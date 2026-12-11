"""Stage the pinned Windows x64 CPython/Tk distribution and NumPy wheel."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


# Published hashes from the PSF Windows release manifest and the NumPy PyPI release.
PYTHON = ("https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.zip",
          "b26ca4b4ee51e157836049934d2b8eabd55939be296f3130254251b6df96ec2f")
NUMPY = ("https://files.pythonhosted.org/packages/45/74/bb9161943fb65caf24e4bb04c788f5c7815e6cb78ac595e7f46781033c82/numpy-2.5.5-cp313-cp313-win_amd64.whl",
         "e0608d1585557b68dcb6a70a41654f7536567960afad79d91752d2863b242b68")


def archive(cache, url, expected):
    target = cache / url.rsplit("/", 1)[1]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        return target
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        download = Path(tmp) / target.name
        with urllib.request.urlopen(url, timeout=90) as response, download.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        if hashlib.sha256(download.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Upstream archive SHA-256 mismatch: {target.name}")
        os.replace(download, target)
    return target


def stage(destination, cache):
    destination.mkdir(parents=True, exist_ok=False)
    for artifact, folder in ((PYTHON, destination), (NUMPY, destination / "Lib/site-packages")):
        with zipfile.ZipFile(archive(cache, *artifact)) as files:
            files.extractall(folder)
    probe = """import json, sys, tkinter, numpy
from pathlib import Path
root = Path(sys.executable).parent.resolve()
tcl = tkinter.Tcl()
assert Path(sys.prefix).resolve() == root
assert Path(numpy.__file__).resolve().is_relative_to(root)
assert Path(tcl.eval('info library')).resolve().is_relative_to(root)
print(json.dumps(dict(python=sys.version.split()[0], tk=tcl.call('info','patchlevel'), numpy=numpy.__version__)))
"""
    info = json.loads(subprocess.check_output([destination / "python.exe", "-I", "-B", "-c", probe]))
    info["upstream_archives"] = [{"url":u, "sha256":s} for u,s in (PYTHON, NUMPY)]
    return info


if __name__ == "__main__":
    print(json.dumps(stage(Path(sys.argv[1]), Path(sys.argv[2]))))

"""Check the exact Windows release archive, then exercise the unpacked applications."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(text):
    rows = {}
    for line in text.splitlines():
        checksum, name = line.split("  ", 1)
        if not re.fullmatch("[0-9a-f]{64}", checksum) or name in rows:
            raise ValueError(f"Bad checksum record: {name}")
        rows[name] = checksum
    return rows


def verify(package, directory):
    external = manifest((package.parent / "SHA256SUMS.txt").read_text(encoding="utf-8-sig"))
    assert set(external) == {package.name, "BUILD_INFO.json"}
    for name in external:
        assert digest(package.parent / name) == external[name], name
    directory.mkdir(parents=True, exist_ok=False)
    root = directory / package.stem
    with zipfile.ZipFile(package) as archive:
        seen = set()
        for item in archive.infolist():
            parts = PurePosixPath(item.filename.replace("\\", "/")).parts
            if (not parts or parts[0] != root.name or ".." in parts or
                    any(":" in p for p in parts) or tuple(p.casefold() for p in parts) in seen):
                raise ValueError(f"Unexpected archive path: {item.filename}")
            seen.add(tuple(p.casefold() for p in parts))
        archive.extractall(directory)
    expected = manifest((root / "CHECKSUMS.sha256").read_text(encoding="utf-8-sig"))
    files = {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()}
    assert files == set(expected) | {"CHECKSUMS.sha256"}, "Archive/checksum file lists differ"
    for name, checksum in expected.items():
        assert digest(root / name) == checksum, name
    assert (root / "BUILD_INFO.json").read_bytes() == (package.parent / "BUILD_INFO.json").read_bytes()
    info = json.loads((root / "BUILD_INFO.json").read_text(encoding="utf-8-sig"))
    apps = root / "build/Release"
    models = apps / "studio_models"
    assert (models / "version.txt").read_text(encoding="utf-8-sig").strip() == info["source_commit"]
    for entry in info["executables"]:
        assert digest(root / entry["path"]) == entry["sha256"]
    for doc in (root / "README.md",root / "docs/INSTALL_RU.md",root / "docs/USER_GUIDE_RU.md",
                models / "digits/EQUATION_MODELS_RU.md"):
        for link in re.findall(r"\]\(([^)]+)\)",doc.read_text(encoding="utf-8")):
            if "://" not in link and not link.startswith("#"):
                assert (doc.parent / link.split("#")[0]).is_file(), (doc,link)
    print(f"PASS {len(files)} packaged files, SHA-256, commit and offline documentation",flush=True)

    # System Python, the developer venv and the GPU cache must not satisfy this smoke test.
    env = os.environ.copy()
    for key in ("PYTHONHOME","PYTHONPATH","NETWORK_STUDIO_PYTHON","NETWORK_STUDIO_ENGINE_PYTHON","NETWORK_STUDIO_MNIST_DATA"):
        env.pop(key,None)
    system_root = Path(os.environ["SystemRoot"])
    env.update(PATH=os.pathsep.join((str(system_root/"System32"),str(system_root))),
               PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1")
    work = directory / "checks"
    work.mkdir()
    def run(exe,*args):
        return subprocess.run([exe,*args],cwd=work,env=env,check=True,stdout=subprocess.PIPE,
                              encoding="utf-8",errors="replace",timeout=420).stdout
    cli = apps / "network_studio_cli.exe"
    assert json.loads(run(cli,"--package-build-info"))["checkpoint_build"] == info["numerical_build"]["checkpoint_build"]
    inventory = json.loads(run(cli,"--devices"))
    assert not inventory["pygenn_version"] and "runtime" in inventory["error"].lower(), inventory
    run(apps / "runtime/python.exe","-B","-X","utf8",models / "verify_model_library.py")
    run(cli,"--config",models / "digits/smoke.json","--backend","cpu","--output","short-mnist")
    summary = json.loads((work / "short-mnist/summary.json").read_text(encoding="utf-8"))
    assert summary["engine"]["backend"] == "cpu" and set(summary["equal_budget"]) == {"stdp","astdp"}
    run(cli,"--preset","4","--duration","0.03","--checkpoint","full.nscp","--output","full")
    run(cli,"--preset","4","--duration","0.03","--stop-at","0.01","--checkpoint","part.nscp","--output","part")
    run(cli,"--resume","part.nscp","--checkpoint","resumed.nscp","--output","resumed")
    for suffix in (".nscp","_trace.csv","_weights.csv","_events.csv"):
        assert digest(work / ("full"+suffix)) == digest(work / ("resumed"+suffix)), suffix
    run(apps / "network_studio.exe","--smoke",str(work / "native-gui"))
    assert "error=\n" in (work / "native-gui/renderer.txt").read_text(encoding="utf-8")
    print("PASS extracted native GUI, checkpoint restart, bundled model library and both CPU MNIST arms",flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive",type=Path)
    p.add_argument("new_directory",type=Path)
    args = p.parse_args()
    verify(args.archive.resolve(),args.new_directory.resolve())

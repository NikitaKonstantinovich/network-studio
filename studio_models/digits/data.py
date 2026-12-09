"""Verified MNIST IDX files and deterministic train/test selections."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import urllib.request

import numpy as np

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = next((d for d in PACKAGE.parents if (d / "CMakeLists.txt").is_file() and
             (d / "studio_models/mnist.py").is_file()), PACKAGE.parent)


def application_version():
    installed = PACKAGE / "version.txt"
    if installed.is_file():
        return installed.read_text(encoding="utf-8-sig").strip()
    try:
        git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return git.stdout.strip() if git.returncode == 0 else "unavailable"


CHECKSUMS = {
    "train-images-idx3-ubyte.gz": "440fcabf73cc546fa21475e81ea370265605f56be210a4024d2ca8f203523609",
    "train-labels-idx1-ubyte.gz": "3552534a0a558bbed6aed32b30c495cca23d567ec52cac8be1a0730e8010255c",
    "t10k-images-idx3-ubyte.gz": "8d422c7b0a1c1c79245a5bcf07fe86e33eeafee792b84584aec276f5a2dbc4e6",
    "t10k-labels-idx1-ubyte.gz": "f7ae60f92e00ec6debd23a6088c31dbd2371eca3ffa0defaefb259924204aec6",
}
URL = "https://storage.googleapis.com/cvdf-datasets/mnist/"
SMOKE = Path(__file__).with_name("mnist-smoke.npz")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def archives(folder, download):
    folder = Path(folder)
    arrays = []
    for name, checksum in CHECKSUMS.items():
        target = folder / name
        if not target.is_file() and download:
            folder.mkdir(exist_ok=True, parents=True)
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                temp = Path(stream.name)
            try:
                urllib.request.urlretrieve(URL + name, temp)
                if digest(temp) != checksum:
                    raise ValueError(f"Invalid downloaded MNIST checksum: {name}")
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
        if not target.is_file():
            raise ValueError(f"Missing {target}; specify --data or --download")
        if digest(target) != checksum:
            raise ValueError(f"MNIST SHA-256 mismatch: {target}")
        with gzip.open(target, "rb") as stream:
            magic, size = struct.unpack(">II", stream.read(8))
            expected = 60000 if name.startswith("train") else 10000
            if size != expected:
                raise ValueError(f"Unexpected number of records: {name}")
            if "images" in name:
                if magic != 2051 or struct.unpack(">II", stream.read(8)) != (28, 28):
                    raise ValueError(f"Wrong image header: {name}")
                shape = size, 784
            else:
                if magic != 2049:
                    raise ValueError(f"Wrong label header: {name}")
                shape = (size,)
            arrays.append(np.frombuffer(stream.read(), dtype=np.uint8).reshape(shape))
    return arrays


def first_per_class(labels, number):
    return np.sort(np.concatenate([np.flatnonzero(labels == c)[:number] for c in range(10)]))


def extract_fixture(folder):
    train, labels, test, truth = archives(folder, False)
    ti, vi = first_per_class(labels, 2), first_per_class(truth, 1)
    np.savez_compressed(SMOKE, train=train[ti], labels=labels[ti], test=test[vi],
                        truth=truth[vi], train_ids=ti, test_ids=vi)


def load_data(preset, directory=None, download=False):
    folder = directory or os.environ.get("NETWORK_STUDIO_MNIST_DATA") or ROOT / "build/mnist-data"
    if preset == "smoke" and not directory and not download:
        with np.load(SMOKE, allow_pickle=False) as z:
            return tuple(z[n] for n in ("train", "labels", "test", "truth", "train_ids", "test_ids"))
    train, labels, test, truth = archives(folder, download)
    if preset == "smoke":
        ti, vi = first_per_class(labels, 2), first_per_class(truth, 1)
        return train[ti], labels[ti], test[vi], truth[vi], ti, vi
    return train, labels, test, truth, np.arange(len(train)), np.arange(len(test))


def save_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")

"""Single-writer, image-boundary checkpoints for the paired MNIST protocol."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

import numpy as np

def replace(source, dest):
    for attempt in range(6):
        try:
            os.replace(source, dest)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.01 * 2**attempt)

@contextmanager
def atomic_file(path):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

def atomic_json(path, content):
    with atomic_file(path) as target:
        target.write((json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())

def atomic_npz(path, **arrays):
    with atomic_file(path) as target:
        np.savez_compressed(target, **arrays)

@contextmanager
def output_lock(out, resume):
    out.mkdir(parents=True, exist_ok=True)
    lock_path = out / ".mnist.lock"
    if not resume and any(p != lock_path for p in out.iterdir()):
        raise ValueError(f"Select an empty result directory or explicitly resume: {out}")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError(f"Another MNIST process owns {out}") from exc
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(f"Another MNIST process owns {out}") from exc
        # Closing lock releases it, including after an abrupt process exit.
        existing = [p for p in out.iterdir() if p != lock_path]
        if existing and not resume:
            raise ValueError(f"Select an empty result directory or explicitly resume: {out}")
        if resume and not (out / ".mnist-state" / "identity.json").is_file():
            raise ValueError("No resumable MNIST state in the chosen result directory")
        yield

def implementation_hash():
    sources = Path(__file__).parent
    names = ("data.py","feedback.py","genn_network.py","event_plasticity.py","frozen.py","genn_graph.py","genn_graph.h","network.py","protocol.py","resume.py","../language.py")
    return hashlib.sha256(b"".join((sources / name).read_bytes().replace(b"\r\n", b"\n") for name in names)).hexdigest()

class Journal:
    def __init__(self, out, resume, every, identity, total_images):
        self.out = out
        self.root = out / ".mnist-state"
        self.root.mkdir(exist_ok=True)
        self.every = every
        self.total_images = total_images
        self.phase = 0
        self.prior_seconds = 0.
        self.last_progress = 0.
        manifest = self.root / "identity.json"
        if resume:
            previous = json.loads(manifest.read_text(encoding="utf-8"))
            if previous != identity:
                fields = sorted(k for k in set(previous) | set(identity) if previous.get(k) != identity.get(k))
                raise ValueError("Incompatible MNIST checkpoint: " + ", ".join(fields))
        else:
            atomic_json(manifest, identity)

    def progress(self, stage, pos, length, obs, delta, saved):
        observations = {k:v+delta[k] for k,v in obs.items()}
        atomic_json(self.out / "progress.json", {"status":"running","stage":stage,"phase":self.phase,
                    "phase_image":pos,"phase_images":length,"checkpoint_image":saved,
                    "completed_images":observations["training_images"]+observations["evaluation_images"],
                    "total_images":self.total_images, "observations":observations, "updated_unix":time.time()})
        self.last_progress = time.monotonic()

    def images(self, stage, length, weights, theta, rule, obs, calculate, *, calculate_batch=None, batch_size=1):
        """Training advances one image. Independent evaluations can fill [start, stop) together."""
        if calculate_batch is not None:
            if rule is not None:
                raise ValueError("MNIST batched evaluation requires a frozen network")
            if type(batch_size) is not int or batch_size < 1:
                raise ValueError("MNIST evaluation batch_size must be a positive integer")
        self.phase += 1
        stem = f"phase_{self.phase:04}"
        state_file = self.root / (stem + ".npz")
        count_file = self.root / (stem + ".npy")
        pos, prior_seconds = 0, 0.
        delta = dict.fromkeys(obs, 0)
        key = [stage, rule, length, len(theta)]
        if state_file.exists():
            with np.load(state_file, allow_pickle=False) as z:
                saved = json.loads(z["metadata"].item())
                if saved["key"] != key:
                    raise ValueError(f"MNIST checkpoint stage mismatch at {stem}")
                pos, delta, prior_seconds = saved["position"], saved["observations"], saved["seconds"]
                if type(pos) is not int or not 0 <= pos <= length or delta.keys() != obs.keys():
                    raise ValueError(f"Invalid MNIST checkpoint counters at {stem}")
                if rule:
                    for name, dest in (("weights",weights),("theta",theta)):
                        value=z[name]
                        if value.shape != dest.shape or value.dtype != dest.dtype or not np.all(np.isfinite(value)):
                            raise ValueError(f"Invalid {name} at {stem}")
                        dest[...] = value
        counts = None
        if not rule:
            # The checkpoint cursor is published only after this prefix is durable.
            if pos:
                counts = np.lib.format.open_memmap(count_file, mode="r+")
                if counts.shape != (length,len(theta)) or counts.dtype != np.int32:
                    raise ValueError(f"Invalid MNIST readout matrix at {stem}")
            else:
                counts = np.lib.format.open_memmap(count_file, mode="w+", dtype=np.int32, shape=(length,len(theta)))
        self.prior_seconds += prior_seconds
        saved_pos = pos
        start = time.perf_counter()
        if pos < length:
            self.progress(stage, pos, length, obs, delta, saved_pos)
        while pos < length:
            if calculate_batch is None:
                input_count, output = calculate(pos)
                if counts is not None:
                    counts[pos] = output
                stop = pos + 1
            else:
                boundary = pos + self.every - pos % self.every
                stop = min(pos + batch_size, boundary, length)
                input_counts, output = calculate_batch(pos, stop)
                input_counts, output = np.asarray(input_counts), np.asarray(output)
                if input_counts.shape != (stop-pos,) or output.shape != (stop-pos,len(theta)):
                    raise ValueError(f"MNIST evaluation returned the wrong batch shape at {stage}[{pos}:{stop}]")
                if not np.issubdtype(input_counts.dtype,np.integer) or not np.issubdtype(output.dtype,np.integer):
                    raise ValueError("MNIST batched readout expects integer spike counts")
                counts[pos:stop] = output
                input_count = int(input_counts.sum(dtype=np.int64))
            delta["training_images" if rule else "evaluation_images"] += stop - pos
            delta["input_spikes"] += input_count
            delta["output_spikes"] += int(output.sum(dtype=np.int64))
            pos = stop
            if pos % self.every == 0 or pos == length:
                if counts is not None:
                    counts.flush()
                    with count_file.open("r+b") as f:
                        os.fsync(f.fileno())
                metadata = dict(key=key, position=pos, observations=delta,
                                seconds=prior_seconds+time.perf_counter()-start)
                with atomic_file(state_file) as f:
                    arrays = {"weights":weights,"theta":theta} if rule else {}
                    np.savez(f,metadata=json.dumps(metadata),**arrays)
                saved_pos = pos
                self.progress(stage,pos,length,obs,delta,saved_pos)
            elif time.monotonic() - self.last_progress >= 10:
                self.progress(stage,pos,length,obs,delta,saved_pos)
        for k in obs:
            obs[k] += delta[k]
        return counts

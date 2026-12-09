"""JSON Lines control channel. One process owns one loaded experiment."""
import json
import os
import sys
import time
import shutil
import subprocess
from pathlib import Path
from engines import Genn, Reference, devices
from language import Network, integer
from stages import Stages

def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result

def cuda_ordinals():
    # nvidia-smi enumerates physical adapters. CUDA_VISIBLE_DEVICES and driver
    # ordering can change visible ordinals; compare PCI addresses before loading.
    import ctypes
    driver = ctypes.WinDLL("nvcuda") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
    def checked(result):
        if result:
            raise RuntimeError(f"CUDA driver returned error {result}")
    checked(driver.cuInit(0))
    count = ctypes.c_int()
    checked(driver.cuDeviceGetCount(ctypes.byref(count)))
    ordinals = {}
    for ordinal in range(count.value):
        device = ctypes.c_int()
        checked(driver.cuDeviceGet(ctypes.byref(device), ordinal))
        bus = ctypes.create_string_buffer(64)
        checked(driver.cuDeviceGetPCIBusId(bus, len(bus), device))
        ordinals[bus.value.decode("ascii").lower().lstrip("0")] = ordinal
    return ordinals

def capabilities():
    state = devices()
    toolkit = os.environ.get("CUDA_PATH")
    binary = str(Path(toolkit)/"bin"/("nvcc.exe" if os.name=="nt" else "nvcc")) if toolkit else shutil.which("nvcc")
    arches = []
    try:
        data = subprocess.run([binary, "--list-gpu-code"], check=True, capture_output=True, text=True, timeout=10)
        arches = data.stdout.split()
    except (TypeError, OSError, subprocess.SubprocessError):
        state["error"] = (state["error"] + " CUDA toolkit nvcc --list-gpu-code unavailable.").strip()
    state["toolkit_architectures"] = arches
    mapped = {}
    if state["devices"]:
        try:
            visible = cuda_ordinals()
            rows = subprocess.check_output(["nvidia-smi", "--query-gpu=index,pci.bus_id",
                                            "--format=csv,noheader"], text=True, timeout=10)
            for row in rows.splitlines():
                i, bus = row.split(",")
                mapped[int(i)] = visible.get(bus.strip().lower().lstrip("0"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            state["error"] += " Cannot map physical PCI devices to CUDA ordinals: " + str(exc)
    for device in state["devices"]:
        device["cuda_ordinal"] = mapped.get(device["id"])
        device["toolkit_compatible"] = device["architecture"] in arches
    return state

def validate_backend(net, backend, device):
    if backend == "reference":
        if net.precision != "float64":
            raise ValueError("reference supports float64; select float64 for CPU")
        if sum(size for _,size,_ in net.pops.values()) > 10000:
            raise ValueError("reference supports at most 10000 instances total")
        return {"device":"CPU", "architecture":"CPU"}
    state = capabilities()
    if state["pygenn_version"] != "5.5.0":
        raise ValueError("CUDA requires PyGeNN 5.5.0. " + state["error"])
    chosen = next((d for d in state["devices"] if d["id"] == device), None)
    if chosen is None:
        raise ValueError(f"CUDA device {device} is unavailable. {state['error']}")
    if chosen["cuda_ordinal"] != device:
        raise ValueError(f"Physical GPU {device} has CUDA ordinal {chosen['cuda_ordinal']}; this mapping is unsupported. "
                         "Run with matching NVIDIA and CUDA PCI order. " + state["error"])
    if not chosen["toolkit_compatible"]:
        raise ValueError(f"nvcc cannot target {chosen['architecture']} on {chosen['name']}. {state['error']}")
    try:
        from pygenn import cuda_backend
    except (ImportError, OSError) as exc:
        raise ValueError(f"PyGeNN CUDA backend unavailable: {exc}") from exc
    return {"device":chosen["name"], "architecture":chosen["architecture"]}

def main():
    # Native build tools inherit stdout. Keep a private copy of the protocol
    # pipe and route regular/native stdout to stderr before importing PyGeNN.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n") as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        session = None
        try:
            for line in sys.stdin.buffer:
                try:
                    req = json.loads(line, object_pairs_hook=unique_keys)
                    cmd = req["cmd"]
                    if cmd == "devices":
                        result = capabilities()
                    elif cmd in ("validate", "open"):
                        config = req["config"]
                        net = Network(config)
                        planned = Stages(config, net)
                        backend = req.get("backend", "reference")
                        if backend not in ("reference", "genn"):
                            raise ValueError("backend: expected reference or genn")
                        device = req.get("device", 0)
                        hardware = validate_backend(net, backend, device)
                        if cmd == "validate":
                            result = dict(populations=len(net.pops), types=len(net.types), channels=len(net.record),
                                          stages=len(planned.entries), precision=net.precision, **hardware)
                        else:
                            if session:
                                session.close()
                                session = None
                            compile_spec = {k: v for k, v in config.items() if k != "stages"}
                            session = Reference(net, config) if backend == "reference" else Genn(net, compile_spec, req.get("device", 0))
                            schedule = planned
                            result = {**session.meta, **session.snapshot(), **schedule.describe()}
                    elif cmd in ("step", "snapshot"):
                        if session is None:
                            raise ValueError("open a configuration before stepping")
                        start = time.perf_counter()
                        if cmd == "step":
                            steps = integer(req.get("steps"), "steps", 1)
                            if (session.step + steps) > round(session.net.duration / session.net.dt) + 0.000001:
                                raise ValueError("steps exceed configured duration")
                            schedule.advance(session, steps)
                        calc = time.perf_counter() - start
                        start = time.perf_counter()
                        result = session.snapshot()
                        result.update(compute_s=calc, download_s=time.perf_counter() - start, **schedule.describe())
                    elif cmd == "close":
                        if session:
                            session.close()
                            session = None
                        result = {}
                    elif cmd == "checkpoint":
                        if not isinstance(session, Reference):
                            raise ValueError("checkpoint is supported for a loaded author FP64 reference experiment only")
                        saved = session.checkpoint()
                        saved["controller"] = schedule.checkpoint()
                        result = {"checkpoint": saved}
                    elif cmd == "resume":
                        if req.get("backend", "reference") != "reference":
                            raise ValueError("checkpoint resume is unavailable for author CUDA experiments")
                        config = req["config"]
                        net = Network(config)
                        planned = Stages(config, net)
                        candidate = Reference(net, config)
                        candidate.restore(req["checkpoint"])
                        planned.update(candidate)
                        if planned.checkpoint() != req["checkpoint"].get("controller"):
                            raise ValueError("checkpoint: incompatible experiment controller or stage")
                        if session:
                            session.close()
                        session = candidate
                        schedule = planned
                        result = {**session.meta, **session.snapshot(), **schedule.describe()}
                    else:
                        raise ValueError(f"unknown worker command {cmd!r}")
                    reply = json.dumps({"ok": True, **result}, allow_nan=False)
                except Exception as exc:
                    reply = json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                replies.write(reply + "\n")
                replies.flush()
        finally:
            if session:
                session.close()

if __name__ == "__main__":
    main()

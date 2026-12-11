"""Fixed grid CPU reference and compiled CUDA populations with sparse coupling."""
from collections import deque
import contextlib
import csv
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .language import BASE_ENV
else:
    from language import BASE_ENV

def devices():
    result = {"devices": [], "pygenn_version": "", "error": ""}
    try:
        result["pygenn_version"] = importlib.metadata.version("pygenn")
    except importlib.metadata.PackageNotFoundError:
        result["error"] = "PyGeNN is not installed in " + sys.executable
    try:
        data = subprocess.run(["nvidia-smi", "--query-gpu=index,name,compute_cap,memory.total,driver_version",
                               "--format=csv,noheader,nounits"], capture_output=True, text=True,
                              timeout=10, check=True)
        for row in csv.reader(data.stdout.splitlines(), skipinitialspace=True):
            i, name, cap, memory, driver = row
            result["devices"].append(dict(id=int(i), name=name, architecture="sm_" + cap.replace(".", ""),
                                          memory_mib=int(memory), driver=driver))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result["error"] += f" NVIDIA device enumeration: {exc}"
    return result

def cache_key(config, engine, version, device):
    # Initial state and static parameters may be folded by GeNN. Only parameters
    # explicitly marked dynamic on the GeNN population are removed from the key.
    spec = json.loads(json.dumps(config))
    for field in ("seed", "record", "duration_ms", "description", "title"):
        spec.pop(field, None)
    dynamic = {}
    for typ in spec["types"]:
        dynamic[typ["id"]] = {p["name"] for p in typ.get("parameters", []) if not p.get("compile_time", False)}
        for param in typ.get("parameters", []):
            if param["name"] in dynamic[typ["id"]]:
                param.pop("value", None)
    for pop in spec["populations"]:
        pop["parameters"] = {k: v for k, v in pop.get("parameters", {}).items() if k not in dynamic[pop["type"]]}
    compiler = ""
    if engine == "genn":
        nvcc = shutil.which("nvcc")
        if nvcc:
            compiler = subprocess.check_output([nvcc, "--version"], text=True).strip()
    source_id = hashlib.sha256(Path(__file__).read_bytes() + Path(__file__).with_name("language.py").read_bytes()).hexdigest()
    key = [spec, engine, version, device, sys.implementation.cache_tag, platform.system(), compiler, source_id]
    return hashlib.sha256(json.dumps(key, sort_keys=True, allow_nan=False).encode()).hexdigest()

def channel_value(typ, var, value):
    if not math.isfinite(value):
        raise ArithmeticError(f"{typ.name}.{var}: non-finite trajectory; check equations and dt_ms")
    return value / typ.scales.get(var, 1.)

class Reference:
    def __init__(self, net, config):
        if net.precision != "float64":
            raise ValueError("reference uses float64; choose float64 for CPU")
        if sum(size for _, size, _ in net.pops.values()) > 10000:
            raise ValueError("reference supports at most 10000 coordinates per network population total")
        self.net, self.step = net, 0
        self.config_hash = hashlib.sha256(json.dumps(config, sort_keys=True, allow_nan=False).encode()).hexdigest()
        self.cells = {}
        self.events = dict.fromkeys(net.pops, 0)
        self.meta = dict(engine_version=sys.version.split()[0], architecture="CPU", device="CPU", cache_hit=False,
                         cache_key=cache_key(config, "reference", sys.version.split()[0], "CPU"), compile_s=0., load_s=0.)
        for name, (typ, size, params) in net.pops.items():
            self.cells[name] = []
            for _ in range(size):
                env = {**BASE_ENV, **params, **typ.initial, **dict.fromkeys(typ.inputs, 0.),
                       "time_ms": 0., "dt_ms": net.dt, "spike": 0.}
                env.update({k: f(env) for k, f in typ.outputs.items()})
                self.cells[name].append(env)

        self.past = []
        for src, _, out, _, _, delay in net.connections:
            initial = tuple(env[out] for env in self.cells[src])
            self.past.append(deque([initial] * delay))

    def advance(self, steps):
        net = self.net
        for _ in range(steps):
            for pop, (typ, _, _) in net.pops.items():
                for env in self.cells[pop]:
                    env.update(dict.fromkeys(typ.inputs, 0.))
            for j, (src, dst, out, inp, edges, delay) in enumerate(net.connections):
                signal = tuple(env[out] for env in self.cells[src])
                if delay:
                    self.past[j].append(signal)
                    signal = self.past[j].popleft()
                for a, b, gain in edges:
                    self.cells[dst][b][inp] += signal[a] * gain
            for name, (typ, _, _) in net.pops.items():
                for env in self.cells[name]:
                    env["time_ms"] = self.step * net.dt
                    before = [fn(env) if mode != "level" else False for fn, _, mode in typ.events]
                    env.update({k: env[k] + net.dt * fn(env) for k, fn in typ.rhs.items()})
                    triggers = [((not fn(env) and old) if mode == "falling" else fn(env) and not old)
                                for (fn, _, mode), old in zip(typ.events, before)]
                    for active, (_, actions, _) in zip(triggers, typ.events):
                        if active:
                            for k, fn in actions:
                                env[k] = fn(env)
                    env["spike"] = float(any(triggers))
                    self.events[name] += int(any(triggers))
                    env.update({k: fn(env) for k, fn in typ.outputs.items()})
            self.step += 1

    def snapshot(self):
        samples = {k: channel_value(self.net.pops[p][0], v, self.cells[p][i][v])
                   for k, (p, i, v) in self.net.record.items()}
        return dict(time_ms=self.step * self.net.dt, step=self.step, samples=samples, events=dict(self.events))

    def checkpoint(self):
        cells = {p: [{k: env[k] for k in [*typ.states, *typ.outputs, "spike"]} for env in self.cells[p]]
                 for p, (typ, _, _) in self.net.pops.items()}
        return dict(format="studio-author-reference-checkpoint-1", engine_key=self.meta["cache_key"],
                    config_sha256=self.config_hash, step=self.step, cells=cells, events=dict(self.events),
                    pending=[list(q) for q in self.past])

    def restore(self, saved):
        def real(value):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("checkpoint: invalid state value")
            return value

        expected = self.checkpoint()
        if any(saved.get(k) != expected[k] for k in ("format", "engine_key", "config_sha256")):
            raise ValueError("checkpoint: incompatible build, model or configuration")
        step = saved.get("step")
        if type(step) is not int or not 0 <= step <= round(self.net.duration/self.net.dt):
            raise ValueError("checkpoint: invalid step")
        if saved["cells"].keys() != self.cells.keys() or saved["events"].keys() != self.cells.keys():
            raise ValueError("checkpoint: populations differ")
        for p, (typ, size, _) in self.net.pops.items():
            if len(saved["cells"][p]) != size:
                raise ValueError("checkpoint: population size differs")
            for env, state in zip(self.cells[p], saved["cells"][p]):
                if state.keys() != expected["cells"][p][0].keys():
                    raise ValueError("checkpoint: coordinates differ")
                env.update({k: real(v) for k, v in state.items()})
            count = saved["events"][p]
            if type(count) is not int or not 0 <= count <= step * size:
                raise ValueError("checkpoint: invalid event count")
            self.events[p] = count
        if len(saved["pending"]) != len(self.past):
            raise ValueError("checkpoint: projection count differs")
        for j, (src, _, _, _, _, delay) in enumerate(self.net.connections):
            queue = saved["pending"][j]
            if len(queue) != delay or any(len(row) != self.net.pops[src][1] for row in queue):
                raise ValueError("checkpoint: invalid delay history")
            self.past[j] = deque(tuple(real(v) for v in row) for row in queue)
        self.step = step

    def close(self):
        pass

def generate_neuron(typ, pg):
    variables = ["a_" + k for k in [*typ.states, *typ.outputs]] + ["nsSpike", "nsCount"]
    lines = []
    for i, (cond, _, mode) in enumerate(typ.events):
        if mode != "level":
            lines.append(f"const bool before{i} = {cond.cpp};")
    for name, rhs in typ.rhs.items():
        lines.append(f"const scalar d_{name} = {rhs.cpp};")
    for name in typ.states:
        lines.append(f"a_{name} += dt * d_{name};")
    for i, (cond, _, mode) in enumerate(typ.events):
        pred = {"level": cond.cpp, "rising": f"(!before{i} && {cond.cpp})",
                "falling": f"(before{i} && !{cond.cpp})"}[mode]
        lines.append(f"const bool fired{i} = {pred};")
    lines.append("nsSpike = 0.0;")
    for i, (_, actions, _) in enumerate(typ.events):
        lines.append(f"if (fired{i}) {{")
        lines.append("nsSpike = 1.0;")
        for name, expr in actions:
            lines.append(f"a_{name} = {expr.cpp};")
        lines.append("}")
    lines.append("if(nsSpike > 0.0) { nsCount++; }")
    for k, expr in typ.outputs.items():
        lines.append(f"a_{k} = {expr.cpp};")
    return pg.create_neuron_model("Author_" + typ.name,
                                  params=["a_" + k for k in typ.params],
                                  vars=[(k, "scalar" if k != "nsCount" else "uint64_t") for k in variables],
                                  additional_input_vars=[("a_" + k, "scalar", 0.) for k in typ.inputs],
                                  sim_code="\n".join(lines))

@contextlib.contextmanager
def build_lock(directory):
    """Process-scoped lock; the OS releases it when a build is cancelled."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "build.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            # PyGeNN initializes MSVC before entering the build lock. Re-running
            # vcvars64 from nvcc can fail during device linking in a GUI worker.
            if os.environ.get("VCToolsInstallDir") and shutil.which("cl.exe"):
                flags = os.environ.get("NVCC_APPEND_FLAGS", "")
                configured = (os.environ.get("NVCC_PREPEND_FLAGS", "") + " " + flags).split()
                if not {"--use-local-env", "-use-local-env"}.intersection(configured):
                    os.environ["NVCC_APPEND_FLAGS"] = (flags + " --use-local-env").strip()
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(.25)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

class Genn:
    def __init__(self, net, config, device_id):
        import numpy as np
        import pygenn as pg
        from pygenn import cuda_backend
        available = devices()
        device = next((x for x in available["devices"] if x["id"] == device_id), None)
        if device is None:
            raise ValueError(f"CUDA device {device_id} is unavailable: {available['error']}")
        self.net, self.step = net, 0
        key = cache_key(config, "genn", available["pygenn_version"], device)
        root = Path(os.environ.get("NETWORK_STUDIO_GENN_CACHE", Path(__file__).resolve().parents[1] / "build" / "genn-cache"))
        directory = root.resolve() / key[:20]
        self.model = pg.GeNNModel("double" if net.precision == "float64" else "float", "ns",
                                  backend="cuda", device_select_method=cuda_backend.DeviceSelect.MANUAL,
                                  manual_device_id=device_id)
        self.model.dt = net.dt
        # Equations are deterministic; randomized inputs are materialized by experiment controllers.
        self.populations = {}
        for name, (typ, size, params) in net.pops.items():
            initial = {"a_" + k: v for k, v in typ.initial.items()}
            # Derived outputs can depend on instance parameters. Pass arrays so
            # these runtime initial values never become compile-time constants.
            env = {**BASE_ENV, **params, **typ.initial, **dict.fromkeys(typ.inputs, 0.), "time_ms": 0., "dt_ms": net.dt}
            initial.update({"a_" + k: np.full(size, expr(env)) for k, expr in typ.outputs.items()})
            initial.update(nsSpike=0., nsCount=0)
            group = self.model.add_neuron_population("P_" + name, size, generate_neuron(typ, pg),
                                                      {"a_" + k: v for k, v in params.items()}, initial)
            for k, entry in typ.params.items():
                if not entry.get("compile_time", False):
                    group.set_param_dynamic("a_" + k)
            self.populations[name] = group
        reduce_events = pg.create_custom_update_model("EventTotal",
                        update_code="total = source;",
                        vars=[("total", "uint64_t", pg.CustomUpdateVarAccess.REDUCE_NEURON_SUM)],
                        var_refs=[("source", "uint64_t", pg.VarAccessMode.READ_ONLY)])
        self.totals = {p:self.model.add_custom_update("Sum_" + p, "ReadEvents", reduce_events, {},
                            {"total":0}, {"source":pg.create_var_ref(group, "nsCount")})
                       for p, group in self.populations.items()}
        selected = {}
        for p, i, v in net.record.values():
            selected.setdefault((p,v), set()).add(i)
        self.slices = {}
        for channel, indices in selected.items():
            runs = []
            for idx in sorted(indices):
                if runs and idx == runs[-1][1]:
                    runs[-1][1] += 1
                else:
                    runs.append([idx, idx+1])
            self.slices[channel] = runs
        analog = pg.create_weight_update_model("AuthorLink", vars=[("gain", "scalar", pg.VarAccess.READ_ONLY)],
                                               pre_neuron_var_refs=[("signal", "scalar", pg.VarAccessMode.READ_ONLY)],
                                               synapse_dynamics_code="addToPost(gain * signal);")
        for i, (src, dst, out, inp, edges, delay) in enumerate(net.connections):
            a, b, gains = map(np.asarray, zip(*edges))
            pre = self.populations[src]
            wu = pg.init_weight_update(analog, vars={"gain": gains},
                                       pre_var_refs={"signal": pg.create_var_ref(pre, self.varname(out))})
            syn = self.model.add_synapse_population(f"C{i}", "SPARSE", pre, self.populations[dst],
                                                    wu, pg.init_postsynaptic("DeltaCurr"))
            syn.axonal_delay_steps = delay
            syn.post_target_var = "a_" + inp
            syn.set_sparse_connections(a, b)
        with build_lock(directory):
            start = time.perf_counter()
            marker = directory / "complete"
            hit = marker.is_file() and marker.read_text() == key
            self.model.build(str(directory), never_rebuild=hit, always_rebuild=not hit)
            compiled = time.perf_counter() - start
            start = time.perf_counter()
            self.model.load()
            for name, (typ, _, params) in net.pops.items():
                for k, entry in typ.params.items():
                    if not entry.get("compile_time", False):
                        self.populations[name].set_dynamic_param_value("a_" + k, params[k])
            self.sync()
            loaded = time.perf_counter() - start
            if not hit:
                marker.write_text(key)
        self.meta = dict(cache_key=key, engine_version=available["pygenn_version"], architecture=device["architecture"],
                         device=device["name"], compile_s=compiled, load_s=loaded, cache_hit=hit)

    @staticmethod
    def varname(var):
        return "nsSpike" if var == "spike" else "a_" + var

    @staticmethod
    def sync():
        import ctypes
        driver = ctypes.WinDLL("nvcuda") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
        status = driver.cuCtxSynchronize()
        if status:
            raise RuntimeError(f"CUDA synchronization failed ({status})")

    def advance(self, steps):
        for _ in range(steps):
            self.model.step_time()
        self.sync()
        self.step += steps

    def snapshot(self):
        self.model.custom_update("ReadEvents")
        copied, payload = {}, 0
        for (p,v), runs in self.slices.items():
            var = self.populations[p].vars[self.varname(v)]
            # current_view is a host view into the last written delay slot.
            # The pinned 5.5 runtime exposes an element-wise slice copy.
            view = var.current_view.ravel()
            offset = (view.ctypes.data - var.view.ctypes.data) // view.itemsize
            for begin, end in runs:
                var._array.pull_slice_1d_from_device(offset + begin, end - begin)
                payload += (end - begin) * view.itemsize
            copied[p,v] = view
        samples = {label: channel_value(self.net.pops[p][0], v, float(copied[p,v][i]))
                   for label, (p,i,v) in self.net.record.items()}
        events = {}
        for name, total in self.totals.items():
            var = total.vars["total"]
            var.pull_from_device()
            events[name] = int(var.view.item())
            payload += var.view.itemsize
        return dict(time_ms=self.step * self.net.dt, step=self.step, samples=samples, events=events,
                    download_bytes=payload)

    def close(self):
        self.model.unload()

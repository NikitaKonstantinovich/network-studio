"""Replicable sparse LIF/astrocyte/STDP benchmark for PyGeNN CUDA."""
import argparse
import ctypes
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import numpy as np

from digits.data import ROOT, application_version, save_json
from engines import build_lock, devices


def device_memory():
    driver = ctypes.WinDLL("nvcuda") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
    if driver.cuCtxSynchronize():
        raise RuntimeError("CUDA context synchronization failed")
    free, total = ctypes.c_size_t(), ctypes.c_size_t()
    if driver.cuMemGetInfo_v2(ctypes.byref(free), ctypes.byref(total)):
        raise RuntimeError("cuMemGetInfo_v2 failed")
    return {"free_bytes": free.value, "total_bytes": total.value}


def baseline_memory(device_id):
    """Use the CUDA primary context for comparable queries before load and after unload."""
    driver = ctypes.WinDLL("nvcuda") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
    device, ctx, popped = ctypes.c_int(), ctypes.c_void_p(), ctypes.c_void_p()
    def check(code):
        if code:
            raise RuntimeError(f"CUDA driver memory probe failed: {code}")
    check(driver.cuInit(0))
    check(driver.cuDeviceGet(ctypes.byref(device), device_id))
    check(driver.cuDevicePrimaryCtxRetain(ctypes.byref(ctx), device))
    try:
        check(driver.cuCtxPushCurrent_v2(ctx))
        try:
            return device_memory()
        finally:
            check(driver.cuCtxPopCurrent_v2(ctypes.byref(popped)))
    finally:
        check(driver.cuDevicePrimaryCtxRelease_v2(device))


class Monitor:
    """Sample total device memory through NVML's nvidia-smi front end, including other clients."""
    def __init__(self, device):
        self.samples = []
        self.command = ["nvidia-smi", "-i", str(device), "--query-gpu=memory.used",
                        "--format=csv,noheader,nounits"]

    def __enter__(self):
        self.samples.append(int(subprocess.check_output(self.command, text=True).strip()))
        self.process = subprocess.Popen(self.command + ["-lms", "50"], stdout=subprocess.PIPE,
                                        text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def collect():
            for line in self.process.stdout:
                if line.strip().isdigit():
                    self.samples.append(int(line))
        self.thread = threading.Thread(target=collect, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.process.terminate()
        self.process.wait()
        self.thread.join()
        self.process.stdout.close()


def run(cfg, output, device_id):
    import pygenn as pg
    from pygenn import cuda_backend
    directory = Path(output).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError("Benchmark needs an empty output directory")
    card = next((d for d in devices()["devices"] if d["id"] == device_id), None)
    if not card:
        raise ValueError(f"No NVIDIA device {device_id}")
    n, a, k = (cfg[v] for v in ("neurons", "astrocytes", "outdegree"))
    if n != 10000 or a != 1000 or k != 100 or cfg["precision"] != "float64" or cfg["dt_ms"] != 1:
        raise ValueError("The comparison scenario requires 10000 LIF, 1000 astrocytes, 1M edges, FP64, 1 ms")
    if cfg.get("format") != "studio-scale-1":
        raise ValueError("Expected studio-scale-1 configuration")
    if cfg["steps"] < 50 or cfg["trials"] < 1 or cfg["stimulus_period_ms"] < 2:
        raise ValueError("At least 50 steps, one trial and period >=2 ms are required")
    version = importlib.metadata.version("pygenn")
    compiler = subprocess.check_output(["nvcc", "--version"], text=True).strip()
    source_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    key = hashlib.sha256(json.dumps([source_hash, card, version, compiler, cfg["weight_initial"],
        cfg["stimulus_period_ms"], cfg["dt_ms"], n, a, k, cfg["precision"]], sort_keys=True).encode()).hexdigest()
    cache = ROOT / "build" / "genn-cache" / key[:20]
    model = pg.GeNNModel("double", "Scale", backend="cuda",
        device_select_method=cuda_backend.DeviceSelect.MANUAL, manual_device_id=device_id)
    model.dt = 1
    lif_model = pg.create_neuron_model("LIF", params=[("period", "int")],
        vars=[("v","scalar"), ("phase","int"), ("fired","int"), ("spikes","uint32_t"), ("glu","scalar"),
              ("trace","scalar"), ("oldTrace","scalar"), ("sicTotal","scalar")],
        additional_input_vars=[("sic","scalar",0.)],
        sim_code="""
            glu = Isyn;
            sicTotal += sic;
            v = v * exp(-dt / 20.0) + Isyn + sic + ((phase == 0) ? 1.2 : 0.0);
            phase = (phase + 1) % period;
            fired = (v >= 1.0);
            oldTrace = trace * exp(-dt / 20.0);
            trace = fired ? 1.0 : oldTrace;
            if (fired) { v=0.0; spikes++; }
        """, threshold_condition_code="fired != 0")
    neurons = model.add_neuron_population("Neurons", n, lif_model, {"period": cfg["stimulus_period_ms"]},
        {"v": 0., "phase": 0, "fired": 0, "spikes": 0, "glu": 0., "trace": 0., "oldTrace": 0., "sicTotal": 0.})
    astro_model = pg.create_neuron_model("Astrocyte", vars=[("response","scalar"), ("calcium","scalar")],
        sim_code="""
            const scalar dc = (response - calcium) / 100.0;
            response += dt * (-response + 0.1 * Isyn) / 20.0;
            calcium += dt * dc;
        """)
    astro = model.add_neuron_population("Astro", a, astro_model, {}, {"response": 0., "calcium": 0.})
    plastic = pg.create_weight_update_model("STDP", vars=[("w","scalar")],
        pre_neuron_var_refs=[("xf","scalar"), ("preF","int")],
        post_neuron_var_refs=[("yf","scalar"), ("postF","int")],
        pre_spike_syn_code="""
            addToPost(w);
            const scalar dw = (postF ? 0.0001 * xf : 0.0) - 0.00012 * yf;
            w = fmin(0.03, fmax(0.0, w + dw));
        """, post_spike_syn_code="""
            if (!preF) w = fmin(0.03, w + 0.0001 * xf);
        """)
    initial_w = cfg["weight_initial"]
    if not 0 < initial_w < .03:
        raise ValueError("Initial STDP weight must lie between 0 and .03")
    recurrent = model.add_synapse_population("Excitatory", "SPARSE", neurons, neurons,
        pg.init_weight_update(plastic, vars={"w": initial_w},
            pre_var_refs={"xf": "oldTrace", "preF": "fired"},
            post_var_refs={"yf": "oldTrace", "postF": "fired"}), pg.init_postsynaptic("DeltaCurr"))
    # Offsets lie in [1,9901], are unique and cover 100 offsets at each source.
    ids = np.arange(n, dtype=np.uint32)
    pre = np.repeat(ids, k)
    post = ((ids[:,None] + 1 + 100 * np.arange(k, dtype=np.uint32)) % n).ravel()
    recurrent.set_sparse_connections(pre, post)
    conn_hash = hashlib.sha256(pre.tobytes() + post.tobytes()).hexdigest()
    analog = pg.create_weight_update_model("Analog", params=["gain"], pre_neuron_var_refs=[("val","scalar")],
                                          synapse_dynamics_code="addToPost(val * gain);")
    domains = ids // (n // a)
    to_astro = model.add_synapse_population("Glutamate", "SPARSE", neurons, astro,
        pg.init_weight_update(analog, {"gain": 1.}, pre_var_refs={"val": "glu"}), pg.init_postsynaptic("DeltaCurr"))
    to_astro.set_sparse_connections(ids, domains)
    from_astro = model.add_synapse_population("SIC", "SPARSE", astro, neurons,
        pg.init_weight_update(analog, {"gain": .05}, pre_var_refs={"val": "calcium"}), pg.init_postsynaptic("DeltaCurr"))
    from_astro.post_target_var = "sic"
    from_astro.set_sparse_connections(domains, ids)
    outcomes = []
    save_json(directory / "config.json", cfg)
    with Monitor(device_id) as monitor, build_lock(cache):
        marker = cache / "complete"
        hit = marker.is_file() and marker.read_text() == key
        start = time.perf_counter()
        model.build(str(cache), never_rebuild=hit, always_rebuild=not hit)
        build_s = time.perf_counter() - start
        for trial in range(cfg["trials"]):
            before_memory = baseline_memory(device_id)
            start = time.perf_counter()
            model.load()
            phase = neurons.vars["phase"]
            phase.view[...] = np.random.default_rng(np.random.SeedSequence([cfg["seed"], trial])).integers(
                cfg["stimulus_period_ms"], size=phase.view.shape)
            phase.push_to_device()
            loaded_memory = device_memory()
            load_s = time.perf_counter() - start
            if trial == 0:
                marker.write_text(key)
            start = time.perf_counter()
            for i in range(cfg["steps"]):
                model.step_time()
            final_memory = device_memory()
            compute_s = time.perf_counter() - start
            start = time.perf_counter()
            def pull(var):
                var.pull_from_device()
                return np.asarray(var.values).ravel()
            v = pull(neurons.vars["v"])
            ca = pull(astro.vars["calcium"])
            w = pull(recurrent.vars["w"])
            spike_count = pull(neurons.vars["spikes"])
            sic = pull(neurons.vars["sicTotal"])
            device_memory()
            download_s = time.perf_counter() - start
            changed = int(np.count_nonzero(np.abs(w - initial_w) > 1e-12))
            if len(w) != n*k or not changed or not np.all(ca > 0) or not np.all(sic > 0):
                raise RuntimeError("Incomplete benchmark: verify nonzero plasticity and both feedback pathways")
            outcomes.append({"trial": trial + 1, "load_s": load_s, "synchronized_compute_s": compute_s,
                "download_s": download_s, "spikes": int(spike_count.sum()), "active_astrocytes": int((ca>0).sum()),
                "changed_weights": changed, "max_abs_delta_w": float(np.abs(w-initial_w).max()),
                "mean_sic_integral": float(sic.mean()), "free_memory_loaded": loaded_memory,
                "free_memory_done": final_memory, "final_samples": {"v":v[:4].tolist(),
                "calcium": ca[:4].tolist(), "weights": w[:4].tolist()}})
            model.unload()
            after_memory = baseline_memory(device_id)
            outcomes[-1].update(free_memory_before_load=before_memory, free_memory_after_unload=after_memory,
                observed_load_delta_bytes=before_memory["free_bytes"] - loaded_memory["free_bytes"],
                observed_unload_delta_bytes=after_memory["free_bytes"] - final_memory["free_bytes"])
    model_s = cfg["steps"] * cfg["dt_ms"] / 1000
    compute_total = sum(r["synchronized_compute_s"] for r in outcomes)
    trial_total = sum(r["synchronized_compute_s"]+r["load_s"]+r["download_s"] for r in outcomes)
    result = {"config":cfg,"config_sha256":hashlib.sha256((directory/"config.json").read_bytes()).hexdigest(),
        "application_revision":application_version(),
        "implementation_sha256":source_hash,"engine":"pygenn "+version,"gpu":card,"nvcc":compiler,
        "precision":"float64","method":"1 ms exponential LIF and trace, Euler astrocyte, grid spike delivery",
        "topology_sha256":conn_hash,"plastic_edges":n*k,"astro_afferents":n,"sic_pairs":n,
        "recorded_final_channels":12,"sampled_board_vram_peak_mib":max(monitor.samples),
        "sampled_board_vram_initial_mib":monitor.samples[0],"board_samples":len(monitor.samples),
        "memory_scope":"nvidia-smi samples whole board at 50 ms; other processes included. CUDA free/total sampled before load, after load, after compute, after unload. Free-memory deltas include allocator and driver effects.",
        "cache_hit":hit,"cache_key":key,"build_or_cache_check_s":build_s,
        "synchronized_s_per_model_s":compute_total/(cfg["trials"]*model_s),
        "trials_per_hour_excluding_build":3600*cfg["trials"]/trial_total,"trials":outcomes}
    save_json(directory / "summary.json", result)
    print(json.dumps({k:result[k] for k in ("gpu","synchronized_s_per_model_s","sampled_board_vram_peak_mib","trials_per_hour_excluding_build")}))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("scale.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--device", type=int, default=0)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    if args.steps is not None:
        config["steps"] = args.steps
    from app import describe_run
    describe_run("genn",args.device,"float64","exponential LIF/trace + Euler Ca",config["dt_ms"])
    run(config, args.output, args.device)

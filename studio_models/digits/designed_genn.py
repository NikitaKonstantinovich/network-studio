"""GeNN FP64 training with user-selected pre/post rates and percentile exponent."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import time

import numpy as np

from .designed import CANONICAL
from .genn_network import GennNetwork
from .network import INPUTS


class DesignedGennNetwork(GennNetwork):
    """Reuse the legacy image upload/reset/readback and frozen-evaluation lifecycle."""
    def __init__(self, n, bins, directory, recipes, feedback=None, device_id=0):
        import pygenn as pg
        from pygenn import cuda_backend
        try:
            from ..engines import build_lock
        except ImportError:
            from engines import build_lock
        self.n, self.bins, self.recipes = n, bins, recipes
        self._graph = self._graph_root = None
        self.astro_initial = {"a_" + k: v for k, v in feedback.t.initial.items()} if feedback else {}
        astro_code = feedback.gpu_code() if feedback else ""
        version = importlib.metadata.version("pygenn")
        device = subprocess.check_output(["nvidia-smi", "-i", str(device_id),
            "--query-gpu=name,compute_cap,driver_version", "--format=csv,noheader"], text=True).strip()
        compiler = subprocess.check_output(["nvcc", "--version"], text=True).strip()
        # Parameters are uploaded before each image; every recipe uses this same compiled operator.
        fingerprint = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        settings = (fingerprint, version, device, device_id, compiler, n, bins, astro_code, self.astro_initial)
        key = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:20]
        cache = Path(directory).resolve() / key
        self._stock_root = cache
        sim = pg.GeNNModel("double", "AuthoredMNIST" + key, backend="cuda",
                           device_select_method=cuda_backend.DeviceSelect.MANUAL, manual_device_id=device_id)
        self.model = sim
        sim.dt = 1
        trace_vars = [("frame", "int"), ("fired", "int"), ("trace", "scalar"), ("oldTrace", "scalar")]
        source_type = pg.create_neuron_model("RecordedPixels", params=[("length", "int")], vars=trace_vars,
            extra_global_params=[("raster", "uint8_t*")], sim_code="""
                oldTrace = trace * exp(-dt / 20.0);
                fired = (frame < length) && (raster[frame * num_neurons + id] != 0);
                trace = fired ? 1.0 : oldTrace;
                frame++;
            """, threshold_condition_code="fired != 0")
        init_trace = {"frame": 0, "fired": 0, "trace": 0., "oldTrace": 0.}
        self.source = sim.add_neuron_population("Sources", INPUTS, source_type, {"length": bins}, init_trace)
        self.source.extra_global_params["raster"].set_init_values(np.zeros(INPUTS * bins, np.uint8))
        lif_type = pg.create_neuron_model("AdaptiveLIF", params=[("length", "int"), ("training", "int")],
            vars=[*trace_vars, ("ref", "int"), ("v", "scalar"), ("theta", "scalar"), ("count", "int"),
                  ("recoveryGain", "scalar"), *[(k, "scalar") for k in self.astro_initial]],
            sim_code="""
                fired = 0;
                if (frame < length) {
                    if (training) theta *= exp(-dt / 1.0e7);
                    if (ref > 0) { v = -60.0; ref--; }
                    else {
                        v = -65.0 + (v + 65.0) * exp(-dt / 100.0) + Isyn;
                        fired = v >= -52.0 + theta;
                    }
                    if (fired) {
                        ref = 5; v = -60.0; count++;
                        if (training) theta += 0.05;
                    }
                    oldTrace = trace * exp(-dt / 20.0);
                    trace = fired ? 1.0 : oldTrace;
                    ASTRO_CODE
                }
                frame++;
            """.replace("ASTRO_CODE", astro_code), threshold_condition_code="fired != 0")
        self.lif = sim.add_neuron_population("LIF", n, lif_type, {"length": bins, "training": 0},
            {**init_trace, "v": -65., "ref": 0, "theta": 0., "count": 0, "recoveryGain": 0., **self.astro_initial})
        self.lif.set_param_dynamic("training")
        weight_type = pg.create_weight_update_model("AuthoredPlasticity",
            params=[("rule", "int"), "percentile", "etaPre", "etaPost", "power"],
            vars=[("w", "scalar"), ("alive", "uint8_t")],
            pre_neuron_var_refs=[("preFired", "int"), ("xpre", "scalar")],
            post_neuron_var_refs=[("postFired", "int"), ("xpost", "scalar"), ("ca", "scalar")],
            synapse_dynamics_code="""
                if (alive) {
                    if (preFired) addToPost(w);
                    if (rule && (preFired || postFired)) {
                        scalar gain = 0.0;
                        const scalar baseGain = etaPost * xpre;
                        if (postFired && baseGain > 0.0) {
                            scalar factor = 1.0;
                            if (rule == 2) factor = percentile > 0.0 ? pow(w / percentile, power) : 0.0;
                            if (rule == 3) factor += ca;
                            gain = baseGain * factor;
                        }
                        w = fmin(1.0, fmax(0.0, w + gain - etaPre * preFired * xpost));
                    }
                }
            """)
        defaults = {"rule": 0, "percentile": 0., "etaPre": 0., "etaPost": 0., "power": 0.}
        self.feed = sim.add_synapse_population("Feedforward", "DENSE", self.source, self.lif,
            pg.init_weight_update(weight_type, defaults, {"w": 0., "alive": 1},
                pre_var_refs={"preFired": "fired", "xpre": "oldTrace"},
                post_var_refs={"postFired": "fired", "xpost": "oldTrace", "ca": "recoveryGain"}),
            pg.init_postsynaptic("DeltaCurr"))
        for param in defaults:
            self.feed.set_wu_param_dynamic(param)
        lateral = pg.create_weight_update_model("LateralInhibition",
            pre_spike_syn_code="if (id_pre != id_post) { addToPost(-120.0); }")
        sim.add_synapse_population("Lateral", "DENSE", self.lif, self.lif,
            pg.init_weight_update(lateral), pg.init_postsynaptic("DeltaCurr"))
        with build_lock(cache):
            marker = cache / "complete"
            hit = marker.is_file() and marker.read_text() == key
            start = time.perf_counter()
            sim.build(path_to_model=str(cache), never_rebuild=hit, always_rebuild=not hit)
            built = time.perf_counter()
            self.restore()
            marker.write_text(key)
        self.info = {"backend": "genn", "engine": "pygenn " + version, "gpu": device, "precision": "float64",
                     "integration": "fixed grid, exponential leak + jumps, dt=1 ms", "cache_key": key,
                     "weight_updates": "authored_power_rule", "learning_rules": recipes,
                     "cuda_graph": {"enabled": False, "reason": "authored training uses ordinary GeNN stepping"},
                     "cache_hit": hit, "build_or_cache_check_s": built - start, "load_s": time.perf_counter() - built}

    def present(self, spikes, weights, theta, mask, rule):
        # The base method uses mode 2 to compute fresh Q98 before this image and mode 3 for Ca.
        recipe = self.recipes.get(rule, CANONICAL["stdp"])
        self.feed.set_dynamic_param_value("etaPre", recipe["eta_pre"])
        self.feed.set_dynamic_param_value("etaPost", recipe["eta_post"])
        self.feed.set_dynamic_param_value("power", recipe["power"])
        mode = ("astdp" if recipe["power"] > 0 else "stdp") if rule in self.recipes else rule
        return super().present(spikes, weights, theta, mask, mode)

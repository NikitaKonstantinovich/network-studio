"""Fixed-grid CUDA kernel definitions for PyGeNN 5.5."""
import hashlib
import importlib.metadata
import os
from pathlib import Path
import subprocess
import time

import numpy as np

from . import event_plasticity, genn_graph
from .network import INPUTS, q98


def push(var, value):
    var.view[...] = np.asarray(value).reshape(var.view.shape) if np.ndim(value) else value
    var.push_to_device()


def read(var, shape):
    var.pull_from_device()
    return var.view.reshape(shape).copy()


class GennNetwork:
    def __init__(self, n, bins, directory, feedback=None, device_id=0, *, dense_reference=True, cuda_graph=False):
        try:
            from pygenn import (GeNNModel, create_neuron_model, create_weight_update_model,
                                init_weight_update, init_postsynaptic)
        except ImportError as exc:
            raise ValueError("PyGeNN 5.5 with CUDA is required for --backend genn") from exc
        self.n, self.bins = n, bins
        version = importlib.metadata.version("pygenn")
        from pygenn import cuda_backend
        try:
            from ..engines import build_lock
        except ImportError:
            from engines import build_lock
        device = subprocess.check_output(["nvidia-smi", "-i", str(device_id),
            "--query-gpu=name,compute_cap,driver_version", "--format=csv,noheader"], text=True).strip()
        compiler = subprocess.check_output(["nvcc", "--version"], text=True).strip()
        astro_code = feedback.gpu_code() if feedback else ""
        self.astro_initial = {"a_" + k: v for k,v in feedback.t.initial.items()} if feedback else {}
        source = Path(__file__).read_bytes() + Path(event_plasticity.__file__).read_bytes()
        key = hashlib.sha256(source + genn_graph.fingerprint().encode() + repr((dense_reference, version, device, device_id, n, bins, "fp64",
                             compiler, astro_code, self.astro_initial)).encode()).hexdigest()[:18]
        model = GeNNModel("double", "MNIST" + key, backend="cuda",
                          device_select_method=cuda_backend.DeviceSelect.MANUAL, manual_device_id=device_id)
        self.model = model
        model.dt = 1
        # All populations reset fast state between images. The extra final step
        # commits the last emitted pre/post weight updates without a new emission.
        source_type = create_neuron_model("RecordedPoisson", params=[("length", "int")],
            vars=[("frame", "int"), ("fired", "int"), ("trace", "scalar"), ("oldTrace", "scalar")],
            extra_global_params=[("raster", "uint8_t*")],
            sim_code="""
                oldTrace = trace * exp(-dt / 20.0);
                fired = (frame < length) && (raster[frame * num_neurons + id] != 0);
                trace = fired ? 1.0 : oldTrace;
                frame++;
            """, threshold_condition_code="fired != 0")
        self.source = model.add_neuron_population("Sources", INPUTS, source_type, {"length": bins},
            {"frame": 0, "fired": 0, "trace": 0., "oldTrace": 0.})
        self.source.extra_global_params["raster"].set_init_values(np.zeros(INPUTS * bins, np.uint8))
        lif_type = create_neuron_model("AdaptiveLIF", params=[("length", "int"), ("training", "int")],
            vars=[("frame", "int"), ("fired", "int"), ("ref", "int"), ("v", "scalar"),
                  ("theta", "scalar"), ("trace", "scalar"), ("oldTrace", "scalar"),
                  ("count", "int"), ("recoveryGain", "scalar"), *[(k,"scalar") for k in self.astro_initial]],
            sim_code="""
                fired = 0;
                if (frame < length) {
                    if (training != 0) theta *= exp(-dt / 1.0e7);
                    if (ref > 0) { v = -60.0; ref--; }
                    else {
                        v = -65.0 + (v + 65.0) * exp(-dt / 100.0) + Isyn;
                        fired = v >= -52.0 + theta;
                    }
                    if (fired) {
                        ref = 5; v = -60.0; count++;
                        if (training != 0) theta += 0.05;
                    }
                    oldTrace = trace * exp(-dt / 20.0);
                    trace = fired ? 1.0 : oldTrace;
                    ASTRO_CODE
                }
                frame++;
            """.replace("ASTRO_CODE", astro_code), threshold_condition_code="fired != 0")
        self.lif = model.add_neuron_population("LIF", n, lif_type, {"length": bins, "training": 0},
            {"frame": 0, "fired": 0, "ref": 0, "v": -65., "theta": 0., "trace": 0.,
             "oldTrace": 0., "count": 0, "recoveryGain": 0., **self.astro_initial})
        self.lif.set_param_dynamic("training")
        # Dense updates were faster on RTX 3070 for both supported sizes in the 250-bin test.
        # Visit each edge exactly once. Simultaneous events use the same old
        # weight for delivery and potentiation and the two pre-jump traces.
        weight_type = create_weight_update_model("MaskedSTDP", params=[("rule", "int"), "percentile"],
            vars=[("w", "scalar"), ("alive", "uint8_t")],
            pre_neuron_var_refs=[("preFired", "int"), ("xpre", "scalar")],
            post_neuron_var_refs=[("postFired", "int"), ("xpost", "scalar"), ("ca", "scalar")],
            synapse_dynamics_code="""
                if (alive) {
                    if (preFired) addToPost(w);
                    if (rule != 0 && (preFired || postFired)) {
                        scalar factor = 1.0;
                        if (rule == 2) {
                            const scalar ratio = percentile > 0.0 ? w / percentile : 0.0;
                            factor = ratio * ratio;
                        }
                        if (rule == 3) factor += ca;
                        w = fmin(1.0, fmax(0.0, w + 0.01 * postFired * xpre * factor
                                                 - 0.0001 * preFired * xpost));
                    }
                }
            """) if dense_reference else event_plasticity.model()
        self.feed = model.add_synapse_population("Feedforward", "DENSE", self.source, self.lif,
            init_weight_update(weight_type, {"rule": 0, "percentile": 0.}, {"w": 0., "alive": 1},
                pre_var_refs={"preFired": "fired", "xpre": "oldTrace"},
                post_var_refs={"postFired": "fired", "xpost": "oldTrace", "ca": "recoveryGain"}),
            init_postsynaptic("DeltaCurr"))
        self.feed.set_wu_param_dynamic("rule")
        self.feed.set_wu_param_dynamic("percentile")
        inhibition = create_weight_update_model("LateralInhibition",
            pre_spike_syn_code="if (id_pre != id_post) { addToPost(-120.0); }")
        model.add_synapse_population("Lateral", "DENSE", self.lif, self.lif,
            init_weight_update(inhibition), init_postsynaptic("DeltaCurr"))
        cache = Path(directory).resolve() / key
        self._stock_root = cache
        self._graph_root = None
        self._graph = None
        self._graph_strict = cuda_graph is True
        graph_requested = (os.environ.get("NETWORK_STUDIO_MNIST_GRAPH","1")!="0" if cuda_graph is None else cuda_graph)
        supported = (os.name=="nt" and version=="5.5.0" and n in (225,400) and bins==250
                     and feedback is None and dense_reference)
        if self._graph_strict and not supported:
            raise ValueError("MNIST CUDA Graph requires Windows, PyGeNN 5.5.0, a dense 225/400-output model, 250 bins and no ODE feedback")
        self.info = {"backend":"genn","engine":"pygenn "+version,"gpu":device,
                     "precision":"float64","integration":"fixed grid, exponential leak + jumps, dt=1 ms",
                     "cache_key":key,"weight_updates":"dense_reference" if dense_reference else "spike_events",
                     "cuda_graph":{"enabled":False,"reason":"disabled" if not graph_requested else "unsupported configuration"}}
        with build_lock(cache):
            marker = cache/"complete"
            hit = marker.is_file() and marker.read_text()==key
            t0 = time.perf_counter()
            model.build(path_to_model=str(cache),never_rebuild=hit,always_rebuild=not hit)
            if graph_requested and supported:
                try:
                    self._graph_root, identity = genn_graph.build_sidecar(model,cache,dense_reference)
                    self.info["cuda_graph"] = dict(identity,enabled=False)
                except (ValueError,OSError,RuntimeError,AttributeError,ImportError) as exc:
                    if self._graph_strict: raise
                    self.info["cuda_graph"] = {"enabled":False,"reason":str(exc)}
            t1 = time.perf_counter()
            self.restore()
            marker.write_text(key)
        self.info.update(cache_hit=hit,build_or_cache_check_s=t1-t0,load_s=time.perf_counter()-t1)

    def suspend(self):
        """Release graph nodes before the GeNN arrays referenced by their kernel parameters."""
        if self._graph is not None:
            self._graph.close()
            self._graph = None
        self.model.unload()

    def restore(self):
        """Allocate a new runtime and capture kernels bound to its actual device pointers."""
        # PyGeNN 5.5 Runtime takes its generated runner directory from this attribute in load().
        self.model._path_to_model = str(self._graph_root or self._stock_root)
        self.model.load()
        if self._graph_root is not None:
            try:
                self._graph = genn_graph.ImageGraph(self.model,self._graph_root)
            except (OSError,RuntimeError,AttributeError) as exc:
                self.model.unload()
                if self._graph_strict: raise
                self._graph_root = None
                self.model._path_to_model = str(self._stock_root)
                self.model.load()
                self.info["cuda_graph"].update(enabled=False,reason=str(exc))
            else:
                self.info["cuda_graph"].update(enabled=True,nodes=self._graph.nodes,
                                               capture_s=self._graph.capture_seconds)

    def present(self, spikes, weights, theta, mask, rule):
        if spikes.shape != (self.bins, INPUTS):
            raise ValueError("Input raster shape differs from compiled dimensions")
        mode = {None: 0, "stdp": 1, "astdp": 2, "calcium": 3}[rule]
        self.lif.set_dynamic_param_value("training", int(bool(rule)))
        self.feed.set_dynamic_param_value("rule", mode)
        self.feed.set_dynamic_param_value("percentile", q98(weights) if mode == 2 else 0.)
        push(self.source.extra_global_params["raster"], spikes)
        for var in self.source.vars.values():
            push(var, 0)
        for name, var in self.lif.vars.items():
            if name == "theta":
                push(var, theta)
            elif name == "v":
                push(var, -65.)
            else:
                push(var, self.astro_initial.get(name, 0))
        push(self.feed.vars["w"], weights)
        push(self.feed.vars["alive"], mask)
        if self._graph is None:
            for frame in range(self.bins + 1):
                self.model.step_time()
        else:
            # A launch can have partially advanced device state. Propagate runtime errors.
            self._graph.advance(self.model)
        if rule:
            weights[...] = read(self.feed.vars["w"], weights.shape)
            theta[...] = read(self.lif.vars["theta"], theta.shape)
        return read(self.lif.vars["count"], theta.shape)

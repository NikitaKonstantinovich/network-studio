"""Batched readout of a frozen MNIST network with shared weights and independent images."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

from .genn_network import push, read
from .network import INPUTS


class FrozenEvaluation:
    batch_size = 64

    def __init__(self, training, outputs, bins, cache, device):
        self.training = training
        self.outputs = outputs
        self.bins = bins
        self.device = device
        self.sim = None
        self.loaded = False
        self.memory_fallback = None
        compiler = subprocess.check_output(["nvcc", "--version"], text=True).strip()
        settings = [training.info["engine"], training.info["gpu"], device, compiler, self.batch_size,
                    outputs, bins, "float64", hashlib.sha256(Path(__file__).read_bytes()).hexdigest()]
        key = hashlib.sha256(json.dumps(settings).encode()).hexdigest()
        self.cache = Path(cache) / key[:20]
        self.info = {"engine": "PyGeNN frozen image batch", "batch_size": self.batch_size,
                     "precision": "float64", "dt_ms": 1, "cache_key": key}

    def _build(self):
        import pygenn as pg
        from pygenn import cuda_backend
        try:
            from ..engines import build_lock
        except ImportError:
            from engines import build_lock
        sim = pg.GeNNModel("double", "Frozen" + self.info["cache_key"][:16], backend="cuda",
            device_select_method=cuda_backend.DeviceSelect.MANUAL, manual_device_id=self.device)
        sim.dt = 1
        sim.batch_size = self.batch_size
        source_type = pg.create_neuron_model("BatchedReplay", params=[("bins", "int")],
            vars=[("frame", "int"), ("offset", "uint32_t", pg.VarAccess.READ_ONLY_DUPLICATE),
                  ("spike", "int")], extra_global_params=[("raster", "uint8_t*")],
            sim_code="""
                spike = frame < bins && raster[offset + frame * num_neurons];
                frame++;
            """, threshold_condition_code="spike != 0")
        self.source = sim.add_neuron_population("Input", INPUTS, source_type, {"bins": self.bins},
                                                {"frame": 0, "offset": 0, "spike": 0})
        self.source.extra_global_params["raster"].set_init_values(
            np.zeros(self.batch_size * self.bins * INPUTS, np.uint8))
        # theta and w have no BATCH dimension and are read-only in generated kernels.
        # Fast membrane, refractory and output counter states are private to each image.
        lif_type = pg.create_neuron_model("FrozenLIF", params=[("bins", "int")],
            vars=[("v", "scalar"), ("ref", "int"), ("fired", "int"), ("count", "int"),
                  ("frame", "int"), ("theta", "scalar", pg.VarAccess.READ_ONLY)],
            sim_code="""
                fired = 0;
                if (frame < bins) {
                    if (ref > 0) { v = -60.0; ref--; }
                    else {
                        v = -65.0 + (v + 65.0) * exp(-dt / 100.0) + Isyn;
                        fired = v >= -52.0 + theta;
                    }
                    if (fired) { ref = 5; v = -60.0; count++; }
                }
                frame++;
            """, threshold_condition_code="fired != 0")
        self.lif = sim.add_neuron_population("LIF", self.outputs, lif_type, {"bins": self.bins},
            {"v": -65., "ref": 0, "fired": 0, "count": 0, "frame": 0, "theta": 0.})
        input_type = pg.create_weight_update_model("FrozenInput",
            vars=[("w", "scalar", pg.VarAccess.READ_ONLY)], pre_spike_syn_code="addToPost(w);")
        self.feed = sim.add_synapse_population("InputEdges", "DENSE", self.source, self.lif,
            pg.init_weight_update(input_type, {}, {"w": 0.}), pg.init_postsynaptic("DeltaCurr"))
        lateral = pg.create_weight_update_model("LateralInhibition",
            pre_spike_syn_code="if (id_pre != id_post) { addToPost(-120.0); }")
        sim.add_synapse_population("Lateral", "DENSE", self.lif, self.lif,
            pg.init_weight_update(lateral), pg.init_postsynaptic("DeltaCurr"))
        with build_lock(self.cache):
            marker = self.cache / "complete"
            hit = marker.is_file() and marker.read_text() == self.info["cache_key"]
            sim.build(str(self.cache), never_rebuild=hit, always_rebuild=not hit)
            sim.load()
            marker.write_text(self.info["cache_key"])
        self.sim = sim

    def start(self, weights, theta, mask):
        # At a presentation boundary the host weights and thresholds are complete.
        # Keep one GeNN runtime loaded per worker even when two trials share a card.
        if self.memory_fallback is not None:
            return
        self.training.suspend()
        try:
            if self.sim is None:
                self._build()
            else:
                self.sim.load()
            self.loaded = True
            offsets = (np.arange(self.batch_size, dtype=np.uint32)[:, None] * self.bins * INPUTS
                       + np.arange(INPUTS, dtype=np.uint32))
            push(self.source.vars["offset"], offsets)
            push(self.feed.vars["w"], np.where(mask, weights, 0.))
            push(self.lif.vars["theta"], theta)
        except Exception as exc:
            if self.loaded:
                self.sim.unload()
            self.loaded = False
            self.sim = None
            message = str(exc)
            # GeNN wraps CUDA's memory-allocation error in a RuntimeError.
            # Other compilation/runtime errors must reach the caller unchanged.
            is_oom = isinstance(exc, MemoryError) or any(word in message.lower() for word in
                ("out of memory", "cudaerrormemoryallocation", "cuda_error_out_of_memory"))
            if is_oom:
                self.memory_fallback = message or "out of memory"
                print("Frozen batch unavailable; using single-image GeNN evaluation: " +
                      self.memory_fallback, file=sys.stderr, flush=True)
            self.training.restore()
            if not is_oom:
                raise

    def finish(self):
        if self.loaded:
            self.sim.unload()
            self.loaded = False
            self.training.restore()

    def present(self, rasters):
        length = len(rasters)
        if not self.loaded or not 1 <= length <= self.batch_size:
            raise ValueError("Frozen evaluation requires an active stage and a nonempty batch")
        if length < self.batch_size:
            padded = np.zeros((self.batch_size, self.bins, INPUTS), np.uint8)
            padded[:length] = rasters
            rasters = padded
        push(self.source.extra_global_params["raster"], rasters)
        push(self.source.vars["frame"], 0)
        for name in ("v", "fired", "count", "ref", "frame"):
            push(self.lif.vars[name], -65. if name == "v" else 0)
        # The last, silent frame drains the queued lateral and input deliveries.
        for _ in range(self.bins + 1):
            self.sim.step_time()
        return read(self.lif.vars["count"], (self.batch_size, self.outputs))[:length]


"""One time step is 1 ms. The same validated neuron, glia and contact equations run in every phase."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

try:
    from ..language import BASE_ENV
except ImportError:
    from language import BASE_ENV

from .designed import CANONICAL, DISPATCH_CORE, checkpoint_hash
from .network import TRACE_DECAY, q98

VECTOR_ENV = {**BASE_ENV, "exp": np.exp, "log": np.log, "sin": np.sin, "cos": np.cos,
              "min": np.minimum, "max": np.maximum, "abs": np.abs}


def execution_digest(core, config):
    if "equation_models" not in config:
        # This dispatch-only change leaves both existing engines and their data layout intact.
        previous_core = DISPATCH_CORE if core == COMPATIBLE_CORE else core
        return checkpoint_hash(previous_core, config)
    root = Path(__file__).parent
    h = hashlib.sha256(checkpoint_hash(core, config).encode())
    for name in ("../mnist_equations.py", "../mnist_design.py", "../language.py", "designed.py",
                 "equation_network.py", "equation_genn.py", "genn_graph.py", "genn_graph.h"):
        h.update((root / name).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


COMPATIBLE_CORE = "46e4af6656decf291d43be9344e5ab508701923b97cf0a7f5eba642e0edcd8da"


class Population:
    """Vectorized Euler update. All derivatives see the same pre-step state."""
    def __init__(self, model, size):
        self.model, self.size = model, size
        self.state = {k: np.full(size, v, dtype=np.float64) for k, v in model.initial.items()}

    def step(self, inputs, frame):
        t = self.model
        env = {**VECTOR_ENV, **t.values, **inputs, **self.state, "time_ms": frame, "dt_ms": 1.}
        before = [np.asarray(c(env)) if mode != "level" else None for c, _, mode in t.events]
        self.state = {k: self.state[k] + f(env) for k, f in t.rhs.items()}
        env.update(self.state)
        masks = []
        for i, (cond, _, mode) in enumerate(t.events):
            after = np.asarray(cond(env))
            mask = after if mode == "level" else (~before[i] & after if mode == "rising" else before[i] & ~after)
            masks.append(np.broadcast_to(mask, (self.size,)))
        fired = np.zeros(self.size, bool)
        for mask, (_, actions, _) in zip(masks, t.events):
            if np.any(mask):
                fired |= mask
                for name, expr in actions:
                    # Only selected cells evaluate the assignment (important for guarded domains).
                    local = {k: (v[mask] if isinstance(v, np.ndarray) and v.ndim else v) for k, v in env.items()}
                    self.state[name][mask] = expr(local)
        outputs = {k: np.broadcast_to(f(env), (self.size,)) for k, f in t.outputs.items()}
        if any(not np.isfinite(a).all() for a in (*self.state.values(), *outputs.values())):
            raise ValueError(f"{t.name} · нечисловое состояние или выход на шаге {frame}.")
        return fired, outputs


class EquationReference:
    def __init__(self, models, recipes):
        self.models = models
        self.recipes = recipes or CANONICAL
        self.info = {"backend": "cpu", "engine": "numpy "+np.__version__, "precision": "float64",
                     "integration": "author equations, simultaneous Euler, dt=1 ms", "gpu": None,
                     "model_ids": {k:m.name for k,m in models.types.items()}}

    def present(self, spikes, weights, theta, mask, rule):
        try:
            with np.errstate(over="raise", divide="raise", invalid="raise"):
                return self._present(spikes, weights, theta, mask, rule)
        except (FloatingPointError, ZeroDivisionError, OverflowError) as exc:
            raise ValueError(f"Ошибка в численном расчёте уравнений: {exc}") from exc

    def _present(self, spikes, weights, theta, mask, rule):
        recipe = self.recipes[rule or "stdp"]
        training = float(rule is not None)
        power = recipe["power"]
        percentile = q98(weights) if power else 0.
        src, dst = np.nonzero(mask)
        n = len(theta)
        w = weights[src, dst].copy()
        models = self.models
        neuron = Population(models.types["neuron"], n)
        astro = Population(models.types["astrocyte"], n)
        synapse = Population(models.types["synapse"], len(w))
        if models.carry:
            neuron.state[models.carry][:] = theta
        pre_trace, post_trace = np.zeros(spikes.shape[1]), np.zeros(n)
        counts, previous = np.zeros(n, dtype=np.int32), np.zeros(n)
        drive = np.zeros(n)
        for frame, pre in enumerate(spikes):
            # Current and inhibition from the last spike pair drive this frame.
            inh = -120.*(previous.sum()-previous)
            _, out = astro.step({"drive": drive, "firing": previous, "training": training}, frame)
            gain = out["gain"]
            fired, _ = neuron.step({"exc": drive, "inh": inh, "glia": gain, "training": training}, frame)
            post = fired.astype(float)
            counts += fired
            pre_trace *= TRACE_DECAY
            post_trace *= TRACE_DECAY
            factor = 1.
            if power:
                factor = (w/percentile)**power if percentile > 0 else 0.
            _, out = synapse.step({"pre": pre[src].astype(float), "post": post[dst], "w": w,
                                   "xpre": pre_trace[src], "xpost": post_trace[dst], "glia": gain[dst],
                                   "etaPre": recipe["eta_pre"], "etaPost": recipe["eta_post"], "factor": factor,
                                   "repair": float(rule=="astdp"), "training": training}, frame)
            drive = np.bincount(dst, weights=out["current"], minlength=n)
            if training:
                np.clip(w + out["delta"], 0., 1., out=w)
            pre_trace[pre] = 1.
            post_trace[fired] = 1.
            previous = post
        if training:
            weights[src, dst] = w
            if models.carry:
                theta[:] = neuron.state[models.carry]
        return counts

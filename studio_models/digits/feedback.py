"""Optional author-specified ODE. Gain modulates a separate recovery arm."""
import numpy as np

try:
    from ..language import ModelType, BASE_ENV, ZERO
except ImportError:  # running studio_models/mnist.py as a standalone worker
    from language import ModelType, BASE_ENV, ZERO


class Feedback:
    def __init__(self, raw):
        self.t = ModelType(raw)
        if raw.get("kind") != "astrocyte" or set(self.t.inputs) != {"firing"} or self.t.events:
            raise ValueError("MNIST feedback requires an astrocyte ODE with a single input 'firing' and no events")
        if self.t.symbols["firing"] != ZERO or "gain" not in self.t.outputs or self.t.output_dims["gain"] != ZERO:
            raise ValueError("MNIST feedback requires dimensionless input 'firing' and dimensionless output 'gain'")

    def start(self, n):
        return {name: np.full(n, value, dtype=np.float64) for name, value in self.t.initial.items()}

    def step(self, state, firing, frame):
        # Scalar DSL expressions also apply elementwise to all astrocytes.
        env = {**BASE_ENV, "exp": np.exp, "log": np.log, "cos": np.cos, "sin": np.sin,
               "min": np.minimum, "max": np.maximum, **state, **self.t.values, "time_ms": frame,
               "dt_ms": 1., "firing": firing.astype(float)}
        state.update({k: env[k] + rhs(env) for k, rhs in self.t.rhs.items()})
        gain = np.broadcast_to(self.t.outputs["gain"]({**env, **state}), firing.shape)
        if not np.all(np.isfinite(gain)):
            raise ValueError("Non-finite MNIST astrocyte gain")
        return gain

    def gpu_code(self):
        # 'a_' names come from the shared validator's typed expression emitter.
        parts = ["const scalar a_firing = fired;"]
        parts += [f"const scalar a_{name} = {value!r};" for name, value in self.t.values.items()]
        def cpp(expr):
            import re
            return re.sub(r"\bt\b", "(frame * dt)", expr.cpp)
        parts += [f"const scalar deriv_{k} = {cpp(expr)};" for k, expr in self.t.rhs.items()]
        parts += [f"a_{k} += dt * deriv_{k};" for k in self.t.rhs]
        parts += [f"recoveryGain = {cpp(self.t.outputs['gain'])};"]
        return "\n".join(parts)

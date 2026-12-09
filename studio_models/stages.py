"""Fixed-grid experiment stages. Stage parameters are expressed in the model's declared units."""
import hashlib
import json
import math
from pathlib import Path
from language import members, numeric

class Stages:
    def __init__(self, config, net):
        self.entries = []
        names = set()
        for i, raw in enumerate(members(config, "stages")):
            path = f"stages[{i}]"
            if set(raw) - {"id", "start_ms", "parameters"}:
                raise ValueError(f"{path}: supported fields are id, start_ms, parameters")
            name = raw.get("id")
            if not isinstance(name, str) or not name or name in names:
                raise ValueError(f"{path}.id: expected a unique nonempty stage name")
            names.add(name)
            start = numeric(raw.get("start_ms"), path + ".start_ms")
            tick = round(start / net.dt)
            if start < 0 or start >= net.duration or not math.isclose(tick * net.dt, start, rel_tol=1e-13, abs_tol=1e-13):
                raise ValueError(f"{path}.start_ms: expected a grid boundary in [0, duration)")
            if self.entries and tick <= self.entries[-1][0]:
                raise ValueError(f"{path}.start_ms: stages must be in strictly increasing order")
            overrides = {}
            for pop, fields in raw.get("parameters", {}).items():
                if pop not in net.pops:
                    raise ValueError(f"{path}: unknown population {pop!r}")
                typ = net.pops[pop][0]
                for key, value in fields.items():
                    if key not in typ.params:
                        raise ValueError(f"{path}: unknown parameter {pop}.{key}")
                    if typ.params[key].get("compile_time", False):
                        raise ValueError(f"{path}: {pop}.{key} is marked compile_time and cannot change during a run")
                    overrides[pop,key] = numeric(value, path + "." + key) * typ.scales[key]
            self.entries.append((tick, name, overrides))
        self.position = -1
        self.signature = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        if self.entries and self.entries[0][0] == 0:
            # Derived outputs at t=0 may already depend on these parameters.
            for (p,k), value in self.entries[0][2].items():
                net.pops[p][2][k] = value
            self.position = 0

    def update(self, engine):
        from engines import Reference
        while self.position+1 < len(self.entries) and self.entries[self.position+1][0] <= engine.step:
            self.position += 1
            for (p,k), value in self.entries[self.position][2].items():
                if isinstance(engine, Reference):
                    for env in engine.cells[p]:
                        env[k] = value
                else:
                    engine.populations[p].set_dynamic_param_value("a_" + k, value)

    def advance(self, engine, steps):
        end = engine.step + steps
        while engine.step < end:
            until = self.entries[self.position+1][0] if self.position+1 < len(self.entries) else end
            engine.advance(min(end, until) - engine.step)
            self.update(engine)

    def describe(self):
        return {"stage": self.entries[self.position][1] if self.position >= 0 else None,
                "stage_index": self.position}

    def checkpoint(self):
        return dict(**self.describe(), version=self.signature)

"""Validated scalar equations. Internal units are ms, mV and uM."""
import ast
import math
import re
from dataclasses import dataclass

ZERO = (0, 0, 0)
TIME = (1, 0, 0)
VOLTAGE = (0, 1, 0)
CONCENTRATION = (0, 0, 1)
UNITS = {"1": (1., ZERO), "ms": (1., TIME), "s": (1000., TIME),
         "us": (.001, TIME), "mV": (1., VOLTAGE), "V": (1000., VOLTAGE),
         "uM": (1., CONCENTRATION), "mM": (1000., CONCENTRATION),
         "Hz": (.001, (-1, 0, 0))}
FUNCTIONS = {"exp": math.exp, "log": math.log, "sin": math.sin, "cos": math.cos,
             "abs": abs, "min": min, "max": max}
NAMES = {"time_ms", "dt_ms", "spike", *UNITS, *FUNCTIONS}
OPERATORS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/",
             ast.Lt: "<", ast.Gt: ">", ast.LtE: "<=", ast.GtE: ">=",
             ast.Eq: "==", ast.NotEq: "!="}

def dimension(a, b, sign):
    return tuple(x + sign*y for x, y in zip(a, b))

def compatible(a, b):
    # A literal zero can initialise or reset any real coordinate.
    if a is not None and b is not None and a != b:
        raise ValueError(f"incompatible dimensions {a} and {b} (time, voltage, concentration)")
    return a if a is not None else b

def numeric(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field}: expected a finite number")
    return value

def integer(value, field, lower):
    if type(value) is not int or value < lower:
        raise ValueError(f"{field}: expected integer >= {lower}")
    return value

def identifier(name, field):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,62}", name) or name in NAMES:
        raise ValueError(f"{field}: invalid or reserved identifier {name!r}")
    return name

def unit(entry):
    name = entry.get("unit", "1")
    if name not in UNITS:
        raise ValueError(f"{entry.get('name')}.unit: unknown unit {name!r}")
    return UNITS[name]

def members(entry, field, require=False):
    value = entry.get(field, [])
    if not isinstance(value, list) or (require and not value):
        raise ValueError(f"{field}: expected {'non-empty ' if require else ''}array")
    return value

def unique(obj, name, value, path):
    if name in obj:
        raise ValueError(f"{path}: duplicate name {name!r}")
    obj[name] = value

@dataclass
class Expression:
    code: object
    cpp: str

    def __call__(self, env):
        return eval(self.code, {"__builtins__": {}}, env)

def expression(source, symbols, expected, path, predicate=False):
    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (float, int):
            numeric(node.value, "constant")
            return (None if node.value == 0 else ZERO), repr(float(node.value))
        if isinstance(node, ast.Name):
            if node.id in UNITS:
                return UNITS[node.id][1], repr(UNITS[node.id][0])
            if node.id not in symbols:
                raise ValueError(f"unknown variable {node.id!r}")
            return symbols[node.id], {"time_ms": "t", "dt_ms": "dt"}.get(node.id, "a_" + node.id)
        if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
            dim, code = visit(node.operand)
            return dim, f"({'-' if isinstance(node.op, ast.USub) else '+'}{code})"
        if isinstance(node, ast.BinOp):
            a, x = visit(node.left)
            b, y = visit(node.right)
            op = type(node.op)
            if op in (ast.Add, ast.Sub):
                result = compatible(a, b)
            elif op in (ast.Mult, ast.Div):
                result = dimension(a or ZERO, b or ZERO, 1 if op is ast.Mult else -1)
            elif op is ast.Pow and isinstance(node.right, ast.Constant) and type(node.right.value) is int and abs(node.right.value) <= 8:
                return tuple(d * node.right.value for d in (a or ZERO)), f"pow({x}, {y})"
            else:
                raise ValueError("unsupported arithmetic operator (use ** with integer power 0..8)")
            return result, f"({x} {OPERATORS[op]} {y})"
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in OPERATORS:
            a, x = visit(node.left)
            b, y = visit(node.comparators[0])
            compatible(a, b)
            return ZERO, f"({x} {OPERATORS[type(node.ops[0])]} {y})"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and not node.keywords:
            name = node.func.id
            args = [visit(n) for n in node.args]
            if len(args) != (2 if name in ("min", "max") else 1):
                raise ValueError(f"wrong number of arguments to {name}")
            result = args[0][0]
            if len(args) == 2:
                result = compatible(result, args[1][0])
            elif name != "abs":
                compatible(result, ZERO)
                result = ZERO
            cpp_name = {"abs": "fabs", "min": "fmin", "max": "fmax"}.get(name, name)
            return result, f"{cpp_name}({', '.join(v for _, v in args)})"
        raise ValueError(f"unsupported expression node {type(node).__name__}")

    try:
        if not isinstance(source, str) or not source.strip() or len(source) > 2048:
            raise ValueError("expected a nonempty expression of <= 2048 characters")
        root = ast.parse(source.strip(), mode="eval")
        if sum(1 for _ in ast.walk(root)) > 256:
            raise ValueError("expression exceeds 256 syntax nodes")
        if predicate and not isinstance(root.body, ast.Compare):
            raise ValueError("expected a comparison")
        found, cpp = visit(root.body)
        compatible(found, expected)
        return Expression(compile(root, "<studio equation>", "eval"), cpp)
    except (ValueError, SyntaxError, OverflowError, RecursionError) as exc:
        raise ValueError(f"{path} = {source!r}: {exc}") from None

class ModelType:
    def __init__(self, raw, *, require_states=True):
        self.name = identifier(raw["id"], "type.id")
        integer(raw.get("version"), self.name + ".version", 1)
        if raw.get("kind") not in ("neuron", "synapse", "astrocyte", "source"):
            raise ValueError(f"{self.name}.kind: expected neuron/synapse/astrocyte/source")
        self.symbols = {"time_ms": TIME, "dt_ms": TIME}
        self.states, self.params, self.inputs, self.outputs = {}, {}, {}, {}
        self.initial, self.values, self.scales = {}, {}, {}
        for field, dest in (("states", self.states), ("parameters", self.params), ("inputs", self.inputs)):
            for entry in members(raw, field, field == "states" and require_states):
                name = identifier(entry["name"], self.name + "." + field)
                scale, dim = unit(entry)
                unique(self.symbols, name, dim, self.name + "." + field)
                dest[name] = entry
                self.scales[name] = scale
                if field == "states":
                    self.initial[name] = scale * numeric(entry.get("initial"), f"{self.name}.{name}.initial")
                elif field == "parameters":
                    self.values[name] = scale * numeric(entry.get("value"), f"{self.name}.{name}.value")
        self.rhs = {name: expression(entry.get("rhs"), self.symbols, dimension(self.symbols[name], TIME, -1),
                                     f"{self.name}.states.{name}.rhs") for name, entry in self.states.items()}
        self.events = []
        for i, item in enumerate(members(raw, "events")):
            path = f"{self.name}.events[{i}]"
            cond = expression(item.get("when"), self.symbols, ZERO, path + ".when", True)
            actions = []
            for j, action in enumerate(members(item, "set")):
                var = action.get("name")
                if var not in self.states:
                    raise ValueError(f"{path}.set[{j}]: unknown state {var!r}")
                actions.append((var, expression(action.get("expr"), self.symbols, self.symbols[var], f"{path}.set[{j}].{var}")))
            mode = item.get("direction", "level")
            if mode not in ("level", "rising", "falling"):
                raise ValueError(f"{path}.direction: expected level/rising/falling")
            self.events.append((cond, actions, mode))
        self.output_dims = {name: self.symbols[name] for name in self.states}
        self.output_dims["spike"] = ZERO
        for item in members(raw, "outputs"):
            name = identifier(item["name"], self.name + ".outputs")
            scale, dim = unit(item)
            if name in self.symbols:
                raise ValueError(f"{self.name}.outputs: duplicate name {name!r}")
            unique(self.output_dims, name, dim, self.name + ".outputs")
            self.outputs[name] = expression(item.get("expr"), self.symbols, dim, f"{self.name}.outputs.{name}")
            self.scales[name] = scale

BASE_ENV = {**FUNCTIONS, **{k: v[0] for k, v in UNITS.items()}}

class Network:
    def __init__(self, config):
        if config.get("format") != "studio-author-1":
            raise ValueError("format: expected studio-author-1")
        if config.get("method", "euler") != "euler":
            raise ValueError("method: author worker supports fixed-step Euler only")
        self.dt = numeric(config.get("dt_ms"), "dt_ms")
        self.duration = numeric(config.get("duration_ms"), "duration_ms")
        if min(self.dt, self.duration) <= 0:
            raise ValueError("dt_ms and duration_ms must be positive")
        self.precision = config.get("precision", "float64")
        if self.precision not in ("float32", "float64"):
            raise ValueError("precision: expected float32/float64")
        self.seed = integer(config.get("seed", 1), "seed", 0)
        self.types, self.pops = {}, {}
        for item in members(config, "types", True):
            typ = ModelType(item)
            unique(self.types, typ.name, typ, "types")
        for item in members(config, "populations", True):
            name = identifier(item["id"], "population.id")
            typ = self.types.get(item["type"])
            if not typ:
                raise ValueError(f"{name}.type: unknown model type {item['type']!r}")
            size = integer(item.get("size"), name + ".size", 1)
            params = typ.values.copy()
            for key, value in item.get("parameters", {}).items():
                if key not in params:
                    raise ValueError(f"{name}.parameters: unknown parameter {key}")
                params[key] = numeric(value, f"{name}.{key}") * typ.scales[key]
            unique(self.pops, name, (typ, size, params), "populations")
        self.connections = []
        for i, item in enumerate(members(config, "connections")):
            path = f"connections[{i}]"
            src, dst, out, inp = [item[k] for k in ("from", "to", "output", "input")]
            if src not in self.pops or dst not in self.pops:
                raise ValueError(f"{path}: unknown population")
            st, ns, _ = self.pops[src]
            tt, nt, _ = self.pops[dst]
            if out not in st.output_dims or inp not in tt.inputs:
                raise ValueError(f"{path}: unknown source output or target input")
            # Gain has dimensions of input/output; expressed in canonical units.
            edges = []
            for j, edge in enumerate(members(item, "edges", True)):
                if not isinstance(edge, list) or len(edge) != 3:
                    raise ValueError(f"{path}.edges[{j}]: expected [source,target,gain]")
                a, b, w = edge
                if integer(a, path, 0) >= ns or integer(b, path, 0) >= nt:
                    raise ValueError(f"{path}.edges[{j}]: index outside population")
                edges.append((a, b, numeric(w, path + ".gain")))
            delay = numeric(item.get("delay_ms", 0), path + ".delay_ms")
            if delay < 0:
                raise ValueError(f"{path}.delay_ms: expected nonnegative delay")
            # The projection reads at the start of a tick. Extra propagation time
            # rounds up to the first eligible fixed-grid instant.
            delay_steps = math.ceil(math.nextafter(delay / self.dt, -math.inf))
            self.connections.append((src, dst, out, inp, edges, delay_steps))
        self.record = {}
        for i, item in enumerate(members(config, "record")):
            pop, var = item["population"], item["variable"]
            index = integer(item["index"], f"record[{i}].index", 0)
            if pop not in self.pops or var not in self.pops[pop][0].output_dims or index >= self.pops[pop][1]:
                raise ValueError(f"record[{i}]: unknown channel {pop}[{index}].{var}")
            key = item.get("label", f"{pop}[{index}].{var}")
            unique(self.record, key, (pop, index, var), "record")

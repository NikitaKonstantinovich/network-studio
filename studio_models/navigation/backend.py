"""Compile the two editable derivatives and load a persistent CPU/CUDA decision session."""
import ast
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

import numpy as np

if __package__ and "." in __package__:
    from ..language import TIME, UNITS, ZERO, expression as studio_expression
else:
    from language import TIME, UNITS, ZERO, expression as studio_expression

HERE = Path(__file__).resolve().parent
TABLE = HERE / "STDP.txt"
TABLE_SHA = "26f8376addab5a6ab44fbfa6c9f365cf2d903a505eb50f64cf09255bb992e2d3"
MODES = ("code-timer", "code-ode", "paper-ode")


def expression(text, field):
    # Navigation uses seconds for calcium and milliseconds for LIF, as in Table 1.
    # The common Studio compiler validates dimensions and emits closed C++ expressions.
    symbols = {"ca": ZERO, "y": (-1, 0, 0), "drive": ZERO, "tau": TIME}
    expected = (-1, 0, 0) if field == "rhs_ca" else (-2, 0, 0)
    code = studio_expression(text, symbols, expected, "astrocyte."+field).cpp
    unit_literals = any(isinstance(node,ast.Name) and node.id in UNITS
                        for node in ast.walk(ast.parse(text.strip(),mode="eval")))
    names = {"a_ca":"ca","a_drive":"drive","a_y":"y","a_tau":"tau"}
    if unit_literals:
        # Studio's unit constants use ms. Convert the local state at the boundary.
        names.update(a_y="(y / 1000.0)", a_tau="(tau * 1000.0)")
    for name,value in names.items(): code = code.replace(name,value)
    if unit_literals:
        return "(" + code + (" * 1000.0)" if field == "rhs_ca" else " * 1000000.0)")
    return code


def read_table():
    if hashlib.sha256(TABLE.read_bytes()).hexdigest() != TABLE_SHA:
        raise ValueError("STDP.txt differs from the published lookup table")
    return np.loadtxt(TABLE, dtype=np.float32).reshape(101, 120)


class Settings(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("tau", "amplitude", "threshold", "timer_ms")] + [
        ("mode", ct.c_int), ("ticks", ct.c_int)]


def checked(command, **kwargs):
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
    if proc.returncode:
        raise RuntimeError(f"{Path(command[0]).name}: {proc.stdout.decode(errors='replace')[-5000:]}")
    return proc.stdout.decode(errors="replace").strip()


def build(cfg, backend, device):
    template = (HERE / "decision.cpp").read_text(encoding="utf-8")
    for field in ("rhs_ca", "rhs_y"):
        template = template.replace("/*" + field.upper() + "*/", expression(cfg["astrocyte"][field], field))
    env = os.environ.copy()
    win = os.name == "nt"
    if win and not shutil.which("cl"):
        vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
        vs = checked([str(vswhere), "-latest", "-products", "*", "-requires",
                      "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"])
        script = Path(vs) / "VC/Auxiliary/Build/vcvars64.bat"
        if not script.is_file():
            raise RuntimeError("MSVC x64 Build Tools not found")
        # The path comes from vswhere. Arguments supplied by the model never reach cmd.
        output = subprocess.check_output(f'call "{script}" >nul && set', shell=True)
        env.update(dict(line.split("=", 1) for line in output.decode("mbcs",errors="replace").splitlines()
                        if "=" in line and not line.startswith("=")))
        env["PATH"] = next((v for k,v in env.items() if k == "Path"), env.get("PATH",""))
    info = {"backend": backend, "precision": "FP64 (STDP lookup FP32)", "numpy": np.__version__,
            "app": "studio-maze-1", "system": platform.platform(), "device": None}
    if backend == "cuda":
        gpu = checked(["nvidia-smi", "-i", str(device), "--query-gpu=name,compute_cap,driver_version",
                       "--format=csv,noheader"]).split(", ")
        if len(gpu) != 3: raise RuntimeError("could not identify CUDA architecture")
        info.update(device=gpu[0], architecture=gpu[1], driver=gpu[2], compiler=checked(["nvcc","--version"]))
        compile_cmd = ["nvcc","-shared","-O2","--fmad=false","--cudart","static","-arch=sm_"+gpu[1].replace(".","")]
        if not win: compile_cmd += ["-Xcompiler", "-fPIC"]
    elif win:
        compiler = shutil.which("cl", path=env["PATH"]) or "cl"
        info["compiler"] = checked([compiler], env=env)
        compile_cmd = [compiler, "/nologo","/LD","/O2","/EHsc","/fp:strict"]
    else:
        info["compiler"] = checked(["c++","--version"])
        compile_cmd = ["c++","-std=c++17","-O2","-shared","-fPIC","-ffp-contract=off"]
    digest = hashlib.sha256((template + json.dumps(info,sort_keys=True)).encode()).hexdigest()
    cache = Path(env.get("NETWORK_STUDIO_CACHE", HERE.parents[1] / "build" / "navigation_cache"))
    cache.mkdir(exist_ok=True, parents=True)
    target = cache / (digest + (".dll" if win else ".so"))
    info.update(cache_key=digest, cache_hit=target.exists())
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            directory = Path(tmp)
            source = directory / ("decision.cu" if backend == "cuda" else "decision.cpp")
            source.write_text(template, encoding="utf-8")
            local = directory / target.name
            cmd = compile_cmd + [str(source)] + (["/link", "/OUT:"+str(local)] if win and backend == "cpu" else ["-o",str(local)])
            checked(cmd, cwd=tmp, env=env)
            try:
                if not target.exists(): os.replace(local,target)
            except PermissionError:
                if not target.exists(): raise
    lib = ct.CDLL(str(target))
    ptr = ct.c_void_p
    lib.nav_open.argtypes = [ct.c_int,ct.c_int,Settings,ptr,ptr,ptr]
    lib.nav_open.restype = ptr
    lib.nav_step.argtypes = [ptr,ptr,ptr,ptr]
    lib.nav_step.restype = ct.c_int
    lib.nav_close.argtypes = [ptr]
    lib.nav_close.restype = None
    lib.nav_weight_probe.argtypes = [ptr,ct.c_double,ct.c_double,ct.c_double,ct.c_int,ct.c_int]
    lib.nav_weight_probe.restype = ct.c_double
    return lib, info


class Session:
    def __init__(self, lib, cfg, mode, pair_count, device, graph, weights, table):
        self.lib = lib
        astro = cfg["astrocyte"]
        self.ticks = cfg["window_ms"]
        p = Settings(astro["tau"], astro["amplitude"], astro["threshold"],
                     astro["timer_windows"] * self.ticks, MODES.index(mode), self.ticks)
        self.output = np.zeros((pair_count*2,100), dtype=np.dtype(
            [("ca","f8"),("old","f8"),("new","f8"),("count","i4")],align=True))
        self.handle = lib.nav_open(2*pair_count, device, p, graph.ctypes.data, weights.ctypes.data, table.ctypes.data)
        if not self.handle: raise RuntimeError("could not allocate navigation state on the selected device")

    def step(self, positions, spikes):
        status = self.lib.nav_step(self.handle, positions.ctypes.data, spikes.ctypes.data, self.output.ctypes.data)
        if status: raise RuntimeError(f"navigation kernel or device copy failed (status {status})")
        if not np.isfinite(self.output["ca"]).all() or not np.isfinite(self.output["new"]).all():
            raise ValueError("non-finite navigation state; check the astrocyte equations and time constant")
        return self.output

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.lib.nav_close(self.handle)

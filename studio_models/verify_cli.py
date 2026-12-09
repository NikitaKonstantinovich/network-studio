"""Regression check both native configuration formats and an interrupted equation run."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from app import HERE, load, save


def verify(exe, root):
    def cli(*args, ok=True):
        result=subprocess.run([str(exe),*map(str,args)], capture_output=True,encoding="utf-8",errors="replace")
        assert (result.returncode==0)==ok, (result.args,result.stdout,result.stderr)

    # No CUDA or installed engine required by either reference path.
    os.environ["NETWORK_STUDIO_PYTHON"]=sys.executable
    os.environ["NETWORK_STUDIO_ENGINE_PYTHON"]=sys.executable
    root.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        tmp=Path(directory)
        cfg=load(HERE/"examples/closed_loop.json")
        cfg["connections"][0]["delay_ms"]=.15
        config=tmp/"уравнения.json"
        save(config,cfg)
        cli("--config",config,"--backend","reference","--output",tmp/"full","--sample-steps",10)
        cli("--config",config,"--backend","reference","--output",tmp/"early","--sample-steps",10,
            "--stop-step",185,"--checkpoint",tmp/"checkpoint.json")
        cli("--resume",tmp/"checkpoint.json","--output",tmp/"late","--sample-steps",10)
        full=load(tmp/"full/summary.json")["last"]
        late=load(tmp/"late/summary.json")["last"]
        for field in ("step","time_ms","samples","events"):
            assert full[field]==late[field],field
        cli("--config",config,"--backend","native","--output",tmp/"bad",ok=False)
        cli("--config",config,"--backend","genn","--checkpoint",tmp/"cuda.json",ok=False)
        cli("--preset",0,"--duration",.004,"--sample",.0002,"--save",tmp/"native.json")
        old=load(tmp/"native.json")
        assert old["schema"]==10
        old["schema"]=11
        old["astrocytes"][0]["record_mask"]=4
        save(tmp/"native.json",old)
        cli("--config",tmp/"native.json","--backend","native","--output",tmp/"native",
            "--checkpoint",tmp/"legacy.nscp")
        cli("--resume",tmp/"legacy.nscp","--output",tmp/"resumed")
        traces=[]
        for name in ("native","resumed"):
            with (tmp/(name+"_trace.csv")).open(encoding="utf-8") as f:traces.append(list(csv.reader(f)))
        assert traces[0]==traces[1]
        assert [k for k in traces[0][0] if k.startswith("A1_")]==["A1_Ca_uM"]
        assert all(len(row)==len(traces[0][0]) for row in traces[0])
    print("Native/author dispatch, checkpoint resume, selected Ca history passed.")


if __name__=="__main__":
    verify(Path(sys.argv[1]),Path(sys.argv[2]))

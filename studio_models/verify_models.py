"""Measure independent analytic errors, unit conversions, event timing and coupled GPU parity."""
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from engines import Reference
from language import Network

ROOT = Path(__file__).resolve().parent

def run_worker(config, backend, intervals):
    commands = [{"cmd": "open", "backend": backend, "config": config}]
    commands.extend({"cmd": "step", "steps": n} for n in intervals)
    return exchanges(commands)

def exchanges(commands):
    p = subprocess.run([sys.executable, "-B", "-u", str(ROOT / "worker.py")],
                       input="".join(json.dumps(r) + "\n" for r in commands), text=True,
                       stdout=subprocess.PIPE, check=True)
    results = [json.loads(s) for s in p.stdout.splitlines()]
    assert len(results) == len(commands)
    for row in results:
        assert row["ok"], row
    return results

def decay_config(dt=.1, unit="ms"):
    return dict(format="studio-author-1", precision="float64", method="euler", dt_ms=dt,
                duration_ms=20, seed=1, types=[dict(id="Decay", kind="astrocyte", version=1,
                states=[dict(name="x", initial=1, rhs="-x / tau")],
                parameters=[dict(name="tau", unit=unit, value=20 if unit == "ms" else .020)])],
                populations=[dict(id="cells", type="Decay", size=1)],
                record=[dict(population="cells", index=0, variable="x")])

def check_stages():
    cfg = decay_config()
    cfg["stages"] = [dict(id="fast", start_ms=0, parameters={"cells":{"tau":10}}),
                     dict(id="slow", start_ms=5, parameters={"cells":{"tau":40}})]
    begin = {"cmd":"open", "config":cfg}
    first = exchanges([begin, {"cmd":"step","steps":75}, {"cmd":"checkpoint"}])
    cp = first[-1]["checkpoint"]
    assert cp["controller"]["stage"] == "slow"
    last = exchanges([{"cmd":"resume","config":cfg,"checkpoint":cp},{"cmd":"step","steps":125}])[-1]
    chunk = run_worker(cfg,"reference",[200])[-1]
    split = run_worker(cfg,"reference",[50,150])
    assert split[1]["stage"] == "slow"
    exact = (1-.1/10)**50 * (1-.1/40)**150
    assert abs(chunk["samples"]["cells[0].x"]-exact) < 1e-14
    assert chunk["samples"] == split[-1]["samples"] == last["samples"]
    return dict(tick=last["step"], stage=last["stage"], x=last["samples"]["cells[0].x"], expected=exact)

def validate_diagnostics():
    for change, expected in [(lambda t: t["states"][0].update(rhs="oops / tau"), "unknown variable"),
                             (lambda t: t["states"][0].pop("rhs"), "rhs"),
                             (lambda t: t["states"][0].update(rhs="1)"), "rhs"),
                             (lambda t: t["parameters"][0].update(name="x"), "duplicate"),
                             (lambda t: t["states"][0].update(rhs="x + tau"), "incompatible dimensions"),
                             (lambda t: t["states"][0].update(rhs="x.__class__"), "unsupported")]:
        cfg = decay_config()
        change(cfg["types"][0])
        try:
            Network(cfg)
        except ValueError as exc:
            assert expected in str(exc), str(exc)
        else:
            raise AssertionError(expected)

def delay_check(backend):
    cfg = decay_config(.1)
    cfg.update(duration_ms=.6, types=[
        dict(id="Pulse", version=1, kind="source", states=[dict(name="dummy", initial=0, rhs="0")],
             events=[dict(when="time_ms < 0.15 * ms", set=[])]),
        dict(id="Receiver", version=1, kind="synapse", inputs=[dict(name="fast"), dict(name="slow")],
             states=[dict(name="q", initial=0, rhs="0")],
             events=[dict(when="fast + slow > 0", set=[dict(name="q", expr="q + fast + slow")])])],
        populations=[dict(id="src", type="Pulse", size=1),dict(id="dst", type="Receiver", size=1)],
        connections=[{"from":"src","to":"dst","output":"spike","input":name,"delay_ms":delay,"edges":[[0,0,1]]}
                     for name,delay in [("fast",0),("slow",.15)]],
        record=[dict(population="dst", index=0, variable="q")])
    ref = run_worker(cfg, backend, [1]*6)
    result = [r["samples"]["dst[0].q"] for r in ref]
    assert result == [0, 0, 1, 2, 3, 4, 4], result
    if backend == "reference":
        net = Network(cfg)
        initial = Reference(net, cfg)
        initial.advance(1)
        resumed = Reference(net, cfg)
        resumed.restore(json.loads(json.dumps(initial.checkpoint())))
        for i in range(5):
            initial.advance(1)
            resumed.advance(1)
            assert resumed.snapshot() == initial.snapshot() == {k:v for k,v in ref[i+2].items() if k in resumed.snapshot()}
        bad_config = copy.deepcopy(cfg)
        bad_config["seed"] += 1
        try:
            Reference(Network(bad_config), bad_config).restore(initial.checkpoint())
        except ValueError as exc:
            assert "incompatible" in str(exc)
        else:
            raise AssertionError("accepted an incompatible checkpoint")
    return result

def check_selection():
    cfg = decay_config()
    cfg.update(dt_ms=1,duration_ms=8,types=[
        {"id":"Source","kind":"source","version":1,"states":[{"name":"x","initial":0,"rhs":"0"}],
         "events":[{"when":"time_ms < 2 * ms","set":[]}]},
        {"id":"Count","kind":"synapse","version":1,"states":[{"name":"q","initial":0,"rhs":"0"}],
         "inputs":[{"name":"pulse"}],"events":[{"when":"pulse > 0","set":[{"name":"q","expr":"q + pulse"}]}]}],
        populations=[{"id":"sources","type":"Source","size":1},{"id":"receivers","type":"Count","size":257}],
        connections=[{"from":"sources","to":"receivers","output":"spike","input":"pulse",
                      "edges":[[0,1,3],[0,72,2],[0,255,4]]},
                     {"from":"receivers","to":"sources","output":"q","input":"unused","edges":[[1,0,1]],"delay_ms":2}],
        record=[{"population":"receivers","variable":"q","index":i} for i in [1,72,255]])
    cfg["types"][0]["inputs"] = [{"name":"unused"}]
    measured = run_worker(cfg,"genn",[8])[-1]
    assert list(measured["samples"].values()) == [6,4,8]
    assert measured["events"] == {"sources":2,"receivers":6}
    assert measured["download_bytes"] == 3 * 8 + 2 * 8
    return measured

def check_parallel_cache():
    from concurrent.futures import ThreadPoolExecutor
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    build = ROOT.parent / "build"
    build.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=build, prefix="parallel-genn-") as directory:
        with patch.dict(os.environ, {"NETWORK_STUDIO_GENN_CACHE":directory}), ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(lambda seed:run_worker(dict(decay_config(),seed=seed),"genn",[200]),[1,2]))
    assert sorted(r[0]["cache_hit"] for r in runs) == [False,True]
    assert runs[0][-1]["samples"] == runs[1][-1]["samples"]
    return {"hits":[r[0]["cache_hit"] for r in runs], "samples":runs[0][-1]["samples"]}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--genn", action="store_true")
    parser.add_argument("--concurrent", action="store_true", help="also run two CUDA processes on a cold cache")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.concurrent and not args.genn:
        parser.error("--concurrent requires --genn")
    validate_diagnostics()
    report = {"zero_and_fractional_delay_counts": delay_check("reference"), "staged_checkpoint":check_stages()}
    errors = []
    for dt in [.2, .1, .05]:
        cfg = decay_config(dt)
        ms, sec = [run_worker(decay_config(dt, u), "reference", [round(20 / dt)])[-1]["samples"]["cells[0].x"] for u in ["ms", "s"]]
        assert ms == sec
        error = abs(ms - math.exp(-1))
        errors.append(error)
        # Euler decay error at one tau ~ exp(-1)*dt/(2*tau).
        assert error < .19 * dt / 20
    assert 1.95 < errors[0] / errors[1] < 2.05 and 1.95 < errors[1] / errors[2] < 2.05
    report["decay_abs_error_at_20ms"] = dict(zip([.2,.1,.05], errors))
    cfg = json.loads((ROOT / "examples" / "closed_loop.json").read_text())
    net = Network(cfg)
    cpu = Reference(net, cfg)
    # Two separate contacts deliver 2g; a single SIC edge carries one Ca.
    for e in cpu.cells["contacts"]:
        e["g"] = .5
    cpu.cells["glia"][0]["ca"] = .2
    cpu.advance(1)
    assert abs(cpu.cells["glia"][0]["trace"] - .1/8) < 1e-14
    assert abs(cpu.cells["postCells"][0]["v"] - .1*(19 + 2)/20) < 1e-14
    # Controlled simultaneous pre/post with unequal old decayed traces.
    for p in ["preCells","postCells"]:
        cpu.cells[p][0]["spike"] = 1
    edge = cpu.cells["contacts"][0]
    edge.update(preTrace=2., postTrace=.5, w=.4)
    cpu.advance(1)
    assert abs(edge["w"] - (.4 + .05*(2-.5)*(1-.1/20))) < 1e-14
    report["simultaneous_stdp_weight"] = edge["w"]
    # Isolated LIF before threshold; first grid emission and reset.
    lif = Reference(net, cfg)
    times = []
    last = 0
    ideal = -20*math.log(1-15/25)
    between_reset_max = 0.
    for _ in range(1200):
        lif.advance(1)
        if lif.events["preCells"] > last:
            times.append(lif.step*net.dt)
            last += 1
            assert lif.cells["preCells"][0]["v"] == 0
        else:
            age = lif.step * net.dt - (times[-1] if times else 0.)
            exact_v = 25 * (-math.expm1(-age/20))
            between_reset_max = max(between_reset_max, abs(lif.cells["preCells"][0]["v"] - exact_v))
    # Max Euler error for this ramp is bounded by drive*dt/(2*tau),
    # obtained from log(1-dt/tau) at the subthreshold maximum.
    assert between_reset_max < 25 * net.dt / 40
    report["lif_max_abs_between_reset_mV"] = between_reset_max
    assert len(times) == math.floor(120/ideal)
    assert max(abs(t/(i+1)-ideal) for i,t in enumerate(times)) <= net.dt
    report["lif_period_analytic_ms"] = ideal
    report["lif_grid_emission_times_ms"] = times
    # Forced linear two-lag calcium, analytic step response.
    ca_cfg = decay_config()
    typ = copy.deepcopy(cfg["types"][2])
    typ["states"][0]["rhs"] = "(1 - trace) / tauG"
    ca_cfg.update(types=[typ], populations=[dict(id="cells", type=typ["id"], size=1)],
                  record=[dict(population="cells", index=0, variable="ca")])
    ca = run_worker(ca_cfg, "reference", [200])[-1]["samples"]["cells[0].ca"]
    ca_exact = 1 - (35*math.exp(-20/35)-8*math.exp(-20/8))/(35-8)
    assert abs(ca-ca_exact) < .002
    report["calcium_abs_error_at_20ms"] = abs(ca-ca_exact)
    intervals = [50]*24
    reference = run_worker(cfg, "reference", intervals)
    altered = copy.deepcopy(cfg)
    altered["types"][2]["states"][1]["rhs"] = "(2 * trace - ca) / tauCa"
    reference_edit = run_worker(altered, "reference", intervals)
    key = "glia[0].ca"
    report["edited_rhs_comparison"] = [reference[-1]["samples"][key], reference_edit[-1]["samples"][key]]
    assert report["edited_rhs_comparison"][1] > 1.5 * report["edited_rhs_comparison"][0]
    report["configuration_sha256"] = hashlib.sha256((ROOT / "examples" / "closed_loop.json").read_bytes()).hexdigest()
    report["fixed_grid_refinement"] = []
    for dt in [.2,.1,.05,.025]:
        refined = copy.deepcopy(cfg)
        refined["dt_ms"] = dt
        refined["types"][2]["events"] = [{"when":"ca >= 0.2","direction":"rising","set":[]}]
        last = run_worker(refined, "reference", [round(120 / dt)])[-1]
        report["fixed_grid_refinement"].append(dict(dt_ms=dt, ca=last["samples"][key],
                                                   weight=last["samples"]["contacts[0].w"], events=last["events"]))
    if args.genn:
        report["cuda_zero_and_fractional_delay_counts"] = delay_check("genn")
        report["sparse_download_257_cells"] = check_selection()
        for config, ref, title in [(cfg, reference, "original"), (altered, reference_edit, "edited")]:
            gpu = run_worker(config, "genn", intervals)
            diff = max(abs(a["samples"][k] - b["samples"][k])
                       for a,b in zip(ref,gpu) for k in a["samples"])
            assert diff < 1e-9 and all(a["events"] == b["events"] for a,b in zip(ref,gpu)), diff
            report[title] = dict(max_abs_gpu_vs_reference=diff, open=gpu[0], final=gpu[-1], snapshots=len(gpu))
        staged = copy.deepcopy(cfg)
        staged["stages"] = [dict(id="drive", start_ms=0, parameters={"preCells":{"drive":28}}),
                            dict(id="rest", start_ms=60, parameters={"preCells":{"drive":12}})]
        cpu_staged = run_worker(staged, "reference", [1200])[-1]
        gpu_staged = run_worker(staged, "genn", [1200])
        staged_error = max(abs(v - gpu_staged[-1]["samples"][k]) for k,v in cpu_staged["samples"].items())
        assert gpu_staged[0]["cache_hit"] and staged_error < 1e-9 and gpu_staged[-1]["stage"] == "rest"
        report["staged_cuda_max_error"] = staged_error
        fp32 = copy.deepcopy(cfg)
        fp32["precision"] = "float32"
        single = run_worker(fp32, "genn", intervals)
        errors32 = {k:max(abs(a["samples"][k]-b["samples"][k]) for a,b in zip(reference,single))
                    for k in reference[0]["samples"]}
        assert max(errors32.values()) < .001 and all(a["events"] == b["events"] for a,b in zip(reference,single))
        report["float32_max_error_by_channel"] = errors32
        cfg["seed"] += 1
        repeated = run_worker(cfg, "genn", [1200])
        assert repeated[0]["cache_hit"] and repeated[0]["cache_key"] == report["original"]["open"]["cache_key"]
        cfg["populations"][0]["parameters"] = {"drive": 30}
        changed = run_worker(cfg, "genn", [1200])
        assert changed[0]["cache_hit"] and changed[0]["cache_key"] == repeated[0]["cache_key"]
        assert changed[-1]["events"]["preCells"] > repeated[-1]["events"]["preCells"]
        report["cached_dynamic_parameter_event_counts"] = [repeated[-1]["events"]["preCells"], changed[-1]["events"]["preCells"]]
    report["settings"] = {"format":"studio-author-1", "backend_reference":"scalar FP64 Euler",
                          "seed":42, "dt_ms":.1, "duration_ms":120, "channels":6,
                          "snapshots":25, "precision_tested":["float64","float32"] if args.genn else ["float64"],
                          "admissible_max_abs_error_fp64":1e-9, "admissible_max_abs_error_fp32":.001,
                          "application_engine_sha256":hashlib.sha256((ROOT/"engines.py").read_bytes()+
                                                                     (ROOT/"language.py").read_bytes()).hexdigest()}
    if args.concurrent:
        report["concurrent_cache"] = check_parallel_cache()
    value = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(value + "\n", encoding="utf-8")
    print(value)

if __name__ == "__main__":
    main()

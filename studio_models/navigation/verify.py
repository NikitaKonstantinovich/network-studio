"""Run model-level and decision-window checks against the pinned authors' outputs.

From the repository root: python -m studio_models.navigation.verify [--backend cuda]
"""
import argparse
import copy
import json
import math

from ..maze import HERE, build, load, make_task, read_table, run_batch, summarize, validate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend",choices=("cpu","cuda"),default="cpu")
    parser.add_argument("--device",type=int,default=0)
    args = parser.parse_args()
    cfg = load(HERE/"maze.json")
    validate(cfg)
    invalid = copy.deepcopy(cfg)
    invalid["astrocyte"]["rhs_ca"] = "tau + drive"
    try: validate(invalid)
    except ValueError as exc: assert "rhs_ca" in str(exc) and "incompatible" in str(exc)
    else: raise AssertionError("invalid dimensions accepted")
    table = read_table()
    lib,engine = build(cfg,args.backend,args.device)

    # At weight 0.70 the published table uses row 7. A 5 ms lag maps to column 65.
    w0 = 0.7
    post_delta = lib.nav_weight_probe(table.ctypes.data,w0,math.exp(-5.0/20),0,0,1)
    pre_delta = lib.nav_weight_probe(table.ctypes.data,w0,0,math.exp(-10.0/20),1,0)
    assert abs(post_delta - (10*float(table[7,65])-.005*w0)) < 1e-12
    assert abs(pre_delta - 10*float(table[7,50])) < 1e-12

    # Pinned original decision_window/episode, numpy FP32, first six decisions,
    # for both branches of trials 0, 1, 2, measured with Table STDP.txt.
    tasks = [make_task(i,0,"single",0) for i in range(3)]
    cfg["mode"] = "code-timer"
    rows = run_batch(lib,cfg,tasks,table,6,args.device)
    max_error = 0.0
    for row,expected in zip(rows,load(HERE/"upstream_windows.json"),strict=True):
        initial = row["first_decision"]
        assert row["feedback"]==expected["feedback"] and row["seed"]==expected["trial"]
        assert row["route"]==[expected["start"], *expected["choices"]]
        assert initial["motor_spikes"]==expected["counts"][0]
        max_error = max(max_error,abs(initial["weight_after_choice"]-expected["first_after"]))
    # Upstream accumulates in FP32, while this implementation accumulates in FP64.
    assert max_error < 3e-6
    cfg["mode"] = "paper-ode"
    rows = run_batch(lib,cfg,tasks[:1],table,1,args.device)
    assert rows[1]["first_decision"]["source_spikes"]==150
    # Independent Euler integration of eqs. 3-5 using the original saved sensor seed.
    import numpy as np
    glutamate = calcium = velocity = 0.
    for pre in np.random.default_rng(tasks[0]["sensor_seed"]).random(1000)<.15:
        glutamate = .999*glutamate + .2*pre
        drive = 110 if glutamate>.2 else 0
        calcium,velocity = (calcium+.001*velocity, velocity+.001*(drive-44*velocity-calcium)/484)
    ca_error = abs(rows[1]["first_decision"]["source_ca"]-calcium)
    assert ca_error < 1e-12 and rows[0]["first_decision"]["source_ca"] == 0.0
    mock = [dict(task=k,steps=s,success=done,feedback=f,wall_percent=40) for k,s,done,f in
            [(0,5,True,False),(0,3,True,True),(1,5000,False,False),(1,20,True,True)]]
    stats = summarize(mock)["40"]
    assert stats["off"]["timeouts"]==1 and stats["on"]["median_successful_steps"]==11.5
    assert stats["on"]["median_on_common_successes"]==3
    print(json.dumps(dict(engine=engine,choices_checked=36,max_first_weight_error=max_error,
                          max_initial_ca_error=ca_error,pre_delta=pre_delta,post_delta=post_delta)))


if __name__ == "__main__":
    main()

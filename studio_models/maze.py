"""Paired 10x10 navigation trials. Invoke with python -m studio_models.maze."""
import argparse
import base64
from collections import deque
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import time

import numpy as np

if __package__:
    from .navigation.backend import HERE, MODES, Session, build, expression, read_table, TABLE_SHA
else:
    from navigation.backend import HERE, MODES, Session, build, expression, read_table, TABLE_SHA

CELLS = 100
EDGES = [(i,j) for i in range(CELLS) for j in (i+1,i+10)
         if (j == i+1 and i%10 != 9) or (j == i+10 and j<CELLS)]
EDGE_SET = set(EDGES)
UPSTREAM = "84645363978bb8195992ff37d778904eab70e19f"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha(value):
    return hashlib.sha256(encode(value)).hexdigest()


def save(path, value):
    tmp = path.with_suffix(".writing")
    tmp.write_bytes(encode(value))
    tmp.replace(path)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def reachable(graph, start):
    reached = {start}
    todo = deque([start])
    while todo:
        for n in graph[todo.popleft()]:
            if n not in reached:
                reached.add(n)
                todo.append(n)
    return reached


def neighbors(edges):
    adj = [set() for _ in range(CELLS)]
    for a,b in edges:
        adj[a].add(b)
        adj[b].add(a)
    return adj


def make_task(trial, seed, protocol, walls):
    # Draw goals, wall-removal permutations and the 100x100 initial weight draw in
    # the same order as make_task/init_weights in the pinned Python source.
    base = seed * 1_000_003 + trial
    rng = np.random.default_rng(base)
    start = int(rng.integers(CELLS))
    goals = []
    for _ in range(1 if protocol == "single" else 3):
        goals.append(int(rng.choice([i for i in range(CELLS) if i != start and i not in goals])))
    target = math.ceil(len(EDGES) * walls / 100)
    best = list(EDGES)
    for _ in range(50):
        opened = set(EDGES)
        adj = neighbors(EDGES)
        for k in rng.permutation(len(EDGES)):
            if len(EDGES) - len(opened) >= target: break
            a,b = EDGES[k]
            adj[a].remove(b)
            adj[b].remove(a)
            if set(goals).issubset(reachable(adj,start)):
                opened.remove((a,b))
            else:
                adj[a].add(b)
                adj[b].add(a)
        if len(opened) < len(best): best = sorted(opened)
        if len(EDGES) - len(opened) >= target: break
    weights = np.clip(rng.normal(.65,.1,(CELLS,CELLS)),.5,.8).astype("f4")
    # One row per open bidirectional passage, both directed weights preserved.
    passages = [[a,b,float(weights[a,b]),float(weights[b,a])] for a,b in sorted(best)]
    return {"id":f"{protocol}-{walls}-{trial}", "trial":trial, "base_seed":base,
            "wall_percent":walls, "actual_walls":len(EDGES)-len(best), "start":start,
            "goals":goals, "passages":passages, "sensor_seed":base+19, "tie_seed":base+7}


def validate_task(task, protocol):
    start,goals,edges = task["start"], task["goals"], task["passages"]
    if not (type(start) is int and 0 <= start < CELLS and
            len(goals) == (1 if protocol=="single" else 3) and start not in goals and len(set(goals)) == len(goals)):
        raise ValueError(f"{task['id']}: invalid start or goals")
    pairs = [(r[0],r[1]) for r in edges if len(r)==4]
    if (len(pairs)!=len(edges) or len(set(pairs))!=len(edges) or not set(pairs).issubset(EDGE_SET)
            or any(not math.isfinite(w) or not .001<=w<=1 for row in edges for w in row[2:])):
        raise ValueError(f"{task['id']}: invalid passages or weights")
    if not isinstance(task["sensor_seed"],int) or task["sensor_seed"] < 0 or not isinstance(task["tie_seed"],int) or task["tie_seed"] < 0:
        raise ValueError(f"{task['id']}: invalid input or tie seed")
    if task["actual_walls"] != len(EDGES)-len(pairs):
        raise ValueError(f"{task['id']}: saved wall count disagrees with passages")
    if not set(goals).issubset(reachable(neighbors(pairs),start)):
        raise ValueError(f"{task['id']}: unreachable goal")


def validate(cfg):
    if cfg.get("format") != "studio-maze-1": raise ValueError("unsupported navigation preset format")
    if cfg["mode"] not in MODES or cfg["protocol"] not in ("single","return"):
        raise ValueError("unknown source/model mode or protocol")
    if cfg["backend"] not in ("cpu","cuda"): raise ValueError("backend must be cpu or cuda")
    if type(cfg["window_ms"]) is not int or cfg["window_ms"] != 1000:
        raise ValueError("the reference decision window is 1000 ms")
    cap = 1000 if cfg["protocol"]=="single" else 5000
    for name, low, high in (("smoke_trials",1,None),("smoke_steps",1,cap),("batch_size",1,512),
                            ("seed",0,None),("record_trials",0,None)):
        n = cfg[name]
        if type(n) is not int or n < low or (high is not None and n > high):
            raise ValueError(f"{name}: invalid integer {n!r}")
    walls = cfg["return_walls"]
    if not isinstance(walls,list) or not walls or any(type(x) is not int or not 0<=x<=90 for x in walls) or len(set(walls))!=len(walls):
        raise ValueError("return_walls must contain distinct integer percentages from 0 to 90")
    channels = cfg["record_cells"]
    if not isinstance(channels,list) or any(type(x)!=int or not 0<=x<100 for x in channels) or len(set(channels))!=len(channels):
        raise ValueError("record_cells must contain distinct cell indices from 0 to 99")
    astro = cfg["astrocyte"]
    for f in ("tau","amplitude","threshold","timer_windows"):
        if type(astro[f]) not in (int,float) or not math.isfinite(astro[f]) or astro[f]<=0:
            raise ValueError("astrocyte."+f+" must be positive and finite")
    for f in ("rhs_ca","rhs_y"): expression(astro[f],f)


def sensor_windows(task,cfg,budget,explicit):
    """Return a portable packed input when requested, otherwise pin the generator."""
    sampler = source_name(cfg)
    bits = task.get("sensor_bits")
    if bits is not None and bits["source"] == sampler:
        if bits.get("bitorder") != "big" or bits.get("repeat") != (sampler=="refractory-40ms"):
            raise ValueError(task["id"]+": unsupported packed spike encoding")
        raw = base64.b64decode(bits["base64"],validate=True)
        count = bits["windows"]
        if type(count) != int or count<=0 or len(raw)!=125*count or hashlib.sha256(raw).hexdigest()!=bits["sha256"]:
            raise ValueError(task["id"]+": invalid packed sensor spike train")
        if sampler!="refractory-40ms" and count<budget:
            # Permit a longer experiment when the saved prefix agrees with the generator.
            rng = np.random.default_rng(task["sensor_seed"])
            reference = np.packbits(rng.random((count,1000))<.15,axis=1)
            if raw!=reference.tobytes():
                raise ValueError("saved exogenous input has no continuation beyond its recorded budget")
        elif sampler=="refractory-40ms" and count!=1:
            raise ValueError("refractory source stores one repeating window")
        else:
            return bits
    if sampler=="refractory-40ms":
        spikes = (np.arange(1000)[None,:] % 40)==0
    elif explicit:
        spikes = np.random.default_rng(task["sensor_seed"]).random((budget,1000)) < .15
    else:
        return None
    packed = np.packbits(spikes,axis=1).tobytes()
    return {"source":sampler,"windows":len(spikes),"bitorder":"big","repeat":sampler=="refractory-40ms",
            "sha256":hashlib.sha256(packed).hexdigest(),"base64":base64.b64encode(packed).decode("ascii")}


def run_batch(lib,cfg,tasks,table,budget,device):
    n = len(tasks)*2
    graph = np.zeros((n,CELLS,CELLS),dtype="u1")
    weights = np.zeros((n,CELLS,4),dtype="f8")
    positions = np.full((n,2),-1,dtype="i4")
    ties, sensors, remaining, rows = [], [], [], []
    directions = {-10:0,-1:1,1:2,10:3}
    for i,task in enumerate(tasks):
        sensors.append(np.random.default_rng(task["sensor_seed"]))
        for branch in range(2):
            index = 2*i+branch
            positions[index,0] = task["start"]
            for a,b,ab,ba in task["passages"]:
                graph[index,a,b] = graph[index,b,a] = 1
                weights[index,b,directions[b-a]] = ab
                weights[index,a,directions[a-b]] = ba
            ties.append(np.random.default_rng(task["tie_seed"]))
            remaining.append(set(task["goals"]))
            rows.append({"task":task["id"],"seed":task["base_seed"],"wall_percent":task["wall_percent"],
                         "feedback":bool(branch),"source":source_name(cfg),"astrocyte":astro_name(cfg,branch),
                         "route":[task["start"]],"steps":0,"success":False,"tie_windows":0,"goal_order":[],
                         "trace":[],"record_channels":cfg["record_cells"]})
    stimuli = []
    for task in tasks:
        saved = task.get("sensor_bits")
        if saved and saved["source"]==source_name(cfg):
            raw = np.frombuffer(base64.b64decode(saved["base64"],validate=True),dtype="u1")
            stimuli.append(np.unpackbits(raw.reshape(-1,125),axis=1))
        else:
            stimuli.append(None)
    regular = np.arange(1000) % 40 == 0
    spikes = np.empty((len(tasks),1000),dtype="u1")
    with Session(lib,cfg,cfg["mode"],len(tasks),device,graph,weights,table) as session:
        for move in range(1,budget+1):
            if np.all(positions[:,0] == -1): break
            for i,rng in enumerate(sensors):
                if stimuli[i] is not None:
                    step = move-1 if cfg["mode"]=="paper-ode" else 0
                    spikes[i] = stimuli[i][step]
                else:
                    spikes[i] = rng.random(1000)<.15 if cfg["mode"]=="paper-ode" else regular
            out = session.step(positions,spikes)
            for index,row in enumerate(rows):
                pos = int(positions[index,0])
                if pos<0: continue
                task = tasks[index//2]
                options = np.flatnonzero(graph[index,pos])
                counts = out["count"][index,options]
                winners = options[counts==counts.max()]
                nxt = int(winners[ties[index].integers(len(winners))])
                row["route"].append(nxt)
                row["steps"] = move
                row["tie_windows"] += int(len(winners)>1)
                if task["trial"] < cfg["record_trials"]:
                    row["trace"].append([float(out["ca"][index,cell]) for cell in cfg["record_cells"]])
                if move == 1:
                    # Also export the input cell, even when it is outside the selected channels.
                    before,after = float(out["old"][index,nxt]),float(out["new"][index,nxt])
                    reinforced = before+1.5*(after-before)
                    if cfg["mode"]=="paper-ode": reinforced = max(.001,min(1.,reinforced))
                    row["first_decision"] = {"source":pos,"target":nxt,"neighbor_ids":options.tolist(),
                        "motor_spikes":counts.tolist(),"source_spikes":int(spikes[index//2].sum()),
                        "source_ca":float(out["ca"][index,pos]),"weight_before":before,
                        "weight_after_stdp":after,"weight_after_choice":reinforced}
                if nxt in remaining[index]:
                    remaining[index].remove(nxt)
                    row["goal_order"].append([nxt,move])
                success = not remaining[index] and (cfg["protocol"]=="single" or nxt==task["start"])
                row["success"] = success
                positions[index] = (-1 if success else nxt,pos)
    return rows


def source_name(cfg):
    return "bernoulli-p0.15" if cfg["mode"]=="paper-ode" else "refractory-40ms"


def astro_name(cfg, active):
    if not active: return "off"
    return "timer-ms" if cfg["mode"]=="code-timer" else "calcium-ode"


def summarize(rows):
    result = {}
    for walls in sorted({r["wall_percent"] for r in rows}):
        subset = [r for r in rows if r["wall_percent"]==walls]
        success = [{r["task"]:r["steps"] for r in subset if r["feedback"]==variant and r["success"]}
                   for variant in (False,True)]
        common = success[0].keys() & success[1].keys()
        item = {"paired_successes":len(common)}
        for i,key in enumerate(("off","on")):
            n = sum(r["feedback"]==bool(i) for r in subset)
            lengths = list(success[i].values())
            item[key] = {"trials":n,"success":len(lengths),"timeouts":n-len(lengths),
                         "success_percent":100*len(lengths)/n,
                         "median_successful_steps":statistics.median(lengths) if lengths else None,
                         "median_on_common_successes":statistics.median(success[i][k] for k in common) if common else None}
        result[str(walls)] = item
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset",type=Path,default=HERE/"maze.json")
    parser.add_argument("--output",type=Path)
    parser.add_argument("--validate",action="store_true")
    parser.add_argument("--inputs",type=Path)
    parser.add_argument("--backend",choices=["cuda","cpu"])
    parser.add_argument("--device",type=int,default=0)
    parser.add_argument("--seed",type=int)
    parser.add_argument("--protocol",choices=["single","return"])
    parser.add_argument("--mode",choices=MODES)
    parser.add_argument("--full",action="store_true")
    parser.add_argument("--save-spikes",action="store_true",help="embed binary sensor spikes for every Bernoulli window in inputs.json")
    parser.add_argument("--trials",type=int,help="number of trials per wall fraction")
    parser.add_argument("--steps",type=int)
    parser.add_argument("--walls",nargs="+",type=int)
    args = parser.parse_args(argv)
    cfg = load(args.preset)
    manifest = load(args.inputs) if args.inputs else None
    if manifest is not None and manifest.get("format")!="studio-maze-inputs-1":
        raise ValueError("--inputs: unsupported manifest")
    if manifest and args.protocol and args.protocol!=manifest["protocol"]:
        raise ValueError("--protocol differs from saved tasks")
    cfg.update(mode=args.mode or cfg["mode"], protocol=args.protocol or (manifest["protocol"] if manifest else cfg["protocol"]),
               backend=args.backend or cfg["backend"])
    if args.seed is not None: cfg["seed"] = args.seed
    if manifest:
        if args.seed is not None and args.seed!=manifest["seed"]: raise ValueError("--seed differs from saved inputs")
        cfg["seed"] = manifest["seed"]
    validate(cfg)
    if __package__:
        from .app import describe_run
    else:
        from app import describe_run
    describe_run(cfg["backend"],args.device,"float64 / float32 lookup",cfg["mode"],1.)
    if args.validate:
        print(json.dumps({"valid":True,"mode":cfg["mode"],"astrocyte":astro_name(cfg,True),"source":source_name(cfg)}))
        return 0
    if args.output is None: parser.error("--output is required for a run")
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        raise ValueError("output directory must be new or empty: "+str(args.output))
    max_steps = 1000 if cfg["protocol"]=="single" else 5000
    budget = args.steps if args.steps is not None else (max_steps if args.full else
                        manifest["budget"] if manifest else cfg["smoke_steps"])
    n_trials = args.trials if args.trials is not None else (1000 if args.full else cfg["smoke_trials"])
    walls = args.walls if args.walls else ([0] if cfg["protocol"]=="single" else cfg["return_walls"])
    if not 0<budget<=max_steps or n_trials<=0 or cfg["seed"]<0 or any(not 0<=f<=90 for f in walls):
        raise ValueError("invalid budget, trial count, wall percentage or seed")
    if cfg["protocol"]=="single" and walls!=[0]:
        raise ValueError("single protocol uses the open field")
    if len(set(walls))!=len(walls): raise ValueError("duplicate wall fraction")
    if manifest:
        tasks = [x for x in manifest["tasks"] if (not args.walls or x["wall_percent"] in walls)
                 and (args.trials is None or x["trial"]<args.trials)]
    else:
        tasks = [make_task(i,cfg["seed"],cfg["protocol"],w) for w in walls for i in range(n_trials)]
    if not tasks: raise ValueError("no matching tasks")
    if len(set(t["id"] for t in tasks))!=len(tasks): raise ValueError("duplicate task IDs")
    for task in tasks:
        validate_task(task,cfg["protocol"])
        bits = sensor_windows(task,cfg,budget,args.save_spikes or len(tasks)*budget<=10000)
        if bits is not None: task["sensor_bits"] = bits
        else: task.pop("sensor_bits",None)
    manifest = {"format":"studio-maze-inputs-1","protocol":cfg["protocol"],"seed":cfg["seed"],"budget":budget,
                "source_rng":"NumPy PCG64, one vector of 1000 uniforms per decision; same in each pair",
                "stop":"first_goal" if cfg["protocol"]=="single" else "all_three_goals_then_start","tasks":tasks}
    args.output.mkdir(parents=True,exist_ok=True)
    # Only one producer may claim an output directory, including GUI/CLI races.
    with (args.output/".navigation-running").open("x",encoding="utf-8") as marker:
        marker.write("Paired navigation output in progress.\n")
    if any(item.name!=".navigation-running" for item in args.output.iterdir()):
        (args.output/".navigation-running").unlink()
        raise ValueError("output directory is already in use: "+str(args.output))
    save(args.output/"inputs.json",manifest)
    save(args.output/"preset.json",cfg)
    table = read_table()
    start = time.perf_counter()
    lib,info = build(cfg,cfg["backend"],args.device)
    built = time.perf_counter()
    try:
        revision = subprocess.check_output(["git","-C",str(HERE.parents[1]),"rev-parse","HEAD"],
                    text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.SubprocessError):
        version_file = HERE.parent/"version.txt"
        revision = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else None
    fields = {"app_revision":revision,"implementation_sha256":hashlib.sha256(
              Path(__file__).read_bytes()+(HERE/"backend.py").read_bytes()+(HERE/"decision.cpp").read_bytes()).hexdigest(),
              "upstream_commit":UPSTREAM,"stdp_sha256":TABLE_SHA,
              "config_sha256":sha(cfg),"inputs_sha256":sha(manifest),"mode":cfg["mode"],"protocol":cfg["protocol"],
              "seed":cfg["seed"],"dt_ms":1,"window_ms":1000,"method":"fixed step (Euler Ca; exponential membrane leak)",
              "source":source_name(cfg),"astrocyte":astro_name(cfg,True),"budget":budget,"engine":info,
              "network":{"sources":100,"motors":100,"interneurons":100,"astrocytes":100}}
    compact = []
    with (args.output/"trials.jsonl").open("w",encoding="utf-8") as f:
        for offset in range(0,len(tasks),cfg["batch_size"]):
            group = run_batch(lib,cfg,tasks[offset:offset+cfg["batch_size"]],table,budget,args.device)
            for row in group:
                f.write(encode(row).decode()+"\n")
                compact.append({k:row[k] for k in ("task","steps","feedback","wall_percent","success")})
            f.flush()
    report = dict(fields,metrics=summarize(compact),executed_trials=len(compact),
                  decision_windows=sum(r["steps"] for r in compact),build_load_seconds=built-start,
                  run_export_seconds=time.perf_counter()-built)
    save(args.output/"summary.json",report)
    (args.output/".navigation-running").unlink()
    print(json.dumps(report,ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try: sys.exit(main())
    except (ValueError,KeyError,OSError,RuntimeError) as error:
        sys.exit("navigation: "+str(error))

"""Report full MNIST runs; safe to call while their result directories are growing.

python -m studio_models.digits.full_report --run-225 DIR --run-400 DIR --output DIR [--require-complete]
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
import time
import zipfile

PAPER = "https://www.frontiersin.org/journals/neuroscience/articles/10.3389/fnins.2020.603796/full#T2"
# Table 2, MNIST rows at 80% fault probability. Accuracy and SD in percentage points.
REFERENCE = {
    225: {"baseline": (89.53,None), "faulty": (30.42,3.26), "normalized": (69.13,.85),
          "stdp_one_epoch": (67.42,1.37), "astdp_peak": (75.42,.48), "gain_over_normalized": (6.29,None)},
    400: {"baseline": (92.02,None), "faulty": (30.18,2.60), "normalized": (73.08,.87),
          "stdp_one_epoch": (73.26,1.16), "astdp_peak": (78.68,.73), "gain_over_normalized": (5.58,None)},
}
LABELS = {"baseline":"Исходная сеть","faulty":"Сразу после повреждения","normalized":"После нормировки",
          "stdp_one_epoch":"STDP после 60 000 примеров","astdp_peak":"A-STDP, лучшая точка каждого повтора",
          "gain_over_normalized":"Прирост A-STDP относительно нормировки, п.п."}
TRAIN = 60_000
TEST = 10_000


def read(path):
    # The simulation writes JSON after each repeat. A reader can briefly see an
    # incomplete document during that write; retry before reporting an error.
    for attempt in range(3):
        try: return json.loads(path.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, PermissionError):
            if attempt == 2: raise
            time.sleep(.1)


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""): checksum.update(chunk)
    return checksum.hexdigest()


def percent(value):
    if type(value) not in (int,float) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError(f"invalid test accuracy {value!r}")
    return value


def stats(values):
    return {"n":len(values),"mean_percent":statistics.mean(values) if values else None,
            "sample_sd_percent":statistics.stdev(values) if len(values)>1 else None}


def make_tables(rows, baseline, epochs, n):
    budgets = [TRAIN*j//4 for j in range(1,4*epochs+1)]
    values = {stage:[] for stage in LABELS}
    if baseline is not None: values["baseline"] = [percent(baseline)]
    fixed = {budget:{"stdp":[],"astdp":[],"difference_pp":[]} for budget in budgets}
    matched = []
    for row in rows:
        curves = row["recovery"]
        for rule in ("stdp","astdp"):
            if [p["images"] for p in curves[rule]] != budgets:
                raise ValueError(f"repeat {row['repeat']}: {rule} has a different recovery budget")
        values["faulty"].append(percent(row["faulty_percent"]))
        norm = percent(row["normalized_percent"])
        values["normalized"].append(norm)
        for ix,budget in enumerate(budgets):
            scores = {rule:percent(curves[rule][ix]["accuracy_percent"]) for rule in ("stdp","astdp")}
            for rule,score in scores.items(): fixed[budget][rule].append(score)
            fixed[budget]["difference_pp"].append(scores["astdp"]-scores["stdp"])
        stdp = fixed[TRAIN]["stdp"][-1]
        peak = max(curves["astdp"], key=lambda point:point["accuracy_percent"])
        values["stdp_one_epoch"].append(stdp)
        values["astdp_peak"].append(peak["accuracy_percent"])
        values["gain_over_normalized"].append(peak["accuracy_percent"]-norm)
        matched.append({"repeat":row["repeat"],"mask_sha256":row["mask_sha256"],
                        "surviving":row["surviving"],"faulty":row["faulty_percent"],"normalized":norm,
                        "stdp_one_epoch":stdp,"astdp_peak":peak["accuracy_percent"],"astdp_peak_images":peak["images"]})
    compared = {}
    for stage, measurements in values.items():
        author_mean, author_sd = REFERENCE[n][stage]
        measured = stats(measurements)
        compared[stage] = {**measured,"paper_mean":author_mean,"paper_sd":author_sd,
                           "mean_difference_pp":measured["mean_percent"]-author_mean if measurements else None}
    return {"table2":compared, "per_repeat":matched,
            "equal_budget":[{"images":b, **{k:stats(v) for k,v in scores.items()}} for b,scores in fixed.items()]}


def stable_test_score(path):
    if not path.is_file(): return None
    try:
        import numpy as np
    except ImportError:
        return None  # The JSON-only terminal report has no numerical dependencies.
    before = path.stat()
    if not zipfile.is_zipfile(path): return None
    try:
        with np.load(path,allow_pickle=False) as z:
            truth,predicted = z["truth"],z["predicted"]
        after = path.stat()
    except (zipfile.BadZipFile,EOFError,FileNotFoundError,PermissionError):
        return None
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns): return None
    if truth.shape!=(TEST,) or predicted.shape!=truth.shape:
        raise ValueError(f"{path}: full-MNIST test set must contain exactly {TEST} examples")
    if not np.issubdtype(truth.dtype,np.integer) or not np.issubdtype(predicted.dtype,np.integer):
        raise ValueError(f"{path}: expected integer class IDs")
    return float(100*np.mean(truth==predicted))


def interim_points(directory,epochs):
    available = {}
    for rule in ("stdp","astdp"):
        for epoch in range(epochs):
            for quarter in range(4):
                budget = TRAIN*(4*epoch+quarter+1)//4
                value = stable_test_score(directory/f"test_{rule}_{epoch}_{quarter}.npz")
                if value is not None: available.setdefault(budget,{})[rule] = value
    return [{"images":budget,**branches,"paired_difference_pp":branches["astdp"]-branches["stdp"]
             if set(branches)=={"stdp","astdp"} else None} for budget,branches in sorted(available.items())]


def snapshot(folder, n):
    view = {"directory":str(folder.resolve()),"outputs":n,"expected_repeats":5,"status":"awaiting_config",
            "completed_repeats":0,"baseline_ready":False,"active_repeat":None,**make_tables([],None,2,n)}
    if not (folder/"config.json").is_file():
        if (folder/"summary.json").exists(): raise ValueError(f"{folder}: config.json missing")
        return view
    config = read(folder/"config.json")
    if (config.get("format")!="studio-mnist-1" or config.get("preset")!="full" or
            config.get("outputs")!=n or config.get("repeats")!=5 or config.get("recovery_epochs",0)<1):
        raise ValueError(f"{folder}: requires a full MNIST {n}-output configuration with five repeats")
    final_file = folder/"summary.json"
    final = read(final_file) if final_file.is_file() else None
    view.update(seed=config["seed"], backend=config["backend"], config_sha256=digest(folder/"config.json"),
                baseline_selection=config.get("baseline_selection","last_epoch"),
                status="training_or_initializing", baseline_ready=(folder/"baseline.npz").is_file())
    rows = []
    for i in range(1,6):
        rep = folder/f"repeat_{i:02d}"
        path = rep/"metrics.json"
        if not path.is_file():
            if rep.is_dir():
                view["active_repeat"] = {"repeat":i,"mask_saved":(rep/"mask.npz").is_file(),
                    "faulty_percent":stable_test_score(rep/"test_damaged.npz"),
                    "normalized_percent":stable_test_score(rep/"test_normalized.npz"),
                    "test_points":interim_points(rep,config["recovery_epochs"]),
                    "damage_test_saved":(rep/"test_damaged.npz").is_file(),
                    "normalized_test_saved":(rep/"test_normalized.npz").is_file(),
                    "recovery_test_files":{k:len(list(rep.glob("test_"+k+"_*.npz"))) for k in ("stdp","astdp")}}
            if final is not None: raise ValueError(f"{path}: completed summary has a missing repeat")
            break
        row = read(path)
        if row["repeat"]!=i or row["mask_sha256"]!=digest(rep/"mask.npz"):
            raise ValueError(f"{rep}: repeat ID or mask hash mismatch")
        rows.append(row)
    baseline = stable_test_score(folder/"test_baseline.npz") if final is None else None
    if final is not None:
        if (final["experiment"]!="MNIST mask 0.8" or final["config"]!=config or
                final["config_sha256"]!=view["config_sha256"] or final["dataset"]["train_examples"]!=TRAIN or
                final["dataset"]["test_examples"]!=TEST or final["repeats"]!=rows or len(rows)!=5):
            raise ValueError(f"{folder}: full summary and saved repeat data disagree")
        if final["inputs_sha256"]!=digest(folder/"inputs.npz"):
            raise ValueError(f"{folder}: input schedule checksum mismatch")
        topo = final["topology"]
        if topo["sources"]!=784 or topo.get("output_neurons" if "equation_models" in config else "adaptive_lif")!=n or topo["excitatory"]!=784*n or topo["lateral_inhibitory_no_self"]!=n*(n-1):
            raise ValueError(f"{folder}: unexpected pre-damage topology")
        if "equation_models" in config:
            ids = {k:config["equation_models"][k]["id"] for k in ("neuron","astrocyte","synapse")}
            if topo.get("astrocytes")!=n or topo.get("authored_models")!=ids or final["engine"].get("model_ids")!=ids:
                raise ValueError(f"{folder}: unexpected coupled models")
            view["model_ids"] = ids
        baseline = percent(final["baseline_percent"])
        view.update(status="complete",baseline_ready=True,summary_sha256=digest(final_file),
                    provenance={k:final[k] for k in ("dataset","engine","observations","application_revision",
                                "implementation_sha256","inputs_sha256","topology","elapsed_simulation_pipeline_s")},
                    selected_baseline_epoch=final["selected_baseline_epoch"])
    elif rows or view["baseline_ready"] or view["active_repeat"] is not None:
        view["status"] = "recovering_or_finalizing"
    if final is None and (folder/"progress.json").is_file():
        progress = read(folder/"progress.json")
        view["progress"] = {k:progress[k] for k in ("status","stage","phase","phase_image","phase_images","checkpoint_image","updated_unix","observations") if k in progress}
    view["completed_repeats"] = len(rows)
    view.update(make_tables(rows,baseline,config["recovery_epochs"],n))
    if final is not None:
        for stage,published in (("faulty",final["faulty"]),("normalized",final["normalized"]),
                ("stdp_one_epoch",final["table2_report"]["stdp_one_epoch"]),("astdp_peak",final["table2_report"]["astdp_best_point"])):
            calculated = view["table2"][stage]
            if published["n"]!=5 or any(not math.isclose(calculated[k],published[k],abs_tol=1e-9,rel_tol=1e-12)
                    for k in ("mean_percent","sample_sd_percent")):
                raise ValueError(f"{folder}: reported {stage} disagrees with the per-repeat observations")
    return view


def fmt(x):
    return "—" if x is None else f"{x:.2f}".replace(".",",")


def pair(mean,sd):
    return fmt(mean)+(f" ± {fmt(sd)}" if sd is not None else "")


def markdown(report):
    lines = ["# Восстановление MNIST при 80% повреждений", "",
             "В таблицах приведены точность на тестовой выборке в процентах и выборочное стандартное отклонение по завершённым маскам. "
             "У исходной сети одно измерение. Прирост и разность точностей выражены в процентных пунктах.",
             "", f"Опубликованные значения приведены для пяти повторов. [Rastogi и соавт., таблица 2]({PAPER})"]
    for run in report["runs"]:
        n = run["outputs"]
        lines.extend(["",f"## {n} выходных нейронов","",
            f"Завершено повторов {run['completed_repeats']}/5. " +
            ("Итоговый файл проверен." if run["status"]=="complete" else "Промежуточный снимок.")])
        if run.get("model_ids"):
            lines.append("Уравнения пользователя · " + " / ".join(run["model_ids"].values()) + ".")
        if run["status"]!="complete":
            progress = run["active_repeat"]
            live = run.get("progress",{})
            if "phase_image" in live and "phase_images" in live:
                lines += ["",f"Этап `{live.get('stage','?')}` · {live['phase_image']} из {live['phase_images']} изображений. "
                          f"Последняя контрольная точка на изображении {live.get('checkpoint_image','—')}."]
            if progress:
                counts = progress["recovery_test_files"]
                lines += ["",f"В повторе {progress['repeat']} сохранено файлов проверки STDP {counts['stdp']}, A-STDP {counts['astdp']}.",
                          f"Точность после повреждения {fmt(progress['faulty_percent'])}%, после нормировки {fmt(progress['normalized_percent'])}%."]
                if progress["test_points"]:
                    lines += ["","Измерения текущего повтора с полным тестовым набором", "",
                             "| Изображений | STDP, % | A-STDP, % | Разность, п.п. |","|---:|---:|---:|---:|"]
                    for point in progress["test_points"]:
                        lines.append(f"| {point['images']} | {fmt(point.get('stdp'))} | {fmt(point.get('astdp'))} | {fmt(point['paired_difference_pp'])} |")
            elif run["status"]=="awaiting_config":
                lines += ["","Конфигурация прогона ещё не появилась."]
            else:
                lines += ["","Сводка включает завершённые пары измерений."]
        lines += ["","| Стадия | Studio | Статья | Разность средних, п.п. |","|---|---:|---:|---:|"]
        for key,r in run["table2"].items():
            lines.append(f"| {LABELS[key]} | {pair(r['mean_percent'],r['sample_sd_percent'])} | "
                         f"{pair(r['paper_mean'],r['paper_sd'])} | {fmt(r['mean_difference_pp'])} |")
        if run["completed_repeats"]:
            curve = run["equal_budget"]
            differences = [point["difference_pp"]["mean_percent"] for point in curve]
            positive = sum(d > 1e-10 for d in differences)
            negative = sum(d < -1e-10 for d in differences)
            equal = len(curve) - positive - negative
            greatest = max(curve, key=lambda point: abs(point["difference_pp"]["mean_percent"]))
            lines += ["", f"На {len(curve)} одинаковых бюджетах средняя точность A-STDP выше STDP в {positive} точках, "
                      f"ниже в {negative}, совпадает в {equal}. При {curve[-1]['images']} изображениях разность "
                      f"A-STDP − STDP составила {fmt(differences[-1])} п.п. Наибольшая по модулю разность "
                      f"составила {fmt(greatest['difference_pp']['mean_percent'])} п.п. при {greatest['images']} изображениях.",
                      "", f"![Точность STDP и A-STDP, {n} выходов](recovery-{n}.svg)"]
            lines += ["","При одинаковом числе обучающих изображений разность A-STDP − STDP рассчитана внутри каждой пары.",
                 "","| Изображений | STDP | A-STDP | Разность, п.п. |","|---:|---:|---:|---:|"]
            for row in run["equal_budget"]:
                parts = [pair(row[k]["mean_percent"],row[k]["sample_sd_percent"]) for k in ("stdp","astdp","difference_pp")]
                lines.append("| " + " | ".join([str(row["images"]),*parts])+" |")
            peaks = ", ".join(f"{r['repeat']} → {r['astdp_peak_images']}" for r in run["per_repeat"])
            lines += ["",f"Номер повтора и бюджет выбранного максимума A-STDP в изображениях — {peaks}."]
    lines += ["","Для сравнения с таблицей 2 берётся точность STDP после одной эпохи и максимум A-STDP в каждом повторе. "
              "При равенстве максимумов указывается самый ранний бюджет. Для 400 нейронов авторы напечатали прирост 5,58 п.п. "
              "вычитание округлённых средних 78,68 и 73,08 даёт 5,60 п.п."]
    return "\n".join(lines)+"\n"


def replace_file(path, content):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8",dir=path.parent,delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try: os.replace(tmp,path)
    finally: tmp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Full MNIST 225/400 paired recovery report")
    parser.add_argument("--run-225",type=Path,required=True)
    parser.add_argument("--run-400",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--require-complete",action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.output.resolve() in (args.run_225.resolve(),args.run_400.resolve()):
            raise ValueError("choose a separate report output directory")
        runs = [snapshot(args.run_225,225),snapshot(args.run_400,400)]
        complete = all(r["status"]=="complete" for r in runs)
        report = {"format":"studio-mnist-full-report-1","status":"complete" if complete else "intermediate",
                  "source":PAPER,"runs":runs}
        args.output.mkdir(parents=True,exist_ok=True)
        from .curves import plot
        for run in runs:
            if run["completed_repeats"]:
                curves = {rule: [{"images": row["images"], "mean_percent": row[rule]["mean_percent"]}
                                 for row in run["equal_budget"]] for rule in ("stdp", "astdp")}
                n = run["outputs"]
                target = args.output / f"recovery-{n}.svg"
                with tempfile.TemporaryDirectory(dir=args.output) as temporary:
                    figure = Path(temporary) / target.name
                    plot(figure, curves, run["table2"]["normalized"]["mean_percent"],
                         f"Восстановление MNIST · {n} выходов · повторов {run['completed_repeats']}")
                    os.replace(figure, target)
        replace_file(args.output/"report.md",markdown(report))
        replace_file(args.output/"report.json",json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    except (OSError,ValueError,KeyError,TypeError) as exc:
        parser.exit(2,f"MNIST report: {exc}\n")
    print(f"{report['status']} · {runs[0]['completed_repeats']}/5 + {runs[1]['completed_repeats']}/5 · {args.output}")
    return 3 if args.require_complete and not complete else 0


if __name__ == "__main__":
    raise SystemExit(main())

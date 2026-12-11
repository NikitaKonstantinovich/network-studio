"""Read the MNIST runner's published results without touching its GPU or checkpoints."""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import zipfile

from digits import full_report

RULES = {"stdp": "STDP", "astdp": "A-STDP", "calcium": "Авторский астроцит"}
MEAN = "Точность восстановления · среднее"
DIFFERENCE = "Разность A-STDP − STDP"
POINT_FILE = re.compile(r"test_(stdp|astdp|calcium)_(\d+)_(\d+)\.npz")


def graph(points, units="%"):
    return ("Обучающих изображений после нормировки", units, points)


def repeat_graph(normalized, branches):
    zero = [(0, normalized)] if normalized is not None else []
    return graph([(RULES.get(name, name), zero + points) for name, points in branches.items() if points])


def rule_descriptions(config):
    design = config.get("network_design")
    eq = config.get("equation_models")
    if eq:
        from mnist_equations import KINDS
        lines = [" · ".join(f"{label} {eq[k]['id']}" for k,label in KINDS.items()),
                 "Численный метод — Эйлер, 1 мс · одни уравнения для обучения и оценки"]
        for k in ("astrocyte","synapse"):
            lines.extend(f"{o['name']} = {o['expr']}" for o in eq[k]["outputs"])
        if design:
            lines += [f"{RULES[r['role']]} · etaPre = {r['eta_pre']:g}, etaPost = {r['eta_post']:g}, p = {r['power']:g}"
                      for r in design["rules"]]
        return lines
    if not design:
        return []
    descriptions = []
    for r in design["rules"]:
        gain = f"(w/Q98)^{r['power']:g}" if r["power"] else "1"
        descriptions.append(f"{RULES[r['role']]} · {r['id']} на {r['projection']} · "
                            f"Δw(pre) = −{r['eta_pre']:g} × xpost · Δw(post) = {r['eta_post']:g} × xpre × {gain}")
    return descriptions


def completed(summary):
    base = summary["baseline_percent"]
    norm = summary["normalized"]["mean_percent"]
    lines = [f"Выходов {summary['config']['outputs']} · завершено повторов {len(summary['repeats'])}",
             f"Исходная точность {base:.2f}% · после повреждения {summary['faulty']['mean_percent']:.2f}% · после нормировки {norm:.2f}%"]
    lines.extend(rule_descriptions(summary["config"]))
    curves = {}
    points = {k: [(p["images"], p["mean_percent"]) for p in rows] for k, rows in summary["equal_budget"].items()}
    curves[MEAN] = repeat_graph(norm, points)
    stdp = dict(points["stdp"])
    dif = [(x, y-stdp[x]) for x, y in points["astdp"] if x in stdp]
    curves[DIFFERENCE] = graph([("A-STDP − STDP", [(0, 0.)] + dif)], "п.п.")
    for row in summary["repeats"]:
        branches = {k: [(p["images"], p["accuracy_percent"]) for p in ps] for k, ps in row["recovery"].items()}
        curves[f"Повтор {row['repeat']}"] = repeat_graph(row["normalized_percent"], branches)
    lines += ["", "На одинаковом бюджете дообучения", "Изображений     STDP, %     A-STDP, %     Разность, п.п."]
    for x, d in dif:
        lines.append(f"{x:>11}    {stdp[x]:>8.2f}     {stdp[x]+d:>8.2f}     {d:>+8.2f}")
    for k, title in (("stdp_one_epoch", "STDP после одной эпохи"), ("astdp_best_point", "Лучшее измерение A-STDP каждого повтора")):
        row = summary["table2_report"][k]
        lines.append(f"{title} · {full_report.pair(row['mean_percent'], row['sample_sd_percent'])}%")
    return curves, lines


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class LiveMeasurements:
    def __init__(self, directory, full):
        self.directory = directory
        self.train = 60000 if full else 20
        self.test = 10000 if full else 10
        self.scores = {}

    def score(self, file):
        if not file.is_file():
            return None
        stamp = file.stat()
        key = (stamp.st_mtime_ns, stamp.st_size)
        if file in self.scores and self.scores[file][0] == key:
            return self.scores[file][1]
        try:
            import numpy as np
        except ImportError:
            # Progress and completed repeats can still be displayed from JSON.
            return None
        with np.load(file, allow_pickle=False) as data:
            truth, predicted = data["truth"], data["predicted"]
        if truth.shape != (self.test,) or predicted.shape != truth.shape:
            raise ValueError(f"Неожиданная размерность тестовых ответов в {file.name}")
        value = float(100*np.mean(truth == predicted))
        self.scores[file] = (key, value)
        return value

    def snapshot(self):
        path = self.directory / "progress.json"
        progress = read_json(path) if path.is_file() else {}
        curves, lines = {}, []
        for epoch in (1, 2):
            acc = self.score(self.directory / f"test_epoch_{epoch}.npz")
            if acc is not None:
                lines.append(f"Исходная сеть · эпоха {epoch} · {acc:.2f}%")
        if not lines and (self.directory / "baseline.npz").is_file():
            acc = self.score(self.directory / "test_baseline.npz")
            if acc is not None:
                lines.append(f"Обученная базовая сеть · {acc:.2f}%")
        for folder in sorted(self.directory.glob("repeat_[0-9]*")):
            if not folder.is_dir() or not folder.name[7:].isdigit():
                continue
            title = f"Повтор {int(folder.name[7:])}"
            done = folder / "metrics.json"
            if done.is_file():
                row = read_json(done)
                points = {k: [(p["images"], p["accuracy_percent"]) for p in ps] for k, ps in row["recovery"].items()}
                curves[title] = repeat_graph(row["normalized_percent"], points)
                lines.append(f"{title} · завершён")
                continue
            damaged = self.score(folder / "test_damaged.npz")
            norm = self.score(folder / "test_normalized.npz")
            if damaged is not None:
                lines.append(f"{title} · после повреждения {damaged:.2f}%")
            if norm is not None:
                lines.append(f"{title} · после нормировки {norm:.2f}%")
            points = {}
            for file in folder.glob("test_*_*_*.npz"):
                match = POINT_FILE.fullmatch(file.name)
                if match:
                    rule, epoch, quarter = match.groups()
                    images = self.train * int(epoch) + self.train * (int(quarter)+1) // 4
                    value = self.score(file)
                    if value is not None:
                        points.setdefault(rule, []).append((images, value))
            if points:
                for rule, data in points.items():
                    data.sort()
                    x, y = data[-1]
                    lines.append(f"{title} · {RULES[rule]} · {x} изображений · {y:.2f}%")
                curves[title] = repeat_graph(norm, points)
        return progress, curves, lines


class ResultWatch:
    def __init__(self, updates):
        self.updates = updates
        self.event = None

    def stop(self):
        if self.event:
            self.event.set()
        self.event = None

    def start(self, cfg, directory):
        self.stop()
        event = self.event = threading.Event()
        measurements = LiveMeasurements(directory, cfg["preset"] == "full")

        def observe():
            previous = None
            while not event.is_set():
                try:
                    snapshot = measurements.snapshot()
                    if snapshot != previous:
                        self.updates.put(("mnist_live", (event, directory, *snapshot)))
                        previous = snapshot
                except (FileNotFoundError, PermissionError, json.JSONDecodeError, zipfile.BadZipFile, EOFError):
                    pass  # A producer may be publishing a file.
                except Exception as exc:
                    self.updates.put(("mnist_watch_error", (event, str(exc))))
                    return
                if event.wait(1):
                    return
        threading.Thread(target=observe, daemon=True).start()


def comparison(directories):
    configs = [read_json(p / "config.json") for p in directories]
    if {cfg.get("outputs") for cfg in configs} != {225, 400}:
        raise ValueError("Выберите две завершённые серии MNIST на 225 и 400 выходов.")
    runs = []
    for cfg, directory in sorted(zip(configs, directories), key=lambda x: x[0]["outputs"]):
        if not (directory / "summary.json").is_file():
            raise ValueError(f"Для сравнения нужен завершённый расчёт в {directory}")
        run = full_report.snapshot(directory, cfg["outputs"])
        run["rule_descriptions"] = rule_descriptions(cfg)
        runs.append(run)
    return runs

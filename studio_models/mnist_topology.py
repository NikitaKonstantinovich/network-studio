"""MNIST connectivity and snapshot inspector for the author-model editor."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk
from zipfile import BadZipFile


AUTO = "Последний сохранённый снимок"
RULES = {"stdp": "STDP", "astdp": "A-STDP", "calcium": "Кальциевая ОДУ"}
MASKED = "#b9c3cf"
ZERO = "#f4cc83"
POSITIVE = tuple(f"#{round(221 - 207*i/99):02x}{round(244 - 139*i/99):02x}{round(240 - 130*i/99):02x}" for i in range(100))


@dataclass(frozen=True)
class Snapshot:
    key: str
    label: str
    weights: Path
    mask: Path | None = None
    transform: str = ""
    stage: str = ""
    phase: int = 0


def phase_name(stage):
    match = re.fullmatch(r"baseline/epoch_(\d+)/training", stage)
    if match:
        return f"Обучение · эпоха {match[1]}"
    match = re.fullmatch(r"repeat_(\d+)/(stdp|astdp|calcium)/epoch_(\d+)/quarter_(\d+)", stage)
    if match:
        return f"Повтор {int(match[1])} · {RULES[match[2]]} · эпоха {match[3]}, четверть {match[4]}"
    return stage


def file_key(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size


class SnapshotReader:
    """One reader per run, used by a single loader. Cache one matrix and phase headers."""
    def __init__(self, directory):
        self.root = directory
        self.headers = {}
        self.last_key = self.last_matrix = None

    def sources(self, np):
        root = self.root
        items = []
        initial, baseline = root / "initial.npz", root / "baseline.npz"
        for key, label, file in (("initial", "Начальные веса", initial),
                                 ("baseline", "Обученная базовая сеть", baseline)):
            if file.is_file():
                items.append(Snapshot(key, label, file))
        for sub in sorted(root.glob("repeat_[0-9][0-9]*")):
            if not re.fullmatch(r"repeat_\d+", sub.name):
                continue
            mask = sub / "mask.npz"
            if not mask.is_file():
                continue
            prefix = f"Повтор {int(sub.name[7:])} · "
            if baseline.is_file():
                for kind, label in (("damaged", "после повреждения"), ("normalized", "после нормировки")):
                    items.append(Snapshot(f"{sub.name}/{kind}", prefix + label, baseline, mask, kind))
            for rule, name in RULES.items():
                file = sub / f"{rule}_final.npz"
                if file.is_file():
                    items.append(Snapshot(f"{sub.name}/{rule}_final", prefix + name + " · итог", file, mask))
        for file in sorted((root / ".mnist-state").glob("phase_*.npz")):
            if not re.fullmatch(r"phase_\d+", file.stem):
                continue
            signature = file_key(file)
            cached = self.headers.get(file)
            if not cached or cached[0] != signature:
                with np.load(file, allow_pickle=False) as archive:
                    meta = json.loads(archive["metadata"].item()) if "weights" in archive.files else None
                self.headers[file] = (signature, meta)
            else:
                meta = cached[1]
            if meta is None:
                continue
            stage, _, length, _ = meta["key"]
            rep = re.match(r"(repeat_\d+)/", stage)
            mask = root / rep[1] / "mask.npz" if rep else None
            phase = int(file.stem[6:])
            label = f"КТ {phase} · {phase_name(stage)}"
            items.append(Snapshot(file.stem, label, file, mask, stage=stage, phase=phase))
        return items

    def latest(self, items, progress):
        by_key = {s.key: s for s in items}
        fixed = [s for s in items if not s.phase]
        stage = str(progress.get("stage", ""))
        rep = re.match(r"(repeat_\d+)/", stage)
        if rep:
            if stage.endswith("/test_normalized") or stage.endswith("/test_damaged"):
                key = rep[1] + "/" + stage.rsplit("_", 1)[-1]
                if key in by_key:
                    return by_key[key]
            rule = re.match(r"repeat_\d+/(?:test_)?(stdp|astdp|calcium)(?:/|_)", stage)
            if rule:
                # A new recovery arm always starts from the same normalized damaged baseline.
                branch = f"{rep[1]}/{rule[1]}/"
                options = [s for s in items if s.stage.startswith(branch) and s.phase <= progress.get("phase", 0)]
                if options:
                    return options[-1]
                for key in (f"{rep[1]}/normalized", f"{rep[1]}/damaged"):
                    if key in by_key:
                        return by_key[key]
        if progress.get("status") != "complete":
            phases = [s for s in items if s.phase and (not progress.get("phase") or s.phase <= progress["phase"])]
            if phases:
                return phases[-1]
        return fixed[-1] if fixed else (items[-1] if items else None)

    def load(self, outputs, selected, progress):
        import numpy as np
        items = self.sources(np)
        if not progress:
            path = self.root / "progress.json"
            if path.is_file():
                progress = json.loads(path.read_text(encoding="utf-8-sig"))
            elif (self.root / "summary.json").is_file():
                progress = {"status": "complete"}
        chosen = next((s for s in items if s.key == selected), None) or self.latest(items, progress)
        if chosen is None:
            return items, None, None
        key = (outputs, chosen.key, file_key(chosen.weights), file_key(chosen.mask) if chosen.mask else None)
        if key == self.last_key:
            return items, chosen, self.last_matrix
        with np.load(chosen.weights, allow_pickle=False) as data:
            w = data["weights"]
            if w.shape != (784, outputs) or not np.issubdtype(w.dtype, np.floating) or not np.isfinite(w).all():
                raise ValueError(f"{chosen.weights.name}: ожидалась конечная матрица 784 × {outputs}")
            stamp = chosen.label
            if chosen.phase:
                meta = json.loads(data["metadata"].item())
                stamp += f" · {int(meta['position'])} / {int(meta['key'][2])} изображений этапа"
        if chosen.mask is None:
            alive = np.ones(w.shape, bool)
        else:
            with np.load(chosen.mask, allow_pickle=False) as data:
                alive = data["alive"]
            if alive.shape != w.shape or alive.dtype != np.bool_:
                raise ValueError("Размер или тип сохранённой маски не совпадает с матрицей весов.")
            if chosen.transform:
                w[~alive] = 0.
                if chosen.transform == "normalized":
                    if __package__:
                        from .digits.network import normalize
                    else:
                        from digits.network import normalize
                    normalize(w, alive)
            elif np.any(w[~alive] != 0.):
                raise ValueError("В сохранённой матрице ненулевой вес повреждённого контакта.")
        source = str(chosen.weights.relative_to(self.root))
        if chosen.mask:
            source += " + " + str(chosen.mask.relative_to(self.root))
        if chosen.transform == "normalized":
            source += " · применена нормировка протокола"
        elif chosen.transform == "damaged":
            source += " · применена маска"
        active = int(np.count_nonzero(alive))
        zero = int(np.count_nonzero(alive & (w == 0)))
        self.last_matrix = (w, alive, active, zero, stamp, source)
        self.last_key = key
        return items, chosen, self.last_matrix


class MnistTopology(ttk.Frame):
    """Call set_run(directory, progress) from the Tk thread; disk reads stay off that thread."""
    def __init__(self, parent):
        super().__init__(parent)
        self.outputs = 225
        self.directory = self.reader = self.matrix = None
        self.progress = {}
        self.items = []
        self.selected = None
        self.signature = self.requested = None
        self.generation = 0
        self.worker_active = self.destroyed = False
        self.queue = queue.Queue()
        self.timer = None
        self.photo = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)
        self.overview = tk.Canvas(self, height=59, bg="#f5f8fa", highlightthickness=0)
        self.overview.grid(row=0, column=0, sticky="ew")
        self.overview.bind("<Configure>", lambda _: self.draw_overview())
        bar = ttk.Frame(self)
        bar.grid(row=1, column=0, sticky="ew", pady=(6, 2))
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Снимок").grid(row=0, column=0, padx=(0, 7))
        self.stage = ttk.Combobox(bar, state="readonly", values=[AUTO])
        self.stage.grid(row=0, column=1, sticky="ew")
        self.stage.set(AUTO)
        self.stage.bind("<<ComboboxSelected>>", self.pick_stage)
        self.stamp = tk.StringVar()
        self.filename = tk.StringVar()
        ttk.Label(self, textvariable=self.stamp).grid(row=2, column=0, sticky="w")
        ttk.Label(self, textvariable=self.filename, foreground="#485b69").grid(row=3, column=0, sticky="w")
        body = ttk.Frame(self)
        body.grid(row=4, column=0, sticky="nsew", pady=(6, 0))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nw", padx=(0, 16))
        ttk.Label(left, text="Входные контакты · 28 × 28").pack(anchor="w")
        self.scale = 6
        self.map = tk.Canvas(left, width=28*self.scale, height=28*self.scale, background="#f1f3f5",
                             highlightthickness=1, highlightbackground="#a5b1bc", cursor="crosshair")
        self.map.pack(anchor="w", pady=3)
        self.map.bind("<Button-1>", self.pick_pixel)
        ttk.Label(left, text="Вес    0+  →  1").pack(anchor="w")
        ramp = tk.Canvas(left, width=28*self.scale, height=6, highlightthickness=0)
        ramp.pack(anchor="w")
        for i, color in enumerate(POSITIVE):
            ramp.create_rectangle(i*28*self.scale/100, 0, (i+1)*28*self.scale/100, 6, width=0, fill=color)
        legend = ttk.Frame(left)
        legend.pack(anchor="w", pady=(3, 0))
        for name, color in (("Вес 0", ZERO), ("Маска 0", MASKED)):
            swatch = tk.Canvas(legend, width=10, height=10, highlightthickness=0, background=color)
            swatch.pack(side="left", padx=(0, 3))
            ttk.Label(legend, text=name).pack(side="left", padx=(0, 7))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        selection = ttk.Frame(right)
        selection.grid(row=0, column=0, sticky="w")
        self.neuron = tk.StringVar(value="0")
        self.source = tk.StringVar(value="0")
        ttk.Label(selection, text="Выходной нейрон").pack(side="left")
        self.neuron_box = ttk.Spinbox(selection, from_=0, to=224, width=6, textvariable=self.neuron, command=self.draw_map)
        self.neuron_box.pack(side="left", padx=(4, 12))
        ttk.Label(selection, text="Вход").pack(side="left")
        self.source_box = ttk.Spinbox(selection, from_=0, to=783, width=6, textvariable=self.source, command=self.draw_map)
        self.source_box.pack(side="left", padx=(4, 6))
        for box in (self.source_box, self.neuron_box):
            box.bind("<Return>", lambda _: self.draw_map())
            box.bind("<FocusOut>", lambda _: self.draw_map())
        ttk.Button(selection, text="Показать", command=self.draw_map).pack(side="left")
        self.counts = tk.StringVar()
        self.inspect = tk.StringVar()
        ttk.Label(right, textvariable=self.counts, justify="left").grid(row=1, column=0, sticky="w", pady=(5, 0))
        ttk.Label(right, textvariable=self.inspect, justify="left").grid(row=2, column=0, sticky="w", pady=(4, 3))
        self.patch = ttk.Treeview(right, columns=("pixel", "weight", "alive"), show="headings", height=3)
        for key, title, size in (("pixel", "Вход рядом (x, y)", 120), ("weight", "Вес", 86), ("alive", "Состояние", 130)):
            self.patch.heading(key, text=title)
            self.patch.column(key, width=size, minwidth=55, stretch=True)
        self.patch.grid(row=3, column=0, sticky="nsew")
        right.rowconfigure(3, weight=1)
        scroll = ttk.Scrollbar(right, orient="vertical", command=self.patch.yview)
        scroll.grid(row=3, column=1, sticky="ns")
        self.patch.configure(yscrollcommand=scroll.set)
        self.bind("<Destroy>", self.on_destroy)
        self.design_info = ttk.Label(self, wraplength=850, justify="left")
        self.design_info.grid(row=5, column=0, sticky="w", pady=3)
        self.reset(225)

    def on_destroy(self, event):
        if event.widget is self:
            self.destroyed = True
            if self.timer is not None:
                self.after_cancel(self.timer)

    def reset(self, outputs, design=None, equations=None):
        self.design = design
        self.equations = equations
        self.overview.configure(height=119 if equations else 59)
        self.cell_name = equations["neuron"]["id"] if equations else "LIF"
        self.outputs = int(outputs)
        details = []
        if design:
            edges = [f"{p['id']} ({p['source']} → {p['target']})" for p in design["projections"]]
            branches = [f"{RULES[r['role']]} — {r['id']}" for r in design["rules"]]
            details.extend((" · ".join(edges), " · ".join(branches)))
        if equations:
            details.append(f"Входы → {equations['synapse']['id']} → {self.cell_name} · "
                           f"{outputs} астроцитов {equations['astrocyte']['id']} · gain → нейрон и его входные синапсы")
        if details:
            self.design_info.configure(text="\n".join(details))
            self.design_info.grid()
        else:
            self.design_info.grid_remove()
        self.neuron_box.configure(to=max(0, self.outputs-1))
        self.neuron.set("0")
        self.source.set("0")
        self.directory = self.reader = self.signature = self.requested = None
        self.progress = {}
        self.generation += 1
        self.clear_source()
        self.draw_overview()

    def clear_source(self):
        self.items = []
        self.selected = self.matrix = None
        self.stage.configure(values=[AUTO])
        self.stage.set(AUTO)
        self.stamp.set("Конфигурация сети · веса и маски появятся после сохранения снимка.")
        self.filename.set("")
        self.draw_map()

    def set_run(self, directory, progress=None):
        directory = Path(directory) if directory else None
        progress = progress or {}
        signature = (directory, progress.get("status"), progress.get("phase"), progress.get("stage"),
                     progress.get("checkpoint_image"))
        if self.signature == signature:
            return
        if directory != self.directory:
            self.clear_source()
            self.directory = directory
            self.reader = SnapshotReader(directory) if directory else None
        self.signature, self.progress = signature, dict(progress)
        self.generation += 1
        if self.winfo_ismapped():
            self.activate()

    def pick_stage(self, event=None):
        index = self.stage.current()
        self.selected = self.items[index-1].key if index > 0 else None
        self.generation += 1
        self.matrix = None
        self.draw_map()
        self.activate()

    def activate(self):
        if self.destroyed or self.worker_active or self.reader is None or self.requested == self.generation:
            return
        self.requested = self.generation
        generation, reader = self.generation, self.reader
        args = self.outputs, self.selected, self.progress
        self.worker_active = True
        if self.matrix is None:
            self.stamp.set("Чтение сохранённого снимка…")
            self.filename.set("")
        def load():
            try:
                payload = reader.load(*args)
            except ImportError as exc:
                payload = f"Для просмотра весов требуется NumPy в Python редактора. {exc}"
            except (OSError, ValueError, TypeError, KeyError, IndexError, BadZipFile) as exc:
                payload = f"Не удалось прочитать снимок: {exc}"
            self.queue.put((generation, payload))
        threading.Thread(target=load, daemon=True).start()
        self.timer = self.after(40, self.finish_load)

    def finish_load(self):
        self.timer = None
        if self.destroyed:
            return
        try:
            generation, payload = self.queue.get_nowait()
        except queue.Empty:
            self.timer = self.after(40, self.finish_load)
            return
        self.worker_active = False
        if generation != self.generation:
            if self.winfo_ismapped():
                self.activate()
            return
        if isinstance(payload, str):
            self.matrix = None
            self.stamp.set(payload)
            self.filename.set("")
        else:
            self.items, chosen, self.matrix = payload
            labels = [AUTO] + [item.label for item in self.items]
            self.stage.configure(values=labels)
            self.stage.set(chosen.label if self.selected and chosen else AUTO)
            if chosen is None:
                self.stamp.set("В этом каталоге ещё нет сохранённых весов.")
                self.filename.set("")
            else:
                self.stamp.set(self.matrix[4])
                self.filename.set(self.matrix[5])
        self.draw_map()

    def draw_overview(self):
        c, n = self.overview, self.outputs
        c.delete("all")
        width = max(570, c.winfo_width())
        if self.equations:
            self.draw_equations(width)
            return
        left, right = width*.14, width*.60
        labels = ("784 входа · 28 × 28", f"{n} нейронов LIF")
        if self.design:
            names = {p["kind"]:p["id"] for p in self.design["populations"]}
            short = lambda s: s if len(s) <= 16 else s[:15] + "…"
            labels = (f"{short(names['poisson_pixels'])} · 784", f"{short(names['adaptive_lif'])} · {n}")
        for x, label in zip((left, right), labels):
            c.create_rectangle(x-77, 14, x+77, 44, fill="#ffffff", outline="#93a6b0")
            c.create_text(x, 29, text=label)
        c.create_line(left+78, 29, right-80, 29, arrow="last", fill="#26726d", width=2)
        c.create_text((left+right)/2, 14, text=f"{784*n:,} возбуждающих".replace(",", " "), fill="#315c59")
        c.create_line(right+77, 29, right+90, 29, right+90, 51, right+28, 51, right+28, 45,
                      fill="#945c4b", width=2)
        c.create_line(right+23, 45, right+33, 45, fill="#945c4b", width=2)
        c.create_text(right+98, 29, anchor="w", text=f"{n*(n-1):,} тормозных\nбез самосвязей".replace(",", " "), fill="#765143")

    def draw_equations(self, width):
        c, eq, n = self.overview, self.equations, self.outputs
        pixel, contact, neuron, astro = (width*f for f in (.13,.45,.82,.63))
        half = min(96, width*.115)
        def node(x,y,name,detail,fill,outline):
            c.create_rectangle(x-half,y-19,x+half,y+19,fill=fill,outline=outline)
            c.create_text(x,y-7,text=name if len(name)<=16 else name[:15]+"…",fill="#233740")
            c.create_text(x,y+9,text=detail,fill="#445b64")
        def line(*points,color):
            c.create_line(*points,arrow="last",width=2,fill=color)
        line(pixel+half,25,contact-half,25,color="#377a80")
        line(contact+half,25,neuron-half,25,color="#377a80")
        c.create_text((contact+neuron)/2,14,text="current",fill="#315a63")
        line(neuron+10,45,neuron+10,89,astro+half,89,color="#796582")
        c.create_text(neuron+15,63,text="firing",anchor="w",fill="#655472")
        line(astro-half,89,contact,89,contact,45,color="#55784d")
        line(contact+20,45,contact+20,57,astro-29,57,astro-29,69,color="#377a80")
        c.create_text((contact+astro)/2,52,text="drive",fill="#315a63")
        line(astro,69,astro,56,neuron-20,56,neuron-20,45,color="#55784d")
        c.create_text(contact+5,73,text="gain",anchor="w",fill="#415e39")
        c.create_text(astro+8,55,text="gain",anchor="sw",fill="#415e39")
        node(pixel,25,"Пиксели MNIST","784 · 28 × 28","#fff","#97acb2")
        node(contact,25,eq["synapse"]["id"],f"{784*n:,} контактов".replace(","," "),"#fff","#97acb2")
        node(neuron,25,eq["neuron"]["id"],f"{n} нейронов","#eef4f7","#86a7b3")
        node(astro,89,eq["astrocyte"]["id"],f"{n} астроцитов","#eef5ed","#97ac8b")

    def pick_pixel(self, event):
        x = max(0, min(27, (event.x-1)//self.scale))
        y = max(0, min(27, (event.y-1)//self.scale))
        self.source.set(str(28*y+x))
        self.draw_map()

    def draw_map(self):
        c = self.map
        c.delete("all")
        self.photo = None
        self.patch.delete(*self.patch.get_children())
        try:
            j, p = int(self.neuron.get()), int(self.source.get())
            if not (0 <= j < self.outputs and 0 <= p < 784):
                raise ValueError()
        except ValueError:
            self.counts.set("")
            self.inspect.set(f"Допустимые индексы: нейрон 0…{self.outputs-1}, вход 0…783.")
            return
        lateral = f"{self.cell_name}[{j}] · {self.outputs-1} входящих и {self.outputs-1} исходящих тормозных связей, вес −120"
        if self.matrix is None:
            self.counts.set(lateral)
            self.inspect.set("Вес и состояние контакта доступны в снимке.")
            c.create_text(14*self.scale, 14*self.scale, text="Нет матрицы весов", fill="#526573")
            return
        weights, alive, active, zero, _, _ = self.matrix
        column, mask = weights[:, j], alive[:, j]
        selected_alive = int(mask.sum())
        self.counts.set(f"Вся сеть · маска 1: {active:,} · повреждено: {weights.size-active:,} · вес 0 при маске 1: {zero:,}\n"
                        f"Входы {self.cell_name}[{j}] · маска 1: {selected_alive} из 784 · вес 0 при маске 1: {int((mask & (column == 0)).sum())}\n"
                        f"{lateral}".replace(",", " "))
        x, y = p%28, p//28
        def state(idx):
            return "повреждён" if not mask[idx] else "нулевой вес" if column[idx] == 0 else "сохранён"
        self.inspect.set(f"Вход {p} ({x}, {y}) → {self.cell_name}[{j}] · w = {column[p]:.8g} · {state(p)}")
        for yy in range(max(0,y-1), min(28,y+2)):
            for xx in range(max(0,x-1), min(28,x+2)):
                idx = yy*28+xx
                self.patch.insert("", "end", values=(f"{idx} ({xx}, {yy})", f"{column[idx]:.8g}", state(idx)))
        colors = [MASKED if not flag else ZERO if value == 0 else POSITIVE[min(99, max(0, round(99*float(value))))]
                  for value, flag in zip(column, mask)]
        pic = tk.PhotoImage(master=self, width=28, height=28)
        pic.put(" ".join("{" + " ".join(colors[r:r+28]) + "}" for r in range(0, 784, 28)))
        self.photo = pic.zoom(self.scale)
        c.create_image(0, 0, anchor="nw", image=self.photo)
        k = self.scale
        c.create_rectangle(x*k, y*k, (x+1)*k-1, (y+1)*k-1, width=2, outline="#6b3296")

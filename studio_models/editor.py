"""Network Studio model editor. Simulation and compiler work run off the Tk thread."""
from __future__ import annotations

import argparse
import copy
import csv
import gc
import math
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from mnist_design import compile_design, populations as mnist_populations
from mnist_results import ResultWatch, comparison, completed
from mnist_topology import MnistTopology, phase_name
from app import HERE, FORMATS, ModelRun, Worker, interpreter, load, save, spawn, stop_tree
from mnist_controls import MnistControls, PRESETS as MNIST_PRESETS, open_preset as open_mnist_preset


class Editor:
    def __init__(self, root, path):
        self.root = root
        root.title("Network Studio · Авторские модели")
        root.geometry("970x740")
        self.updates = queue.Queue()
        self.result_watch = ResultWatch(self.updates)
        self.compare_busy = False
        self.last_result_parent = None
        self.job = self.process = self.worker = None
        self.stop_event = threading.Event()
        self.gate = threading.Condition()
        self.continuous = False
        self.permits = 0
        self.restore_state = None
        self.checkpoint_file = None
        self.fields = []
        self.closed = False
        self.status = tk.StringVar(value="Готово")
        self.device_name = tk.StringVar()
        self.device_ids = {}
        self.backend = tk.StringVar()
        self.population = tk.StringVar()
        self.typ = tk.StringVar()
        self.output = tk.StringVar()
        self.inputs = tk.StringVar()
        self.info = tk.StringVar()
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        self.edit_buttons = []
        for label, action in [("Свои уравнения MNIST…", self.edit_equations), ("Библиотека моделей…", self.open_library),
                              ("Собрать сеть MNIST…", self.build_mnist), ("Открыть…", self.open_dialog),
                              ("Сохранить как…", self.save_dialog),
                              ("JSON…", self.json_dialog), ("Наблюдения…", self.record_dialog), ("Проверить", self.validate)]:
            b = ttk.Button(bar, text=label, command=lambda f=action: self.guard(f))
            b.pack(side="left", padx=2)
            self.edit_buttons.append(b)
        presets = ttk.Menubutton(bar, text="Примеры")
        menu = tk.Menu(presets, tearoff=False)
        for label, file in [("Замкнутая сеть", "examples/closed_loop.json"), ("Лабиринт", "navigation/maze.json")]:
            menu.add_command(label=label, command=lambda f=file: self.guard(lambda: self.open(HERE/f)))
        for entry in MNIST_PRESETS:
            menu.add_command(label=entry[0], command=lambda item=entry: self.guard(lambda: open_mnist_preset(self, *item)))
        presets.configure(menu=menu)
        presets.pack(side="left")
        self.edit_buttons.append(presets)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=4)
        self.model = ttk.Frame(self.tabs, padding=10)
        self.graph = ttk.Frame(self.tabs, padding=8)
        self.graph_number=tk.StringVar(value="0")
        self.graph_text=tk.StringVar()
        self.results = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(self.model, text="Модель")
        self.tabs.add(self.graph, text="Контакты популяции")
        self.tabs.add(self.results, text="Результаты")
        self.mnist_topology = MnistTopology(self.graph)
        self.model_graph = ttk.Frame(self.graph)
        gbar=ttk.Frame(self.model_graph)
        gbar.pack(fill="x")
        ttk.Label(gbar,text="Индекс клетки или контакта").pack(side="left")
        ttk.Entry(gbar,textvariable=self.graph_number,width=10).pack(side="left",padx=6)
        ttk.Button(gbar,text="Показать",command=lambda:self.guard(self.show_fragment)).pack(side="left")
        ttk.Label(self.model_graph,textvariable=self.graph_text).pack(anchor="w",pady=5)
        self.neighbors=tk.Listbox(self.model_graph,font=("Consolas",10))
        self.neighbors.pack(fill="both",expand=True)
        self.tabs.bind("<<NotebookTabChanged>>",lambda _:self.guard(self.show_fragment) if self.tabs.select()==str(self.graph) else None)
        selector = ttk.Frame(self.model)
        selector.pack(fill="x")
        ttk.Label(selector, text="Популяция").pack(side="left")
        self.pop_box = ttk.Combobox(selector, textvariable=self.population, state="readonly", width=18)
        self.pop_box.pack(side="left", padx=6)
        self.pop_box.bind("<<ComboboxSelected>>", lambda _: self.guard(self.render_fields))
        ttk.Label(selector, text="Тип").pack(side="left")
        self.type_box = ttk.Combobox(selector, textvariable=self.typ, state="readonly", width=19)
        self.type_box.pack(side="left", padx=6)
        self.type_box.bind("<<ComboboxSelected>>", lambda _: self.guard(self.set_type))
        canvas = tk.Canvas(self.model, highlightthickness=0)
        scroll = ttk.Scrollbar(self.model, command=canvas.yview, orient="vertical")
        scroll.pack(side="right", fill="y")
        canvas.pack(fill="both", expand=True)
        self.form = ttk.Frame(canvas, padding=(1,8))
        win = canvas.create_window((0,0), window=self.form, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self.form.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.configure(yscrollcommand=scroll.set)
        self.form.columnconfigure(1, weight=1)
        result_bar = ttk.Frame(self.results)
        result_bar.pack(fill="x", pady=(0, 4))
        self.archive_button = ttk.Button(result_bar, text="Открыть результат MNIST…", command=lambda: self.guard(self.open_result))
        self.archive_button.pack(side="left", padx=(0, 4))
        self.edit_buttons.append(self.archive_button)
        self.compare_button = ttk.Button(result_bar, text="Сравнить с таблицей 2…", command=lambda: self.guard(self.compare_results))
        self.compare_button.pack(side="left")
        self.run_progress = tk.StringVar()
        ttk.Label(self.results, textvariable=self.run_progress, wraplength=850).pack(anchor="w")
        self.progress_bar = ttk.Progressbar(self.results, maximum=100)
        self.curves={}
        self.selected_curve=tk.StringVar()
        self.curve_box=ttk.Combobox(self.results,textvariable=self.selected_curve,state="readonly")
        self.curve_box.pack(fill="x")
        self.curve_box.bind("<<ComboboxSelected>>",lambda _:self.draw_curve())
        self.chart=tk.Canvas(self.results,height=170,background="#fbfcfd",highlightthickness=0)
        self.chart.pack(fill="x")
        self.chart.bind("<Configure>",lambda _:self.draw_curve())
        self.report = tk.Text(self.results, wrap="word", state="disabled",height=9)
        report_scroll=ttk.Scrollbar(self.results, command=self.report.yview)
        report_scroll.pack(side="right", fill="y")
        self.report.configure(yscrollcommand=report_scroll.set)
        self.report.pack(fill="both", expand=True)
        bottom = ttk.Frame(root, padding=8)
        bottom.pack(fill="x")
        bottom.columnconfigure(2, weight=1)
        ttk.Label(bottom,text="Исполнитель").grid(row=0,column=0,sticky="w")
        self.backend_box = ttk.Combobox(bottom,textvariable=self.backend,width=13,state="readonly")
        self.backend_box.grid(row=0,column=1,sticky="w",padx=4)
        self.device_box = ttk.Combobox(bottom,textvariable=self.device_name,state="readonly")
        self.device_box.grid(row=0,column=2,sticky="ew")
        ttk.Label(bottom,textvariable=self.info).grid(row=1,columnspan=4,sticky="w",pady=3)
        for row, (label,var,action) in enumerate([("Результат",self.output,self.choose_output),
                                                 ("Входы опыта",self.inputs,self.choose_inputs)],2):
            ttk.Label(bottom,text=label).grid(row=row,column=0,sticky="w")
            ttk.Entry(bottom,textvariable=var).grid(row=row,column=1,columnspan=2,sticky="ew")
            ttk.Button(bottom,text="Обзор…",command=action).grid(row=row,column=3)
        controls = ttk.Frame(bottom)
        controls.grid(row=4,columnspan=4,sticky="w",pady=4)
        self.buttons={}
        for label, action in [("Запуск / продолжить", lambda:self.begin(True)), ("Шаг", lambda:self.begin(False)),
                              ("Пауза", self.pause), ("Контрольная точка…", self.request_checkpoint), ("Остановить", self.stop)]:
            b=ttk.Button(controls,text=label,command=lambda f=action:self.guard(f))
            b.pack(side="left",padx=2)
            self.buttons[label]=b
        ttk.Label(bottom, textvariable=self.status, wraplength=880).grid(row=5,columnspan=4,sticky="w")
        self.open(path or HERE/"examples/closed_loop.json")
        self.root.after(50,self.poll)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self.discover, daemon=True).start()

    def guard(self, fn):
        try:
            return fn()
        except Exception as exc:
            self.status.set(str(exc))
            self.display(str(exc))

    def discover(self):
        w=None
        try:
            w=Worker()
            self.updates.put(("devices",w.request("devices")))
        except Exception as exc:
            self.updates.put(("notice",str(exc)))
        finally:
            if w:w.stop()

    def poll(self):
        while not self.updates.empty():
            kind,value=self.updates.get()
            if kind=="devices":
                self.device_ids={f"GPU {d['id']} · {d['name']} · {d['architecture']} · {d['memory_mib']} MiB":d['id'] for d in value["devices"]}
                names=list(self.device_ids)
                self.device_box["values"]=names
                if self.kind=="mnist":
                    self.mnist_controls.sync_devices()
                elif self.device_name.get() not in self.device_ids:
                    self.device_name.set(names[0] if names else "CUDA-устройства отсутствуют")
                if value.get("error"):
                    if not value.get("pygenn_version") and (HERE.parent/"runtime/python.exe").is_file():
                        self.status.set("Редактор и CPU готовы. Для вычислений на NVIDIA запустите setup-gpu.cmd из папки релиза.")
                    else:
                        self.status.set(value["error"])
            elif kind=="progress":
                self.status.set(value)
            elif kind=="notice":
                self.status.set(value)
            elif kind=="result":
                self.display(value)
            elif kind=="summary":
                summary,directory=value
                self.show_summary(summary,Path(directory))
            elif kind=="mnist_live":
                token, directory, progress, curves, lines = value
                if token is self.result_watch.event:
                    self.show_live(directory, progress, curves, lines)
            elif kind=="mnist_watch_error":
                token, error = value
                if token is self.result_watch.event:
                    self.run_progress.set("Ошибка чтения измерений · " + error)
            elif kind in ("comparison_ready", "comparison_failed"):
                self.compare_busy=False
                self.compare_button.state(["!disabled"])
                if kind=="comparison_ready":
                    from mnist_comparison import show
                    self.guard(lambda: show(self.root,value))
                    if not self.job:self.status.set("Сравнение двух серий готово.")
                else:
                    self.status.set(value)
                    messagebox.showerror("Сравнение MNIST",value,parent=self.root)
            elif kind=="finished":
                self.result_watch.stop()
                self.job=None
                self.lock(False)
                self.status.set(value)
        if not self.closed:self.root.after(50,self.poll)

    def draw_curve(self):
        c=self.chart
        c.delete("all")
        data=self.curves.get(self.selected_curve.get())
        if not data:return
        xlabel,ylabel,series=data
        points=[p for _,xy in series for p in xy]
        if not points:return
        xmin=min(x for x,y in points);xmax=max(x for x,y in points)
        ymin=min(y for x,y in points)
        ymax=max(y for x,y in points)
        if ylabel=="%":
            ymin=max(0,math.floor(ymin/5)*5-5)
            ymax=min(100,math.ceil(ymax/5)*5+5)
        if ymin==ymax:ymax=ymin+1
        if xmin==xmax:xmax=xmin+1
        left,top,right,bottom=62,22,max(100,c.winfo_width()-36),c.winfo_height()-30
        def pos(x,y):return left+(right-left)*(x-xmin)/(xmax-xmin),bottom-(bottom-top)*(y-ymin)/(ymax-ymin)
        c.create_line(left,top,left,bottom,right,bottom,fill="#546579")
        for i in range(3):
            v=ymin+(ymax-ymin)*i/2
            x,y=pos(xmin,v)
            c.create_text(x-5,y,text=f"{v:.3g}",anchor="e")
        c.create_text(left,bottom+4,text=f"{xmin:g}",anchor="nw")
        c.create_text(right,bottom+4,text=f"{xmax:g}",anchor="ne")
        c.create_text((right+left)/2,bottom+4,text=xlabel,anchor="n")
        c.create_text(left-5,4,text=ylabel,anchor="ne")
        colors=("#087b70","#bb6725","#634bb2","#1d6bb5")
        for idx,(label,xy) in enumerate(series):
            color=colors[idx%len(colors)]
            coords=[coord for point in xy for coord in pos(*point)]
            if len(coords)>=4:c.create_line(*coords,width=2,fill=color)
            if len(xy)<16:
                for x,y in xy:
                    px,py=pos(x,y);c.create_oval(px-3,py-3,px+3,py+3,fill=color,outline="")
            c.create_text(left+idx*180,4,text=label,fill=color,anchor="nw")

    def display(self, value, select=True):
        self.report.configure(state="normal")
        self.report.delete("1.0","end")
        self.report.insert("1.0",value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2))
        self.report.configure(state="disabled")
        if select:self.tabs.select(self.results)

    def set_curves(self, curves):
        selected = self.selected_curve.get()
        self.curves = curves
        self.curve_box["values"] = list(curves)
        self.selected_curve.set(selected if selected in curves else next(iter(curves), ""))
        self.draw_curve()

    def start_result_watch(self, cfg, directory):
        self.result_watch.start(cfg, directory)
        self.mnist_topology.set_run(directory)
        self.run_progress.set("Подготовка расчёта…")
        self.progress_bar.configure(value=0)
        self.progress_bar.pack(fill="x", before=self.curve_box, pady=(0, 4))
        self.set_curves({})
        self.display(str(directory), select=False)

    def show_live(self, directory, progress, curves, lines):
        total = progress.get("total_images", 0)
        done = progress.get("completed_images", 0)
        if total:
            pct = 100 * done / total
            stage = phase_name(progress.get("stage", "Завершено"))
            info = f"{pct:.2f}% · {done:,} / {total:,} предъявлений · {stage}".replace(",", " ")
            if "phase_images" in progress:
                info += f" · {progress['phase_image']} / {progress['phase_images']} на этапе"
            self.run_progress.set(info)
            self.progress_bar.configure(value=pct)
            if self.job:self.status.set(info)
        self.mnist_topology.set_run(directory, progress)
        if curves != self.curves:self.set_curves(curves)
        lines = lines or ["Первые значения точности появятся после проверки сети на тестовых изображениях."]
        self.display("\n".join([str(directory), *lines]), select=False)

    def open_result(self):
        path = filedialog.askdirectory(parent=self.root, title="Папка результата MNIST", initialdir=self.last_result_parent)
        if not path:return
        directory = Path(path)
        config = load(directory/"config.json")
        if config.get("format") != "studio-mnist-1":
            raise ValueError("Выберите папку опыта MNIST.")
        if not (directory/"summary.json").is_file():
            raise ValueError("Выберите папку завершённого опыта. Прерванный опыт можно продолжить на вкладке «Модель».")
        summary = load(directory/"summary.json")
        if summary.get("config") != config or "equal_budget" not in summary:
            raise ValueError("Сводка и настройки выбранного результата MNIST расходятся.")
        self.open(directory/"config.json")
        self.last_result_parent = directory.parent
        self.show_summary(summary,directory)
        self.status.set(f"Открыт завершённый опыт · {directory}")

    def compare_results(self):
        if self.compare_busy:return
        directories = []
        initial = self.last_result_parent
        for n in (225,400):
            path = filedialog.askdirectory(parent=self.root, title=f"Завершённый полный MNIST · папка для {n} выходов", initialdir=initial)
            if not path:return
            directories.append(Path(path))
            initial = Path(path).parent
        self.compare_busy=True
        self.compare_button.state(["disabled"])
        self.status.set("Проверка двух полных серий для сравнения с таблицей 2…")
        def compare():
            try:
                self.updates.put(("comparison_ready", comparison(directories)))
            except Exception as exc:
                self.updates.put(("comparison_failed", str(exc)))
        threading.Thread(target=compare, daemon=True).start()

    def show_summary(self, s, directory):
        self.curves={}
        lines=[str(directory)]
        if "metrics" in s:
            lines += [f"{s['mode']} · {s['source']} · {s['decision_windows']} окон"]
            with (directory/"trials.jsonl").open(encoding="utf-8") as f:
                first_pair=[json.loads(line) for _,line in zip(range(2),f)]
            if first_pair and all(r["trace"] for r in first_pair):
                for j,cell in enumerate(first_pair[0]["record_channels"]):
                    self.curves[f"Клетка {cell}"]=("Ход", "мс" if s["mode"]=="code-timer" else "Ca",
                        [("Обратная связь" if r["feedback"] else "Контроль",
                          [(i+1,values[j]) for i,values in enumerate(r["trace"])]) for r in first_pair])
            for walls,pair in s["metrics"].items():
                lines.append(f"Стены {walls}% · совместных успехов {pair['paired_successes']}")
                for key,label in (("off","Контроль"),("on","С обратной связью")):
                    r=pair[key]
                    lines.append(f"  {label}: {r['success']}/{r['trials']} успешно, {r['timeouts']} тайм-аутов, "
                                 f"медиана ходов {r['median_successful_steps']} (совместные {r['median_on_common_successes']})")
        elif "table2_report" in s:
            self.result_watch.stop()
            self.last_result_parent = directory.parent
            self.mnist_topology.set_run(directory, {"status": "complete"})
            self.run_progress.set("100% · расчёт завершён")
            self.progress_bar.configure(value=100)
            self.progress_bar.pack(fill="x", before=self.curve_box, pady=(0, 4))
            self.curves, rows = completed(s)
            lines += rows
        else:
            with (directory/"trace.csv").open(encoding="utf-8",newline="") as f:
                reader=csv.DictReader(f)
                names=reader.fieldnames[2:]
                stride=max(1,math.ceil(s["observations"]/800))
                xy={name:[] for name in names}
                for i,row in enumerate(reader):
                    if i%stride==0 or i+1==s["observations"]:
                        for name in names:xy[name].append((float(row["time_ms"]),float(row[name])))
                self.curves={name:("Время, мс","",[(name,pts)]) for name,pts in xy.items()}
            last=s["last"]
            lines += [f"{s['backend']} · {s['precision']} · {last.get('time_ms',0):g} мс · {s['observations']} отсчётов",
                      f"События: {last.get('events',{})}"]
            lines.extend(f"{k}   {v:.8g}" for k,v in last.get("samples",{}).items())
        self.curve_box["values"]=list(self.curves)
        self.selected_curve.set(next(iter(self.curves),""))
        self.display("\n".join(lines))
        self.root.after_idle(self.draw_curve)

    def clear_run_view(self):
        self.result_watch.stop()
        self.run_progress.set("")
        self.progress_bar.pack_forget()
        self.set_curves({})
        self.display("", select=False)

    def open_library(self):
        return self.edit_equations().open_library()

    def edit_equations(self):
        from equation_editor import EquationEditor
        existing = self.config.get("equation_models")
        def apply(spec):
            if existing == spec:
                return
            old = self.mnist_controls if self.kind=="mnist" else None
            cfg = copy.deepcopy(self.config) if old else load(HERE/"digits/full.json")
            cfg.update(equation_models=spec, calcium_control=False)
            cfg.pop("astro_model", None)
            if old:
                cfg["backend"] = self.backend.get()
            self.restore_state = None
            self.install(cfg)
            if old:
                # The experiment may still have blank fields when equations are attached.
                new = self.mnist_controls
                for key in old.values:
                    new.values[key].set(old.values[key].get())
                for key in ("baseline","data","download","interval"):
                    getattr(new,key).set(getattr(old,key).get())
                if old.dataset is not None:
                    new.dataset.set(old.dataset.get())
            self.inputs.set("")
            self.output.set("")
            self.path = Path("mnist-equations.nsmnist")
            self.root.title("Свои уравнения MNIST · Network Studio")
            self.status.set("Три модели подключены. Выберите набор данных, число выходов и папку результата.")
        sheet = EquationEditor(self.root,existing,apply)
        if self.kind=="model":
            # The current type's derivative fields may still be open in the main editor.
            memo = {}
            types = copy.deepcopy(self.config["types"],memo)
            for target,key,value,_ in self.fields:
                if key=="rhs" and id(target) in memo:
                    memo[id(target)][key] = value.get()
            sheet.source_project = {"format":"studio-author-1","types":types}
        elif existing is None and self.kind=="mnist":
            sheet.source_project = self.config
        return sheet

    def build_mnist(self, edit=False):
        from mnist_builder import open_builder
        equations = self.config.get("equation_models")
        edit = edit or bool(equations)
        existing = self.config.get("network_design") if edit else None

        def apply(design):
            _, cells = mnist_populations(design)
            size = cells["size"]
            compile_design({"network_design": design, "outputs": size})
            if edit:
                if design == existing:
                    return
                self.clear_run_view()
                self.config.update(network_design=design, outputs=size)
                self.mnist_controls.values["outputs"].set(str(size))
                if existing is None and equations:
                    self.mnist_controls.lock_output_size()
                self.mnist_controls.resume.set(False)
                self.mnist_topology.reset(size, design, self.config.get("equation_models"))
            else:
                self.restore_state = None
                config = {"format":"studio-mnist-1", "network_design":design, "outputs":size, "preset":"",
                          "backend":"genn", "bins":"", "peak_hz":"", "seed":"", "repeats":"",
                          "recovery_epochs":"", "baseline_selection":"", "calcium_control":False}
                self.install(config)
            self.inputs.set("")
            self.output.set("")
            self.path = Path(f"mnist-{size}.nsmnist" if equations else f"mnist-{size}.json")
            self.root.title(f"{cells['id']} · Network Studio")
            self.status.set("Схема применена. Укажите параметры опыта и нажмите «Сохранить как…».")
        return open_builder(self.root, copy.deepcopy(existing), apply, equations)

    def open(self,path):
        cfg=load(path)
        from app import version
        self.restore_state=None
        if cfg.get("format")=="studio-author-checkpoint-1":
            if cfg.get("application")!=version():
                raise ValueError("Контрольная точка сохранена в другой версии приложения.")
            self.restore_state=cfg["state"]
            cfg=cfg["config"]
        self.install(cfg)
        if self.restore_state:self.backend.set("reference")
        self.path=Path(path)
        self.inputs.set("")
        self.output.set("")
        self.root.title(f"{self.path.name} · Network Studio")
        self.status.set(str(self.path))

    def install(self,cfg):
        fmt=cfg.get("format")
        if fmt not in (*FORMATS, "studio-author-1"):
            raise ValueError("Требуется конфигурация авторской модели, лабиринта или MNIST.")
        if fmt=="studio-author-1" and not cfg.get("populations"):
            raise ValueError("populations: добавьте хотя бы одну популяцию.")
        if fmt == "studio-mnist-1":
            compile_design(cfg)
            from mnist_equations import check_config
            check_config(cfg)
        self.clear_run_view()
        self.config=cfg
        self.kind=FORMATS.get(fmt,"model")
        self.model_graph.pack_forget()
        self.mnist_topology.pack_forget()
        self.mnist_topology.reset(cfg.get("outputs", 225) if self.kind == "mnist" else 225, cfg.get("network_design"), cfg.get("equation_models"))
        if self.kind == "mnist":
            self.mnist_topology.pack(fill="both", expand=True)
        elif self.kind == "model":
            self.model_graph.pack(fill="both", expand=True)
        self.tabs.tab(self.graph, text="Топология MNIST" if self.kind == "mnist" else "Контакты популяции")
        self.graph_number.set("0")
        modes={"model":("reference","genn"),"maze":("cpu","cuda"),"mnist":("cpu","genn")}[self.kind]
        self.backend_box["values"]=modes
        self.backend.set(cfg.get("backend",modes[0]))
        pops=[p["id"] for p in cfg["populations"]] if self.kind=="model" else ["Астроциты" if self.kind=="maze" else "MNIST"]
        self.pop_box["values"]=pops
        self.population.set(pops[0])
        self.fields=[]
        self.render_fields(False)
        self.tabs.select(self.model)
        self.lock(False)

    def commit_fields(self):
        if self.restore_state is not None:return
        if self.kind=="mnist":self.mnist_controls.commit()
        changes=[]
        for target,key,var,convert in self.fields:
            try:value=convert(var.get())
            except ValueError:raise ValueError(f"{key}: неверное значение {var.get()!r}") from None
            changes.append((target,key,value))
        for target,key,value in changes:target[key]=value
        self.config["backend"]=self.backend.get()

    def field(self,label,target,key,convert=str,default=None):
        row=len(self.fields)
        ttk.Label(self.form,text=label).grid(row=row,column=0,sticky="w",padx=(0,8),pady=2)
        v=tk.StringVar(value=str(target.get(key,default)))
        e=ttk.Entry(self.form,textvariable=v)
        e.grid(row=row,column=1,sticky="ew",pady=2)
        self.fields.append((target,key,v,convert))

    def pop(self):
        return next(p for p in self.config["populations"] if p["id"]==self.population.get())

    def set_type(self):
        self.commit_fields()
        p=self.pop()
        p["type"]=self.typ.get()
        p["parameters"]={}
        self.render_fields(False)

    def render_fields(self,commit=True):
        if commit:
            self.commit_fields()
            if self.kind=="mnist":return
        for child in self.form.winfo_children():child.destroy()
        self.fields=[]
        c=self.config
        if self.kind=="model":
            pop=self.pop()
            typ=next(t for t in c["types"] if t["id"]==pop["type"])
            self.type_box["values"]=[t["id"] for t in c["types"] if t["kind"]==typ["kind"]]
            self.typ.set(typ["id"])
            self.field("Размер популяции",pop,"size",int)
            for s in typ["states"]:self.field(f"d({s['name']})/dt",s,"rhs")
            for p in typ.get("parameters",[]):
                self.field(f"{p['name']} [{p.get('unit','1')}]",pop.setdefault("parameters",{}),
                           p["name"],float,p["value"])
            self.field("Шаг, мс",c,"dt_ms",float)
            self.field("Длительность, мс",c,"duration_ms",float)
            self.field("Seed",c,"seed",int,1)
            self.info.set(f"{c.get('precision','float64')} · {c.get('method','euler')} · фиксированная сетка · checkpoint на CPU reference")
        else:
            self.type_box["values"]=[]
            self.typ.set(c.get("mode",self.kind))
            if self.kind=="maze":
                for k in ("rhs_ca","rhs_y"):self.field(k,c["astrocyte"],k)
                for k in ("tau","amplitude","threshold"):self.field(k,c["astrocyte"],k,float)
                for k in ("mode","protocol"):self.field(k,c,k)
                for k in ("seed","smoke_trials","smoke_steps"):self.field(k,c,k,int)
                self.info.set("FP64 · Эйлер, 1 мс · таблица STDP FP32 · парный опыт")
            else:
                self.mnist_controls=MnistControls(self)
                if "equation_models" in c:
                    self.info.set("Три авторские модели · FP64 · Эйлер, 1 мс · обучение и оценка на выбранном исполнителе")
                else:
                    self.info.set("FP64 · LIF и следы: экспоненциальный шаг 1 мс · STDP и A-STDP · парные маски")
        self.lock(False)

    def lock(self,yes):
        self.tabs.tab(self.graph, state="normal" if self.kind in ("model", "mnist") else "disabled")
        if self.kind=="mnist":self.mnist_controls.lock(yes)
        for b in self.edit_buttons:b.state(["disabled"] if yes else ["!disabled"])
        for b in (self.pop_box,self.type_box,self.backend_box,self.device_box):
            b.configure(state="disabled" if yes else "readonly")
        for w in self.form.winfo_children():
            if isinstance(w,ttk.Entry):w.state(["disabled"] if yes else ["!disabled"])
        self.buttons["Контрольная точка…"].state(["!disabled"] if self.kind=="model" else ["disabled"])
        for name in ("Шаг","Пауза"):
            self.buttons[name].state(["!disabled"] if self.kind=="model" else ["disabled"])

    def open_dialog(self):
        p=filedialog.askopenfilename(parent=self.root,filetypes=[("Проекты Network Studio",("*.nsmnist","*.json")),
                                                               ("Проект MNIST","*.nsmnist"),("Конфигурация","*.json")])
        if p:self.open(p)

    def save_dialog(self):
        self.commit_fields()
        if "equation_models" in self.config:
            p=filedialog.asksaveasfilename(parent=self.root,defaultextension=".nsmnist",
                    filetypes=[("Проект MNIST","*.nsmnist")],initialfile=self.path.with_suffix(".nsmnist").name)
        else:
            p=filedialog.asksaveasfilename(parent=self.root,defaultextension=".json",initialfile=self.path.name)
        if p:
            save(p,self.config)
            self.path=Path(p)
            self.status.set(f"Сохранено: {p}")

    def json_dialog(self):
        self.commit_fields()
        from json_editor import edit_json

        previous = self.config
        population = self.population.get()
        tab = self.tabs.select()

        def apply(candidate):
            try:
                self.install(candidate)
            except Exception:
                # A partially rendered population can fail after install()
                # has replaced self.config and cleared the editable fields.
                if self.config is candidate:
                    self.install(previous)
                    self.population.set(population)
                    self.render_fields(False)
                    self.tabs.select(tab)
                raise

        edit_json(self.root, self.config, apply)

    def show_fragment(self):
        if self.kind == "mnist":
            outputs = int(self.mnist_controls.values["outputs"].get())
            if outputs not in (225, 400):
                raise ValueError("MNIST поддерживает 225 или 400 выходных нейронов.")
            if outputs != self.mnist_topology.outputs:
                view = self.mnist_topology
                directory, progress = view.directory, view.progress
                view.reset(outputs, self.config.get("network_design"), self.config.get("equation_models"))
                if outputs == self.config["outputs"] and directory is not None:
                    view.set_run(directory, progress)
            self.mnist_topology.activate()
            return
        if self.kind!="model":return
        name=self.population.get()
        index=int(self.graph_number.get())
        if not 0<=index<self.pop()["size"]:raise ValueError("Индекс за пределами выбранной популяции.")
        self.neighbors.delete(0,"end")
        incoming=outgoing=shown=total=0
        for link in self.config.get("connections",[]):
            src,dst=link["from"],link["to"]
            total+=len(link["edges"])
            if name not in (src,dst):continue
            for a,b,gain in link["edges"]:
                leaves=src==name and a==index
                enters=dst==name and b==index
                incoming+=int(enters);outgoing+=int(leaves)
                if (leaves or enters) and shown<40:
                    self.neighbors.insert("end",f"{src}[{a}].{link['output']}  →  {dst}[{b}].{link['input']}    × {gain:g}")
                    shown+=1
        self.graph_text.set(f"{name}[{index}] · входящих {incoming}, исходящих {outgoing} · показано {shown}"
                            f" · во всей сети {total} контактов")

    def record_dialog(self):
        if self.kind=="mnist":
            self.tabs.select(self.results)
            return
        if self.kind!="model":
            self.json_dialog()
            return
        self.commit_fields()
        p=self.pop()
        typ=next(t for t in self.config["types"] if t["id"]==p["type"])
        variables=[s["name"] for s in typ["states"]]
        w=tk.Toplevel(self.root)
        w.title(f"Наблюдения · {p['id']} (0…{p['size']-1})")
        box=tk.Listbox(w,width=52)
        box.pack(fill="both",expand=True)
        channels=self.config.setdefault("record",[])
        def sync():
            box.delete(0,"end")
            for ch in channels:box.insert("end",f"{ch['population']}[{ch['index']}].{ch['variable']}")
        sync()
        v=tk.StringVar(value=variables[0]); idx=tk.IntVar(value=0)
        ttk.Combobox(w,textvariable=v,values=variables,state="readonly").pack(side="left")
        ttk.Spinbox(w,from_=0,to=p["size"]-1,width=6,textvariable=idx).pack(side="left")
        def add():
            i=idx.get()
            if not 0<=i<p["size"]:raise ValueError("Индекс за пределами популяции.")
            ch=dict(population=p["id"],index=i,variable=v.get())
            if ch not in channels:channels.append(ch)
            sync()
        def remove():
            for i in reversed(box.curselection()):channels.pop(i)
            sync()
        ttk.Button(w,text="Добавить",command=lambda:self.guard(add)).pack(side="left")
        ttk.Button(w,text="Убрать",command=remove).pack(side="left")
        w.transient(self.root)
        w.grab_set()

    def request_checkpoint(self):
        if not self.job or self.kind!="model" or self.backend.get()!="reference":
            raise ValueError("Сохранение состояния доступно во время расчёта уравнений на CPU reference.")
        self.pause()
        path=filedialog.asksaveasfilename(parent=self.root,defaultextension=".json",initialfile="checkpoint.json")
        if path:
            with self.gate:
                self.checkpoint_file=path
                self.gate.notify_all()

    def choose_output(self):
        p=filedialog.askdirectory(parent=self.root,title="Пустой каталог результата",mustexist=False)
        if p:self.output.set(p)

    def choose_inputs(self):
        if self.kind=="mnist":
            p=filedialog.askdirectory(parent=self.root,title="Предыдущий результат MNIST")
        else:p=filedialog.askopenfilename(parent=self.root,title="Сохранённые входы",filetypes=[("JSON","*.json")])
        if p:self.inputs.set(p)

    def validate(self):
        self.commit_fields()
        cfg=copy.deepcopy(self.config)
        out,inputs=(self.output.get(),self.inputs.get()) if self.kind=="mnist" else ("","")
        self.launch("validate",cfg,self.backend.get(),self.device_ids.get(self.device_name.get(),0),out,inputs)

    def begin(self,continuous):
        if self.job:
            if self.kind=="model":
                with self.gate:
                    self.continuous=continuous
                    self.permits+=int(not continuous)
                    self.gate.notify()
            return
        if self.restore_state is None:self.commit_fields()
        if not self.output.get():
            self.choose_output()
            if not self.output.get():return
        backend=self.backend.get()
        if backend in ("cuda","genn") and not self.device_ids:
            raise ValueError("Для выбранного исполнителя не обнаружено CUDA-устройство.")
        self.continuous=continuous
        self.permits=int(not continuous)
        self.launch("run",copy.deepcopy(self.config),backend,self.device_ids.get(self.device_name.get(),0),
                    self.output.get(),self.inputs.get())

    def launch(self,action,cfg,backend,device,out,inputs):
        extra_args=self.mnist_controls.arguments(action,out,inputs,device) if self.kind=="mnist" else ()
        if "network_design" in cfg or "equation_models" in cfg:
            # Finalize discarded Tk dialog variables on the UI thread before starting workers.
            gc.collect()
        self.stop_event.clear()
        self.status.set("Проверка модели…" if action=="validate" else "Подготовка расчёта…")
        self.job=threading.Thread(target=self.execute,args=(action,cfg,backend,device,out,inputs,extra_args),daemon=True)
        self.lock(True)
        if action=="run" and self.kind=="mnist":
            self.start_result_watch(cfg, Path(out))
        self.job.start()

    def execute(self,action,cfg,backend,device,out,inputs,extra_args=()):
        run=None
        try:
            if cfg["format"] in FORMATS:
                import tempfile
                with tempfile.TemporaryDirectory() as tmp:
                    current=Path(tmp)/"preset.json"
                    save(current,cfg)
                    cmd=[sys.executable,"-X","utf8",str(HERE/"app.py"),"--config",str(current),
                         "--backend",backend,"--device",str(device)]
                    if "--resume-run" in extra_args:
                        # Resume with the exact saved config, including its original device field.
                        cmd=[interpreter(),"-X","utf8",str(HERE/"mnist.py"),"--config",str(current)]
                    cmd.extend(extra_args)
                    if action=="validate":cmd+=["--validate"]
                    else:cmd+=["--output",out]
                    if inputs:cmd+=["--inputs",inputs]
                    self.process=spawn(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
                    if self.stop_event.is_set():stop_tree(self.process)
                    log,_=self.process.communicate()
                    if self.process.returncode:raise RuntimeError(log[-4000:] or "Расчёт остановлен.")
                    if action=="validate":self.updates.put(("result",log))
                    else:self.updates.put(("summary",(load(Path(out)/"summary.json"),out)))
            else:
                self.worker=Worker()
                if self.stop_event.is_set():return
                if action=="validate":
                    self.updates.put(("result",self.worker.request("validate",config=cfg,backend=backend,device=device)))
                else:
                    run=ModelRun(self.worker,cfg,backend,device,out,1,self.restore_state)
                    while not self.stop_event.is_set():
                        with self.gate:
                            self.gate.wait_for(lambda:self.continuous or self.permits or self.checkpoint_file or self.stop_event.is_set())
                            if self.stop_event.is_set():break
                            checkpoint_path=self.checkpoint_file
                            self.checkpoint_file=None
                            if not checkpoint_path and self.permits:self.permits-=1
                        if checkpoint_path:
                            run.checkpoint(checkpoint_path)
                            self.updates.put(("progress",f"Контрольная точка сохранена: {checkpoint_path}"))
                            continue
                        done=run.advance()
                        if done or run.last["step"]%25==0 or not self.continuous:
                            self.updates.put(("progress",f"{run.last['time_ms']:.5g} / {cfg['duration_ms']} мс · {run.last['samples']}"))
                        if done:break
                    run.finish("stopped" if self.stop_event.is_set() else "complete")
                    self.updates.put(("summary",(load(Path(out)/"summary.json"),out)))
            msg="Проверка пройдена." if action=="validate" else f"Результат сохранён в {out}"
        except Exception as exc:
            if run:run.finish("stopped" if self.stop_event.is_set() else "error")
            msg="Расчёт остановлен." if self.stop_event.is_set() else str(exc)
            self.updates.put(("result",msg))
        finally:
            if self.worker:self.worker.stop()
            self.worker=self.process=None
            self.updates.put(("finished",locals().get("msg","Расчёт остановлен.")))

    def pause(self):
        with self.gate:self.continuous=False;self.permits=0
        self.status.set("Пауза после текущего шага. Состояние сохраняется в процессе расчёта.")

    def stop(self):
        self.stop_event.set()
        with self.gate:self.gate.notify_all()
        p=self.process or (self.worker and self.worker.process)
        if p:stop_tree(p)

    def close(self):
        self.closed=True
        self.result_watch.stop()
        self.stop()
        self.root.destroy()


def start(args):
    p=argparse.ArgumentParser()
    p.add_argument("--config",type=Path)
    p.add_argument("--verify",type=Path)
    p.add_argument("--equations",action="store_true")
    p.add_argument("--library",action="store_true")
    opts=p.parse_args(args)
    root=tk.Tk()
    editor=Editor(root,opts.config)
    if opts.library:
        root.after_idle(lambda:editor.guard(editor.open_library))
    elif opts.equations:
        root.after_idle(editor.edit_equations)
    if opts.verify:
        from verify_editor import verify
        try:
            verify(editor,opts.verify)
        except Exception:
            import traceback
            opts.verify.mkdir(parents=True,exist_ok=True)
            (opts.verify/"author-error.txt").write_text(traceback.format_exc(),encoding="utf-8")
            raise
        finally:
            editor.close()
    else:
        root.mainloop()
    return 0

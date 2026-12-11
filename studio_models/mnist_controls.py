"""Tk form and runtime options for the paired MNIST experiment."""
from __future__ import annotations

import copy
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from app import HERE, load


PRESETS = (
    ("MNIST · короткий опыт", "smoke.json", 225),
    ("MNIST · полный, 225 нейронов", "full.json", 225),
    ("MNIST · полный, 400 нейронов", "full.json", 400),
    ("MNIST · короткий с авторским астроцитом", "calcium.json", 225),
)
DATASETS = {"Полный MNIST": "full", "Короткий MNIST": "smoke"}
BASELINE = {"После второй эпохи": "last_epoch", "Лучшая из двух эпох по тесту": "best_epoch_end"}
ARCHIVES = ("train-images-idx3-ubyte.gz", "train-labels-idx1-ubyte.gz",
            "t10k-images-idx3-ubyte.gz", "t10k-labels-idx1-ubyte.gz")


def open_preset(editor, label, file, outputs):
    editor.open(HERE / "digits" / file)
    editor.mnist_controls.values["outputs"].set(str(outputs))
    editor.config["outputs"] = outputs
    editor.root.title(f"{label} · Network Studio")
    editor.status.set(label)


def default_data_dir():
    override = os.environ.get("NETWORK_STUDIO_MNIST_DATA")
    if override:
        return Path(override)
    root = next((p for p in HERE.parents if (p / "CMakeLists.txt").is_file() and
                 (p / "studio_models/mnist.py").is_file()), HERE.parent)
    return root / "build/mnist-data"


class MnistControls:
    def __init__(self, editor):
        self.editor = editor
        self.cfg = editor.config
        self.root = editor.root
        self.requested_device = self.cfg.get("device")
        self.sync_devices()
        full = self.cfg["preset"] == "full"
        self.data = tk.StringVar(self.root, value=str(default_data_dir()) if full else "")
        self.download = tk.BooleanVar(self.root)
        self.resume = tk.BooleanVar(self.root)
        self.interval = tk.StringVar(self.root, value="128")
        self.calcium = tk.BooleanVar(self.root, value=self.cfg.get("calcium_control", False))
        self.astro = copy.deepcopy(self.cfg.get("astro_model"))
        self.values = {}
        self.astro_fields = []
        self.widgets = []
        self.frame = ttk.Frame(editor.form)
        self.frame.grid(row=0, column=0, columnspan=2, sticky="new")
        self.frame.columnconfigure(0, weight=1)
        authored = "network_design" in self.cfg
        equations = self.cfg.get("equation_models")
        title = "Параметры опыта" if authored or equations else ("Полный MNIST · 60 000 обучающих и 10 000 тестовых изображений" if full else "Короткий MNIST · 20 обучающих и 10 тестовых изображений")
        protocol = ttk.LabelFrame(self.frame, text=title, padding=(9, 5))
        protocol.grid(row=0, column=0, sticky="ew")
        protocol.columnconfigure(1, weight=1)
        protocol.columnconfigure(3, weight=1)
        fields = (
            ("Выходные нейроны", "outputs", ("225", "400")),
            ("Повторы повреждения", "repeats", None),
            ("Длительность изображения, мс", "bins", None),
            ("Эпохи восстановления", "recovery_epochs", None),
            ("Пиковая частота входов, Гц", "peak_hz", None),
            ("Seed генератора", "seed", None),
        )
        self.dataset = None
        if authored or equations:
            self.dataset = tk.StringVar(self.root, value=next((k for k,v in DATASETS.items() if v==self.cfg["preset"]), ""))
            picker = self.entry(protocol, 0, 0, "Набор данных", self.dataset, tuple(DATASETS))
            picker.bind("<<ComboboxSelected>>", self.pick_dataset)
            edit = ttk.Button(protocol, text="Изменить схему…" if authored else "Задать схему вручную…",
                              command=lambda: editor.guard(lambda: editor.build_mnist(edit=True)))
            edit.grid(row=0, column=2, columnspan=2, sticky="w", padx=5)
            self.widgets.append(edit)
            self.edit_design = edit
        offset = int(bool(authored or equations))
        for i, (label, key, choices) in enumerate(fields):
            var = tk.StringVar(self.root, value=self.cfg[key])
            self.values[key] = var
            row, col = offset + i // 2, 2 * (i % 2)
            if authored and key == "outputs":
                ttk.Label(protocol, text="Выходные нейроны (по схеме)").grid(row=row, column=col, sticky="w")
                ttk.Label(protocol, textvariable=var).grid(row=row, column=col+1, sticky="w")
            else:
                field = self.entry(protocol, row, col, label, var, choices)
                if key == "outputs":
                    self.output_picker = field
        base = self.cfg.get("baseline_selection", "last_epoch")
        self.baseline = tk.StringVar(self.root, value=next((k for k, v in BASELINE.items() if v == base), base))
        self.entry(protocol, offset+3, 0, "Базовая сеть", self.baseline, tuple(BASELINE))
        check = ttk.Checkbutton(protocol, text="Третий вариант с авторским астроцитом",
                                variable=self.calcium, command=self.toggle_astro)
        if equations:
            check.destroy()
            names = "   ·   ".join(equations[k]["id"] for k in ("neuron","astrocyte","synapse"))
            ttk.Label(protocol,text="Подключены модели",font=("Segoe UI",9,"bold")).grid(row=offset+4,column=0,sticky="w")
            ttk.Label(protocol,text=names,wraplength=430).grid(row=offset+4,column=1,columnspan=3,sticky="w")
            btn = ttk.Button(protocol,text="Изменить уравнения…",command=lambda:editor.guard(editor.edit_equations))
            btn.grid(row=offset+3,column=2,columnspan=2,sticky="w",padx=5)
            self.widgets.append(btn)
        else:
            check.grid(row=offset+3, column=2, columnspan=2, sticky="w", padx=5)
            self.widgets.append(check)
        self.astro_frame = ttk.LabelFrame(self.frame, text="Обратная связь астроцита", padding=(9, 4))
        self.astro_frame.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        self.astro_frame.columnconfigure(1, weight=1)
        self.toggle_astro()
        files = ttk.LabelFrame(self.frame, text="Данные и контрольные точки", padding=(9, 4))
        files.grid(row=2, column=0, sticky="ew", pady=5)
        files.columnconfigure(1, weight=1)
        self.entry(files, 0, 0, "Папка архивов MNIST (.gz)", self.data)
        browse = ttk.Button(files, text="Обзор…", command=self.choose_data)
        browse.grid(row=0, column=2, padx=4)
        self.widgets.append(browse)
        dl = ttk.Checkbutton(files, text="Скачать недостающие архивы MNIST при запуске", variable=self.download)
        dl.grid(row=1, column=1, columnspan=2, sticky="w")
        self.widgets.append(dl)
        self.entry(files, 2, 0, "Контрольная точка каждые N изображений", self.interval)
        actions = ttk.Frame(files)
        actions.grid(row=3, column=0, columnspan=3, sticky="w", pady=3)
        for label, fn in (("Взять входы завершённого опыта…", lambda: self.open_run(False)),
                          ("Открыть прерванный опыт…", lambda: self.open_run(True))):
            b = ttk.Button(actions, text=label, command=lambda f=fn: editor.guard(f))
            b.pack(side="left", padx=(0, 5))
            self.widgets.append(b)
        cont = ttk.Checkbutton(files, text="Продолжить из контрольной точки в папке результата", variable=self.resume)
        cont.grid(row=4, column=0, columnspan=3, sticky="w")
        self.widgets.append(cont)

    def lock_output_size(self):
        self.edit_design.configure(text="Изменить схему…")
        self.output_picker.state(["disabled"])
        self.widgets.remove(self.output_picker)

    def sync_devices(self):
        """Apply the config's device once, even if discovery finishes after open()."""
        devices = self.editor.device_ids
        if not devices:
            self.editor.device_name.set("CUDA-устройства отсутствуют")
            return
        current = self.editor.device_name.get()
        if self.requested_device is not None:
            current = next((name for name, index in devices.items() if index == self.requested_device), "")
            self.requested_device = None
        self.editor.device_name.set(current if current in devices else next(iter(devices)))

    def entry(self, parent, row, column, label, var, choices=None):
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w", padx=(0, 5), pady=2)
        if choices:
            box = ttk.Combobox(parent, textvariable=var, values=choices, state="readonly", width=16)
        else:
            box = ttk.Entry(parent, textvariable=var, width=16)
        box.grid(row=row, column=column+1, sticky="ew", padx=(0, 7), pady=2)
        self.widgets.append(box)
        return box

    def pick_dataset(self, event=None):
        if DATASETS.get(self.dataset.get()) == "full" and not self.data.get():
            self.data.set(str(default_data_dir()))

    def build_astro(self):
        for state in self.astro["states"]:
            unit = state.get("unit", "1")
            self.astro_field(state, "rhs", f"d({state['name']})/dt", str)
            self.astro_field(state, "initial", f"{state['name']} при t=0 [{unit}]", float, 0)
        for p in self.astro.get("parameters", []):
            self.astro_field(p, "value", f"{p['name']} [{p.get('unit','1')}]", float)
        for output in self.astro["outputs"]:
            self.astro_field(output, "expr", f"Выход {output['name']}", str)

    def astro_field(self, obj, key, label, convert, default=None):
        var = tk.StringVar(self.root, value=obj.get(key, default))
        self.entry(self.astro_frame, len(self.astro_fields), 0, label, var)
        self.astro_fields.append((obj, key, var, convert, label))

    def toggle_astro(self):
        if self.calcium.get():
            if not self.astro_fields:
                if self.astro is None:
                    self.astro = load(HERE / "digits/calcium.json")["astro_model"]
                self.build_astro()
            self.astro_frame.grid()
        else:
            self.astro_frame.grid_remove()

    def lock(self, locked):
        for w in self.widgets:
            w.state(["disabled"] if locked else ["!disabled"])

    def choose_data(self):
        path = filedialog.askdirectory(parent=self.root, title="Папка для четырёх архивов MNIST",
                                       initialdir=self.data.get() or None, mustexist=False)
        if path:
            self.data.set(path)

    def open_run(self, resume):
        path = filedialog.askdirectory(parent=self.root, title="Каталог прерванного опыта" if resume else "Каталог завершённого опыта")
        if not path:
            return
        path = Path(path)
        evidence = path / (".mnist-state/identity.json" if resume else "summary.json")
        if not evidence.is_file() or not (path / "inputs.npz").is_file():
            raise ValueError(f"В выбранной папке отсутствуют сохранённые данные опыта MNIST: {path}")
        config = load(path / "config.json")
        if config.get("format") != "studio-mnist-1":
            raise ValueError("Выберите папку результата MNIST.")
        if resume and (path / "summary.json").is_file():
            raise ValueError("Этот опыт завершён. Для нового запуска выберите «Взять входы завершённого опыта…».")
        if not resume and "equation_models" in self.cfg:
            from mnist_equations import replay_differences
            self.editor.commit_fields()
            differences = replay_differences(self.cfg, config)
            if differences:
                raise ValueError("Для повтора входов согласуйте с исходным опытом поля «" + "», «".join(differences) + "».")
            self.resume.set(False)
            self.editor.inputs.set(str(path))
            self.editor.output.set("")
            self.editor.clear_run_view()
            self.editor.mnist_topology.reset(self.cfg["outputs"],self.cfg.get("network_design"),self.cfg["equation_models"])
            self.editor.status.set("Выбраны расписание входов и маски для ваших уравнений. Укажите новую папку результата.")
            return
        replay_source = load(evidence).get("replay_directory") if resume else None
        data_dir = self.data.get()
        self.editor.open(path / "config.json")
        controls = self.editor.mnist_controls
        if data_dir:
            controls.data.set(data_dir)
        controls.resume.set(resume)
        if resume:
            self.editor.output.set(str(path))
            self.editor.inputs.set(replay_source or "")
        else:
            self.editor.inputs.set(str(path))
        self.editor.status.set(f"Выбран каталог {'продолжения' if resume else 'сохранённых входов'}: {path}")
        if replay_source and not (Path(replay_source) / "summary.json").is_file():
            self.editor.status.set(f"Для продолжения восстановите исходную папку входов завершённого опыта: {replay_source}")

    def commit(self):
        labels = {"outputs":"Выходные нейроны", "bins":"Длительность изображения", "seed":"Seed генератора",
                  "repeats":"Повторы повреждения", "recovery_epochs":"Эпохи восстановления", "peak_hz":"Пиковая частота входов"}
        updates = {}
        if self.dataset is not None:
            preset = DATASETS.get(self.dataset.get())
            if not preset:
                raise ValueError("Выберите набор данных MNIST.")
            updates["preset"] = preset
        for key, var in self.values.items():
            try:
                value = float(var.get().replace(",", ".")) if key == "peak_hz" else int(var.get())
            except ValueError:
                raise ValueError(f"{labels[key]} — введите число.") from None
            if key == "outputs" and value not in (225, 400):
                raise ValueError("Выходные нейроны — выберите 225 или 400.")
            if key == "peak_hz" and not 0 < value <= 1000:
                raise ValueError("Пиковая частота входов должна быть больше 0 и не выше 1000 Гц.")
            if key not in ("outputs", "peak_hz") and value < (0 if key == "seed" else 1):
                raise ValueError(f"{labels[key]} — недопустимое значение.")
            updates[key] = value
        base = BASELINE.get(self.baseline.get())
        if base is None:
            raise ValueError("Выберите способ определения базовой сети.")
        if base != "last_epoch" or "baseline_selection" in self.cfg:
            updates["baseline_selection"] = base
        updates["calcium_control"] = self.calcium.get()
        if self.calcium.get():
            staged = []
            for obj, key, var, convert, label in self.astro_fields:
                try:
                    value = convert(var.get().replace(",", ".")) if convert is float else var.get()
                except ValueError:
                    raise ValueError(f"{label} — введите число.") from None
                if convert is float and not math.isfinite(value):
                    raise ValueError(f"{label} — введите конечное число.")
                staged.append((obj, key, value))
            for obj, key, value in staged:
                if obj.get(key, 0 if key == "initial" else None) != value:
                    obj[key] = value
            updates["astro_model"] = self.astro
        if self.editor.backend.get() == "genn" and not self.resume.get():
            selected_device = self.editor.device_ids.get(self.editor.device_name.get())
            if selected_device is not None and (selected_device != 0 or "device" in self.cfg):
                updates["device"] = selected_device
        for key, value in updates.items():
            if key not in self.cfg or self.cfg[key] != value:
                self.cfg[key] = value

    def arguments(self, action, out, inputs, device):
        try:
            interval = int(self.interval.get())
        except ValueError:
            interval = 0
        if interval < 1:
            raise ValueError("Интервал контрольных точек — целое число от 1.")
        args = ["--checkpoint-every", str(interval)]
        selected = self.data.get().strip()
        if selected:
            args += ["--data", selected]
        if self.download.get():
            args.append("--download")
        if (selected or self.cfg["preset"] == "full") and not self.download.get():
            folder = Path(selected) if selected else default_data_dir()
            missing = [name for name in ARCHIVES if not (folder / name).is_file()]
            if missing:
                raise ValueError("Укажите папку архивов MNIST или включите загрузку. Отсутствуют: " + ", ".join(missing))
        dst = Path(out)
        if action == "run" and not self.resume.get() and dst.exists():
            if not dst.is_dir() or any(p.name != ".mnist.lock" for p in dst.iterdir()):
                raise ValueError(f"Для нового расчёта выберите пустую папку результата: {dst}")
        if self.resume.get():
            manifest = dst / ".mnist-state/identity.json"
            if not manifest.is_file() or (dst / "summary.json").is_file():
                raise ValueError("Выберите прерванный расчёт кнопкой «Открыть прерванный опыт…».")
            stored = load(dst / "config.json")
            if self.cfg != stored or (self.cfg["backend"] == "genn" and device != stored.get("device", 0)):
                raise ValueError("Для продолжения нужны сохранённые настройки и исходное устройство. Откройте прерванный опыт заново.")
            source = load(manifest).get("replay_directory")
            if source:
                expected = Path(source).resolve()
                if inputs and Path(inputs).resolve() != expected:
                    raise ValueError(f"В поле «Входы опыта» укажите исходную папку завершённого опыта: {expected}")
                if not inputs:
                    inputs = str(expected)
                    self.editor.inputs.set(inputs)
                    args.extend(("--inputs", inputs))
            elif inputs:
                raise ValueError("У этого расчёта входы созданы по seed. Для продолжения очистите поле «Входы опыта».")
            if action == "run":
                args.append("--resume-run")
        if inputs:
            source = Path(inputs)
            masks = (source / f"repeat_{n:02d}/mask.npz" for n in range(1, self.cfg["repeats"] + 1))
            if not (source / "summary.json").is_file() or not (source / "inputs.npz").is_file() or not all(p.is_file() for p in masks):
                raise ValueError(f"В поле «Входы опыта» укажите исходную папку завершённого опыта с расписанием и масками: {source}")
        return tuple(args)

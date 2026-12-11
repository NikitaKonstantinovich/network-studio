"""Interactive authoring of MNIST populations, projections and event-based plasticity."""
from __future__ import annotations

import copy
import math
import tkinter as tk
from tkinter import messagebox, ttk


POPULATIONS = {"poisson_pixels": "Пуассоновские пиксели", "adaptive_lif": "Адаптивные LIF"}
PROJECTIONS = {"plastic_excitation": "Пластическое возбуждение", "lateral_inhibition": "Боковое торможение"}
PATTERNS = {"all_to_all": "Все со всеми", "all_except_self": "Все, кроме самосвязей"}
ROLES = {"stdp": "STDP", "astdp": "A-STDP"}
FACTORS = ("Единица", "Степень отношения w / Q98")
GROUPS = {"populations": "Популяция", "projections": "Проекция", "rules": "Правило"}


def count_edges(projection, sizes):
    a, b = projection["source"], projection["target"]
    if a not in sizes or b not in sizes:
        return 0
    return sizes[a] * sizes[b] - (sizes[a] if a == b and projection["pattern"] == "all_except_self" else 0)


def number(value):
    return f"{value:,}".replace(",", " ")


def rule_formula(rule):
    factor = "" if rule["power"] == 0 else f" · (w / Q98)^{rule['power']:g}"
    return f"Δw_pre = −{rule['eta_pre']:g} · xpost     Δw_post = {rule['eta_post']:g} · xpre{factor}"


class ElementDialog(tk.Toplevel):
    def __init__(self, builder, group, index):
        super().__init__(builder)
        self.builder, self.group, self.index = builder, group, index
        self.title(GROUPS[group])
        self.transient(builder)
        self.resizable(True, False)
        self.columnconfigure(0, weight=1)
        self.form = ttk.Frame(self, padding=(14, 12))
        self.form.grid(sticky="nsew")
        self.form.columnconfigure(1, weight=1)
        self.vars, self.boxes = {}, {}
        self.item = builder.design[group][index] if index is not None else {}
        self.error = tk.StringVar(self)
        self.field("id", "Имя")
        if group == "populations":
            self.choice("kind", "Тип популяции", builder.population_labels)
            self.field("size", "Размер", choices=())
            self.boxes["kind"].bind("<<ComboboxSelected>>", self.sizes)
            self.sizes()
        elif group == "projections":
            populations = [x["id"] for x in builder.design["populations"]]
            self.choice("kind", "Тип проекции", PROJECTIONS)
            self.field("source", "Источник", choices=populations)
            self.field("target", "Приёмник", choices=populations)
            self.choice("pattern", "Схема связей", PATTERNS)
        else:
            projections = [x["id"] for x in builder.design["projections"] if x["kind"] == "plastic_excitation"]
            self.choice("role", "Ветвь", ROLES)
            self.field("projection", "Проекция", choices=projections)
            self.field("eta_pre", "ηpre · депрессия")
            self.field("eta_post", "ηpost · потенциация")
            current = self.item.get("power")
            self.field("factor", "Множитель LTP", choices=FACTORS,
                       value=("" if current is None else FACTORS[int(current != 0)]))
            self.field("power", "Показатель p", value=("" if not current else str(current)))
            self.formula = tk.StringVar(self)
            ttk.Label(self.form, textvariable=self.formula, justify="left").grid(
                row=self.form.grid_size()[1], column=0, columnspan=2, sticky="w", pady=(6, 0))
            self.boxes["factor"].bind("<<ComboboxSelected>>", self.show_formula)
            self.show_formula()
        ttk.Label(self.form, textvariable=self.error, foreground="#a52a23", wraplength=460).grid(
            row=self.form.grid_size()[1], column=0, columnspan=2, sticky="w", pady=4)
        actions = ttk.Frame(self.form)
        actions.grid(row=self.form.grid_size()[1], column=0, columnspan=2, sticky="e")
        ttk.Button(actions, text="Отмена", command=self.close).pack(side="right")
        self.save_button = ttk.Button(actions, text="Добавить" if index is None else "Сохранить", command=self.save)
        self.save_button.pack(side="right", padx=5)
        self.bind("<Escape>", lambda _: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.grab_set()
        self.boxes["id"].focus_set()

    def field(self, key, label, *, choices=None, value=None):
        value = self.item.get(key, "") if value is None else value
        var = self.vars[key] = tk.StringVar(self, value=value)
        row = self.form.grid_size()[1]
        ttk.Label(self.form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
        if choices is None:
            box = ttk.Entry(self.form, textvariable=var, width=31)
        else:
            box = ttk.Combobox(self.form, values=tuple(choices), state="readonly", textvariable=var, width=29)
        self.boxes[key] = box
        box.grid(row=row, column=1, sticky="ew", pady=3)

    def choice(self, key, label, mapping):
        self.field(key, label, choices=mapping.values(), value=mapping.get(self.item.get(key), ""))

    def sizes(self, event=None):
        choices = {self.builder.population_labels["poisson_pixels"]: ("784",), self.builder.population_labels["adaptive_lif"]: ("225", "400")}
        allowed = choices.get(self.vars["kind"].get(), ())
        self.boxes["size"].configure(values=allowed)
        if self.vars["size"].get() not in allowed:
            self.vars["size"].set("")

    def show_formula(self, event=None):
        factor = self.vars["factor"].get()
        modulated = factor == FACTORS[1]
        self.boxes["power"].configure(state="normal" if modulated else "disabled")
        if self.builder.equations:
            self.formula.set("etaPre, etaPost и factor поступают в уравнение delta вашего синапса.")
            return
        if factor == FACTORS[0]:
            post = "ηpost · xpre"
        elif modulated:
            post = "ηpost · xpre · (w / Q98)^p"
        else:
            post = "ηpost · xpre · выбранный множитель"
        self.formula.set(f"При спайке входа     Δw_pre = −ηpre · xpost\nПри спайке выхода  Δw_post = {post}")

    def code(self, key, mapping):
        label = self.vars[key].get()
        for code, text in mapping.items():
            if label == text:
                return code
        raise ValueError(f"Выберите значение поля «{self.labels[key]}».")

    labels = {"kind": "Тип", "role": "Ветвь", "pattern": "Схема связей", "eta_pre": "ηpre",
              "eta_post": "ηpost", "power": "Показатель p"}

    def decimal(self, key):
        try:
            value = float(self.vars[key].get().strip().replace(",", "."))
        except ValueError:
            raise ValueError(f"Введите число в поле «{self.labels[key]}».") from None
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"Поле «{self.labels[key]}» требует конечного неотрицательного числа.")
        return value

    def values(self):
        name = self.vars["id"].get().strip()
        if not name:
            raise ValueError("Введите имя элемента.")
        rows = self.builder.design[self.group]
        if any(row["id"] == name for i, row in enumerate(rows) if i != self.index):
            raise ValueError(f"Имя «{name}» уже занято в этой группе.")
        if self.group == "populations":
            kind = self.code("kind", self.builder.population_labels)
            size = self.vars["size"].get()
            allowed = ("784",) if kind == "poisson_pixels" else ("225", "400")
            if size not in allowed:
                raise ValueError("Выберите размер популяции.")
            return dict(id=name, kind=kind, size=int(size))
        if self.group == "projections":
            kind = self.code("kind", PROJECTIONS)
            pops = {row["id"] for row in self.builder.design["populations"]}
            source, target = self.vars["source"].get(), self.vars["target"].get()
            if source not in pops or target not in pops:
                raise ValueError("Выберите существующие популяции источника и приёмника.")
            return dict(id=name, kind=kind, source=source, target=target, pattern=self.code("pattern", PATTERNS))
        role = self.code("role", ROLES)
        projection = self.vars["projection"].get()
        if projection not in {p["id"] for p in self.builder.design["projections"] if p["kind"] == "plastic_excitation"}:
            raise ValueError("Выберите пластическую проекцию.")
        eta_pre, eta_post = self.decimal("eta_pre"), self.decimal("eta_post")
        factor = self.vars["factor"].get()
        if factor == FACTORS[0]:
            power = 0.
        elif factor == FACTORS[1]:
            power = self.decimal("power")
            if power <= 0:
                raise ValueError("Для модуляции по Q98 введите p > 0.")
        else:
            raise ValueError("Выберите множитель LTP.")
        return dict(id=name, role=role, projection=projection, eta_pre=eta_pre, eta_post=eta_post, power=power)

    def save(self):
        try:
            self.builder.store(self.group, self.index, self.values())
        except ValueError as exc:
            self.error.set(str(exc))
            return
        self.close()

    def close(self):
        self.destroy()
        self.builder.dialog = None
        self.builder.grab_set()
        self.builder.focus_set()


class NetworkBuilder(tk.Toplevel):
    def __init__(self, parent, design, on_accept, equations=None):
        super().__init__(parent)
        self.equations = equations
        self.population_labels = dict(POPULATIONS)
        if equations:
            self.population_labels["adaptive_lif"] = "Нейроны · " + equations["neuron"]["id"]
        self.title("Конструктор сети MNIST")
        self.transient(parent.winfo_toplevel())
        self.geometry("900x620")
        self.minsize(630, 440)
        self.design = {key: copy.deepcopy(design[key]) if design is not None else [] for key in GROUPS}
        self.on_accept = on_accept
        self.dialog = None
        self.error = tk.StringVar(self)
        self.total = tk.StringVar(self)
        self.detail = tk.StringVar(self)
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        layout = ttk.Frame(self, padding=10)
        layout.grid(sticky="nsew")
        layout.columnconfigure(0, weight=1)
        layout.rowconfigure(1, weight=3)
        layout.rowconfigure(2, weight=2)
        bar = ttk.Frame(layout)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 7))
        self.add_buttons = {}
        for group, label in (("populations", "Добавить популяцию…"), ("projections", "Добавить проекцию…"),
                             ("rules", "Добавить правило…")):
            button = ttk.Button(bar, text=label, command=lambda g=group: self.open_element(g))
            button.pack(side="left", padx=(0, 5))
            self.add_buttons[group] = button
        graph = ttk.Frame(layout)
        graph.grid(row=1, column=0, sticky="nsew")
        graph.rowconfigure(0, weight=1)
        graph.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(graph, height=170, background="#f5f8fa", highlightthickness=1,
                                highlightbackground="#c8d2d7")
        self.canvas.grid(sticky="nsew")
        scrollbar = ttk.Scrollbar(graph, orient="vertical", command=self.canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        table = ttk.Frame(layout)
        table.grid(row=2, column=0, sticky="nsew", pady=6)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("type", "name", "details"), selectmode="browse",
                                 show="headings", height=5)
        for col, label, width, stretch in (("type", "Элемент", 89, False), ("name", "Имя", 140, True),
                                          ("details", "Параметры", 535, True)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=60, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horiz = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        horiz.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horiz.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.selection_changed())
        self.tree.bind("<Double-1>", lambda _: self.edit())
        self.tree.bind("<Return>", lambda _: self.edit())
        actions = ttk.Frame(layout)
        actions.grid(row=3, column=0, sticky="ew")
        self.edit_button = ttk.Button(actions, text="Изменить…", command=self.edit)
        self.edit_button.pack(side="left")
        self.delete_button = ttk.Button(actions, text="Удалить…", command=self.remove)
        self.delete_button.pack(side="left", padx=5)
        ttk.Label(actions, textvariable=self.total).pack(side="right")
        ttk.Label(layout, textvariable=self.detail, foreground="#215c60", wraplength=760).grid(
            row=4, column=0, sticky="w", pady=(5, 0))
        ttk.Label(layout, textvariable=self.error, foreground="#a52a23", wraplength=680,
                  justify="left").grid(row=5, column=0, sticky="w", pady=3)
        footer = ttk.Frame(layout)
        footer.grid(row=6, column=0, sticky="e")
        self.apply_button = ttk.Button(footer, text="Применить сеть", command=self.apply)
        self.apply_button.pack(side="left", padx=5)
        ttk.Button(footer, text="Закрыть", command=self.destroy).pack(side="left")
        self.refresh()
        self.grab_set()

    def selection(self):
        selected = self.tree.selection()
        if selected:
            group, idx = selected[0].split(":")
            return group, int(idx)
        return None

    def select(self, group, index):
        key = f"{group}:{index}"
        self.tree.selection_set(key)
        self.tree.focus(key)
        self.tree.see(key)
        self.selection_changed()

    def selection_changed(self):
        selected = self.selection()
        state = "!disabled" if selected else "disabled"
        self.edit_button.state([state])
        self.delete_button.state([state])
        if selected and selected[0] == "rules":
            rule = self.design["rules"][selected[1]]
            if self.equations:
                formula = next(o["expr"] for o in self.equations["synapse"]["outputs"] if o["name"]=="delta")
                self.detail.set(f"{rule['id']} · delta = {formula}")
            else:
                self.detail.set(f"{rule['id']}   {rule_formula(rule)}")
        else:
            self.detail.set("")

    def open_element(self, group, index=None):
        self.error.set("")
        if group == "projections" and not self.design["populations"]:
            self.error.set("Сначала добавьте популяции, которые соединит проекция.")
        elif group == "rules" and not any(p["kind"] == "plastic_excitation" for p in self.design["projections"]):
            self.error.set("Сначала добавьте пластическую проекцию для правила.")
        else:
            self.dialog = ElementDialog(self, group, index)
            return self.dialog

    def edit(self):
        selected = self.selection()
        if selected:
            self.open_element(*selected)

    def store(self, group, index, item):
        rows = self.design[group]
        if index is None:
            rows.append(item)
            index = len(rows)-1
        else:
            old = rows[index]["id"]
            if group == "projections" and item["kind"] != "plastic_excitation":
                if any(rule["projection"] == old for rule in self.design["rules"]):
                    raise ValueError("К проекции привязаны правила. Сначала перенесите или удалите их.")
            rows[index] = item
            if old != item["id"]:
                if group == "populations":
                    for projection in self.design["projections"]:
                        for key in ("source", "target"):
                            if projection[key] == old:
                                projection[key] = item["id"]
                elif group == "projections":
                    for rule in self.design["rules"]:
                        if rule["projection"] == old:
                            rule["projection"] = item["id"]
        self.error.set("")
        self.refresh((group, index))

    def remove(self):
        selected = self.selection()
        if not selected:
            return
        group, index = selected
        name = self.design[group][index]["id"]
        deleted = {key: set() for key in GROUPS}
        deleted[group].add(name)
        if group == "populations":
            deleted["projections"].update(p["id"] for p in self.design["projections"]
                                          if name in (p["source"], p["target"]))
        deleted["rules"].update(r["id"] for r in self.design["rules"] if r["projection"] in deleted["projections"])
        listings = [f"{GROUPS[key]} · {', '.join(sorted(names))}" for key, names in deleted.items() if names]
        if not messagebox.askyesno("Удалить из сети", "Будут удалены эти элементы:\n\n" + "\n".join(listings),
                                   parent=self, default="no"):
            return
        for key in GROUPS:
            self.design[key] = [row for row in self.design[key] if row["id"] not in deleted[key]]
        self.error.set("")
        self.refresh()

    def refresh(self, selected=None):
        self.tree.delete(*self.tree.get_children())
        sizes = {p["id"]: p["size"] for p in self.design["populations"]}
        edges = 0
        for group, title in GROUPS.items():
            for i, item in enumerate(self.design[group]):
                if group == "populations":
                    desc = f"{self.population_labels[item['kind']]} · {item['size']}"
                elif group == "projections":
                    n = count_edges(item, sizes)
                    edges += n
                    desc = (f"{item['source']} → {item['target']} · {PROJECTIONS[item['kind']]} · "
                            f"{PATTERNS[item['pattern']]} · {number(n)} связей")
                else:
                    desc = (f"{ROLES[item['role']]} · {item['projection']} · ηpre = {item['eta_pre']:g} · "
                            f"ηpost = {item['eta_post']:g} · p = {item['power']:g}")
                self.tree.insert("", "end", iid=f"{group}:{i}", values=(title, item["id"], desc))
        self.total.set(f"Популяции {len(sizes)}  ·  Проекции {len(self.design['projections'])}  ·  Связи {number(edges)}")
        if selected:
            self.select(*selected)
        self.selection_changed()
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        width, height = max(c.winfo_width()-2, 550), max(c.winfo_height()-2, 120)
        populations = self.design["populations"]
        if not populations:
            c.configure(scrollregion=(0, 0, width, height))
            c.create_text(width/2, height/2, text="Добавьте первую популяцию.", fill="#516674")
            return
        sizes = {p["id"]: p["size"] for p in populations}
        positions = {}
        rows = {"poisson_pixels": 0, "adaptive_lif": 0}
        for p in populations:
            kind = p["kind"]
            x = width * (.21 if kind == "poisson_pixels" else .77)
            positions[p["id"]] = (x, 62 + rows[kind]*150)
            rows[kind] += 1
        c.configure(scrollregion=(0, 0, width, max(height, max(rows.values())*150)))
        half_width = min(98, max(85, width*.105))
        for i, p in enumerate(self.design["projections"]):
            a, b = p["source"], p["target"]
            if a not in positions or b not in positions:
                continue
            x, y = positions[a]
            xx, yy = positions[b]
            color = "#966050" if p["kind"] == "lateral_inhibition" else "#14736a"
            tag = f"edge{i}"
            if a == b:
                length = half_width + 19
                inhibitory = p["kind"] == "lateral_inhibition"
                c.create_line(x+half_width,y,x+length,y,x+length,y+47,x,y+47,x,y+25,
                              fill=color, width=2, arrow="none" if inhibitory else "last", tags=tag)
                if inhibitory:
                    c.create_line(x-6,y+25,x+6,y+25,fill=color,width=3,tags=tag)
                tx, ty = x, y+64
            else:
                direction = 1 if xx >= x else -1
                c.create_line(x+(half_width+2)*direction,y,xx-(half_width+2)*direction,yy, fill=color, width=2, arrow="last", tags=tag)
                tx, ty = (x+xx)/2, (y+yy)/2-19
            c.create_text(tx,ty,text=p["id"],fill=color,width=max(92,width*.25), tags=tag)
            rules = [f"{ROLES[r['role']]} · {r['id']}" for r in self.design["rules"] if r["projection"] == p["id"]]
            label = f"{number(count_edges(p, sizes))} связей"
            if rules:
                label += "\n" + "\n".join(rules)
            c.create_text(tx,ty+(34 if a != b else 9),text=label,fill=color,justify="center",anchor="n",tags=tag)
            c.tag_bind(tag, "<Button-1>", lambda _, idx=i: self.select("projections", idx))
        for i, p in enumerate(populations):
            x, y = positions[p["id"]]
            tag = f"population{i}"
            c.create_rectangle(x-half_width,y-23,x+half_width,y+23,outline="#8ba3ad",fill="#fff",width=1,tags=tag)
            c.create_text(x,y-8,text=p["id"],width=2*half_width-4,tags=tag)
            c.create_text(x,y+10,text=f"{self.population_labels[p['kind']]} · {p['size']}",fill="#46606d",tags=tag)
            c.tag_bind(tag, "<Button-1>", lambda _, idx=i: self.select("populations", idx))

    def apply(self):
        try:
            self.on_accept(copy.deepcopy(self.design))
        except Exception as exc:
            self.error.set(str(exc) or "Не удалось применить сеть.")
            return
        self.destroy()


def open_builder(parent, design, on_accept, equations=None):
    """Open an independent draft; successful acceptance calls on_accept and closes it."""
    return NetworkBuilder(parent, design, on_accept, equations)

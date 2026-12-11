"""Graphical authoring of dynamical models for the paired MNIST workflow."""
from __future__ import annotations

import copy
import re
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from app import HERE, load, save
from language import UNITS, identifier
from mnist_equations import FORMAT, INPUTS, KINDS, OUTPUTS, CoupledModels, blank_type, check_type


DIRECTIONS = {"Пока условие истинно": "level", "При переходе в истину": "rising", "При переходе в ложь": "falling"}
SECTIONS = {"states":"Состояния", "parameters":"Параметры", "events":"События"}
COLUMNS = {"states":("Имя","Единица","Начало","Правая часть dX/dt"), "parameters":("Имя","Единица","Значение"),
           "events":("Условие","Срабатывание","Присваивания")}
WIDTHS = {"states":(110,75,85,330), "parameters":(140,90,220), "events":(160,150,260)}
HINTS = {"states":"Каждая строка задаёт одну переменную и правую часть её производной.",
         "parameters":"Параметр доступен по имени во всех формулах этой модели.",
         "events":"Условие проверяется на каждом шаге. Присваивания выполняются сверху вниз."}
MODEL_HINT = {"neuron":"Задайте уравнение и условие спайка. Каждое срабатывание события выдаёт спайк.",
              "astrocyte":"У каждого выходного нейрона свой астроцит. Формула gain задаёт его обратную связь.",
              "synapse":"У каждого входного контакта своё состояние. Формулы current и delta управляют передачей и обучением."}


def caption(mode):
    return next((k for k,v in DIRECTIONS.items() if v==mode),mode)


def modal(parent, title):
    window = tk.Toplevel(parent)
    window.title(title)
    window.transient(parent)
    window.grab_set()
    def close():
        window.destroy()
        if isinstance(parent,tk.Toplevel) and parent.winfo_exists():
            parent.grab_set()
    window.protocol("WM_DELETE_WINDOW",close)
    window.bind("<Escape>",lambda e: close())
    return window,close


def row_field(panel, row, label, var, choices=None):
    ttk.Label(panel,text=label).grid(row=row,column=0,sticky="w",padx=(0,12),pady=4)
    if choices is not None:
        widget = ttk.Combobox(panel,textvariable=var,values=choices,state="readonly",width=22)
    else:
        widget = ttk.Entry(panel,textvariable=var,width=40)
    widget.grid(row=row,column=1,sticky="ew",pady=4)
    return widget


def ports_help(parent, kind, model):
    win,close = modal(parent, "Обозначения · " + KINDS[kind])
    box = ttk.Frame(win,padding=14)
    box.pack(fill="both",expand=True)
    symbols = [f"{k}  [{unit}]   {helptext}" for k,(unit,helptext) in INPUTS[kind].items()]
    states = [s.get("name","")+" ["+s.get("unit","1")+"]" for key in ("states","parameters") for s in model[key]]
    text = "\n".join(symbols) + "\n\nСостояния и параметры   " + (", ".join(states) or "пока пусто") + (
        "\n\ntime_ms — время от начала изображения, dt_ms — шаг 1 мс."
        "\nЕдиницы в формулах   ms, s, us, mV, V, uM, mM, Hz. Безразмерная величина — 1."
        "\nОперации   +  -  *  /  **   и сравнения. Функции   exp, log, sin, cos, abs, min, max."
        "\nПроизводная имеет единицы состояния за мс. Например, для v [mV] и tau [ms] пишите -v/tau.")
    ttk.Label(box,text=text,justify="left",wraplength=620).pack(anchor="w")
    ttk.Button(box,text="Закрыть",command=close).pack(anchor="e",pady=(10,0))


class RowDialog:
    def __init__(self, tab, section, idx):
        self.tab, self.section, self.idx = tab,section,idx
        self.win,self.close = modal(tab.owner.win, SECTIONS[section]+" · "+KINDS[tab.kind])
        self.win.columnconfigure(0,weight=1)
        self.win.minsize(min(650,self.win.winfo_screenwidth()-32),1)
        p = ttk.Frame(self.win,padding=14)
        p.grid(sticky="nsew")
        p.columnconfigure(1,weight=1)
        entry = {} if idx is None else tab.raw[section][idx]
        self.fields, self.actions = {}, []
        def field(row,key,label,default="",choices=None):
            var = tk.StringVar(self.win,value=entry.get(key,default))
            self.fields[key] = var
            return row_field(p,row,label,var,choices)
        if section == "events":
            first = field(0,"when","Условие события")
            mode = tk.StringVar(self.win,value=caption(entry.get("direction","level")))
            self.fields["direction"] = mode
            row_field(p,1,"Срабатывание",mode,tuple(DIRECTIONS))
            area = ttk.LabelFrame(p,text="Присваивания при событии",padding=7)
            area.grid(row=2,columnspan=2,sticky="ew",pady=5)
            self.action_rows = ttk.Frame(area)
            self.action_rows.pack(fill="x")
            self.action_rows.columnconfigure(2,weight=1)
            for item in entry.get("set",[]):
                self.add_action(item["name"],item["expr"])
            ttk.Button(area,text="+ Присваивание",command=self.add_action).pack(anchor="w")
            last = 3
        else:
            first = field(0,"name","Имя (латиница)")
            field(1,"unit","Единица","1",tuple(UNITS))
            if section=="states":
                field(2,"initial","Начальное значение","0")
                field(3,"rhs","Правая часть dX/dt")
                last = 4
            else:
                field(2,"value","Значение")
                last = 3
        self.issue = tk.StringVar(self.win)
        ttk.Label(p,textvariable=self.issue,foreground="#a12f24",wraplength=520).grid(row=last,columnspan=2,sticky="w")
        bar = ttk.Frame(p)
        bar.grid(row=last+1,columnspan=2,sticky="ew",pady=(8,0))
        ttk.Button(bar,text="Обозначения…",command=lambda:ports_help(self.win,tab.kind,tab.raw)).pack(side="left")
        ttk.Button(bar,text="Сохранить строку",command=self.accept).pack(side="right")
        ttk.Button(bar,text="Отмена",command=self.close).pack(side="right",padx=5)
        first.focus_set()
        self.win.bind("<Control-Return>",lambda _:self.accept())

    def add_action(self,name="",expr=""):
        names = [s["name"] for s in self.tab.raw["states"]]
        state,formula = tk.StringVar(self.win,value=name or (names[0] if names else "")),tk.StringVar(self.win,value=expr)
        row = ttk.Frame(self.action_rows)
        row.pack(fill="x",pady=2)
        ttk.Combobox(row,textvariable=state,values=names,state="readonly",width=14).pack(side="left")
        ttk.Label(row,text=" = ").pack(side="left")
        ttk.Entry(row,textvariable=formula,width=23).pack(side="left",fill="x",expand=True)
        record = (state,formula)
        self.actions.append(record)
        def remove():
            self.actions.remove(record)
            row.destroy()
        ttk.Button(row,text="Убрать",command=remove).pack(side="right",padx=(5,0))

    def accept(self):
        try:
            item = {k:v.get().strip() for k,v in self.fields.items()}
            if self.section=="events":
                if not item["when"]:
                    raise ValueError("Введите условие сравнения.")
                item["direction"] = DIRECTIONS[item["direction"]]
                item["set"] = [dict(name=s.get(),expr=e.get().strip()) for s,e in self.actions]
                if any(not a["name"] or not a["expr"] for a in item["set"]):
                    raise ValueError("Для каждого присваивания выберите состояние и введите выражение.")
            else:
                import math
                identifier(item["name"],"Имя")
                key = "initial" if self.section=="states" else "value"
                try:
                    v = float(item[key].replace(",","."))
                    if not math.isfinite(v):
                        raise ValueError()
                except ValueError:
                    raise ValueError("Введите конечное числовое значение.") from None
                item[key] = v
                if self.section=="states" and not item["rhs"]:
                    raise ValueError("Введите правую часть производной, например 0.")
                other = "parameters" if self.section=="states" else "states"
                names = {p["name"] for p in self.tab.raw[other]} | set(INPUTS[self.tab.kind]) | set(OUTPUTS[self.tab.kind])
                names.update(p["name"] for i,p in enumerate(self.tab.raw[self.section]) if i!=self.idx)
                if item["name"] in names:
                    raise ValueError("Это имя уже занято в модели.")
        except (ValueError,KeyError) as exc:
            self.issue.set(str(exc))
            return
        rows = self.tab.raw[self.section]
        if self.idx is None:
            rows.append(item)
            idx = len(rows)-1
        else:
            rows[self.idx] = item
            idx = self.idx
        self.tab.refresh(self.section,idx)
        self.tab.owner.note.set("Строка сохранена в редакторе.")
        self.close()


class ModelTab:
    def __init__(self, owner, kind, raw, *, project=True):
        self.owner,self.kind,self.raw = owner,kind,copy.deepcopy(raw)
        self.page = p = ttk.Frame(owner.book,padding=(12,8))
        owner.book.add(p,text=KINDS[kind],padding=1)
        p.rowconfigure(2,weight=1)
        p.columnconfigure(0,weight=1)
        self.name = tk.StringVar(p,value=self.raw["id"])
        top = ttk.Frame(p)
        top.grid(row=0,column=0,sticky="ew")
        top.columnconfigure(1,weight=1)
        self.name_field = row_field(top,0,"Имя модели",self.name)
        ttk.Button(top,text="Обозначения…",command=lambda:ports_help(owner.win,kind,self.raw)).grid(row=0,column=2,padx=(8,0))
        ttk.Label(p,text=MODEL_HINT[kind],wraplength=735,justify="left").grid(row=1,column=0,sticky="w",pady=(3,8))
        self.sections = ttk.Notebook(p)
        self.sections.grid(row=2,column=0,sticky="nsew")
        self.trees = {}
        self.empty = {}
        for key,title in SECTIONS.items():
            f = ttk.Frame(self.sections,padding=8)
            self.sections.add(f,text=title)
            f.rowconfigure(1,weight=1)
            f.columnconfigure(0,weight=1)
            ttk.Label(f,text=HINTS[key],wraplength=710).grid(row=0,columnspan=2,sticky="w",pady=(0,6))
            tree = ttk.Treeview(f,columns=COLUMNS[key],show="headings",height=5,selectmode="browse")
            for column,width in zip(COLUMNS[key],WIDTHS[key]):
                tree.heading(column,text=column)
                tree.column(column,width=width,minwidth=38,stretch=True)
            tree.grid(row=1,column=0,sticky="nsew")
            sc = ttk.Scrollbar(f,orient="vertical",command=tree.yview)
            sc.grid(row=1,column=1,sticky="ns")
            tree.configure(yscrollcommand=sc.set)
            self.trees[key] = tree
            self.empty[key] = ttk.Label(tree,text="Пока нет строк. Нажмите «Добавить…».",foreground="#536673")
            actions = ttk.Frame(f)
            actions.grid(row=2,column=0,sticky="w",pady=(6,0))
            for label,cmd in (("Добавить…",lambda k=key:self.edit(k,True)),("Изменить…",lambda k=key:self.edit(k)),
                              ("Удалить",lambda k=key:self.remove(k))):
                ttk.Button(actions,text=label,command=cmd).pack(side="left",padx=(0,5))
            tree.bind("<Double-1>",lambda e,k=key:self.edit(k))
            tree.bind("<Return>",lambda e,k=key:self.edit(k))
            tree.bind("<Delete>",lambda e,k=key:self.remove(k))
        io = ttk.Frame(self.sections,padding=10)
        self.sections.add(io,text="Сигналы и выходы")
        io.columnconfigure(1,weight=1)
        self.outputs = {}
        for i,(name,(unit,desc)) in enumerate(OUTPUTS[kind].items()):
            expr = next(x["expr"] for x in self.raw["outputs"] if x["name"]==name)
            self.outputs[name] = tk.StringVar(p,value=expr)
            row_field(io,i,f"{name} [{unit}] · {desc}",self.outputs[name])
        if kind=="neuron":
            self.carry = tk.StringVar(p,value=owner.carry or "Сбрасывать всё")
            self.carry_box = row_field(io,0,"Между обучающими изображениями",self.carry,())
            ttk.Label(io,text="Выбранное состояние переносится между изображениями обучения. Спайк задаётся во вкладке «События».",
                      wraplength=660).grid(row=1,columnspan=2,sticky="w",pady=4)
        ttk.Label(io,text="Доступные входы",font=("Segoe UI",10,"bold")).grid(row=3,columnspan=2,sticky="w",pady=(8,0))
        ttk.Label(io,text="   ·   ".join(f"{n} [{u}]" for n,(u,_) in INPUTS[kind].items()),
                  wraplength=675,justify="left").grid(row=4,columnspan=2,sticky="w",pady=4)
        bar = ttk.Frame(p)
        bar.grid(row=3,sticky="ew",pady=(8,0))
        ttk.Button(bar,text="Проверить модель",command=self.validate).pack(side="left")
        if project:
            ttk.Button(bar,text="Из библиотеки…",command=lambda:owner.open_library(kind)).pack(side="left",padx=(5,0))
            ttk.Button(bar,text="В мою библиотеку…",command=self.add_personal).pack(side="left",padx=5)
            ttk.Button(bar,text="Открыть модель…",command=self.open_model).pack(side="right")
            ttk.Button(bar,text="Сохранить модель…",command=self.save_model).pack(side="right",padx=4)
        for key in SECTIONS:
            self.refresh(key)

    def refresh(self,key,selected=None):
        tree = self.trees[key]
        tree.delete(*tree.get_children())
        for i,r in enumerate(self.raw[key]):
            if key=="events":
                values = (r["when"],caption(r.get("direction","level")),", ".join(a["name"]+" = "+a["expr"] for a in r.get("set",[])))
            elif key=="states":
                values = (r["name"],r.get("unit","1"),r["initial"],r["rhs"])
            else:
                values = (r["name"],r.get("unit","1"),r["value"])
            tree.insert("","end",iid=str(i),values=values)
        if self.raw[key]:
            self.empty[key].place_forget()
            selected = min(selected or 0,len(self.raw[key])-1)
            tree.selection_set(str(selected))
            tree.see(str(selected))
        else:
            self.empty[key].place(relx=.5,rely=.55,anchor="center")
        if self.kind=="neuron" and key=="states":
            choices = ("Сбрасывать всё",*[s["name"] for s in self.raw["states"]])
            self.carry_box.configure(values=choices)
            if self.carry.get() not in choices:
                self.carry.set(choices[0])

    def edit(self,key,new=False):
        selected = self.trees[key].selection()
        if not new and not selected:
            self.owner.note.set("Сначала выберите строку или нажмите «Добавить…».")
            return
        return RowDialog(self,key,None if new else int(selected[0]))

    def remove(self,key):
        row = self.trees[key].selection()
        if row:
            del self.raw[key][int(row[0])]
            self.refresh(key,int(row[0]))

    def read(self):
        result = copy.deepcopy(self.raw)
        result["id"] = self.name.get().strip()
        for o in result["outputs"]:
            o["expr"] = self.outputs[o["name"]].get().strip()
        return result

    def validate(self):
        try:
            model = self.read()
            check_type(model,self.kind)
        except (ValueError,KeyError) as exc:
            raw = self.read()
            section = next((k for k in SECTIONS if k in str(exc)),None)
            if not raw["id"]:
                self.name_field.focus_set()
            elif self.kind=="neuron" and not raw["events"]:
                section = "events"
            if section:
                self.sections.select(list(SECTIONS).index(section))
            elif "outputs" in str(exc):
                self.sections.select(3)
            self.owner.message(str(exc),error=True)
            return
        self.owner.message(f"«{model['id']}» · уравнения, размерности и события проверены.")
        return model

    def carry_name(self):
        if self.kind=="neuron" and self.carry.get()!="Сбрасывать всё":
            return self.carry.get()
        return ""

    def as_entry(self):
        from dataclasses import replace
        from model_library import unpack
        return replace(unpack(self.read()),carry=self.carry_name())

    def load_entry(self,entry):
        from dataclasses import replace
        from model_library import pack
        self.load_rows(pack(replace(entry,carry="")))
        if self.kind=="neuron":
            self.carry.set(entry.carry or "Сбрасывать всё")

    def add_personal(self):
        from dataclasses import replace
        from library_dialog import NameDialog
        from model_library import new_name
        if self.validate() is None:
            return
        entry = self.as_entry()
        db = self.owner.get_library()
        def accept(name):
            saved = db.store(replace(entry,model=dict(entry.model,id=name)))
            self.owner.message(f"«{saved.title}» сохранена в разделе «Моя библиотека».")
        try:
            occupied = [r.model["id"] for r in db.personal() if r.model["kind"]==self.kind]
            name = entry.model["id"]
            if name.casefold() in {v.casefold() for v in occupied}:
                name = new_name(name,occupied)
            return NameDialog(self.owner.win,"Добавить модель в библиотеку",name,accept)
        except (OSError,ValueError,sqlite3.Error) as exc:
            self.owner.message(str(exc),error=True)

    def save_model(self):
        from model_library import pack
        model = self.validate()
        if model:
            path = filedialog.asksaveasfilename(parent=self.owner.win,defaultextension=".nsmodel",
                    filetypes=[("Модель Network Studio","*.nsmodel")],initialfile=model["id"]+".nsmodel")
            if path:
                self.owner.file_action(lambda:save(path,pack(self.as_entry())),"Модель сохранена.")

    def load_rows(self,model):
        self.raw = model
        self.name.set(model["id"])
        for o in model["outputs"]:
            self.outputs[o["name"]].set(o["expr"])
        for key in SECTIONS:
            self.refresh(key)

    def open_model(self):
        path = filedialog.askopenfilename(parent=self.owner.win,filetypes=[("Модель Network Studio","*.nsmodel")])
        if path:
            def apply():
                from model_library import check_entry, unpack
                entry = unpack(load(path))
                check_type(entry.model,self.kind)
                self.load_entry(check_entry(entry))
            self.owner.file_action(apply,"Модель открыта.")


class EquationEditor:
    def __init__(self,parent,existing,apply):
        self.apply = apply
        self.model_library = None
        self.source_project = None
        self.win,self.close = modal(parent,"Свои уравнения · MNIST")
        self.win.geometry(f"{min(860,parent.winfo_screenwidth()-32)}x{min(590,parent.winfo_screenheight()-90)}")
        p = ttk.Frame(self.win,padding=12)
        p.pack(fill="both",expand=True)
        p.columnconfigure(0,weight=1)
        p.rowconfigure(1,weight=1)
        heading = ttk.Frame(p)
        heading.grid(row=0,column=0,sticky="ew",pady=(0,8))
        ttk.Label(heading,text="Уравнения эксперимента MNIST",font=("Segoe UI",12,"bold")).pack(side="left")
        ttk.Button(heading,text="Библиотека моделей…",command=self.open_library).pack(side="right")
        self.book = ttk.Notebook(p)
        self.book.grid(row=1,column=0,sticky="nsew")
        self.carry = (existing or {}).get("carry","")
        self.note = tk.StringVar(p)
        self.note_label = ttk.Label(p,textvariable=self.note,wraplength=780,justify="left")
        self.note_label.grid(row=2,column=0,sticky="w",pady=(8,0))
        self.tabs = {k:ModelTab(self,k,(existing or {}).get(k) or blank_type(k)) for k in KINDS}
        bar = ttk.Frame(p)
        bar.grid(row=3,column=0,sticky="ew",pady=(8,0))
        ttk.Button(bar,text="Инструкция…",command=self.manual).pack(side="left")
        ttk.Button(bar,text="Начать с нуля…",command=self.clear).pack(side="left",padx=5)
        ttk.Button(bar,text="Подключить к MNIST",command=self.accept).pack(side="right")
        ttk.Button(bar,text="Отмена",command=self.close).pack(side="right",padx=5)
        self.message("Начните с имени и первой переменной состояния." if not existing else "Открыты модели текущего эксперимента.")

    def message(self,msg,error=False):
        self.note_label.configure(foreground="#a12f24" if error else "#285f59")
        self.note.set(msg)

    def get_library(self):
        from model_library import Library
        if self.model_library is None:
            self.model_library = Library()
        return self.model_library

    def open_library(self,kind=None):
        from library_dialog import ModelLibraryDialog
        try:
            return ModelLibraryDialog(self,kind=kind,db=self.get_library())
        except (ValueError,OSError,sqlite3.Error) as exc:
            self.message(str(exc),error=True)

    def select_entry(self,entry):
        tab = self.tabs[entry.model["kind"]]
        tab.load_entry(entry)
        self.book.select(tab.page)
        tab.sections.select(0 if entry.model["states"] else 3)
        self.message(f"Выбрана модель «{entry.model['id']}». Подключите три модели к MNIST после редактирования.")

    def file_action(self,fn,msg):
        try:
            fn()
            self.message(msg)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            self.message(str(exc),error=True)

    def clear(self):
        if not messagebox.askyesno("Новый набор уравнений",
                                   "Очистить поля трёх моделей в черновике?",
                                   parent=self.win,default="no"):
            return
        for kind,tab in self.tabs.items():
            tab.load_rows(blank_type(kind))
            tab.sections.select(0)
        self.book.select(self.tabs["neuron"].page)
        self.tabs["neuron"].name_field.focus_set()
        self.message("Введите имя первой модели.")

    def manual(self):
        win,close = modal(self.win,"Ручное создание уравнений")
        win.geometry(f"{min(995,win.winfo_screenwidth()-36)}x{min(685,win.winfo_screenheight()-90)}")
        body = tk.Text(win,wrap="word",width=88,height=26,padx=12,pady=8)
        scroll = ttk.Scrollbar(win,orient="vertical",command=body.yview)
        scroll.pack(side="right",fill="y")
        body.configure(yscrollcommand=scroll.set)
        body.pack(fill="both",expand=True)
        body.tag_configure("title",font=("Segoe UI",15,"bold"),spacing1=7,spacing3=5,foreground="#1c424b")
        body.tag_configure("heading",font=("Segoe UI",12,"bold"),spacing1=7,spacing3=4)
        body.tag_configure("code",font=("Consolas",10),foreground="#165d55")
        body.tag_configure("bold",font=("Segoe UI",10,"bold"))
        body.configure(font=("Segoe UI",10))
        body.figures = []
        for line in (HERE/"digits/EQUATION_MODELS_RU.md").read_text(encoding="utf-8").splitlines():
            figure = re.fullmatch(r"!\[[^\]]+\]\(([\w-]+\.png)\)",line)
            if figure:
                photo = tk.PhotoImage(master=win,file=str(HERE/"digits"/figure[1]))
                if photo.width()>win.winfo_screenwidth()-92:
                    photo = photo.subsample(2)
                body.figures.append(photo)
                body.image_create("end",image=photo)
                body.insert("end","\n")
                continue
            if line.startswith("#"):
                title = line.startswith("# ")
                body.insert("end",line.lstrip("# ").strip()+"\n","title" if title else "heading")
                continue
            for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)",line):
                if part.startswith("**") and part.endswith("**"):
                    body.insert("end",part[2:-2],"bold")
                elif part.startswith("`") and part.endswith("`"):
                    body.insert("end",part[1:-1],"code")
                else:
                    body.insert("end",part)
            body.insert("end","\n")
        body.configure(state="disabled")
        ttk.Button(win,text="Закрыть",command=close).pack(anchor="e",padx=8,pady=4)

    def accept(self):
        spec = {"format":FORMAT}
        for k,tab in self.tabs.items():
            result = tab.validate()
            if result is None:
                self.book.select(tab.page)
                return
            spec[k] = result
        carry = self.tabs["neuron"].carry.get()
        spec["carry"] = "" if carry=="Сбрасывать всё" else carry
        try:
            CoupledModels(spec)
            self.apply(spec)
        except (ValueError,KeyError,OSError) as exc:
            self.message(str(exc),error=True)
            return
        self.close()

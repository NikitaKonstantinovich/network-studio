"""Pick, compare, edit and duplicate models from the equation editor."""
from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import tkinter as tk
from tkinter import filedialog, ttk

from app import HERE
from equation_editor import ModelTab, modal, row_field
from library_models import EXAMPLES, MNIST, NATIVE, PERSONAL, PROJECT
from mnist_equations import INPUTS, KINDS, OUTPUTS
from model_library import Library, bind_ports, check_entry, describe, local_names, new_name, portable


def text_pane(parent):
    parent.rowconfigure(0,weight=1)
    parent.columnconfigure(0,weight=1)
    text = tk.Text(parent,wrap="word",width=34,height=13,padx=10,pady=8,relief="flat",
                   font=("Segoe UI",10),background="#fbfcfd",foreground="#213947",state="disabled")
    text.grid(row=0,column=0,sticky="nsew")
    scroll = ttk.Scrollbar(parent,orient="vertical",command=text.yview)
    scroll.grid(row=0,column=1,sticky="ns")
    text.configure(yscrollcommand=scroll.set)
    text.tag_configure("heading",font=("Segoe UI",10,"bold"),foreground="#245e65",spacing1=4)
    return text


def show_text(widget,value):
    widget.configure(state="normal")
    widget.delete("1.0","end")
    heads = {"Состояния и уравнения","Параметры","Входы","Выходы","События","Подключение в MNIST","Источник"}
    for i,line in enumerate(value.splitlines()):
        widget.insert("end",line+"\n",("heading",) if line in heads or i==0 else ())
    widget.configure(state="disabled")
    widget.yview_moveto(0)


class NameDialog:
    def __init__(self,parent,title,name,apply):
        self.win,self.close = modal(parent,title)
        p = ttk.Frame(self.win,padding=13)
        p.pack(fill="both",expand=True)
        p.columnconfigure(1,weight=1)
        self.name = tk.StringVar(p,value=name)
        field = row_field(p,0,"Имя модели (латиница)",self.name)
        field.focus_set()
        field.selection_range(0,"end")
        self.issue = tk.StringVar(p)
        ttk.Label(p,textvariable=self.issue,foreground="#a12f24",wraplength=440).grid(row=1,columnspan=2,sticky="w")
        bar = ttk.Frame(p)
        bar.grid(row=2,columnspan=2,sticky="e",pady=(7,0))
        def accept():
            try:
                apply(self.name.get().strip())
            except (ValueError,KeyError,TypeError,OSError,sqlite3.Error) as exc:
                self.issue.set(str(exc))
                return
            self.close()
        ttk.Button(bar,text="Отмена",command=self.close).pack(side="left",padx=4)
        ttk.Button(bar,text="Сохранить",command=accept).pack(side="left")
        self.win.bind("<Return>",lambda _:accept())


class ItemEditor:
    """Edit a detached working copy using the same state, parameter and event editors as the project."""
    def __init__(self,library,entry):
        self.win,self.close = modal(library.win,"Редактирование · "+entry.title)
        self.win.geometry(f"{min(850,self.win.winfo_screenwidth()-32)}x{min(558,self.win.winfo_screenheight()-90)}")
        p = ttk.Frame(self.win,padding=10)
        p.pack(fill="both",expand=True)
        p.columnconfigure(0,weight=1)
        p.rowconfigure(1,weight=1)
        own = entry.group==PERSONAL
        label = "Изменения будут сохранены в личной библиотеке." if own else "Сохранение создаст вашу редакцию выбранной модели в личной библиотеке."
        ttk.Label(p,text=label).grid(row=0,column=0,sticky="w",pady=(0,5))
        self.book = ttk.Notebook(p)
        self.book.grid(row=1,column=0,sticky="nsew")
        self.carry = entry.carry
        self.note = tk.StringVar(self.win)
        self.hint = ttk.Label(p,textvariable=self.note,wraplength=730)
        self.hint.grid(row=2,column=0,sticky="w",pady=4)
        self.tab = ModelTab(self,entry.model["kind"],entry.model,project=False)
        if not own:
            names = library.user_names(entry)
            if entry.model["id"].casefold() in {n.casefold() for n in names}:
                self.tab.name.set(new_name(entry.model["id"],names,"_Edit"))
        bar = ttk.Frame(p)
        bar.grid(row=3,column=0,sticky="e")
        ttk.Button(bar,text="Отмена",command=self.close).pack(side="left",padx=4)
        def accept():
            model = self.tab.validate()
            if model is None:
                return
            try:
                changed = replace(entry,model=model,carry=self.tab.carry_name(),
                                  based_on=entry.based_on or (entry.key if entry.key in library.db.factory else ""))
                saved = library.db.store(changed,entry if own else None)
            except (ValueError,sqlite3.Error,OSError) as exc:
                self.message(str(exc),error=True)
                return
            self.close()
            library.reveal(saved,"Редакция сохранена. Нажмите «Выбрать для проекта», чтобы использовать её в опыте.")
        ttk.Button(bar,text="Сохранить в мою библиотеку",command=accept).pack(side="left")

    def message(self,msg,error=False):
        self.hint.configure(foreground="#a12f24" if error else "#285f59")
        self.note.set(msg)


class BindDialog:
    def __init__(self,parent,entry,apply):
        self.win,self.close = modal(parent,"Подключение входов и выходов · "+entry.title)
        p = ttk.Frame(self.win,padding=12)
        p.pack(fill="both",expand=True)
        p.columnconfigure(1,weight=1)
        ttk.Label(p,text="У исходной модели свои порты. Укажите, какие сигналы опыта они получают.",
                  wraplength=670).grid(row=0,columnspan=2,sticky="w")
        raw,kind = entry.model,entry.model["kind"]
        available = INPUTS[kind]
        ttk.Label(p,text="Сигналы MNIST   "+"   ·   ".join(f"{n} [{u}]" for n,(u,_) in available.items()),
                  wraplength=650).grid(row=1,columnspan=2,sticky="w",pady=4)
        self.inputs,self.outputs = {},{}
        row = 2
        for port in raw["inputs"]:
            name,u = port["name"],port.get("unit","1")
            var = self.inputs[name] = tk.StringVar(p,value=name if name in available and available[name][0]==u else "")
            row_field(p,row,f"Вход {name} [{u}] получает",var)
            row += 1
        names = {p["name"]:p.get("unit","1") for p in raw["states"]+raw["outputs"]}
        ttk.Label(p,text="Состояния и выходы исходника   "+"   ·   ".join(f"{k} [{v}]" for k,v in names.items()),
                  wraplength=650).grid(row=row,columnspan=2,sticky="w",pady=5)
        row += 1
        for name,(unit,_) in OUTPUTS[kind].items():
            var = self.outputs[name] = tk.StringVar(p,value=name if names.get(name)==unit else "")
            row_field(p,row,f"Выход MNIST {name} [{unit}] равен",var)
            row += 1
        renamed = local_names(raw)
        if renamed:
            ttk.Label(p,text="Имена в редакторе   "+", ".join(f"{k} → {v}" for k,v in renamed.items())).grid(
                row=row,columnspan=2,sticky="w")
            row += 1
        self.issue = tk.StringVar(p)
        ttk.Label(p,textvariable=self.issue,foreground="#a12f24",wraplength=620).grid(row=row,columnspan=2,sticky="w")
        def accept():
            try:
                result = bind_ports(entry,{k:v.get() for k,v in self.inputs.items()},
                                    {k:v.get() for k,v in self.outputs.items()})
            except (ValueError,KeyError,TypeError) as exc:
                self.issue.set(str(exc))
                return
            self.close()
            apply(result)
        buttons = ttk.Frame(p)
        buttons.grid(row=row+1,columnspan=2,sticky="e",pady=5)
        ttk.Button(buttons,text="Отмена",command=self.close).pack(side="left",padx=4)
        ttk.Button(buttons,text="Применить соответствие",command=accept).pack(side="left")


class ModelLibraryDialog:
    def __init__(self,owner,kind=None,db=None):
        self.owner,self.db = owner,db or Library()
        self.win,self.close = modal(owner.win,"Библиотека моделей · Network Studio")
        self.win.geometry(f"{min(1020,self.win.winfo_screenwidth()-35)}x{min(635,self.win.winfo_screenheight()-90)}")
        p = ttk.Frame(self.win,padding=12)
        p.pack(fill="both",expand=True)
        p.columnconfigure(0,weight=1)
        p.rowconfigure(2,weight=1)
        tools = ttk.Frame(p)
        tools.grid(row=0,column=0,sticky="ew",pady=(0,8))
        tools.columnconfigure(1,weight=1)
        self.query = tk.StringVar(p)
        self.kind = tk.StringVar(p,value=KINDS.get(kind,"Все типы"))
        self.group = tk.StringVar(p,value="Все источники")
        ttk.Label(tools,text="Поиск").grid(row=0,column=0,sticky="w",padx=(0,5))
        search = ttk.Entry(tools,textvariable=self.query)
        search.grid(row=0,column=1,sticky="ew")
        for idx,(var,choices) in enumerate(((self.kind,("Все типы",*KINDS.values())),
                                            (self.group,("Все источники",PERSONAL,PROJECT,MNIST,NATIVE,EXAMPLES))),2):
            box = ttk.Combobox(tools,textvariable=var,values=choices,state="readonly",width=21)
            box.grid(row=0,column=idx,padx=(6,0))
        ttk.Button(tools,text="Импорт…",command=self.import_files).grid(row=0,column=4,padx=(6,0))
        ttk.Button(tools,text="Обновить",command=self.reload).grid(row=0,column=5,padx=(4,0))
        panes = ttk.Panedwindow(p,orient="horizontal")
        panes.grid(row=2,column=0,sticky="nsew")
        left = ttk.Frame(panes)
        left.rowconfigure(0,weight=1)
        left.columnconfigure(0,weight=1)
        self.tree = ttk.Treeview(left,columns=("name","type","source"),show="headings",selectmode="browse",height=12)
        self.tree.heading("name",text="Модель")
        self.tree.heading("type",text="Тип")
        self.tree.heading("source",text="Источник")
        self.tree.column("source",width=78,minwidth=62,stretch=False)
        self.tree.column("name",width=217,minwidth=95)
        self.tree.column("type",width=68,minwidth=52,stretch=False)
        self.tree.grid(row=0,column=0,sticky="nsew")
        scroll = ttk.Scrollbar(left,orient="vertical",command=self.tree.yview)
        scroll.grid(row=0,column=1,sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        panes.add(left,weight=1)
        detail = ttk.Frame(panes,padding=(10,0,0,0))
        detail.columnconfigure(0,weight=1)
        detail.rowconfigure(2,weight=1)
        self.title = tk.StringVar(p)
        self.origin = tk.StringVar(p)
        ttk.Label(detail,textvariable=self.title,font=("Segoe UI",12,"bold"),wraplength=570).grid(row=0,column=0,sticky="w")
        ttk.Label(detail,textvariable=self.origin,foreground="#506671",wraplength=570).grid(row=1,column=0,sticky="w",pady=(2,6))
        self.pages = ttk.Notebook(detail)
        self.pages.grid(row=2,column=0,sticky="nsew")
        a,b = ttk.Frame(self.pages),ttk.Frame(self.pages)
        self.pages.add(a,text="Уравнения для MNIST")
        self.pages.add(b,text="Исходная модель")
        self.preview = text_pane(a)
        self.reference = text_pane(b)
        self.source_btn = ttk.Button(b,text="Открыть исходный опыт…",command=self.open_original)
        self.source_btn.grid(row=1,column=0,sticky="w",pady=4)
        panes.add(detail,weight=6)
        self.note = tk.StringVar(p)
        self.status = ttk.Label(p,textvariable=self.note,wraplength=910)
        self.status.grid(row=3,column=0,sticky="w",pady=6)
        actions = ttk.Frame(p)
        actions.grid(row=4,column=0,sticky="ew")
        self.buttons = {}
        for label,fn,side in (("Редактировать…",self.edit,"left"),("Создать копию…",self.duplicate,"left"),
                              ("Скопировать текст",self.copy_text,"left"),("Выбрать для проекта",self.choose,"right")):
            button = ttk.Button(actions,text=label,command=fn)
            button.pack(side=side,padx=3)
            self.buttons[label] = button
        ttk.Button(actions,text="Закрыть",command=self.close).pack(side="right",padx=3)
        self.rows = {}
        for var in (self.query,self.kind,self.group):
            var.trace_add("write",lambda *_:self.filter())
        self.tree.bind("<<TreeviewSelect>>",lambda _:self.show())
        self.tree.bind("<Double-1>",lambda e:self.choose() if self.tree.identify_row(e.y) else None)
        self.tree.bind("<Return>",lambda _:self.choose())
        self.win.bind("<Control-f>",lambda _:search.focus_set())
        self.reload()
        search.focus_set()

    def message(self,msg,error=False):
        self.status.configure(foreground="#aa3427" if error else "#285f59")
        self.note.set(msg)

    def reload(self,selected=None):
        try:
            self.rows = dict(self.db.factory)
            self.rows.update((r.key,r) for r in self.db.personal())
            if self.owner.source_project is not None:
                for index,r in enumerate(self.db.read_project(self.owner.source_project,"Открытый проект")):
                    key = "source:"+str(index)
                    self.rows[key] = replace(r,key=key,group=PROJECT)
            for kind,tab in self.owner.tabs.items():
                if tab.name.get().strip():
                    r = tab.as_entry()
                    key = "project:"+kind
                    self.rows[key] = replace(r,key=key,group=PROJECT)
            self.filter(selected)
        except (OSError,ValueError,TypeError,KeyError,sqlite3.Error) as exc:
            self.filter()
            self.message(str(exc),True)

    def selected(self):
        items = self.tree.selection()
        return self.rows.get(items[0]) if items else None

    def filter(self,preferred=None):
        old = self.tree.selection()
        key = preferred or (old[0] if old else None)
        self.tree.delete(*self.tree.get_children())
        query = self.query.get().strip().casefold()
        short = {MNIST:"MNIST",NATIVE:"Программа",EXAMPLES:"Пример",PERSONAL:"Личная",PROJECT:"Проект"}
        for r in self.rows.values():
            kind = KINDS[r.model["kind"]]
            if self.kind.get() not in ("Все типы",kind) or self.group.get() not in ("Все источники",r.group):
                continue
            if query not in (r.title+" "+r.model["id"]+" "+kind+" "+r.group).casefold():
                continue
            self.tree.insert("","end",iid=r.key,values=(r.title,kind,short[r.group]))
        items = self.tree.get_children()
        if items:
            key = key if key in items else items[0]
            self.tree.selection_set(key)
            self.tree.focus(key)
            self.tree.see(key)
        self.show()
        self.message(f"Найдено моделей · {len(items)}" if items else "Совпадений нет. Измените поиск, тип или источник.")

    def show(self):
        entry = self.selected()
        for button in self.buttons.values():
            button.state(["!disabled"] if entry else ["disabled"])
        self.source_btn.grid_remove()
        self.title.set(entry.title if entry else "")
        self.origin.set((entry.group+"   ·   "+entry.model["id"]) if entry else "")
        if not entry:
            show_text(self.preview,"")
            show_text(self.reference,"")
            return
        base = self.db.originals(entry)
        note = entry.note or (base.note if base else "")
        if portable(entry.model):
            content = ("Подключение в MNIST\n"+note+"\n\n" if note else "")+describe(entry.model,entry.carry)
        else:
            content = ("Настройте соответствие входов и выходов при выборе модели. Исходные уравнения доступны на соседней вкладке.\n\n"
                       +describe(entry.model,entry.carry))
        show_text(self.preview,content)
        source = entry.source or (base.source if base else "")
        ref = entry.reference or (base.reference if base else "")
        if isinstance(ref,dict):
            ref = describe(ref)
        if not ref:
            ref = describe(base.model,base.carry) if base else describe(entry.model,entry.carry)
        show_text(self.reference,(("Источник\n"+source+"\n\n") if source else "")+ref)
        if base and (base.preset is not None or base.group==EXAMPLES):
            self.source_btn.grid()

    def open_original(self):
        entry = self.selected()
        base = self.db.originals(entry) if entry else None
        if not base:
            return
        for exe in (HERE.parent/"network_studio.exe",HERE.parent/"build/Release/network_studio.exe"):
            if exe.is_file():
                break
        else:
            self.message("Для исходного опыта откройте библиотеку из Windows-сборки Network Studio.",True)
            return
        args = ["--preset",str(base.preset),"--inspect-model",base.model["kind"]] if base.preset is not None else [str(HERE/"examples/closed_loop.json")]
        try:
            subprocess.Popen([str(exe),*args],cwd=exe.parent)
            self.message("Исходный опыт открыт в отдельном окне Network Studio.")
        except OSError as exc:
            self.message(str(exc),True)

    def reveal(self,entry,msg):
        self.query.set("")
        self.kind.set(KINDS[entry.model["kind"]])
        self.group.set(PERSONAL)
        self.reload(entry.key)
        self.pages.select(0)
        self.message(msg)

    def user_names(self,entry):
        return [r.model["id"] for r in self.db.personal() if r.model["kind"]==entry.model["kind"]]

    def edit(self,entry=None):
        entry = entry or self.selected()
        if entry and not portable(entry.model):
            return BindDialog(self.win,entry,self.edit)
        if entry:
            try:
                return ItemEditor(self,entry)
            except (OSError,ValueError,sqlite3.Error) as exc:
                self.message(str(exc),True)

    def duplicate(self,entry=None):
        entry = entry or self.selected()
        if entry and not portable(entry.model):
            return BindDialog(self.win,entry,self.duplicate)
        if not entry:
            return
        def copy_as(name):
            clone = replace(entry,model=dict(copy.deepcopy(entry.model),id=name),
                            based_on=entry.based_on or (entry.key if entry.key in self.db.factory else ""))
            saved = self.db.store(clone)
            self.reveal(saved,"Создана отдельная модель. Её уравнения можно изменить.")
        try:
            name = new_name(entry.model["id"],self.user_names(entry))
            return NameDialog(self.win,"Создать копию модели",name,copy_as)
        except (ValueError,OSError,sqlite3.Error) as exc:
            self.message(str(exc),True)

    def copy_text(self):
        widget = self.preview if self.pages.index("current")==0 else self.reference
        text = widget.get("1.0","end-1c").strip()
        if text:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
            self.message("Текст открытой карточки скопирован.")

    def choose(self,entry=None):
        entry = entry or self.selected()
        if entry and not portable(entry.model):
            return BindDialog(self.win,entry,self.choose)
        if entry:
            try:
                check_entry(entry)
                base_key = entry.based_on or (entry.key if entry.key in self.db.factory else "")
                self.owner.select_entry(replace(entry,based_on=base_key))
            except (ValueError,KeyError,TypeError) as exc:
                self.message(str(exc),True)
                return
            self.close()

    def import_files(self):
        files = filedialog.askopenfilenames(parent=self.win,title="Модели или проекты Network Studio",
            filetypes=[("Модели и проекты",("*.nsmodel","*.nsmnist","*.json")),("Все файлы","*.*")])
        if not files:
            return
        try:
            pending = [row for file in files for row in self.db.read_file(Path(file))]
            ready = []
        except (OSError,ValueError,KeyError,TypeError) as exc:
            self.message(str(exc),True)
            return
        def advance(mapped=None):
            if mapped:
                ready.append(mapped)
            try:
                while pending:
                    entry = pending.pop(0)
                    if not portable(entry.model):
                        return BindDialog(self.win,entry,advance)
                    ready.append(check_entry(entry))
                saved = self.db.import_all(ready)
                self.reveal(saved[0],f"Моделей в импорте · {len(saved)}. Они доступны в разделе «Моя библиотека».")
            except (ValueError,KeyError,TypeError,OSError,sqlite3.Error) as exc:
                self.message(str(exc),True)
        return advance()

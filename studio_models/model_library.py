"""Persistent per-user library and explicit port bindings for imported equation models."""
from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import sqlite3

from app import load
from language import ModelType, expression, UNITS
from library_models import Entry, PERSONAL, PROJECT, builtins
from mnist_equations import INPUTS, KINDS, OUTPUTS, blank_type, check_type


def default_library():
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local"/"share")
    return root/"NetworkStudio"/"ModelLibrary"/"models.sqlite3"


def normalise(raw):
    if not isinstance(raw,dict) or raw.get("kind") not in KINDS or not isinstance(raw.get("id"),str):
        raise ValueError("Для модели укажите тип и имя.")
    raw = copy.deepcopy(raw)
    for section in ("states","parameters","events","inputs","outputs"):
        rows = raw.setdefault(section,[])
        if not isinstance(rows,list) or any(not isinstance(item,dict) for item in rows):
            raise ValueError(f"Раздел {section} должен содержать строки модели.")
    for section in ("states","parameters","inputs","outputs"):
        for item in raw[section]:
            item.setdefault("unit","1")
    return raw


def check_entry(entry):
    kind = entry.model["kind"]
    typ = check_type(entry.model,kind)
    if entry.carry and (kind!="neuron" or entry.carry not in typ.states):
        raise ValueError("Перенос между изображениями требует существующую координату нейрона.")
    return entry


def unpack(raw,carry=None,source=""):
    raw = normalise(raw)
    info = raw.pop("studio_library",{})
    if not isinstance(info,dict):
        raise ValueError("Некорректное описание происхождения модели.")
    if any(not isinstance(info.get(key,""),str) for key in ("based_on","source","note","carry")):
        raise ValueError("Некорректные поля карточки модели.")
    ref = info.get("reference","")
    if not isinstance(ref,(str,dict)):
        raise ValueError("Неверное описание исходной модели.")
    if isinstance(ref,dict):
        ModelType(normalise(ref),require_states=False)
    return Entry("",raw["id"],PROJECT,raw,carry=info.get("carry","") if carry is None else carry,
                 based_on=info.get("based_on",""),source=info.get("source") or source,
                 note=info.get("note",""),reference=info.get("reference",""))


def pack(entry):
    raw = copy.deepcopy(entry.model)
    info = {k:getattr(entry,k) for k in ("carry","based_on","source","note","reference") if getattr(entry,k)}
    if info:
        raw["studio_library"] = info
    return raw


def new_name(base,occupied,suffix="_Copy"):
    occupied = {name.casefold() for name in occupied}
    count = 1
    while True:
        tail = suffix if count==1 else f"{suffix}{count}"
        name = base[:63-len(tail)]+tail
        if name.casefold() not in occupied:
            return name
        count += 1


class Library:
    def __init__(self,path=None):
        self.path = Path(path) if path is not None else default_library()
        self.factory = builtins()

    @contextmanager
    def connection(self,write=False):
        if write:
            self.path.parent.mkdir(parents=True,exist_ok=True)
        db = sqlite3.connect(self.path,timeout=4)
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS models (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
                    payload TEXT NOT NULL, revision INTEGER NOT NULL, UNIQUE(kind,name))""")
            yield db
            if write:
                db.commit()
        finally:
            db.close()

    def personal(self):
        if not self.path.exists():
            return []
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='models'").fetchone():
                return []
            rows = db.execute("SELECT id,payload,revision FROM models ORDER BY name COLLATE NOCASE").fetchall()
        return [self.from_row(*r) for r in rows]

    @staticmethod
    def from_row(rowid,payload,revision):
        entry = unpack(json.loads(payload))
        return replace(entry,key="user:"+str(rowid),group=PERSONAL,revision=revision)

    @staticmethod
    def payload(entry):
        if not entry.reference and not entry.based_on:
            entry = replace(entry,reference=entry.model)
        return json.dumps(pack(entry),ensure_ascii=False,allow_nan=False,sort_keys=True)

    def store(self,entry,previous=None):
        """Save exactly the revision opened by the editor. Editing a factory item creates a personal item."""
        check_entry(entry)
        kind,name = entry.model["kind"],entry.model["id"]
        payload = self.payload(entry)
        try:
            with self.connection(True) as db:
                if previous is not None:
                    if previous.group!=PERSONAL or not previous.key.startswith("user:"):
                        raise ValueError("Для записи выберите личную версию.")
                    rowid = int(previous.key.split(":")[1])
                    revision = previous.revision+1
                    cur = db.execute("UPDATE models SET name=?,payload=?,revision=? WHERE id=? AND kind=? AND revision=?",
                                     (name,payload,revision,rowid,kind,previous.revision))
                    if cur.rowcount!=1:
                        raise ValueError("Эту модель уже изменили в другом окне. Обновите список или сохраните независимую копию.")
                else:
                    cur = db.execute("INSERT INTO models(kind,name,payload,revision) VALUES(?,?,?,1)",(kind,name,payload))
                    rowid,revision = cur.lastrowid,1
        except sqlite3.IntegrityError:
            raise ValueError(f"В личной библиотеке уже есть {KINDS[kind].lower()} «{name}». Введите другое имя.") from None
        return self.from_row(rowid,payload,revision)

    def import_all(self,entries):
        for entry in entries:
            check_entry(entry)
        if not entries:
            raise ValueError("Файл не содержит моделей нейрона, астроцита или синапса.")
        added = []
        # The set of models in a project is imported in one transaction.
        with self.connection(True) as db:
            for entry in entries:
                kind,name = entry.model["kind"],entry.model["id"]
                row = db.execute("SELECT id,payload,revision FROM models WHERE kind=? AND name=?",(kind,name)).fetchone()
                if row:
                    old = self.from_row(*row)
                    if old.model==entry.model and old.carry==entry.carry:
                        added.append(old)
                        continue
                    candidates = [self.from_row(*r) for r in db.execute("SELECT id,payload,revision FROM models WHERE kind=?",(kind,))]
                    names = {r.title.casefold():r for r in candidates}
                    used = {name.casefold()}
                    while True:
                        candidate = new_name(name,used,"_Import")
                        twin = names.get(candidate.casefold())
                        if twin is None or (twin.model==dict(entry.model,id=twin.title) and twin.carry==entry.carry):
                            break
                        used.add(candidate.casefold())
                    if twin:
                        added.append(twin)
                        continue
                    name = candidate
                    entry = replace(entry,model=dict(entry.model,id=name))
                payload = self.payload(entry)
                rowid = db.execute("INSERT INTO models(kind,name,payload,revision) VALUES(?,?,?,1)",(kind,name,payload)).lastrowid
                added.append(self.from_row(rowid,payload,1))
        return added

    def originals(self,entry):
        return self.factory.get(entry.based_on or entry.key)

    def read_file(self,path):
        return self.read_project(load(path),Path(path).name)

    def read_project(self,data,source):
        if not isinstance(data,dict):
            raise ValueError("Выберите файл модели или проекта Network Studio.")
        if "equation_models" in data:
            spec = data["equation_models"]
            if not isinstance(spec,dict):
                raise ValueError("Раздел уравнений MNIST должен содержать три модели.")
            return [unpack(spec[k],spec.get("carry","") if k=="neuron" else "",source) for k in KINDS]
        if data.get("format")=="studio-author-1":
            types = data.get("types",[])
        elif data.get("format")=="studio-mnist-1":
            keys = ("mnist-lif","mnist-neutral","mnist-pair")
            rows = [replace(self.factory[k],based_on=k) for k in keys]
            if data.get("calcium_control") and data.get("astro_model"):
                rows.extend([self.import_type(data["astro_model"],source),
                             replace(self.factory["mnist-calcium-stdp"],based_on="mnist-calcium-stdp")])
            return rows
        elif data.get("kind") in KINDS:
            types = [data]
        else:
            raise ValueError("Поддерживаются отдельные .nsmodel, проекты .nsmnist и файлы авторских уравнений Network Studio.")
        if not isinstance(types,list) or any(not isinstance(t,dict) for t in types):
            raise ValueError("В проекте ожидается список моделей.")
        return [self.import_type(t,source) for t in types if t.get("kind") in KINDS]

    def import_type(self,raw,source):
        entry = unpack(raw,source=source)
        ModelType(entry.model,require_states=False)
        for key,item in self.factory.items():
            if isinstance(item.reference,dict) and normalise(item.reference)==entry.model:
                return replace(item,based_on=key)
        if not entry.reference and not entry.based_on:
            entry = replace(entry,reference=copy.deepcopy(raw))
        return entry


def portable(raw):
    kind = raw["kind"]
    return all({p["name"]:p.get("unit","1") for p in raw.get(key,[])} ==
               {n:u for n,(u,_) in contract[kind].items()}
               for key,contract in (("inputs",INPUTS),("outputs",OUTPUTS)))


def local_names(raw):
    kind = raw["kind"]
    names = [s["name"] for key in ("states","parameters") for s in raw[key]]
    reserved = set(INPUTS[kind])|set(OUTPUTS[kind])
    taken = set(names)|reserved
    rename = {}
    for name in names:
        if name in reserved:
            dest = new_name(name,taken,"_local")
            rename[name] = dest
            taken.add(dest)
    return rename


def translate(text,names):
    return re.sub(r"\b[A-Za-z][A-Za-z0-9_]*\b",lambda m:names.get(m[0],m[0]),text)


def bind_ports(entry,inputs,outputs):
    """User chooses substitutions from source inputs to dimension-checked protocol expressions."""
    raw,kind = entry.model,entry.model["kind"]
    orig = ModelType(raw,require_states=False)
    renamed = local_names(raw)
    adapted = blank_type(kind)
    adapted.update(id=raw["id"],version=raw.get("version",1))
    for section in ("states","parameters"):
        adapted[section] = [dict(x,name=renamed.get(x["name"],x["name"])) for x in raw[section]]
    symbols = {k:orig.symbols[k] for k in ("time_ms","dt_ms")}
    for row in adapted["states"]+adapted["parameters"]+adapted["inputs"]:
        symbols[row["name"]] = UNITS[row.get("unit","1")][1]
    sub = dict(renamed)
    for item in raw["inputs"]:
        name = item["name"]
        source = inputs[name].strip()
        expression(source,symbols,orig.symbols[name],f"Вход {name}")
        sub[name] = f"({source})"
    for row in adapted["states"]:
        row["rhs"] = translate(row["rhs"],sub)
    adapted["events"] = [dict(ev,when=translate(ev["when"],sub),set=[
        dict(ac,name=renamed.get(ac["name"],ac["name"]),expr=translate(ac["expr"],sub)) for ac in ev.get("set",[])])
        for ev in raw["events"]]
    all_symbols = {**sub,**{o["name"]:"("+translate(o["expr"],sub)+")" for o in raw["outputs"]}}
    for out in adapted["outputs"]:
        out["expr"] = translate(outputs[out["name"]].strip(),all_symbols)
    bindings = [f"{k} ← {v}" for k,v in inputs.items()]+[f"{k} = {v}" for k,v in outputs.items()]
    return check_entry(replace(entry,model=adapted,carry=renamed.get(entry.carry,entry.carry),
                               reference=entry.reference or raw,note="Подключение к MNIST · "+", ".join(bindings)))


def describe(raw,carry=""):
    kind = raw["kind"]
    lines = [KINDS[kind]+" · "+raw["id"]]
    if raw.get("states"):
        lines.extend(["","Состояния и уравнения"])
    for s in raw.get("states",[]):
        lines.extend([f"{s['name']} [{s.get('unit','1')}]   начальное значение {s['initial']}",
                      f"d({s['name']})/dt = {s['rhs']}"])
    if carry:
        lines.append("Перенос между обучающими изображениями · "+carry)
    for title,key in (("Выходы","outputs"),("События","events"),("Параметры","parameters"),("Входы","inputs")):
        rows = raw.get(key,[])
        if not rows:
            continue
        lines.extend(["",title])
        for r in rows:
            if key=="events":
                mode = {"level":"пока истинно","rising":"переход в истину","falling":"переход в ложь"}[r.get("direction","level")]
                lines.append(r["when"]+"   ("+mode+")")
                lines.extend("    "+s["name"]+" ← "+s["expr"] for s in r.get("set",[]))
            else:
                value = "" if key=="inputs" else " = "+str(r["value"] if key=="parameters" else r["expr"])
                lines.append(f"{r['name']} [{r.get('unit','1')}]{value}")
    if kind=="neuron":
        lines.append("spike [1] · срабатывание события")
    return "\n".join(lines)

"""Exercise manual authoring and the MNIST runner through the graphical controls."""
import argparse
from pathlib import Path
import sys
import time
import tkinter as tk
from unittest.mock import patch

from app import load
from editor import Editor
from equation_editor import caption
from verify_mnist_builder import button
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from studio_models.digits.test_equations import manual_models


def verify(folder, gpu, full_starts):
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda typ,value,tb: errors.append(str(value))
    ui = Editor(root,None)
    root.update()
    def wait(condition,timeout=300):
        deadline = time.monotonic()+timeout
        while not condition():
            root.update()
            assert not errors,errors
            if time.monotonic()>deadline:
                raise TimeoutError(ui.status.get())
            time.sleep(.025)
        root.update()
    def save(filename):
        with patch("tkinter.filedialog.asksaveasfilename",return_value=str(filename)):
            button(root,"Сохранить как…").invoke()
        return load(filename)
    try:
        # Construct each row in the same initially empty form opened by the toolbar.
        from equation_editor import EquationEditor,RowDialog
        dialogs = []
        def capture(cls):
            def create(*args):
                obj = cls(*args)
                dialogs.append(obj)
                return obj
            return create
        spec = manual_models()
        with patch("equation_editor.EquationEditor",side_effect=capture(EquationEditor)), \
             patch("equation_editor.RowDialog",side_effect=capture(RowDialog)):
            button(root,"Свои уравнения MNIST…").invoke()
            sheet = dialogs.pop()
            button(sheet.win,"Подключить к MNIST").invoke()
            assert sheet.win.winfo_exists() and sheet.note.get()
            for kind,tab in sheet.tabs.items():
                sheet.book.select(tab.page)
                assert tab.name.get()=="" and all(not tab.raw[k] for k in ("states","events","parameters"))
                model = spec[kind]
                tab.name.set(model["id"])
                for sec,key in enumerate(("states","parameters","events")):
                    page = tab.sections.nametowidget(tab.sections.tabs()[sec])
                    tab.sections.select(page)
                    for row in model[key]:
                        button(page,"Добавить…").invoke()
                        edit = dialogs.pop()
                        for k,var in edit.fields.items():
                            var.set(caption(row[k]) if k=="direction" else str(row[k]))
                        for action in row.get("set",[]):
                            button(edit.win,"+ Присваивание").invoke()
                            s,f = edit.actions[-1]
                            s.set(action["name"])
                            f.set(action["expr"])
                        button(edit.win,"Сохранить строку").invoke()
                        assert not edit.win.winfo_exists(),edit.issue.get()
                tab.sections.select(3)
                for out in model["outputs"]:
                    tab.outputs[out["name"]].set(out["expr"])
                if kind=="synapse":
                    tab.outputs["current"].set("pre*w")
                    button(tab.page,"Проверить модель").invoke()
                    assert "единицы" in sheet.note.get()
                    tab.outputs["current"].set(model["outputs"][0]["expr"])
                button(tab.page,"Проверить модель").invoke()
                assert "проверены" in sheet.note.get(),sheet.note.get()
                with patch("tkinter.filedialog.asksaveasfilename",return_value=str(folder/(kind+".nsmodel"))):
                    button(tab.page,"Сохранить модель…").invoke()
                tab.name.set("Temp")
                with patch("tkinter.filedialog.askopenfilename",return_value=str(folder/(kind+".nsmodel"))):
                    button(tab.page,"Открыть модель…").invoke()
                assert tab.name.get()==model["id"]
            button(sheet.win,"Подключить к MNIST").invoke()
            assert not sheet.win.winfo_exists(),sheet.note.get()
        for n in (225,400):
            controls = ui.mnist_controls
            controls.values["outputs"].set(str(n))
            cfg = save(folder/f"equations-{n}.nsmnist")
            assert cfg["equation_models"]==spec and cfg["preset"]=="full" and cfg["repeats"]==5
            ui.open(folder/f"equations-{n}.nsmnist")
            assert ui.config==cfg
            ui.tabs.select(ui.graph)
            ui.show_fragment()
            assert ui.mnist_topology.outputs==n and ui.mnist_topology.cell_name==spec["neuron"]["id"]
            assert spec["synapse"]["id"] in ui.mnist_topology.design_info["text"]
        from verify_mnist_builder import enter
        from mnist_builder import NetworkBuilder
        button(root,"Задать схему вручную…").invoke()
        root.update()
        builder = next(w for w in root.winfo_children() if isinstance(w,NetworkBuilder))
        for group,values in (
            ("populations",dict(id="Pixels",kind="Пуассоновские пиксели",size=784)),
            ("populations",dict(id="Readout",kind="Нейроны · MyNeuron",size=225)),
            ("projections",dict(id="Feed",kind="Пластическое возбуждение",source="Pixels",target="Readout",pattern="Все со всеми")),
            ("projections",dict(id="Inhib",kind="Боковое торможение",source="Readout",target="Readout",pattern="Все, кроме самосвязей")),
            ("rules",dict(id="Plain",role="STDP",projection="Feed",eta_pre=.0001,eta_post=.01,factor="Единица")),
            ("rules",dict(id="Repair",role="A-STDP",projection="Feed",eta_pre=.0002,eta_post=.02,
                          factor="Степень отношения w / Q98",power=3))):
            builder.add_buttons[group].invoke()
            root.update()
            enter(builder.dialog,values)
        builder.apply_button.invoke()
        assert not builder.winfo_exists(),builder.error.get()
        designed = save(folder/"hand-wired.nsmnist")
        assert designed["outputs"]==225 and designed["equation_models"]==spec
        assert designed["network_design"]["rules"][1]["power"]==3
        fresh = ui.edit_equations()
        with patch("tkinter.messagebox.askyesno",return_value=True):
            button(fresh.win,"Начать с нуля…").invoke()
        assert all(not tab.name.get() and not tab.raw["states"] for tab in fresh.tabs.values())
        fresh.close()
        assert ui.config["equation_models"]==spec
        print("PASS blank form, row entry, model files, project round-trip, hand-wired graph and both sizes",flush=True)
        if not gpu:
            return
        wait(lambda:bool(ui.device_ids))
        assert "RTX 3070" in ui.device_name.get(),ui.device_name.get()
        if full_starts:
            for n in (225,400):
                ui.open(folder/f"equations-{n}.nsmnist")
                ctrl = ui.mnist_controls
                ctrl.interval.set("4")
                out = folder/f"full-{n}"
                ui.output.set(str(out))
                stages = (4,8) if n==225 else (4,)
                for target in stages:
                    if target>4:
                        with patch("tkinter.filedialog.askdirectory",return_value=str(out)):
                            button(root,"Открыть прерванный опыт…").invoke()
                        ui.mnist_controls.interval.set("4")
                    button(root,"Запуск / продолжить").invoke()
                    def ready():
                        if ui.job is None:
                            raise RuntimeError(ui.status.get()+" "+ui.report.get("1.0","end")[-2800:])
                        path = out/"progress.json"
                        return path.exists() and load(path).get("checkpoint_image",0)>=target
                    wait(ready,420)
                    button(root,"Остановить").invoke()
                    wait(lambda:ui.job is None)
                p = load(out/"progress.json")
                manifest = load(out/".mnist-state/identity.json")
                assert p["phase_images"]==60000 and p["checkpoint_image"]>=stages[-1]
                assert "RTX 3070" in manifest["engine"]["gpu"]
                print("PASS full dataset",n,p["checkpoint_image"],"training images, same three CUDA models;",manifest["engine"]["cuda_graph"],flush=True)
        ui.open(folder/"equations-225.nsmnist")
        ctrl = ui.mnist_controls
        ctrl.dataset.set("Короткий MNIST")
        ctrl.data.set("")
        ctrl.values["bins"].set("80")
        ctrl.values["repeats"].set("1")
        ctrl.values["recovery_epochs"].set("1")
        ui.output.set(str(folder/"smoke"))
        button(root,"Проверить").invoke()
        wait(lambda:ui.job is None)
        assert "пройдена" in ui.status.get(),ui.status.get()
        button(root,"Запуск / продолжить").invoke()
        wait(lambda:ui.job is None,420)
        if not (folder/"smoke/summary.json").exists():
            raise AssertionError(ui.status.get()+" "+ui.report.get("1.0","end")[-3500:])
        summary = load(folder/"smoke/summary.json")
        assert summary["config"]["equation_models"]==spec and summary["topology"]["astrocytes"]==225
        assert list(summary["equal_budget"])==["stdp","astdp"] and summary["engine"]["backend"]=="genn"
        assert summary["observations"]["output_spikes"]>0 and "delta =" in ui.report.get("1.0","end")
        print("PASS completed short GPU run",summary["observations"],"equal budget",summary["equal_budget"],flush=True)
        changed = ui.edit_equations()
        changed.tabs["neuron"].name.set("ReplayNeuron")
        button(changed.win,"Подключить к MNIST").invoke()
        with patch("tkinter.filedialog.askdirectory",return_value=str(folder/"smoke")):
            button(root,"Взять входы завершённого опыта…").invoke()
        assert ui.config["equation_models"]["neuron"]["id"]=="ReplayNeuron"
        assert Path(ui.inputs.get())==folder/"smoke" and not ui.mnist_controls.resume.get()
        button(root,"Проверить").invoke()
        wait(lambda:ui.job is None)
        assert "пройдена" in ui.status.get(),ui.status.get()
        print("PASS replay with a different authored model from the GUI",flush=True)
        assert not errors,errors
    finally:
        ui.close()


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--gpu",action="store_true")
    p.add_argument("--full-starts",action="store_true")
    args = p.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    verify(args.output.resolve(),args.gpu,args.full_starts)

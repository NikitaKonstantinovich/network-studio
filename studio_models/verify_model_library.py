"""Round-trip the graphical model library and check the numerical meaning of its factory cards."""
import argparse
import copy
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

import numpy as np

from app import load, save
from digits.data import ROOT
from digits.equation_network import EquationReference
from digits.network import Reference
from editor import Editor
from library_models import PERSONAL, PROJECT
from mnist_equations import CoupledModels, FORMAT
from model_library import Library, bind_ports, check_entry, portable
from verify_mnist_builder import button


def bundle(cards,keys):
    items = [cards[k] for k in keys]
    return CoupledModels({"format":FORMAT, "carry":items[0].carry, **{r.model["kind"]:r.model for r in items}})


def numerical(cards,gpu=False):
    for entry in cards.values():
        check_entry(entry)
    triples = [("mnist-lif","mnist-neutral","mnist-pair"),
               ("native-hh","native-ip3","native-stp"),
               ("native-izh","mnist-recovery","native-tm"),
               ("example-lif","example-ca","example-exp"),
               ("native-izh","mnist-neutral","native-exp"),
               ("mnist-lif","mnist-neutral","mnist-stdp"),
               ("mnist-lif","mnist-recovery","mnist-calcium-stdp")]
    for index,keys in enumerate(triples):
        models = bundle(cards,keys)
        n,bins = 6,40
        engine = EquationReference(models,None)
        tested = []
        if index==0:
            tested.append(Reference(n,bins))
        if gpu:
            from digits.equation_genn import EquationGenn
            tested.append(EquationGenn(models,None,n,bins,ROOT/"build/mnist-genn"))
        rng = np.random.default_rng(42)
        mask = rng.random((784,n))>.2
        w = rng.uniform(.03,.4,mask.shape)*mask
        carry = np.zeros(n)
        states = [(w.copy(),carry.copy()) for _ in tested]
        spikes = 0
        try:
            for rule in ("stdp",None,"astdp",None):
                raster = rng.random((bins,784))<.055
                expected = engine.present(raster,w,carry,mask,rule)
                spikes += expected.sum()
                for other,(weights,theta) in zip(tested,states):
                    result = other.present(raster,weights,theta,mask,rule)
                    np.testing.assert_array_equal(result,expected)
                    np.testing.assert_allclose(weights,w,rtol=0,atol=3e-12)
                    np.testing.assert_allclose(theta,carry,rtol=0,atol=3e-11)
            if index==0:
                assert spikes>0
            print("PASS equations",*keys,"spikes",spikes,flush=True)
        finally:
            for other in tested:
                if hasattr(other,"suspend"):
                    other.suspend()


def choose_row(lib,key):
    lib.query.set("")
    lib.kind.set("Все типы")
    lib.group.set("Все источники")
    lib.filter(key)
    assert lib.selected().key==key


def check_import(db,folder):
    raw = copy.deepcopy(db.factory["example-ca"].reference)
    raw["id"] = "CustomFilter"
    entry = db.import_type(raw,"my-project")
    assert not portable(entry.model)
    mapped = bind_ports(entry,{"glu":"max(0,drive/mV)"},{"gain":"ca"})
    assert mapped.reference==raw
    changed = copy.deepcopy(mapped)
    changed.model["parameters"][0]["value"] += 1
    original = db.import_all([mapped])[0]
    renamed = db.import_all([changed])[0]
    assert original.title=="CustomFilter" and renamed.title=="CustomFilter_Import"
    assert db.import_all([changed])[0].key==renamed.key
    path = folder/"legacy.nsmodel"
    save(path,mapped.model)
    assert db.read_file(path)[0].model==mapped.model
    keys = [p.key for p in db.personal()]
    try:
        db.import_all([replace(mapped,model=dict(mapped.model,id="NewOne")),replace(mapped,carry="typo")])
        raise AssertionError("import accepted invalid carry")
    except ValueError:
        pass
    assert keys==[p.key for p in db.personal()]


def graphical(folder,experiment,full_starts):
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda typ,value,tb: errors.append(repr(value))
    ui = Editor(root,None)
    root.update()
    dbfile = folder/"personal.sqlite3"
    def wait(check,timeout=420):
        deadline = time.monotonic()+timeout
        while not check():
            root.update()
            assert not errors,errors
            if time.monotonic()>deadline:
                raise TimeoutError(ui.status.get())
            time.sleep(.025)
        root.update()
    try:
        with patch("model_library.default_library",return_value=dbfile):
            lib = ui.open_library()
            sheet = lib.owner
            root.update()
            assert lib.tree.winfo_width()>180 and lib.preview.winfo_width()>240
            db = lib.db
            check_import(db,folder)
            for key,entry in db.factory.items():
                choose_row(lib,key)
                card = lib.edit()
                assert card and card.tab.validate(),key
                card.close()
            lib.group.set(PROJECT)
            assert lib.tree.get_children(), "models of open project"
            raw = copy.deepcopy(db.factory["example-ca"].reference)
            raw["id"] = "MappedFromFile"
            source = folder/"custom-model.nsmodel"
            save(source,raw)
            with patch("tkinter.filedialog.askopenfilenames",return_value=[str(source)]):
                binding = lib.import_files()
            binding.inputs["glu"].set("drive")
            binding.outputs["gain"].set("ca")
            button(binding.win,"Применить соответствие").invoke()
            assert binding.win.winfo_exists() and binding.issue.get()
            binding.inputs["glu"].set("max(0,drive/mV)")
            button(binding.win,"Применить соответствие").invoke()
            assert not binding.win.winfo_exists()
            assert lib.selected().title=="MappedFromFile" and lib.selected().reference==raw
            lib.group.set("Все источники")
            lib.kind.set("Все типы")
            lib.query.set("Ходж")
            assert lib.tree.get_children()==("native-hh",)
            assert "HH" in lib.title.get() and "d(v)/dt" in lib.preview.get("1.0","end")
            assert "vtrap" in lib.reference.get("1.0","end")
            with patch("library_dialog.subprocess.Popen") as launch:
                lib.open_original()
                assert launch.call_args.args[0][-4:]==["--preset","0","--inspect-model","neuron"]
            lib.pages.select(1)
            with patch.object(lib.win,"clipboard_clear"),patch.object(lib.win,"clipboard_append") as to_clip:
                button(lib.win,"Скопировать текст").invoke()
                assert "vtrap" in to_clip.call_args.args[0]
            name = lib.duplicate()
            name.name.set("HH_User")
            button(name.win,"Сохранить").invoke()
            assert not name.win.winfo_exists(),name.issue.get()
            original = lib.selected()
            assert original.title=="HH_User" and original.group==PERSONAL
            edit = lib.edit()
            edit.tab.sections.select(1)
            row = edit.tab.edit("parameters")
            row.fields["value"].set("1.25")
            button(row.win,"Сохранить строку").invoke()
            button(edit.win,"Сохранить в мою библиотеку").invoke()
            personal = lib.selected()
            assert personal.key==original.key and personal.revision==2
            assert personal.model["parameters"][0]["value"]==1.25
            assert db.factory["native-hh"].model["parameters"][0]["value"]==1
            try:
                db.store(original,original)
                raise AssertionError("stale edit overwrote newer changes")
            except ValueError:
                pass
            cancel = lib.edit()
            cancel.tab.name.set("Discard")
            button(cancel.win,"Отмена").invoke()
            assert all(e.title!="Discard" for e in Library(dbfile).personal())
            name = lib.duplicate()
            name.name.set("hh_user")
            button(name.win,"Сохранить").invoke()
            assert name.win.winfo_exists() and name.issue.get()
            name.close()
            choose_row(lib,"mnist-lif")
            base = lib.edit()
            base.tab.name.set("AdaptiveLocal")
            button(base.win,"Сохранить в мою библиотеку").invoke()
            assert lib.selected().carry=="theta" and lib.selected().based_on=="mnist-lif"
            choose_row(lib,"mnist-lif")
            button(lib.win,"Выбрать для проекта").invoke()
            assert sheet.tabs["neuron"].carry.get()=="theta"
            for key,kind in (("mnist-neutral","astrocyte"),("mnist-pair","synapse")):
                lib = sheet.open_library()
                choose_row(lib,key)
                button(lib.win,"Выбрать для проекта").invoke()
                assert sheet.tabs[kind].name.get()==db.factory[key].model["id"]
            nsmodel = folder/"AdaptiveLIF.nsmodel"
            tab = sheet.tabs["neuron"]
            with patch("tkinter.filedialog.asksaveasfilename",return_value=str(nsmodel)):
                button(tab.page,"Сохранить модель…").invoke()
            assert db.read_file(nsmodel)[0].carry=="theta"
            button(sheet.win,"Подключить к MNIST").invoke()
            assert not sheet.win.winfo_exists(),sheet.note.get()
            project = folder/"selected.nsmnist"
            with patch("tkinter.filedialog.asksaveasfilename",return_value=str(project)):
                button(root,"Сохранить как…").invoke()
            ui.open(project)
            spec = ui.config["equation_models"]
            assert spec["carry"]=="theta" and spec["neuron"]["studio_library"]["based_on"]=="mnist-lif"
            assert {k:m.name for k,m in CoupledModels(spec).types.items()}==dict(neuron="AdaptiveLIF",astrocyte="NoFeedback",synapse="PairedSTDP")
            lib = ui.open_library()
            lib.group.set(PROJECT)
            assert len(lib.tree.get_children())==3
            # Read a complete project through the same file dialog an end user uses.
            with patch("tkinter.filedialog.askopenfilenames",return_value=[str(project)]):
                button(lib.win,"Импорт…").invoke()
            assert len([r for r in db.personal() if r.title in ("AdaptiveLIF","NoFeedback","PairedSTDP")])==3
            sheet = lib.owner
            lib.close()
            sheet.close()
        assert not errors,errors
        print("PASS library search, model previews, copy, protected originals, editing, import, persistence and project selection",flush=True)
        if experiment or full_starts:
            wait(lambda:bool(ui.device_ids))
            assert "RTX 3070" in ui.device_name.get(),ui.device_name.get()
        if full_starts:
            for n in (225,400):
                ui.open(project)
                ctrl = ui.mnist_controls
                ctrl.dataset.set("Полный MNIST")
                ctrl.values["outputs"].set(str(n))
                ctrl.interval.set("4")
                out = folder/f"full-{n}"
                ui.output.set(str(out))
                button(root,"Запуск / продолжить").invoke()
                def checkpointed():
                    if ui.job is None:
                        raise AssertionError(ui.status.get()+" "+ui.report.get("1.0","end")[-2000:])
                    progress = out/"progress.json"
                    return progress.is_file() and load(progress).get("checkpoint_image",0)>=4
                wait(checkpointed,600)
                button(root,"Остановить").invoke()
                wait(lambda:ui.job is None)
                progress = load(out/"progress.json")
                manifest = load(out/".mnist-state/identity.json")
                assert progress["phase_images"]==60000 and progress["checkpoint_image"]>=4
                assert manifest["engine"]["model_ids"]["synapse"]=="PairedSTDP"
                print("PASS full dataset",n,manifest["engine"]["gpu"],"checkpoint",progress["checkpoint_image"],flush=True)
            ui.open(project)
        if experiment:
            ctrl = ui.mnist_controls
            ctrl.dataset.set("Короткий MNIST")
            ctrl.data.set("")
            ctrl.values["bins"].set("80")
            ctrl.values["repeats"].set("1")
            ctrl.values["recovery_epochs"].set("1")
            out = folder/"short-mnist"
            ui.output.set(str(out))
            button(root,"Проверить").invoke()
            wait(lambda:ui.job is None)
            assert "пройдена" in ui.status.get(),ui.status.get()
            button(root,"Запуск / продолжить").invoke()
            wait(lambda:ui.job is None,600)
            assert (out/"summary.json").exists(),ui.status.get()+" "+ui.report.get("1.0","end")[-2000:]
            summary = load(out/"summary.json")
            assert summary["config"]["equation_models"]==spec
            assert set(summary["equal_budget"])=={"stdp","astdp"} and summary["engine"]["backend"]=="genn"
            assert summary["observations"]["output_spikes"]>0
            print("PASS short MNIST",summary["engine"]["gpu"],summary["engine"]["model_ids"],summary["equal_budget"],flush=True)
        assert not errors,errors
    finally:
        ui.close()


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gpu",action="store_true",help="compare factory models on CPU and CUDA")
    p.add_argument("--experiment",action="store_true",help="complete a short two-arm MNIST run from the GUI")
    p.add_argument("--full-starts",action="store_true",help="reach a checkpoint on full MNIST at both output sizes")
    p.add_argument("--output",type=Path,help="new verification directory, including isolated personal library")
    args = p.parse_args()
    numerical(Library().factory,args.gpu)
    if args.output:
        args.output.mkdir(parents=True,exist_ok=False)
        graphical(args.output.resolve(),args.experiment,args.full_starts)
    else:
        with tempfile.TemporaryDirectory() as folder:
            graphical(Path(folder),args.experiment,args.full_starts)

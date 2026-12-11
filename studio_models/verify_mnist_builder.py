"""Exercise manual graph construction through the editor, without reading an MNIST example."""
import argparse
import json
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

from editor import Editor
from mnist_builder import NetworkBuilder
from mnist_design import compile_design


def walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from walk(child)


def button(widget, label):
    return next(w for w in walk(widget) if isinstance(w, ttk.Button) and w["text"] == label)


def enter(dialog, values):
    for key, value in values.items():
        dialog.vars[key].set(str(value))
        if isinstance(dialog.boxes[key], ttk.Combobox):
            dialog.boxes[key].event_generate("<<ComboboxSelected>>")
            dialog.update()
    dialog.save_button.invoke()
    assert not dialog.winfo_exists(), dialog.error.get()


def verify(directory, backend):
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda typ, val, tb: errors.append(str(val))
    editor = Editor(root, None)
    root.update()

    def wait(predicate, seconds=300):
        deadline = time.monotonic() + seconds
        while not predicate():
            root.update()
            assert not errors, errors
            if time.monotonic() > deadline:
                raise TimeoutError(editor.status.get())
            time.sleep(.025)
        root.update()

    def save(filename):
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(filename)):
            button(root, "Сохранить как…").invoke()
        return json.loads(filename.read_text(encoding="utf-8-sig"))

    try:
        # A fresh authored graph must not be constructed by loading an MNIST preset.
        with patch("mnist_controls.load", side_effect=AssertionError("Unexpected preset read")):
            button(root, "Собрать сеть MNIST…").invoke()
            root.update()
            builder = next(w for w in root.winfo_children() if isinstance(w, NetworkBuilder))
            assert all(not rows for rows in builder.design.values())
            builder.apply_button.invoke()
            assert builder.winfo_exists() and builder.error.get()
            for group, values in (
                ("populations", dict(id="Pixels", kind="Пуассоновские пиксели", size=784)),
                ("populations", dict(id="Winners", kind="Адаптивные LIF", size=225)),
                ("projections", dict(id="Feed", kind="Пластическое возбуждение", source="Pixels", target="Winners", pattern="Все со всеми")),
                ("projections", dict(id="Competition", kind="Боковое торможение", source="Winners", target="Winners", pattern="Все, кроме самосвязей")),
                ("rules", dict(id="Plain", role="STDP", projection="Feed", eta_pre=.0001, eta_post=.01, factor="Единица")),
                ("rules", dict(id="Repair", role="A-STDP", projection="Feed", eta_pre=.0001, eta_post=.01,
                               factor="Степень отношения w / Q98", power=2)),
            ):
                builder.add_buttons[group].invoke()
                root.update()
                enter(builder.dialog, values)
            builder.apply_button.invoke()
            assert not builder.winfo_exists(), builder.error.get()
            controls = editor.mnist_controls
            controls.dataset.set("Полный MNIST")
            controls.pick_dataset()
            for key, value in dict(seed=1203, bins=250, peak_hz=128, repeats=5, recovery_epochs=2).items():
                assert not controls.values[key].get()
                controls.values[key].set(str(value))
            controls.baseline.set("Лучшая из двух эпох по тесту")
            cfg225 = save(directory/"built-225.json")
            assert cfg225["outputs"]==225 and cfg225["preset"]=="full"
            assert compile_design(cfg225)["astdp"]==dict(eta_pre=.0001,eta_post=.01,power=2.)
            with patch("tkinter.filedialog.askopenfilename", return_value=str(directory/"built-225.json")):
                button(root,"Открыть…").invoke()
            assert editor.config==cfg225
            button(root,"Изменить схему…").invoke()
            root.update()
            builder = next(w for w in root.winfo_children() if isinstance(w, NetworkBuilder))
            builder.select("populations",1)
            builder.edit_button.invoke()
            root.update()
            enter(builder.dialog, dict(size=400))
            builder.apply_button.invoke()
            assert not builder.winfo_exists(), builder.error.get()
            cfg400 = save(directory/"built-400.json")
            assert cfg400["outputs"]==400 and cfg400["network_design"]["populations"][1]["size"]==400
            assert cfg225["network_design"]["projections"]==cfg400["network_design"]["projections"]
            assert cfg225["network_design"]["rules"]==cfg400["network_design"]["rules"]
        if backend:
            editor.open(directory/"built-225.json")
            controls = editor.mnist_controls
            controls.dataset.set("Короткий MNIST")
            controls.data.set("")
            for key, value in dict(bins=80, peak_hz=200, repeats=1, recovery_epochs=1).items():
                controls.values[key].set(str(value))
            editor.backend.set(backend)
            if backend=="genn":
                wait(lambda: bool(editor.device_ids))
            button(root,"Проверить").invoke()
            wait(lambda: editor.job is None)
            assert "пройдена" in editor.status.get(), editor.status.get()
            out = directory/"smoke"
            editor.output.set(str(out))
            editor.buttons["Запуск / продолжить"].invoke()
            wait(lambda: editor.job is None)
            summary = json.loads((out/"summary.json").read_text(encoding="utf-8-sig"))
            assert summary["config"]["network_design"]==cfg225["network_design"]
            assert set(summary["equal_budget"])=={"stdp","astdp"}
            assert summary["engine"]["backend"]==backend and len(summary["repeats"])==1
            assert "Repair" in editor.report.get("1.0", "end")
            print("PASS manually assembled graph ran on",backend)
        assert not errors, errors
        print("PASS empty graph, six manual additions, paired rules, save/reopen, edit and save second size")
    finally:
        editor.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("cpu","genn"), help="Also run the assembled graph on the short dataset")
    parser.add_argument("--output", type=Path, help="New directory for verification results")
    args=parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
        verify(args.output.resolve(), args.backend)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            verify(Path(tmp), args.backend)

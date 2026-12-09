"""Exercise the editor widgets, then compare the saved experiment with native CLI output."""
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

from app import HERE, load, save


def verify(editor, directory):
    directory=directory.resolve()
    directory.mkdir(parents=True,exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError("Verification needs a new directory.")
    root=editor.root

    def wait(predicate, timeout=360):
        end=time.monotonic()+timeout
        while not predicate():
            if time.monotonic()>end:raise TimeoutError(editor.status.get())
            root.update()
            time.sleep(.015)
        root.update()

    def button(label):
        return next(b for b in editor.edit_buttons if b.cget("text")==label)

    def reopen(path):
        with patch("tkinter.filedialog.askopenfilename",return_value=str(path)):
            button("Открыть…").invoke()
        assert editor.path==path,editor.status.get()

    def save_as(path):
        with patch("tkinter.filedialog.asksaveasfilename",return_value=str(path)):
            button("Сохранить как…").invoke()
        assert path.is_file(),editor.status.get()

    def job():
        wait(lambda:editor.job is None)

    wait(lambda:bool(editor.device_ids))
    gpu=editor.device_name.get()
    editor.pop_box.set("glia")
    editor.pop_box.event_generate("<<ComboboxSelected>>")
    root.update()
    assert editor.typ.get()==editor.pop()["type"]
    rhs=next(v for obj,key,v,_ in editor.fields if key=="rhs" and obj["name"]=="ca")
    rhs.set("(2 * trace - ca) / tauCa")
    editor.backend_box.set("genn")
    button("Проверить").invoke()
    job()
    assert "пройдена" in editor.status.get(),editor.status.get()
    config=directory/"edited-network.json"
    save_as(config)
    reopen(config)
    assert editor.config["types"][2]["states"][1]["rhs"]==rhs.get()
    # Stop a cold build after the native CUDA project has been generated. The
    # second launch below must be able to reuse the directory and finish.
    cold_cache=directory/"cuda-cache"
    os.environ["NETWORK_STUDIO_GENN_CACHE"]=str(cold_cache)
    editor.output.set(str(directory/"cancelled"))
    editor.buttons["Шаг"].invoke()
    wait(lambda:any(cold_cache.rglob("*.vcxproj")) or editor.job is None)
    assert editor.job and not list(cold_cache.glob("*/complete")),editor.status.get()
    editor.buttons["Остановить"].invoke()
    job()
    assert not list(cold_cache.glob("*/complete"))
    out=directory/"author-gui"
    editor.output.set(str(out))
    editor.buttons["Шаг"].invoke()
    wait(lambda:editor.status.get().startswith("0.1 /") or editor.job is None)
    assert editor.job,editor.status.get()
    editor.buttons["Пауза"].invoke()
    assert editor.status.get().startswith("Пауза")
    editor.buttons["Запуск / продолжить"].invoke()
    job()
    model=load(out/"summary.json")
    assert model["status"]=="complete" and model["backend"]=="genn",model

    reopen(HERE/"navigation/maze.json")
    next(v for obj,key,v,_ in editor.fields if key=="rhs_y").set("(1.4 * drive - 2*tau*y - ca)/(tau*tau)")
    editor.backend_box.set("cuda")
    button("Проверить").invoke()
    job()
    assert "пройдена" in editor.status.get(),editor.status.get()
    maze=directory/"edited-maze.json"
    save_as(maze)
    reopen(maze)
    gui=directory/"maze-gui"
    editor.output.set(str(gui))
    editor.buttons["Запуск / продолжить"].invoke()
    job()
    assert (gui/"summary.json").is_file(),editor.status.get()
    summary=load(gui/"summary.json")
    assert summary["astrocyte"]=="calcium-ode" and summary["executed_trials"]>=2
    cli=HERE.parent/"network_studio_cli.exe"
    replay=directory/"maze-cli"
    subprocess.run([str(cli),"--config",str(maze),"--backend","cuda","--inputs",
                    str(gui/"inputs.json"),"--output",str(replay)],check=True,stdout=subprocess.DEVNULL)
    other=load(replay/"summary.json")
    assert summary["metrics"]==other["metrics"] and summary["inputs_sha256"]==other["inputs_sha256"]
    assert (gui/"trials.jsonl").read_bytes()==(replay/"trials.jsonl").read_bytes()
    model_cli=directory/"author-cli"
    subprocess.run([str(cli),"--config",str(config),"--backend","genn","--output",str(model_cli)],
                   check=True,stdout=subprocess.DEVNULL)
    assert (model_cli/"trace.csv").read_bytes()==(out/"trace.csv").read_bytes()
    save(directory/"acceptance.json",dict(gpu=gpu,edited_rhs=rhs.get(),
        observations=model["observations"],last=model["last"],config_sha256=model["config_sha256"],
        method=model["method"],seed=model["seed"],precision=model["precision"],
        application=model["application"],engine_version=model["engine_version"],maze=summary["metrics"],
        maze_mode=summary["mode"],maze_windows=summary["decision_windows"],
        maze_inputs_sha256=summary["inputs_sha256"],cancelled_cold_build_then_retried=True,gui_cli_traces_equal=True,gui_cli_routes_equal=True))

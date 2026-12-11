"""Shared entry points for Network Studio's equation editor and native CLI."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
FORMATS = {"studio-maze-1": "maze", "studio-mnist-1": "mnist"}


def interpreter():
    explicit = os.environ.get("NETWORK_STUDIO_ENGINE_PYTHON")
    if explicit:
        return explicit
    bundled = HERE.parent / "runtime/python.exe"
    if bundled.is_file():
        env = HERE.parent / "build/genn-env"
        worker = env / "Scripts/python.exe"
        if worker.is_file() and (env / "network-studio-ready").is_file():
            return str(worker)
        return str(bundled)
    for parent in (HERE.parent, *HERE.parents[:3]):
        for env in (parent / "build/genn-env", parent / "genn-env"):
            path = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if path.is_file():
                return str(path)
    return sys.executable


def load(path):
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Configuration exceeds 64 MiB.")
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError(f"Duplicate JSON field: {name}")
            result[name] = value
        return result
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f, object_pairs_hook=unique)


def save(path, data):
    import tempfile
    path = Path(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8",
                                         prefix=f".{path.name}.", delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
        tmp.replace(path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def stop_tree(proc):
    if proc and proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()


def spawn(args, **kwargs):
    return subprocess.Popen(args, text=True, encoding="utf-8", errors="replace",
                            start_new_session=(os.name != "nt"), **kwargs)


class Worker:
    def __init__(self):
        self.log = tempfile.TemporaryFile()
        self.process = spawn([interpreter(), "-X", "utf8", "-u", str(HERE / "worker.py")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)

    def request(self, cmd, **values):
        p = self.process
        try:
            p.stdin.write(json.dumps({"cmd": cmd, **values}, ensure_ascii=True, allow_nan=False) + "\n")
            p.stdin.flush()
            line = p.stdout.readline()
        except (ValueError, OSError) as exc:
            raise RuntimeError("Соединение с процессом расчёта закрыто.") from exc
        if not line:
            self.log.seek(max(0,self.log.tell()-3000))
            reason = self.log.read().decode("utf-8",errors="replace")
            raise RuntimeError(f"Процесс расчёта завершился до ответа (код {p.poll()}). {reason}")
        result = json.loads(line)
        if not result.get("ok"):
            raise ValueError(result.get("error", "Model worker failed"))
        return result

    def stop(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            stop_tree(self.process)
        self.process.stdout.close()
        self.log.close()


def describe_run(backend, device, precision, method, dt, inventory=None):
    if inventory is None:
        probe = Worker()
        try:
            inventory = probe.request("devices")
        finally:
            probe.stop()
    cards = {item["id"]: item["name"] for item in inventory["devices"]}
    selected = "CPU" if backend in ("reference","cpu") else cards.get(device, f"unavailable GPU {device}")
    if backend in ("cuda","genn"):
        gpu = next((item for item in inventory["devices"] if item["id"]==device),None)
        if gpu is None:
            raise ValueError(f"CUDA device {device} is unavailable. {inventory.get('error','')}")
        if gpu.get("cuda_ordinal") != device:
            raise ValueError(f"CUDA device order differs from physical GPU order for {selected}.")
        if not gpu.get("toolkit_compatible"):
            raise ValueError(f"CUDA Toolkit does not target {selected} ({gpu['architecture']}).")
    available = ", ".join(f"{i} {name}" for i,name in cards.items()) or "none"
    print(f"CUDA devices [{available}] | {backend} / {selected} | {precision} | {method} | dt={dt:g} ms",
          file=sys.stderr, flush=True)


def reserve_output(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if any(path.iterdir()):
        raise ValueError(f"Для нового результата нужен пустой каталог: {path}")
    return path


def version():
    stamp = HERE / "version.txt"
    if stamp.exists():
        return stamp.read_text(encoding="utf-8").strip()
    return "source checkout"


class ModelRun:
    """Record at completed step boundaries; both front ends use this controller."""
    def __init__(self, worker, config, backend, device, out, stride, checkpoint=None):
        self.worker = worker
        self.config = config
        self.stride = stride
        self.path = reserve_output(out)
        self.stream = None
        self.last = {}
        self.count = 0
        dt, duration = config.get("dt_ms"), config.get("duration_ms")
        if any(type(x) not in (float,int) or not math.isfinite(x) or x <= 0 for x in (dt,duration)):
            raise ValueError("dt_ms and duration_ms must be positive finite numbers.")
        ticks = duration / dt
        if not math.isfinite(ticks) or ticks > 2**53:
            raise ValueError("duration_ms / dt_ms exceeds the supported clock range.")
        self.target = round(ticks)
        if self.target < 1 or not math.isclose(self.target * config["dt_ms"], config["duration_ms"],
                                               rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError("duration_ms must be a positive integer multiple of dt_ms.")
        save(self.path / "config.json", config)
        self.meta = {"application": version(), "backend": backend, "device_index": device,
                     "seed": config.get("seed", 1), "precision": config.get("precision","float64"),
                     "method": config.get("method","euler"), "dt_ms": config["dt_ms"],
                     "record_every_steps": stride, "config_sha256": hashlib.sha256(
                         (self.path / "config.json").read_bytes()).hexdigest()}
        try:
            if checkpoint is None:
                opened = worker.request("open", config=config, backend=backend, device=device)
            else:
                opened = worker.request("resume", config=config, backend=backend, checkpoint=checkpoint)
                self.meta["resumed_at_step"] = opened["step"]
            self.meta.update({k: v for k, v in opened.items()
                              if k not in ("ok", "samples", "events", "step", "time_ms")})
            self.columns = list(opened["samples"])
            self.stream = (self.path / "trace.csv").open("x", newline="", encoding="utf-8")
            self.writer = csv.writer(self.stream)
            self.writer.writerow(["step", "time_ms", *self.columns])
            self.record(opened)
        except Exception:
            self.finish("error")
            raise

    def record(self, value):
        self.last = value
        self.writer.writerow([value["step"], value["time_ms"], *(value["samples"][k] for k in self.columns)])
        self.stream.flush()
        self.count += 1

    def checkpoint(self, path):
        state = self.worker.request("checkpoint")["checkpoint"]
        save(path, {"format": "studio-author-checkpoint-1", "application": version(),
                    "config": self.config, "state": state})

    def advance(self, single=False, limit=None):
        step = self.last["step"]
        n = min(1 if single else self.stride-step%self.stride, (self.target if limit is None else limit)-step)
        if n > 0:
            self.record(self.worker.request("step", steps=n))
        return self.last["step"] >= self.target

    def finish(self, status):
        if self.stream:
            self.stream.close()
            self.stream = None
        save(self.path / "summary.json", {**self.meta, "status": status, "observations": self.count,
             "last": self.last})


def experiment_args(args, config):
    kind = args.experiment or FORMATS.get(config.get("format"))
    if kind not in ("mnist", "maze"):
        raise ValueError("Unknown experiment.")
    if args.config and FORMATS.get(config.get("format")) != kind:
        raise ValueError("The experiment and the configuration format disagree.")
    if args.checkpoint or args.resume:
        raise ValueError("Restoring an experiment checkpoint is unsupported.")

    python_args = [interpreter(), "-X", "utf8", str(HERE / f"{kind}.py")]
    python_args.extend(["--device", str(args.device)])
    if args.config:
        python_args += ["--preset" if kind == "maze" else "--config", str(Path(args.config).resolve())]
    if args.backend:
        aliases = {"reference": "cpu", "genn": "genn"}
        python_args += ["--backend", aliases.get(args.backend, args.backend)]
    if args.validate:
        python_args.append("--validate")
    if args.output:
        python_args += ["--output", str(Path(args.output).resolve())]
    for option in ("inputs", "seed"):
        value = getattr(args, option)
        if value is not None:
            python_args += ["--"+option, str(value)]
    return python_args


def parser():
    p = argparse.ArgumentParser(description="Network Studio · авторские модели и опыты")
    p.add_argument("--config")
    p.add_argument("--experiment", choices=("maze", "mnist", "scale"))
    p.add_argument("--devices", action="store_true")
    p.add_argument("--backend", choices=("reference", "genn", "cpu", "cuda", "native"))
    p.add_argument("--device", type=int, default=0)
    p.add_argument("--seed", type=int)
    p.add_argument("--sample-steps", type=int, default=1)
    p.add_argument("--output")
    p.add_argument("--inputs")
    p.add_argument("--validate", action="store_true")
    p.add_argument("--stop-step", type=int)
    p.add_argument("--resume")
    p.add_argument("--checkpoint")
    return p


def main():
    if sys.argv[1:2] == ["editor"]:
        from editor import start
        return start(sys.argv[2:])
    p = parser()
    args, extra = p.parse_known_args()
    checkpoint = None
    if args.resume:
        if args.config or args.seed is not None or args.backend not in (None, "reference"):
            raise ValueError("Продолжение авторской модели требует исходной конфигурации и CPU reference.")
        checkpoint = load(args.resume)
        if checkpoint.get("format") != "studio-author-checkpoint-1" or checkpoint.get("application") != version():
            raise ValueError("Несовместимые формат или версия приложения в checkpoint.")
        config = checkpoint["config"]
        args.backend = "reference"
    else:
        config = load(args.config) if args.config else {}
    if args.experiment == "scale" or config.get("format") == "studio-scale-1":
        if (args.backend not in (None,"genn") or args.seed is not None or args.inputs or args.checkpoint
                or args.resume or args.validate or args.stop_step is not None or args.sample_steps != 1):
            raise ValueError("Scale requires GeNN; edit the seed/measurement settings in scale.json.")
        cmd = [interpreter(), "-X", "utf8", str(HERE/"scale.py"), "--device", str(args.device)]
        if args.config:cmd += ["--config",args.config]
        if args.output:cmd += ["--output",args.output]
        return subprocess.call(cmd + extra)
    if args.experiment or config.get("format") in FORMATS:
        if args.stop_step is not None or args.sample_steps != 1:
            raise ValueError("Use the protocol's trial, step and recording settings.")
        if args.device < 0:
            raise ValueError("Номер CUDA-устройства должен быть неотрицательным.")
        return subprocess.call(experiment_args(args, config) + extra)
    if extra:
        p.error(f"unrecognized arguments: {' '.join(extra)}")
    if args.checkpoint and (args.backend or config.get("backend", "reference")) != "reference":
        raise ValueError("Checkpoint авторских уравнений поддерживается только в CPU reference.")
    if not args.devices and config.get("format") != "studio-author-1":
        raise ValueError("Для авторского исполнителя требуется конфигурация studio-author-1.")
    if args.inputs or args.sample_steps < 1:
        raise ValueError("Для уравнений входы хранятся в конфигурации, интервал записи должен быть положительным.")
    if args.seed is not None:
        config["seed"] = args.seed
    worker = Worker()
    run = None
    try:
        if args.devices:
            print(json.dumps(worker.request("devices"), ensure_ascii=False, indent=2))
        elif args.validate:
            print(json.dumps(worker.request("validate", config=config, backend=args.backend or config.get("backend","reference"), device=args.device), ensure_ascii=False))
        else:
            backend = args.backend or config.get("backend", "reference")
            if backend not in ("reference", "genn"):
                raise ValueError("Для уравнений выберите reference или genn.")
            describe_run(backend,args.device,config.get("precision","float64"),config.get("method","euler"),
                         config["dt_ms"],worker.request("devices"))
            run = ModelRun(worker, config, backend, args.device, args.output or "author_result",
                           args.sample_steps, None if checkpoint is None else checkpoint["state"])
            limit = run.target if args.stop_step is None else args.stop_step
            if not run.last["step"] <= limit <= run.target:
                raise ValueError("--stop-step lies outside the remaining experiment.")
            while run.last["step"] < limit:
                run.advance(limit=limit)
            if args.checkpoint:
                run.checkpoint(args.checkpoint)
            run.finish("complete" if limit == run.target else "paused")
            print(run.path.resolve(), flush=True)
    except BaseException:
        if run:
            run.finish("interrupted")
        raise
    finally:
        worker.stop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)

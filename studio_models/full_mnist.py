"""Run both full MNIST sizes through the Studio CLI and publish their paired report."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from studio_models.digits.full_report import main as make_report
from studio_models.digits.resume import atomic_json


def lock_campaign(stack, directory):
    lock = stack.enter_context((directory/"campaign.lock").open("a+b"))
    if os.name == "nt":
        import msvcrt
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--device", type=int, default=0)
    args = parser.parse_args()
    cli = args.cli.resolve(strict=True)
    preset = cli.parent / "studio_models" / "digits" / "full.json"
    if not preset.is_file():
        parser.error("the CLI must have an installed studio_models/digits/full.json")
    runs = args.runs.resolve()
    runs.mkdir(parents=True, exist_ok=True)
    args.report.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, NETWORK_STUDIO_PYTHON=sys.executable,
               NETWORK_STUDIO_ENGINE_PYTHON=sys.executable, PYTHONUNBUFFERED="1")
    report_args = ["--run-225", str(runs/"225"), "--run-400", str(runs/"400"),
                   "--output", str(args.report)]
    active, failures, retries = {}, {}, {225: 0, 400: 0}
    last_files = None
    last_report = 0.

    def launch(n, stack):
        output = runs / str(n)
        command = [str(cli), "--config", str(preset), "--backend", "genn",
                   "--device", str(args.device), "--outputs", str(n),
                   "--data", str(args.data.resolve()), "--output", str(output)]
        if (output/".mnist-state"/"identity.json").is_file():
            command.append("--resume-run")
        log = stack.enter_context((runs/f"{n}.log").open("ab", buffering=0))
        log.write(("\n" + time.strftime("%Y-%m-%d %H:%M:%S %z") + " " +
                   subprocess.list2cmdline(command) + "\n").encode("utf-8"))
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        active[n] = proc

    def state(status):
        atomic_json(runs/"campaign.json", {"status": status, "controller_pid": os.getpid(),
                    "updated_unix": time.time(), "active_cli_pids": {str(n): p.pid for n,p in active.items()},
                    "retries": retries, "failed_exit_codes": failures})

    with ExitStack() as stack:
        try:
            lock_campaign(stack, runs)
        except OSError as exc:
            parser.error(f"cannot claim the full-run directory {runs}: {exc}")
        for n in retries:
            if not (runs/str(n)/"summary.json").is_file():
                launch(n, stack)
        while True:
            for n, proc in list(active.items()):
                code = proc.poll()
                if code is None:
                    continue
                del active[n]
                output = runs/str(n)
                if code or not (output/"summary.json").is_file():
                    if retries[n] == 0 and (output/".mnist-state"/"identity.json").is_file():
                        retries[n] += 1
                        launch(n, stack)
                    else:
                        failures[n] = code if code else 1
            files = tuple(sorted(str(p) for n in retries for p in (runs/str(n)).rglob("*.npz")
                                 if ".mnist-state" not in p.parts))
            if files != last_files or time.monotonic() - last_report >= 120 or not active:
                try:
                    report_code = make_report(report_args)
                except SystemExit as exc:
                    report_code = exc.code
                if report_code == 0:
                    last_files = files
                    last_report = time.monotonic()
                elif not active:
                    state("report_failed")
                    return 2
            if not active:
                break
            state("running")
            time.sleep(30)

    if failures:
        state("simulation_failed")
        return 1
    code = make_report(report_args + ["--require-complete"])
    if code:
        state("incomplete")
        return code
    for n in retries:
        shutil.copyfile(runs/str(n)/"recovery.svg", args.report/f"recovery-{n}.svg")
    state("complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

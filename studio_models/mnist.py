"""Network Studio experiment B. See digits/README.md for the numerical protocol."""
import argparse
import json
from pathlib import Path
import sys
import subprocess


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path)
    p.add_argument("--preset", choices=("smoke", "full"))
    p.add_argument("--outputs", type=int, choices=(225, 400))
    p.add_argument("--seed", type=int)
    p.add_argument("--device", type=int, help="NVIDIA GPU index")
    p.add_argument("--backend", choices=("cpu", "genn"))
    p.add_argument("--repeats", type=int)
    p.add_argument("--data", type=Path, help="Directory containing the four original IDX .gz archives")
    p.add_argument("--download", action="store_true", help="Download missing MNIST archives and verify their hashes")
    p.add_argument("--inputs", type=Path, help="Replay a completed run directory with its schedule and damage masks")
    p.add_argument("--validate", action="store_true", help="Validate protocol and selected engine without running")
    p.add_argument("--resume-run", action="store_true", help="Continue an interrupted MNIST run in --output")
    p.add_argument("--checkpoint-every", type=int, default=128, metavar="IMAGES",
                   help="Full-run checkpoint interval in image presentations (default 128)")
    p.add_argument("--output", type=Path)
    a = p.parse_args(argv)
    try:
        if __package__:
            from .digits.protocol import run
        else:
            from digits.protocol import run
        if a.inputs and a.inputs.is_file():
            a.inputs = a.inputs.parent
        if a.checkpoint_every < 1:
            raise ValueError("--checkpoint-every must be a positive number of images")
        if a.resume_run and not a.output:
            raise ValueError("--resume-run requires --output pointing to the interrupted run")
        config_path = a.config
        if config_path is None and a.resume_run:
            config_path = a.output / "config.json"
        if config_path is None and a.inputs:
            config_path = a.inputs / "config.json"
        if not config_path:
            config_path = Path(__file__).parent / "digits" / ((a.preset or "smoke") + ".json")
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if config.get("format") != "studio-mnist-1":
            raise ValueError("Expected studio-mnist-1 config")
        for name in ("preset", "outputs", "seed", "backend", "repeats", "device"):
            if getattr(a, name) is not None:
                config[name] = getattr(a, name)
        for name in ("seed", "repeats", "outputs", "recovery_epochs", "bins"):
            if type(config.get(name)) is not int:
                raise ValueError(f"Invalid integer in {name}")
        if (config["seed"] < 0 or config["repeats"] < 1 or config["outputs"] not in (225,400)
                or config["preset"] not in ("smoke","full") or config["recovery_epochs"] < 1
                or config["bins"] < 1 or not 0 < config["peak_hz"] <= 1000
                or config["backend"] not in ("cpu","genn") or type(config["calcium_control"]) is not bool):
            raise ValueError("Invalid MNIST configuration; see digits/smoke.json")
        if __package__:
            from .mnist_design import compile_design
            from .mnist_equations import check_config, replay_differences
        else:
            from mnist_design import compile_design
            from mnist_equations import check_config, replay_differences
        compile_design(config)
        bundle = check_config(config)
        if a.inputs:
            previous = json.loads((a.inputs / "config.json").read_text(encoding="utf-8"))
            differences = replay_differences(config, previous)
            if differences:
                raise ValueError("Replay configuration differs from recorded experiment · " + ", ".join(differences))
        if config.get("baseline_selection", "last_epoch") not in ("last_epoch", "best_epoch_end"):
            raise ValueError("Unknown baseline_selection")
        if type(config.get("device", 0)) is not int or config.get("device", 0) < 0:
            raise ValueError("device must be a nonnegative GPU index")
        if config["calcium_control"]:
            if __package__:
                from .digits.feedback import Feedback
            else:
                from digits.feedback import Feedback
            Feedback(config["astro_model"])
        if __package__:
            from .app import describe_run
        else:
            from app import describe_run
        method = "author equations, simultaneous Euler" if bundle else "exponential LIF/trace + jumps"
        describe_run(config["backend"],config.get("device",0),"float64",method,1.)
        if a.validate:
            if config["backend"] == "genn":
                from pygenn import cuda_backend
                subprocess.run(["nvidia-smi", "-i", str(config.get("device", 0)), "--query-gpu=name", "--format=csv,noheader"], check=True, capture_output=True)
            print(json.dumps({"valid": True, "backend": config["backend"], "precision": "float64",
                              "model_ids": {k:m.name for k,m in bundle.types.items()} if bundle else {},
                              "dt_ms": 1, "image_ms": config["bins"], "outputs": config["outputs"]}))
            return 0
        if a.output is None:
            raise ValueError("--output is required for simulation")
        summary = run(config, a.output, a.data, a.download, a.inputs,
                      resume=a.resume_run, checkpoint_every=a.checkpoint_every)
        print(json.dumps({"output": str(a.output.resolve()), "baseline_percent": summary["baseline_percent"],
                          **summary["table2_report"]}, ensure_ascii=True))
    except (OSError, ValueError, ImportError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
        p.exit(2, f"MNIST: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

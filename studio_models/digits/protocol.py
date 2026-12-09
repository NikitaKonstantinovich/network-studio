"""Paired damage/repair experiment; the same deterministic inputs feed each branch."""
import hashlib
import json
import shutil
from pathlib import Path
import time

import numpy as np

from .data import CHECKSUMS, ROOT, application_version, digest, load_data, save_json
from .curves import plot
from .network import Reference, assign_labels, encode, normalize, predict, topology


def rng(seed, stream):
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, stream])))


def make_schedule(seed, train_count, test_count, recovery_epochs, repeat_count):
    gen = rng(seed, 1)
    stages = {"calibration": train_count, "test": test_count}
    for epoch in range(2):
        stages[f"train{epoch}"] = train_count
    for rep in range(repeat_count):
        for epoch in range(recovery_epochs):
            stages[f"recovery{rep}_{epoch}"] = train_count
    plan = {}
    for stage, n in stages.items():
        plan[stage + "_ids"] = (np.arange(n) if stage in ("calibration", "test") else gen.permutation(n))
        plan[stage + "_seeds"] = gen.integers(0, 2**32, size=n, dtype=np.uint32)
    return plan


def stats(values):
    return {"mean_percent": float(np.mean(values)),
            "sample_sd_percent": float(np.std(values, ddof=1)) if len(values) > 1 else None,
            "n": len(values)}


def run(config, output, data=None, download=False, inputs=None):
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError(f"Select an empty result directory: {out}")
    train, labels, test, truth, train_ids, test_ids = load_data(config["preset"], data, download)
    seed, n, bins = (config[x] for x in ("seed", "outputs", "bins"))
    repeats, epochs = config["repeats"], config["recovery_epochs"]
    save_json(out / "config.json", config)
    plan = make_schedule(seed, len(train), len(test), epochs, repeats)
    if inputs:
        meta = json.loads((inputs / "summary.json").read_text(encoding="utf-8"))
        if digest(inputs / "inputs.npz") != meta["inputs_sha256"]:
            raise ValueError("Input replay archive checksum mismatch")
        with np.load(inputs / "inputs.npz", allow_pickle=False) as z:
            if not np.array_equal(train_ids, z["mnist_train_ids"]) or not np.array_equal(test_ids, z["mnist_test_ids"]):
                raise ValueError("Replay MNIST subset mismatch")
            for key, expected in plan.items():
                if key not in z.files or z[key].shape != expected.shape:
                    raise ValueError(f"Replay schedule incompatible at {key}")
                plan[key] = z[key]
    np.savez_compressed(out / "inputs.npz", **plan, mnist_train_ids=train_ids, mnist_test_ids=test_ids)
    from .feedback import Feedback
    feedback = Feedback(config["astro_model"]) if config["calcium_control"] else None
    if config["backend"] == "genn":
        from .genn_network import GennNetwork
        engine = GennNetwork(n, bins, ROOT / "build/mnist-genn", feedback, config.get("device",0))
    else:
        engine = Reference(n, bins, feedback=feedback)
    obs = {"training_images": 0, "evaluation_images": 0, "input_spikes": 0, "output_spikes": 0}
    t0 = time.perf_counter()

    def present(stage, images, weights, theta, mask, rule=None, selection=slice(None)):
        ids = plan[stage + "_ids"][selection]
        seeds = plan[stage + "_seeds"][selection]
        counts = np.zeros((len(ids), n), np.int32)
        for row, (idx, noise) in enumerate(zip(ids, seeds)):
            spikes = encode(images[idx], noise, bins, config["peak_hz"])
            counts[row] = engine.present(spikes, weights, theta, mask, rule)
            if rule:
                normalize(weights, mask)
            obs["training_images" if rule else "evaluation_images"] += 1
            obs["input_spikes"] += int(spikes.sum())
            obs["output_spikes"] += int(counts[row].sum())
        return counts

    def evaluate(path, weights, theta, mask, classes):
        counts = present("test", test, weights, theta, mask)
        predicted = predict(counts, classes)
        np.savez_compressed(path, predicted=predicted, truth=truth, spikes=counts)
        return float(100 * np.mean(predicted == truth))

    healthy = np.ones((784, n), dtype=bool)
    weights = rng(seed, 2).uniform(0., 1., size=(784, n))
    normalize(weights, healthy)
    theta = np.zeros(n)
    np.savez_compressed(out / "initial.npz", weights=weights, theta=theta)
    candidates = []
    best = None
    choose_best = config.get("baseline_selection", "last_epoch") == "best_epoch_end"
    for epoch in range(2):
        present(f"train{epoch}", train, weights, theta, healthy, "stdp")
        if choose_best or epoch == 1:
            cal = present("calibration", train, weights, theta, healthy)
            assigned = assign_labels(cal, labels)
            test_path = out / f"test_epoch_{epoch+1}.npz" if choose_best else out / "test_baseline.npz"
            score = evaluate(test_path, weights, theta, healthy, assigned)
            candidates.append({"epoch": epoch+1, "test_accuracy_percent": score})
            if best is None or score > best[0]:
                best = (score, epoch+1, weights.copy(), theta.copy(), cal, assigned, test_path)
    baseline, chosen_epoch, weights, theta, calibration, classes, test_path = best
    if choose_best:
        shutil.copyfile(test_path, out / "test_baseline.npz")
    np.savez_compressed(out / "baseline.npz", weights=weights, theta=theta, classes=classes,
                        calibration_spikes=calibration, calibration_labels=labels)
    runs = []
    rules = ["stdp", "astdp"] + (["calcium"] if config["calcium_control"] else [])
    for k in range(repeats):
        sub = out / ("repeat_%02d" % (k + 1))
        sub.mkdir()
        mask = rng(seed, 100 + k).random(weights.shape) >= .8
        if inputs:
            saved = inputs / ("repeat_%02d" % (k + 1)) / "mask.npz"
            if digest(saved) != meta["repeats"][k]["mask_sha256"]:
                raise ValueError("Saved damage mask checksum mismatch")
            with np.load(saved, allow_pickle=False) as z:
                mask = z["alive"]
            if mask.dtype != bool or mask.shape != weights.shape:
                raise ValueError("Saved damage mask shape or type mismatch")
        np.savez_compressed(sub / "mask.npz", alive=mask)
        faulty = np.where(mask, weights, 0.)
        damaged = evaluate(sub / "test_damaged.npz", faulty, theta, mask, classes)
        normalize(faulty, mask)
        normalized = evaluate(sub / "test_normalized.npz", faulty, theta, mask, classes)
        row = {"repeat": k + 1, "surviving": int(mask.sum()), "mask_sha256": digest(sub / "mask.npz"),
               "faulty_percent": damaged, "normalized_percent": normalized, "recovery": {}}
        for rule in rules:
            w, th = faulty.copy(), theta.copy()
            curve = []
            for epoch in range(epochs):
                # The full protocol samples the curve at equal quarter epochs.
                points = np.linspace(0, len(train), 5, dtype=int)
                for segment in range(4):
                    start, end = points[segment:segment + 2]
                    present(f"recovery{k}_{epoch}", train, w, th, mask, rule, slice(start, end))
                    accuracy = evaluate(sub / f"test_{rule}_{epoch}_{segment}.npz", w, th, mask, classes)
                    curve.append({"images": int(epoch * len(train) + end), "accuracy_percent": accuracy})
            if np.any(w[~mask] != 0.):
                raise RuntimeError("A masked weight changed during recovery")
            np.savez_compressed(sub / f"{rule}_final.npz", weights=w, theta=th)
            row["recovery"][rule] = curve
        plot(sub / "recovery.svg", row["recovery"], normalized, f"Восстановление MNIST · повтор {k+1}")
        save_json(sub / "metrics.json", row)
        runs.append(row)
    aligned = {}
    for rule in rules:
        aligned[rule] = []
        for i, entry in enumerate(runs[0]["recovery"][rule]):
            aligned[rule].append({"images": entry["images"], **stats(
                [r["recovery"][rule][i]["accuracy_percent"] for r in runs])})
    stdp_one = [next(p["accuracy_percent"] for p in r["recovery"]["stdp"] if p["images"] == len(train)) for r in runs]
    best = [max(p["accuracy_percent"] for p in r["recovery"]["astdp"]) for r in runs]
    summary = {"experiment": "MNIST mask 0.8", "config": config, "config_sha256": digest(out / "config.json"),
               "application_revision": application_version(),
               "implementation_sha256": hashlib.sha256(b"".join(f.read_bytes() for f in sorted(
                   Path(__file__).parent.glob("*.py")))).hexdigest(),
               "inputs_sha256": digest(out / "inputs.npz"), "dataset": {"name": "MNIST original IDX",
                   "archive_sha256": CHECKSUMS, "train_examples": len(train), "test_examples": len(test)},
               "engine": engine.info, "topology": topology(n), "observations": obs,
               "elapsed_simulation_pipeline_s": time.perf_counter() - t0, "baseline_percent": baseline,
               "selected_baseline_epoch": chosen_epoch, "baseline_candidates": candidates,
               "faulty": stats([r["faulty_percent"] for r in runs]),
               "normalized": stats([r["normalized_percent"] for r in runs]), "equal_budget": aligned,
               "table2_report": {"stdp_one_epoch": stats(stdp_one), "astdp_best_point": stats(best)},
               "repeats": runs}
    plot(out / "recovery.svg", aligned, summary["normalized"]["mean_percent"],
         f"Восстановление MNIST · среднее по {len(runs)} повт.")
    save_json(out / "summary.json", summary)
    return summary

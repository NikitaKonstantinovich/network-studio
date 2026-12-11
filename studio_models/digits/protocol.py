"""Paired damage/repair experiment; the same deterministic inputs feed each branch."""
import hashlib
import json
import shutil
from pathlib import Path
import time

import numpy as np

from .data import CHECKSUMS, ROOT, application_version, digest, load_data
from .curves import plot
from .network import Reference, assign_labels, encode, normalize, predict, topology
from .resume import Journal, atomic_json, atomic_npz, implementation_hash, output_lock
from .designed import authored_rules, DesignedReference
from .equation_network import EquationReference, execution_digest
try:
    from ..mnist_equations import check_config
except ImportError:
    from mnist_equations import check_config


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


def run(config, output, data=None, download=False, inputs=None, *, resume=False, checkpoint_every=128):
    if type(checkpoint_every) is not int or checkpoint_every < 1:
        raise ValueError("checkpoint_every must be a positive integer")
    bundle = check_config(config)
    recipes = authored_rules(config)
    out = Path(output).resolve()
    with output_lock(out, resume):
        return _run(config,out,data,download,inputs,resume,checkpoint_every,recipes,bundle)

def _run(config,out,data,download,inputs,resume,checkpoint_every,recipes,bundle):
    identity_file = out / ".mnist-state" / "identity.json"
    previous = json.loads(identity_file.read_text(encoding="utf-8")) if resume else {}
    if resume:
        stored_config = json.loads((out / "config.json").read_text(encoding="utf-8"))
        if stored_config != config:
            raise ValueError("Resume configuration differs from stored config.json")
        if inputs is None and previous["replay_directory"]:
            inputs = Path(previous["replay_directory"])
    if inputs:
        inputs = Path(inputs).resolve()
    train, labels, test, truth, train_ids, test_ids = load_data(config["preset"], data, download)
    seed, n, bins = (config[x] for x in ("seed", "outputs", "bins"))
    repeats, epochs = config["repeats"], config["recovery_epochs"]
    if not resume:
        atomic_json(out / "config.json", config)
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
    if resume:
        if digest(out / "inputs.npz") != previous["inputs_sha256"]:
            raise ValueError("Saved MNIST input schedule checksum mismatch")
        with np.load(out / "inputs.npz", allow_pickle=False) as saved:
            if not np.array_equal(saved["mnist_train_ids"],train_ids) or not np.array_equal(saved["mnist_test_ids"],test_ids):
                raise ValueError("Saved MNIST split differs")
            for key in plan:
                if not np.array_equal(saved[key],plan[key]):
                    raise ValueError(f"Saved MNIST schedule differs at {key}")
    else:
        atomic_npz(out / "inputs.npz", **plan, mnist_train_ids=train_ids, mnist_test_ids=test_ids)
    from .feedback import Feedback
    feedback = Feedback(config["astro_model"]) if config["calcium_control"] else None
    frozen = None
    if bundle and config["backend"] == "genn":
        from .equation_genn import EquationGenn
        engine = EquationGenn(bundle, recipes, n, bins, ROOT / "build/mnist-genn", config.get("device", 0))
    elif bundle:
        engine = EquationReference(bundle, recipes)
    elif config["backend"] == "genn":
        from .frozen import FrozenEvaluation
        from .genn_network import GennNetwork
        device = config.get("device", 0)
        cache = ROOT / "build/mnist-genn"
        if recipes is None:
            engine = GennNetwork(n, bins, cache, feedback, device,
                                 cuda_graph=None if config["preset"] == "full" else False)
        else:
            from .designed_genn import DesignedGennNetwork
            engine = DesignedGennNetwork(n, bins, cache, recipes, feedback, device)
        frozen = FrozenEvaluation(engine, n, bins, cache, device)
        engine.info["evaluation"] = frozen.info
    else:
        engine = (Reference(n, bins, feedback=feedback) if recipes is None else
                  DesignedReference(n, bins, recipes, feedback))
    engine_identity = {k:v for k,v in engine.info.items()
                       if k not in ("build_or_cache_check_s", "load_s", "cache_hit")}
    if "cuda_graph" in engine_identity:
        # Capture time is a measurement. Kernel identity and algorithm stay in the checkpoint.
        engine_identity["cuda_graph"] = {k:v for k,v in engine_identity["cuda_graph"].items() if k != "capture_s"}
    identity = {"format":"studio-mnist-1-image-checkpoint", "config_sha256":digest(out/"config.json"),
                "inputs_sha256":digest(out/"inputs.npz"), "implementation":execution_digest(implementation_hash(), config),
                "replay_directory":str(inputs) if inputs else None,
                "replay_summary_sha256":digest(inputs/"summary.json") if inputs else None,
                "dataset":CHECKSUMS if config["preset"] == "full" else digest(Path(__file__).with_name("mnist-smoke.npz")),
                "numpy":np.__version__, "engine":engine_identity}
    choose_best = config.get("baseline_selection", "last_epoch") == "best_epoch_end"
    rules = ["stdp", "astdp"] + (["calcium"] if config["calcium_control"] else [])
    total_images = (2 * len(train) + (2 if choose_best else 1) * (len(train) + len(test))
                    + repeats * (2 * len(test) + len(rules) * epochs * (len(train) + 4 * len(test))))
    journal = Journal(out,resume,checkpoint_every,identity,total_images)
    obs = {"training_images": 0, "evaluation_images": 0, "input_spikes": 0, "output_spikes": 0}
    t0 = time.perf_counter()

    def present(stage, images, weights, theta, mask, rule=None, selection=slice(None), label=None):
        ids = plan[stage + "_ids"][selection]
        seeds = plan[stage + "_seeds"][selection]
        def calculate(row):
            spikes = encode(images[ids[row]], seeds[row], bins, config["peak_hz"])
            counts = engine.present(spikes, weights, theta, mask, rule)
            if rule:
                normalize(weights, mask)
            return int(spikes.sum()), counts
        if rule is not None or frozen is None:
            return journal.images(label or stage,len(ids),weights,theta,rule,obs,calculate)

        def calculate_batch(first, stop):
            if not frozen.loaded:
                frozen.start(weights, theta, mask)
            rasters = np.empty((stop - first, bins, 784), dtype=bool)
            for slot, row in enumerate(range(first, stop)):
                rasters[slot] = encode(images[ids[row]], seeds[row], bins, config["peak_hz"])
            if frozen.loaded:
                output = frozen.present(rasters)
            else:
                output = np.stack([engine.present(raster, weights, theta, mask, None) for raster in rasters])
            return rasters.sum(axis=(1, 2), dtype=np.int64), output

        try:
            return journal.images(label or stage,len(ids),weights,theta,rule,obs,calculate,
                                  calculate_batch=calculate_batch,batch_size=frozen.batch_size)
        finally:
            frozen.finish()

    def evaluate(path, weights, theta, mask, classes):
        counts = present("test", test, weights, theta, mask, label=path.relative_to(out).with_suffix("").as_posix())
        predicted = predict(counts, classes)
        atomic_npz(path, predicted=predicted, truth=truth, spikes=counts)
        return float(100 * np.mean(predicted == truth))

    healthy = np.ones((784, n), dtype=bool)
    weights = rng(seed, 2).uniform(0., 1., size=(784, n))
    normalize(weights, healthy)
    theta = np.full(n, bundle.initial_carry, dtype=float) if bundle else np.zeros(n)
    if not resume:
        atomic_npz(out / "initial.npz", weights=weights, theta=theta)
    candidates = []
    best = None
    for epoch in range(2):
        present(f"train{epoch}", train, weights, theta, healthy, "stdp", label=f"baseline/epoch_{epoch+1}/training")
        if choose_best or epoch == 1:
            cal = present("calibration", train, weights, theta, healthy, label=f"baseline/epoch_{epoch+1}/class_assignment")
            assigned = assign_labels(cal, labels)
            test_path = out / f"test_epoch_{epoch+1}.npz" if choose_best else out / "test_baseline.npz"
            score = evaluate(test_path, weights, theta, healthy, assigned)
            candidates.append({"epoch": epoch+1, "test_accuracy_percent": score})
            if best is None or score > best[0]:
                best = (score, epoch+1, weights.copy(), theta.copy(), cal, assigned, test_path)
    baseline, chosen_epoch, weights, theta, calibration, classes, test_path = best
    if choose_best:
        shutil.copyfile(test_path, out / "test_baseline.npz")
    atomic_npz(out / "baseline.npz", weights=weights, theta=theta, classes=classes,
                        calibration_spikes=calibration, calibration_labels=labels)
    runs = []
    for k in range(repeats):
        sub = out / ("repeat_%02d" % (k + 1))
        sub.mkdir(exist_ok=resume)
        mask = rng(seed, 100 + k).random(weights.shape) >= .8
        if inputs:
            saved = inputs / ("repeat_%02d" % (k + 1)) / "mask.npz"
            if digest(saved) != meta["repeats"][k]["mask_sha256"]:
                raise ValueError("Saved damage mask checksum mismatch")
            with np.load(saved, allow_pickle=False) as z:
                mask = z["alive"]
            if mask.dtype != bool or mask.shape != weights.shape:
                raise ValueError("Saved damage mask shape or type mismatch")
        atomic_npz(sub / "mask.npz", alive=mask)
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
                    present(f"recovery{k}_{epoch}", train, w, th, mask, rule, slice(start, end),
                            label=f"{sub.name}/{rule}/epoch_{epoch+1}/quarter_{segment+1}")
                    accuracy = evaluate(sub / f"test_{rule}_{epoch}_{segment}.npz", w, th, mask, classes)
                    curve.append({"images": int(epoch * len(train) + end), "accuracy_percent": accuracy})
            if np.any(w[~mask] != 0.):
                raise RuntimeError("A masked weight changed during recovery")
            atomic_npz(sub / f"{rule}_final.npz", weights=w, theta=th)
            row["recovery"][rule] = curve
        plot(sub / "recovery.svg", row["recovery"], normalized, f"Восстановление MNIST · повтор {k+1}")
        atomic_json(sub / "metrics.json", row)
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
               "elapsed_simulation_pipeline_s": journal.prior_seconds + time.perf_counter() - t0, "baseline_percent": baseline,
               "selected_baseline_epoch": chosen_epoch, "baseline_candidates": candidates,
               "faulty": stats([r["faulty_percent"] for r in runs]),
               "normalized": stats([r["normalized_percent"] for r in runs]), "equal_budget": aligned,
               "table2_report": {"stdp_one_epoch": stats(stdp_one), "astdp_best_point": stats(best)},
               "repeats": runs}
    plot(out / "recovery.svg", aligned, summary["normalized"]["mean_percent"],
         f"Восстановление MNIST · среднее по {len(runs)} повт.")
    if "network_design" in config:
        from .designed import compile_design
        summary["learning_rules"] = compile_design(config)
    if bundle:
        summary["topology"].pop("adaptive_lif")
        summary["topology"].update(output_neurons=n, astrocytes=n, authored_models=engine.info["model_ids"])
        summary["equation_implementation_sha256"] = identity["implementation"]
    if frozen is not None:
        summary["frozen_evaluation"] = dict(frozen.info, memory_fallback_this_session=frozen.memory_fallback)
    atomic_json(out / "summary.json", summary)
    completed = obs["training_images"] + obs["evaluation_images"]
    atomic_json(out / "progress.json", {"status":"complete","observations":obs,"phases":journal.phase,
                                        "completed_images":completed,"total_images":total_images})
    return summary

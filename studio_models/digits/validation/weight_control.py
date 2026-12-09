"""CPU counterfactuals on the same neurons, mask, test rows and spike trains as the independent replay."""
import argparse
import json
from pathlib import Path

import numpy as np

from independent_readout import clipped_scale, hist, iq, load_idx, readout, replay


def compare(root, data, size):
    diagnostics = root / "diagnostics"
    run = root / str(size)
    settings = json.loads((run / "config.json").read_text())
    samples = diagnostics / f"readout_{size}_repeat_01_subset.npz"
    with np.load(samples) as z:
        indices = z["original_mnist_ids"]
        seeds = z["raster_seeds"]
        labels = z["truth"]
        reference = z["normalized_cpu_spikes"]
        packed = z["packed_input_rasters"]
    with np.load(run / "baseline.npz") as z:
        weights, theta, classes = z["weights"], z["theta"], z["classes"]
    with np.load(run / "repeat_01/mask.npz") as z:
        damaged = weights * z["alive"]
    sums = damaged.sum(axis=0)
    proportional = damaged * (78.4 / sums)
    clipped_once = np.minimum(1., proportional)
    capped_redistributed, _ = clipped_scale(damaged)
    modes = {"damaged": damaged, "proportional_only": proportional, "proportional_clip_once": clipped_once,
             "capped_redistributed": capped_redistributed}
    images, canonical_labels = load_idx(data)
    assert np.array_equal(canonical_labels[indices], labels)
    rasters = np.unpackbits(packed, axis=2, count=784, bitorder="little")
    for row, (i, seed) in enumerate(zip(indices, seeds)):
        probability = -np.expm1(-images[i].astype(float) * (settings["peak_hz"]/255) * .001)
        rng = np.random.Generator(np.random.PCG64(int(seed)))
        np.testing.assert_array_equal(rasters[row], rng.random((settings["bins"], 784)) < probability)
    report, arrays = {}, {}
    for name, w in modes.items():
        counts = np.stack([replay(r, w, theta)[0] for r in rasters])
        pred, _ = readout(counts, classes)
        if name == "capped_redistributed":
            np.testing.assert_array_equal(counts, reference)
        paired = pred == labels
        arrays[name] = pred
        cos = (w * damaged).sum(axis=0) / (np.linalg.norm(w, axis=0)*np.linalg.norm(damaged, axis=0))
        report[name] = {"correct": int(paired.sum()), "accuracy_percent": 100 * float(paired.mean()),
            "silent": int((counts.sum(axis=1) == 0).sum()), "total_spikes": int(counts.sum()),
            "predictions": hist(pred), "weights_at_or_above_one": int((w >= 1).sum()),
            "weights_above_one": int((w > 1).sum()), "maximum_weight": float(w.max()),
            "per_neuron_weight_sum_min_q1_median_q3_max": iq(w.sum(axis=0)),
            "cosine_to_damaged_weight_vector_min_q1_median_q3_max": iq(cos)}
    for name in modes:
        a, b = arrays["capped_redistributed"] == labels, arrays[name] == labels
        report[name]["discordant_versus_capped_redistributed"] = {
            "only_this_correct": int((~a & b).sum()), "only_capped_redistributed_correct": int((a & ~b).sum())}
    out = {"outputs": size, "repeat": 1, "cpu_samples": len(labels), "source_subset": samples.name,
        "experimental_manipulation": "Only the initial post-lesion weight normalization varies. No learning, relabeling or threshold changes. Proportional-only permits weights above 1. Proportional-clip-once allows incoming sums below 78.4.", "modes": report}
    (diagnostics / f"weight_control_{size}_repeat_01.json").write_text(json.dumps(out, indent=2)+"\n")
    print([ (name, row["accuracy_percent"], row["cosine_to_damaged_weight_vector_min_q1_median_q3_max"][2], row["maximum_weight"]) for name, row in report.items()])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--outputs", type=int, choices=(225, 400), required=True)
    args = p.parse_args()
    compare(args.folder, args.data, args.outputs)

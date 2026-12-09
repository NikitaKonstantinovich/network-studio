"""Compare the two production GeNN execution paths on identical MNIST rasters and synapses."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from digits.data import load_data, save_json
from digits.genn_network import GennNetwork
from digits.network import encode, normalize


def digest(*arrays):
    value = hashlib.sha256()
    for array in arrays:
        value.update(np.ascontiguousarray(array).view(np.uint8))
    return value.hexdigest()


def exercise(n, count, directory, device, use_graph, data):
    train, _, test, *_ = load_data("full" if data else "smoke", data)
    random = np.random.default_rng(31337)
    w = random.random((784, n))
    healthy = np.ones_like(w, dtype=bool)
    alive = random.random(w.shape) >= .8
    theta = np.zeros(n)
    normalize(w, healthy)
    network = GennNetwork(n, 250, directory, device_id=device, cuda_graph=use_graph)
    if network.info["cuda_graph"]["enabled"] != use_graph:
        raise RuntimeError(network.info)
    records, durations = {}, []
    eval_count = max(2, count // 8)
    replayed = 0
    try:
        for stage in ("healthy", "stdp", "astdp"):
            if stage == "healthy":
                mask = healthy
            else:
                w, theta = damaged_weights.copy(), damaged_theta.copy()
                mask = alive
            for i in range(count + eval_count):
                training = i < count
                if i in (count // 3, count):
                    network.suspend()
                    network.restore()
                    replayed += 1
                dataset = train if training else test
                offset = 0 if stage == "healthy" or not training else count
                pos = ((i if training else i - count) + offset) % len(dataset)
                spikes = encode(dataset[pos], 8371 + pos + (0 if training else 172001), 250, 128)
                rule = ("astdp" if stage == "astdp" else "stdp") if training else None
                before = network.model.timestep
                start = time.perf_counter()
                counts = network.present(spikes, w, theta, mask, rule)
                durations.append(time.perf_counter() - start)
                if network.model.timestep - before != 251:
                    raise RuntimeError("GeNN timestep drift")
                synapses_before_normalization = digest(w)
                if training:
                    normalize(w, mask)
                records[(stage, i)] = (synapses_before_normalization, digest(w), digest(theta), digest(counts))
                if np.any(w[~mask]):
                    raise RuntimeError("A masked synapse changed")
            if stage == "healthy":
                damaged_weights, damaged_theta = w.copy(), theta.copy()
                normalize(damaged_weights, alive)
    finally:
        network.suspend()
    engine = {"info": network.info, "reallocations": replayed,
              "median_present_ms": 1000 * statistics.median(durations),
              "all_present_seconds": sum(durations)}
    return records, engine


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", required=True, type=int, choices=(225, 400))
    parser.add_argument("--per-stage", type=int, default=128)
    parser.add_argument("--data", type=Path, help="verified full IDX directory; default is the bundled fixture")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.per_stage < 6:
        parser.error("--per-stage must be at least 6")
    results = {}
    for graph in (True, False):
        records, engine = exercise(args.outputs, args.per_stage, args.cache, args.device, graph, args.data)
        name = "graph" if graph else "stock"
        results[name] = engine
        print(json.dumps({name: engine}), flush=True)
        if graph:
            reference = records
        else:
            mismatches = [key for key in records if records[key] != reference[key]]
    report = dict(outputs=args.outputs, bins=250, steps_per_image=251, train_per_stage=args.per_stage,
                  eval_per_stage=max(2, args.per_stage // 8), dataset="full IDX" if args.data else "fixture",
                  stages=["healthy", "stdp", "astdp"], stages_include_frozen_inference=True,
                  presentations_per_path=len(records), incorrect_presentations=mismatches,
                  checked=["raw weights", "normalized weights", "theta", "spike counts"],
                  comparison="bitwise equality of SHA-256 over every full array, after every image", **results)
    save_json(args.report, report)
    if mismatches:
        raise SystemExit(f"State first differs at {mismatches[0]}")
    print(f"{len(records)} presentations agree at every image.")


if __name__ == "__main__":
    main()

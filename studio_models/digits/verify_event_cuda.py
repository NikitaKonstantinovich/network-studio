"""Timed FP64 parity check on actual MNIST inputs; run as a script on the target card."""
import argparse
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from digits.data import ROOT, load_data, save_json
from digits.genn_network import GennNetwork
from digits.network import Reference, encode, normalize


def compare(n, count, device):
    images = load_data("smoke")[0]
    rasters = [encode(images[i % len(images)], 1800 + i, 250, 128) for i in range(count)]
    init_rng = np.random.default_rng(123)
    initial = init_rng.uniform(0., 1., size=(784,n))
    healthy = np.ones((784,n), bool)
    damaged = init_rng.random((784,n)) >= .8
    normalize(initial, healthy)
    ref_states, dense_states = [], []
    result = {"outputs": n, "images": count, "bins": 250, "dt_ms": 1, "precision": "float64",
              "peak_hz": 128, "first_raster_seed": 1800, "weight_and_mask_seed": 123}
    for method in ("numpy","dense","event"):
        if method == "numpy":
            engine = Reference(n, 250)
        else:
            engine = GennNetwork(n, 250, ROOT/"build/mnist-genn", device_id=device, dense_reference=method=="dense")
        weights, theta, mask = initial.copy(), np.zeros(n), healthy
        # Untimed evaluation warms up kernels, preserves all mutable host state.
        engine.present(rasters[0], weights, theta, mask, None)
        durations, elapsed = [], []
        max_dw, max_dt, max_dc = 0., 0., 0
        max_dense_dw, max_dense_dt, max_dense_dc = 0., 0., 0
        stages = {"stdp":0, "astdp":0, "eval":0}
        spikes = 0
        for i, raster in enumerate(rasters):
            if i == count // 4:
                mask = damaged
                normalize(weights, mask)
            rule = "stdp" if i < count//3 else "astdp" if i < 2*count//3 else None
            stages[rule or "eval"] += 1
            start = time.perf_counter()
            fired = engine.present(raster, weights, theta, mask, rule)
            durations.append(time.perf_counter() - start)
            if rule:
                normalize(weights, mask)
            elapsed.append(time.perf_counter() - start)
            spikes += int(fired.sum())
            if method == "numpy":
                ref_states.append((weights.copy(), theta.copy(), fired.copy()))
            else:
                w,t,c = ref_states[i]
                max_dw = max(max_dw, float(np.abs(weights-w).max()))
                max_dt = max(max_dt, float(np.abs(theta-t).max()))
                max_dc = max(max_dc, int(np.abs(fired-c).max()))
                if method == "dense":
                    dense_states.append((weights.copy(), theta.copy(), fired.copy()))
                else:
                    w,t,c = dense_states[i]
                    max_dense_dw = max(max_dense_dw, float(np.abs(weights-w).max()))
                    max_dense_dt = max(max_dense_dt, float(np.abs(theta-t).max()))
                    max_dense_dc = max(max_dense_dc, int(np.abs(fired-c).max()))
        result[method] = {"engine":engine.info,"stages":stages, "output_spikes":spikes,
                          "max_weight_error_vs_cpu":max_dw, "max_theta_error_vs_cpu":max_dt,
                          "max_count_error_vs_cpu":max_dc, "synchronized_present_s":sum(durations),
                          "present_plus_normalize_s":sum(elapsed), "n_presentations":count}
        if method == "event":
            result[method].update(max_weight_error_vs_dense=max_dense_dw, max_theta_error_vs_dense=max_dense_dt,
                                  max_count_error_vs_dense=max_dense_dc)
        if method != "numpy":
            engine.model.unload()
        if max_dw > 5e-12 or max_dt > 5e-12 or max_dc or max_dense_dw > 5e-12 or max_dense_dt > 5e-12 or max_dense_dc:
            raise ValueError(f"Parity check failed at {method}: {result[method]}")
    result["measured_speedup_device_work_and_transfers"] = result["dense"]["synchronized_present_s"]/result["event"]["synchronized_present_s"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", type=int, choices=(225,400), required=True)
    parser.add_argument("--images",type=int,default=24)
    parser.add_argument("--device",type=int,default=0)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    if args.images < 12:
        parser.error("At least twelve images are required to cover every stage")
    result = compare(args.outputs,args.images,args.device)
    save_json(args.report,result)
    print(json.dumps(result))


"""Optional on-card check of frozen 64-image readout and image-boundary resume."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from digits.data import ROOT, load_data
from digits.frozen import FrozenEvaluation
from digits.genn_network import GennNetwork
from digits.network import Reference, encode, normalize
from digits.resume import Journal


def verify(n, use_graph):
    images = load_data("smoke")[0]
    rasters = [encode(images[i % len(images)], 10009+i, 250, 128) for i in range(131)]
    rasters[128].fill(False)
    gen = np.random.default_rng(2027)
    mask = gen.random((784,n)) >= .8
    w = gen.uniform(.01,.3,size=(784,n))
    normalize(w,mask)
    theta = gen.uniform(0,.2,size=n)
    baseline_theta, baseline_w = theta.copy(), w.copy()
    cpu = Reference(n,250)
    if use_graph:
        engine = GennNetwork(n,250,ROOT/"build/mnist-genn",cuda_graph=True)
    else:
        engine = GennNetwork(n,250,ROOT/"build/mnist-genn")
    gpu = FrozenEvaluation(engine,n,250,ROOT/"build/mnist-genn",0)
    trace = []
    def stage(journal, interrupt):
        obs = {"training_images":0,"evaluation_images":0,"input_spikes":0,"output_spikes":0}
        def batch(first, stop):
            trace.append([first,stop])
            if interrupt and first==128:
                raise InterruptedError("simulated stop after the 128-image durable checkpoint")
            if not gpu.loaded:
                gpu.start(w,theta,mask)
            if not gpu.loaded:
                raise RuntimeError("Test requires actual batched evaluation")
            z = np.stack(rasters[first:stop])
            return z.sum(axis=(1,2),dtype=np.int64),gpu.present(z)
        try:
            counts=journal.images("calibration",len(rasters),w,theta,None,obs,None,
                                  calculate_batch=batch,batch_size=gpu.batch_size)
            return np.array(counts),obs
        finally:
            gpu.finish()
    # Confirm changing training -> frozen -> training preserves both the
    # learned state and the CUDA Graph's runtime ownership across reloads.
    first_gpu = engine.present(rasters[0],w,theta,mask,"stdp")
    first_cpu = cpu.present(rasters[0],baseline_w,baseline_theta,mask,"stdp")
    np.testing.assert_array_equal(first_gpu,first_cpu)
    # Evaluate the state immediately after this learning step.
    expected = np.stack([cpu.present(sp,baseline_w,baseline_theta,mask,None) for sp in rasters])
    with tempfile.TemporaryDirectory(dir=ROOT/"build") as tmp:
        path = Path(tmp)
        identity = {"check":"frozen-1","engine":gpu.info}
        try:
            stage(Journal(path, False, 128, identity, 131), True)
        except InterruptedError:
            pass
        saved = json.loads((path/"progress.json").read_text())
        if saved["checkpoint_image"] != 128:
            raise ValueError("Frozen chunk did not produce a durable image-128 checkpoint")
        observed, obs = stage(Journal(path, True, 128, identity, 131), False)
    np.testing.assert_array_equal(observed, expected)
    np.testing.assert_array_equal(observed[128], 0)
    if trace != [[0,64],[64,128],[128,131],[128,131]]:
        raise ValueError(f"Unexpected checkpoint replay bounds: {trace}")
    if obs["evaluation_images"] != 131 or obs["input_spikes"] != sum(int(x.sum()) for x in rasters):
        raise ValueError("Incorrect counters after resuming frozen calibration")
    np.testing.assert_array_equal(obs["output_spikes"], observed.sum())
    second_gpu = engine.present(rasters[1],w,theta,mask,"stdp")
    second_cpu = cpu.present(rasters[1],baseline_w,baseline_theta,mask,"stdp")
    np.testing.assert_array_equal(second_gpu,second_cpu)
    np.testing.assert_allclose(theta,baseline_theta,rtol=0,atol=1e-12)
    np.testing.assert_allclose(w,baseline_w,rtol=0,atol=1e-12)
    return {"outputs":n,"bins":250,"batch":64,"resume_image":128,"durable_replay_bounds":trace,
            "silent_image":128, "last_batch_size":3, "observations":obs, "max_count_error":0,
            "max_weight_error_after_training_resume":float(np.abs(w-baseline_w).max()),
            "max_theta_error_after_training_resume":float(np.abs(theta-baseline_theta).max()),
            "engine":engine.info,"evaluation":gpu.info}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs",type=int,choices=(225,400),required=True)
    parser.add_argument("--graph",action="store_true",help="Require CUDA Graph training before/after readout")
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    result=verify(args.outputs,args.graph)
    args.report.write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps(result))


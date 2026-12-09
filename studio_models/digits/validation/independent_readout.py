"""Independent FP64 readout using only archived inputs and public MNIST test IDX."""
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import struct

import numpy as np


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(2**20), b""):
            h.update(block)
    return h.hexdigest()


def labels_from_calibration(spikes, labels):
    means = np.stack([spikes[labels == k].mean(axis=0) for k in range(10)])
    best = means.argmax(axis=0)
    best[means.max(axis=0) == 0] = -1
    return best


def readout(spikes, classes):
    scores = np.zeros((len(spikes),10))
    for label in range(10):
        members = np.flatnonzero(classes == label)
        if len(members):
            scores[:,label] = spikes[:,members].sum(axis=1) / len(members)
    winner = scores.argmax(axis=1)
    winner[scores.max(axis=1) == 0] = -1
    return winner,scores


def iq(x):
    return np.quantile(x,[0,.25,.5,.75,1]).tolist()


def hist(x):
    return {str(k):int(np.count_nonzero(x == k)) for k in range(-1,10)}


def clipped_scale(weights):
    """Independently solve sum_i min(1, c_j w_ij) = 78.4 for each target column."""
    normalized = np.zeros_like(weights)
    scales = np.empty(weights.shape[1])
    for col,v in enumerate(weights.T):
        if np.count_nonzero(v) < 79:
            raise ValueError(f"Too few positive weights in column {col}")
        lo,hi = 0.,1.
        while np.minimum(1,hi*v).sum() < 78.4:
            hi *= 2
        for _ in range(64):
            mid = (lo+hi)/2
            if np.minimum(1,mid*v).sum() < 78.4:
                lo = mid
            else:
                hi = mid
        scales[col] = (lo+hi)/2
        normalized[:,col] = np.minimum(1,scales[col]*v)
    return normalized,scales


def replay(raster, w, theta):
    # Maintain the absolute next eligible bin after a spike. An emission in
    # bin k is delivered in bin k+1. Five intervening bins clamp V to -60 mV.
    n = len(theta)
    leak = math.exp(-1/100)
    v = np.full(n,-65.)
    eligible_at = np.zeros(n,np.int64)
    totals = np.zeros(n,np.int32)
    last = np.zeros(n,bool)
    first_time = -1
    first_size = 0
    multi_bins = 0
    for tick in range(len(raster)):
        active = tick >= eligible_at
        if tick:
            inp = w[np.flatnonzero(raster[tick-1])].sum(axis=0)
            inhibition = (last.sum()-last.astype(np.int32)) * -120
            new = -65 + (v+65)*leak + inp + inhibition
        else:
            new = np.full(n,-65.)
        v[:] = -60
        v[active] = new[active]
        last = active & (v >= theta-52)
        active_count = int(last.sum())
        if active_count and first_time < 0:
            first_time, first_size = tick, active_count
        multi_bins += int(active_count>1)
        v[last] = -60
        eligible_at[last] = tick + 6
        totals += last
    return totals, first_time, first_size, multi_bins


def load_idx(folder):
    names=["t10k-images-idx3-ubyte.gz","t10k-labels-idx1-ubyte.gz"]
    expected=["8d422c7b0a1c1c79245a5bcf07fe86e33eeafee792b84584aec276f5a2dbc4e6",
              "f7ae60f92e00ec6debd23a6088c31dbd2371eca3ffa0defaefb259924204aec6"]
    blobs=[]
    for name, want in zip(names,expected):
        p=folder/name
        if digest(p)!=want:
            raise ValueError(f"Incorrect canonical MNIST archive {name}")
        blobs.append(gzip.decompress(p.read_bytes()))
    if struct.unpack(">IIII",blobs[0][:16]) != (2051,10000,28,28) or struct.unpack(">II",blobs[1][:8]) != (2049,10000):
        raise ValueError("Invalid MNIST test header")
    return np.frombuffer(blobs[0],np.uint8,offset=16).reshape(10000,784),np.frombuffer(blobs[1],np.uint8,offset=8)


def verify(folder,data,size,repeat=1):
    parent=Path(folder)
    out=parent/"diagnostics"
    run=parent/str(size)
    sub=run/("repeat_%02d"%repeat)
    config=json.loads((run/"config.json").read_text())
    images, y = load_idx(data)
    with np.load(run/"inputs.npz") as z:
        row_ids = z["mnist_test_ids"][z["test_ids"]]
        seeds = z["test_seeds"]
    with np.load(run/"baseline.npz") as z:
        w,theta,classes=z["weights"],z["theta"],z["classes"]
        assigned = labels_from_calibration(z["calibration_spikes"],z["calibration_labels"])
    if not np.array_equal(classes,assigned):
        raise ValueError("Training responses assign different neuron classes")
    with np.load(sub/"mask.npz") as z:
        mask=z["alive"]
    damaged=w*mask
    normalized,scales=clipped_scale(damaged)
    truth=y[row_ids]
    chosen=np.sort(np.concatenate([np.flatnonzero(truth==k)[:20] for k in range(10)]))
    # Regenerate each original PCG64 raster using the seed and input-index file.
    # Keep rasters in memory so every stage below consumes exactly the same events.
    rasters = []
    for row in chosen:
        rate=images[row_ids[row]].astype(float)*(config["peak_hz"]/255)
        p=-np.expm1(-rate*.001)
        gen=np.random.Generator(np.random.PCG64(int(seeds[row])))
        rasters.append(gen.random((config["bins"],784)) < p)
    rows={}
    stage_arrays={}
    reports=[]
    paths=(run/"test_baseline.npz",sub/"test_damaged.npz",sub/"test_normalized.npz")
    for stage,weights,path in zip(("healthy","damaged","normalized"),(w,damaged,normalized),paths):
        with np.load(path) as z:
            spikes,reported,truth_saved=z["spikes"],z["predicted"],z["truth"]
        if not np.array_equal(truth_saved,truth):
            raise ValueError(f"Test labels/order changed in {path}")
        preds,scores=readout(spikes,classes)
        if not np.array_equal(preds,reported):
            raise ValueError(f"Saved predictions differ from independent decoder in {stage}")
        counts=np.empty((len(chosen),size),np.int32)
        timings=np.empty((len(chosen),3),np.int32)
        for i,r in enumerate(rasters):
            counts[i],*timings[i]=replay(r,weights,theta)
        pred_cpu,_=readout(counts,classes)
        diff=np.abs(counts-spikes[chosen])
        if np.any(diff) or np.any(pred_cpu != preds[chosen]):
            raise ValueError(f"Independent readout differs from {stage}, max spike error {diff.max()}")
        sums=spikes.sum(axis=1)
        assigned_active=spikes[:,classes>=0].sum(axis=1)
        margins=np.sort(scores,axis=1)
        ranks=np.argsort(-spikes.sum(axis=0),kind="stable")[:10]
        rows[stage]=(preds,spikes)
        stage_arrays[stage+"_cpu_spikes"]=counts
        stage_arrays[stage+"_cpu_predictions"]=pred_cpu
        stage_arrays[stage+"_first_bin_group_and_multibin_count"]=timings
        percentile = float(np.quantile(weights,.98,method="linear"))
        reports.append({"stage":stage,"file_sha256":digest(path),"accuracy_percent":float(100*(preds==truth).mean()),
            "correct_count":int((preds==truth).sum()),"fully_silent_images":int((sums==0).sum()),
            "unclassified_images":int((preds<0).sum()),
            "silent_among_assigned_cells":int((assigned_active==0).sum()),
            "any_class_score_ties_among_nonzero_images":int(((margins[:,-1]==margins[:,-2]) & (assigned_active>0)).sum()),
            "prediction_histogram":hist(preds),"per_digit_correct":[int(((truth==k)&(preds==k)).sum()) for k in range(10)],
            "total_output_spikes":int(spikes.sum()),"spikes_per_image_min_q1_median_q3_max":iq(sums),
            "active_cells_per_image_min_q1_median_q3_max":iq((spikes>0).sum(axis=1)),
            "weights":{"sum_incoming_min_q1_median_q3_max":iq(weights.sum(axis=0)),
                "positive_inputs_per_cell_min_q1_median_q3_max":iq((weights>0).sum(axis=0)),
                "q98":percentile,"contacts_above_q98":int((weights>percentile).sum()),
                "ones":int((weights==1).sum()),"positive_weights":int((weights>0).sum()),
                "masked_contact_max":float(weights[~mask].max()),"max_weight":float(weights.max())},
            "top_10_cells_by_test_spikes":[{"neuron":int(k),"assigned_digit":int(classes[k]),
                    "spikes":int(spikes[:,k].sum()),"images_active":int((spikes[:,k]>0).sum())} for k in ranks],
            "cpu_200":{"accuracy_percent":float(100*(pred_cpu==truth[chosen]).mean()),
                "max_abs_spike_count_error":int(diff.max()),"prediction_mismatches":int((pred_cpu!=preds[chosen]).sum()),
                "total_spikes":int(counts.sum()),"silent":int((counts.sum(axis=1)==0).sum()),
                "first_spike_bin_among_responding_min_q1_median_q3_max":iq(timings[timings[:,0]>=0,0]),
                "first_simultaneous_spike_count_min_q1_median_q3_max":iq(timings[timings[:,0]>=0,1]),
                "images_with_simultaneous_first_spikes":int((timings[:,1]>1).sum())}})
    damaged_pred,ds=rows["damaged"]
    norm_pred,ns=rows["normalized"]
    changed=damaged_pred!=norm_pred
    both_active=(ds.sum(axis=1)>0) & (ns.sum(axis=1)>0)
    result={"outputs":size,"repeat":repeat,"snapshot_sources":{str(p.relative_to(run)):digest(p) for p in
            [run/"config.json",run/"inputs.npz",run/"baseline.npz",sub/"mask.npz"]},
        "sample_method":"First 20 test presentations for each true digit, sorted back into the saved order",
        "num_reference_test_images":len(truth),"num_cpu_test_images":len(chosen),"bins":config["bins"],
        "seed":config["seed"],"peak_hz":config["peak_hz"],"raster_seed_source":"inputs.npz:test_seeds",
        "rng":"numpy PCG64 with exact Bernoulli probability for a nonempty Poisson bin",
        "raster_storage":"subset NPZ packed_input_rasters[image,tick,byte], first source at low bit (numpy.unpackbits axis=2 bitorder=little)",
        "test_poisson_spikes_on_cpu_subset":sum(int(sp.sum()) for sp in rasters),
        "test_digit_counts":np.bincount(truth,minlength=10).tolist(),"class_assignment":hist(classes),
        "theta_min_q1_median_q3_max":iq(theta),"theta_by_assigned_digit":{
            str(k):iq(theta[classes==k]) for k in range(10) if (classes==k).any()},
        "retained_contacts":int(mask.sum()),"total_input_contacts":int(mask.size),
        "normalization_scalar_min_q1_median_q3_max":iq(scales),"stages":reports,
        "transitions_damaged_to_normalized":{"changed_prediction":int(changed.sum()),
           "correct_to_wrong":int(((damaged_pred==truth)&(norm_pred!=truth)).sum()),
           "wrong_to_correct":int(((damaged_pred!=truth)&(norm_pred==truth)).sum()),
           "correct_both":int(((damaged_pred==truth)&(norm_pred==truth)).sum()),
           "fully_silent_to_active":int(((ds.sum(axis=1)==0)&(ns.sum(axis=1)>0)).sum()),
           "active_to_fully_silent":int(((ds.sum(axis=1)>0)&(ns.sum(axis=1)==0)).sum()),
           "median_spike_count_change":float(np.median(ns.sum(axis=1)-ds.sum(axis=1))),
           "accuracies_on_both_active_percent": [float(100*(pred[both_active]==truth[both_active]).mean()) for pred in (damaged_pred,norm_pred)]}}
    tag=f"readout_{size}_repeat_{repeat:02d}"
    (out/(tag+".json")).write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    np.savez_compressed(out/(tag+"_subset.npz"),schedule_rows=chosen,original_mnist_ids=row_ids[chosen],
        truth=truth[chosen],raster_seeds=seeds[chosen],
        packed_input_rasters=np.packbits(np.stack(rasters),axis=2,bitorder="little"),**stage_arrays)
    print(json.dumps({"outputs":size,"stages":[(r["stage"],r["accuracy_percent"],r["fully_silent_images"],
          r["prediction_histogram"],r["total_output_spikes"],r["cpu_200"]["max_abs_spike_count_error"]) for r in reports],
          "transitions":result["transitions_damaged_to_normalized"]}))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--folder",type=Path,required=True)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--outputs",type=int,choices=(225,400),required=True)
    args=p.parse_args()
    verify(args.folder,args.data,args.outputs)

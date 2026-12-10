"""Recompute the two full MNIST tables from archived spike counts, weights and labels (CPU only)."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile

import numpy as np

if __package__:
    from .independent_readout import clipped_scale, digest, labels_from_calibration, readout
else:
    from independent_readout import clipped_scale, digest, labels_from_calibration, readout

TRAIN, TEST = 60000, 10000
LABEL_FILES = {
    TRAIN: ("train-labels-idx1-ubyte.gz", "3552534a0a558bbed6aed32b30c495cca23d567ec52cac8be1a0730e8010255c"),
    TEST: ("t10k-labels-idx1-ubyte.gz", "f7ae60f92e00ec6debd23a6088c31dbd2371eca3ffa0defaefb259924204aec6"),
}

def require(value, context):
    if not value:
        raise ValueError(context)

def json_at(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def labels(data, length):
    filename, sha = LABEL_FILES[length]
    require(digest(data / filename) == sha, f"{filename}: archive SHA-256")
    with gzip.open(data / filename, "rb") as stream:
        require(struct.unpack(">II", stream.read(8)) == (2049, length), f"{filename}: IDX header")
        array = np.frombuffer(stream.read(), dtype=np.uint8)
    require(array.shape == (length,) and np.all(array < 10), f"{filename}: labels")
    return array

def compare_numbers(actual, wanted, path):
    """Numerical tables are JSON; compare percentages at sub-observation resolution."""
    if isinstance(wanted, dict):
        require(actual.keys() == wanted.keys(), f"{path}: metric fields")
        for k,v in wanted.items():
            compare_numbers(actual[k], v, f"{path}.{k}")
    elif isinstance(wanted,list):
        require(len(actual)==len(wanted), f"{path}: item count")
        for i,v in enumerate(wanted):
            compare_numbers(actual[i],v,f"{path}[{i}]")
    elif type(wanted) is float:
        require(np.isclose(actual,wanted,atol=1e-10,rtol=0),f"{path}: {actual} != {wanted}")
    else:
        require(actual == wanted, f"{path}: {actual} != {wanted}")

def check_schedule(a,b):
    stages = {"calibration":TRAIN,"test":TEST,"train0":TRAIN,"train1":TRAIN}
    stages.update({f"recovery{r}_{epoch}":TRAIN for r in range(5) for epoch in range(2)})
    keys = {"mnist_train_ids","mnist_test_ids"} | {s+"_"+k for s in stages for k in ("ids","seeds")}
    signature = hashlib.sha256()
    with np.load(a,allow_pickle=False) as left, np.load(b,allow_pickle=False) as right:
        require(set(left.files)==keys==set(right.files),"Schedule: stage set")
        for key in sorted(keys):
            x,y=left[key],right[key]
            require(x.dtype == y.dtype and np.array_equal(x,y),f"Schedule differs between 225 and 400: {key}")
            if key in ("mnist_train_ids","mnist_test_ids"):
                expected=TRAIN if key=="mnist_train_ids" else TEST
                require(np.array_equal(x,np.arange(expected)),f"{key}: original IDX split")
            else:
                stage,column=key.rsplit("_",1)
                require(x.shape == (stages[stage],),f"{key}: shape")
                if column=="ids":
                    sequence=x if stage in ("calibration","test") else np.sort(x)
                    require(x.dtype.kind in "ui" and np.array_equal(sequence,np.arange(stages[stage])),f"{key}: invalid order")
                else:
                    require(x.dtype==np.uint32,f"{key}: PCG seeds")
            signature.update(key.encode()+b"\0"+x.dtype.str.encode()+b"\0"+x.tobytes())
    return {"identical_arrays":len(keys),"array_sha256":signature.hexdigest(),"archive_sha256":[digest(a),digest(b)]}

def stats(values):
    return {"mean_percent":float(np.mean(values)),
            "sample_sd_percent":float(np.std(values,ddof=1)) if len(values)>1 else None,"n":len(values)}

class Audit:
    def __init__(self, directory, n, train_labels, test_labels):
        self.root, self.n = directory,n
        self.journal=directory/".mnist-state"
        self.train_labels,self.test_labels=train_labels,test_labels
        self.cfg=json_at(directory/"config.json")
        for k,v in dict(format="studio-mnist-1",outputs=n,preset="full",repeats=5,recovery_epochs=2,
                        baseline_selection="best_epoch_end",calcium_control=False,bins=250,backend="genn").items():
            require(self.cfg[k] == v,f"{directory}/{k}: expected {v}")
        self.phase=self.tests=self.weight_states=0
        self.max_sum_error=0.
        self.obs=dict(training_images=0,evaluation_images=0,input_spikes=0,output_spikes=0)
        self.input_totals={}
        self.identity=json_at(self.journal/"identity.json")
        for k in ("config","inputs"):
            file="config.json" if k=="config" else "inputs.npz"
            require(digest(directory/file)==self.identity[k+"_sha256"],f"{directory}/{file}: checkpoint SHA-256")

    def checkpoint(self,label,length,rule):
        self.phase+=1
        stem=self.journal/f"phase_{self.phase:04}"
        with np.load(stem.with_suffix(".npz"),allow_pickle=False) as z:
            meta=json.loads(z["metadata"].item())
            require(meta["position"]==length and meta["key"]==[label,rule,length,self.n],
                    f"{stem}: incomplete or different phase {label}")
            weights,theta=(z["weights"],z["theta"]) if rule else (None,None)
        delta=meta["observations"]
        for k,v in self.obs.items():
            require(type(delta[k]) is int and delta[k]>=0,f"{stem}: invalid {k}")
            self.obs[k]=v+delta[k]
        require((delta["training_images"],delta["evaluation_images"])==
                ((length,0) if rule else (0,length)),f"{stem}: number of images")
        self.input_totals[label]=delta["input_spikes"]
        if rule:
            return weights,theta
        counts=np.load(stem.with_suffix(".npy"),mmap_mode="r",allow_pickle=False)
        require(counts.shape==(length,self.n) and counts.dtype==np.int32 and counts.min()>=0,
                f"{stem}: readout dimensions or values")
        require(int(counts.sum(dtype=np.int64))==delta["output_spikes"],f"{stem}: raw output spike total")
        return counts

    def check_weights(self,path,weights,theta,mask=None):
        require(weights.shape==(784,self.n) and theta.shape==(self.n,),f"{path}: state shape")
        require(weights.dtype==theta.dtype==np.float64 and np.isfinite(weights).all() and
                weights.min()>=0 and weights.max()<=1 and np.isfinite(theta).all() and theta.min()>=0,
                f"{path}: invalid weights/thresholds")
        if mask is not None:
            require(np.count_nonzero(weights[~mask])==0,f"{path}: damaged contacts are nonzero")
        deviation=float(np.max(np.abs(weights.sum(axis=0)-78.4)))
        require(deviation<1e-9,f"{path}: input weight sum error {deviation}")
        self.max_sum_error=max(self.max_sum_error,deviation)
        self.weight_states+=1

    def read_test(self,name,classes):
        raw=self.checkpoint(name,TEST,None)
        with np.load(self.root/(name+".npz"),allow_pickle=False) as z:
            spikes,reported,truth=z["spikes"],z["predicted"],z["truth"]
            require(np.array_equal(truth,self.test_labels),f"{name}: truth differs from official MNIST")
            require(spikes.dtype==np.int32 and np.array_equal(spikes,raw),f"{name}: spikes differ from journal")
            predicted,_=readout(raw,classes)
            require(reported.dtype.kind in "iu" and np.array_equal(predicted,reported),f"{name}: predicted classes")
        self.tests+=1
        return int(np.count_nonzero(predicted==truth))/100.

    def baseline(self):
        with np.load(self.root/"initial.npz",allow_pickle=False) as z:
            self.check_weights("initial",z["weights"],z["theta"])
        candidates,best=[],None
        for epoch in (1,2):
            weights,theta=self.checkpoint(f"baseline/epoch_{epoch}/training",TRAIN,"stdp")
            self.check_weights(f"train{epoch}",weights,theta)
            cal=self.checkpoint(f"baseline/epoch_{epoch}/class_assignment",TRAIN,None)
            classes=labels_from_calibration(cal,self.train_labels)
            score=self.read_test(f"test_epoch_{epoch}",classes)
            candidates.append({"epoch":epoch,"test_accuracy_percent":score})
            if best is None or score>best[0]:
                best=score,epoch,weights,theta,cal,classes
        score,epoch,weights,theta,cal,classes=best
        with np.load(self.root/"baseline.npz",allow_pickle=False) as z:
            for key,expected in (("weights",weights),("theta",theta),("calibration_spikes",cal),
                                 ("classes",classes),("calibration_labels",self.train_labels)):
                require(np.array_equal(z[key],expected),f"baseline.{key}: selected epoch mismatch")
        require(digest(self.root/"test_baseline.npz")==digest(self.root/f"test_epoch_{epoch}.npz"),
                "test_baseline: saved readout differs from selected epoch")
        self.baseline_weights=weights
        self.baseline_theta=theta
        return score,epoch,classes,candidates

    def repeat(self,k,classes):
        name=f"repeat_{k:02}"
        sub=self.root/name
        metrics=json_at(sub/"metrics.json")
        require(metrics["repeat"]==k,f"{name}: repeat index")
        mask_file=sub/"mask.npz"
        with np.load(mask_file,allow_pickle=False) as z:
            mask=z["alive"]
        require(mask.shape==(784,self.n) and mask.dtype==bool,f"{name}: mask dimensions or dtype")
        gen=np.random.Generator(np.random.PCG64(np.random.SeedSequence([self.cfg["seed"],99+k])))
        require(np.array_equal(mask,gen.random(mask.shape)>=.8),f"{name}: mask differs from seeded p=0.8 lesion")
        sha=digest(mask_file)
        require(sha==metrics["mask_sha256"] and int(mask.sum())==metrics["surviving"],f"{name}: mask metadata")
        # The pre-repair arrays were not serialized separately. Reconstruct
        # the zeroed and normalized arrays from the saved baseline and mask.
        faulty=np.where(mask,self.baseline_weights,0.)
        require(np.count_nonzero(faulty[~mask])==0 and np.array_equal(faulty[mask],self.baseline_weights[mask]),
                f"{name}: unnormalized lesion")
        normalized,_=clipped_scale(faulty)
        self.check_weights(name+"/reconstructed_normalized",normalized,self.baseline_theta,mask)
        damaged=self.read_test(name+"/test_damaged",classes)
        norm=self.read_test(name+"/test_normalized",classes)
        compare_numbers(metrics["faulty_percent"],damaged,name+".faulty")
        compare_numbers(metrics["normalized_percent"],norm,name+".normalized")
        curves={}
        for rule in ("stdp","astdp"):
            curve=[]
            for epoch in range(2):
                for quarter in range(4):
                    label=f"{name}/{rule}/epoch_{epoch+1}/quarter_{quarter+1}"
                    weights,theta=self.checkpoint(label,TRAIN//4,rule)
                    self.check_weights(label,weights,theta,mask)
                    if rule=="astdp":
                        require(self.input_totals[label]==self.input_totals[label.replace("/astdp/","/stdp/")],
                                f"{label}: branch input spike totals differ")
                    measured=self.read_test(f"{name}/test_{rule}_{epoch}_{quarter}",classes)
                    curve.append(dict(images=TRAIN*epoch+(quarter+1)*(TRAIN//4),accuracy_percent=measured))
            with np.load(sub/(rule+"_final.npz"),allow_pickle=False) as final:
                require(np.array_equal(final["weights"],weights) and np.array_equal(final["theta"],theta),
                        f"{name}: final {rule} weights/thresholds differ from completed quarter")
            curves[rule]=curve
            compare_numbers(metrics["recovery"][rule],curve,name+"."+rule)
        return {"repeat":k,"mask_sha256":sha,"surviving":int(mask.sum()),"faulty_percent":damaged,
                "normalized_percent":norm,"recovery":curves}

    def verify(self,repeats):
        baseline,epoch,classes,candidates=self.baseline()
        rows=[self.repeat(k,classes) for k in range(1,repeats+1)]
        expected={"training_images":2*TRAIN+repeats*4*TRAIN,
                  "evaluation_images":2*(TRAIN+TEST)+repeats*18*TEST}
        for key,count in expected.items():
            require(self.obs[key]==count,f"{self.n}: unexpected {key} {self.obs[key]}")
        table={"stdp_one_epoch":stats([r["recovery"]["stdp"][3]["accuracy_percent"] for r in rows]),
               "astdp_best_point":stats([max(p["accuracy_percent"] for p in r["recovery"]["astdp"]) for r in rows])}
        curves={rule:[{"images":15000*(i+1),**stats([r["recovery"][rule][i]["accuracy_percent"] for r in rows])}
                      for i in range(8)] for rule in ("stdp","astdp")}
        aggregate={"faulty":stats([r["faulty_percent"] for r in rows]),
                   "normalized":stats([r["normalized_percent"] for r in rows]),
                   "table2_report":table,"equal_budget":curves}
        require(len({r["mask_sha256"] for r in rows})==len(rows),f"{self.n}: repeated mask")
        revision=None
        if repeats==5:
            summary=json_at(self.root/"summary.json")
            revision=summary["application_revision"]
            for k,v in {"config":self.cfg,"baseline_percent":baseline,"baseline_candidates":candidates,
                        "selected_baseline_epoch":epoch,"observations":self.obs,"repeats":rows,**aggregate}.items():
                compare_numbers(summary[k],v,f"{self.n}.summary.{k}")
            for field in ("config_sha256","inputs_sha256"):
                require(summary[field]==self.identity[field],f"{self.n}: final {field}")
            progress=json_at(self.root/"progress.json")
            require(progress["status"]=="complete" and progress["total_images"]==progress["completed_images"]==
                    sum(expected.values()),f"{self.n}: progress not complete")
            require(expected=={"training_images":1320000,"evaluation_images":1040000},"full observation count")
        return {"outputs":self.n,"baseline_percent":baseline,"selected_epoch":epoch,"baseline_candidates":candidates,
                "nonduplicate_10000_image_tests_checked":self.tests,"tested_predictions":TEST*self.tests,
                "weight_matrices_checked_including_reconstructions":self.weight_states, "largest_weight_sum_error":self.max_sum_error,
                "restored_nonzero_damaged_weights":0,"observations":self.obs,"phase_count":self.phase,
                "seed":self.cfg["seed"],"image_ms":self.cfg["bins"],"config_sha256":self.identity["config_sha256"],
                "implementation_sha256":self.identity["implementation"],"application_revision":revision,
                "engine":self.identity["engine"],"repeats":rows,**aggregate,
                "astdp_best_common_budget":max(curves["astdp"],key=lambda x:x["mean_percent"])}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder",required=True,type=Path,help="Parent of 225 and 400 full-run directories")
    parser.add_argument("--data",required=True,type=Path,help="Official MNIST IDX .gz directory")
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--completed-repeats",type=int,choices=range(1,6),default=5,
                        help="Audit only first N completed repeats; default checks both full summaries")
    args=parser.parse_args()
    try:
        roots=[args.folder/str(n) for n in (225,400)]
        plan=check_schedule(*(r/"inputs.npz" for r in roots))
        train,test=labels(args.data,TRAIN),labels(args.data,TEST)
        audits=[Audit(d,n,train,test) for d,n in zip(roots,(225,400))]
        require(audits[0].cfg["seed"]==audits[1].cfg["seed"],"Seeds differ")
        runs=[a.verify(args.completed_repeats) for a in audits]
        require(audits[0].input_totals==audits[1].input_totals,"Observed input spike totals differ between output sizes")
        result={"status":"verified_full" if args.completed_repeats==5 else "verified_prefix",
                "repeats_per_size":args.completed_repeats,"input_schedule":plan,
                "matched_input_spike_totals_in_phases":audits[0].phase,
                "weight_checks":"initial, healthy epoch ends, all repair quarter checkpoints and final arrays; pre-repair damaged and normalized matrices reconstructed independently from baseline and masks",
                "verified_runs":runs}
        args.output.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=args.output.parent,delete=False,mode="w",encoding="utf8") as f:
            name=f.name
            try:
                json.dump(result,f,indent=2,allow_nan=False)
                f.write("\n")
            except BaseException:
                f.close()
                os.unlink(name)
                raise
        os.replace(name,args.output)
        print(f"{result['status']}: {args.completed_repeats} repeat(s) per size, {sum(x['tested_predictions'] for x in runs)} predictions checked; {args.output}")
    except (OSError,KeyError,ValueError) as exc:
        parser.exit(1,f"Audit failed: {exc}\n")

if __name__=="__main__":
    main()

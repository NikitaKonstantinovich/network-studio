import contextlib
import hashlib
import io
import json
from pathlib import Path
import statistics
import tempfile
import unittest

from . import full_report as report


def save(path, value):
    path.write_text(json.dumps(value),encoding="utf-8")


def fixture(root, n, final):
    root.mkdir()
    config = {"format":"studio-mnist-1","preset":"full","outputs":n,"backend":"cpu","seed":11,
              "recovery_epochs":1,"repeats":5}
    save(root/"config.json",config)
    (root/"inputs.npz").write_bytes(b"fixture input schedule")
    rows = []
    for i in range(1,6 if final else 2):
        sub = root/f"repeat_{i:02d}"
        sub.mkdir()
        (sub/"mask.npz").write_bytes(bytes([i]))
        # Peak varies between repeats. Max after averaging gives a different result.
        increments = [12,4,8,1] if i%2 else [0,16,2,6]
        curves = {"stdp":[{"images":15000*(k+1),"accuracy_percent":50+i+k} for k in range(4)],
                  "astdp":[{"images":15000*(k+1),"accuracy_percent":50+i+v} for k,v in enumerate(increments)]}
        row = {"repeat":i,"faulty_percent":30+i,"normalized_percent":50+i,"recovery":curves,
               "mask_sha256":hashlib.sha256(bytes([i])).hexdigest(),"surviving":100}
        save(sub/"metrics.json",row)
        rows.append(row)
    if final:
        data = {"repeats":rows,"config":config,"config_sha256":report.digest(root/"config.json"),
                "inputs_sha256":report.digest(root/"inputs.npz"),"experiment":"MNIST mask 0.8",
                "dataset":{"train_examples":60000,"test_examples":10000},"engine":{"backend":"cpu"},
                "selected_baseline_epoch":2,"baseline_percent":90.,
                "observations":{},"application_revision":"fixture","implementation_sha256":"fixture",
                "topology":{"sources":784,"adaptive_lif":n,"excitatory":784*n,"lateral_inhibitory_no_self":n*(n-1)},
                "elapsed_simulation_pipeline_s":1,"faulty":report.stats([r["faulty_percent"] for r in rows]),
                "normalized":report.stats([r["normalized_percent"] for r in rows]),
                "table2_report":{"stdp_one_epoch":report.stats([r["recovery"]["stdp"][3]["accuracy_percent"] for r in rows]),
                "astdp_best_point":report.stats([max(p["accuracy_percent"] for p in r["recovery"]["astdp"]) for r in rows])}}
        save(root/"summary.json",data)


class FullReportTests(unittest.TestCase):
    def test_full_comparison_and_partial_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a,b,out = root/"225",root/"400",root/"report"
            fixture(a,225,True)
            fixture(b,400,False)
            args = ["--run-225",str(a),"--run-400",str(b),"--output",str(out),"--require-complete"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(3,report.main(args))
            snap = report.read(out/"report.json")
            self.assertEqual("intermediate",snap["status"])
            series = snap["runs"][0]
            self.assertEqual("complete",series["status"])
            self.assertEqual(1,snap["runs"][1]["completed_repeats"])
            self.assertEqual(73.08,snap["runs"][1]["table2"]["normalized"]["paper_mean"])
            self.assertEqual(.87,snap["runs"][1]["table2"]["normalized"]["paper_sd"])
            self.assertEqual([15000,30000,15000,30000,15000],[r["astdp_peak_images"] for r in series["per_repeat"]])
            self.assertEqual(66.6,series["table2"]["astdp_peak"]["mean_percent"])
            equal = series["equal_budget"][-1]["difference_pp"]
            self.assertAlmostEqual(0.,equal["mean_percent"])
            self.assertAlmostEqual(statistics.stdev([-2,3,-2,3,-2]),equal["sample_sd_percent"])
            self.assertIn("Разность, п.п.",(out/"report.md").read_text(encoding="utf-8"))
            c=root/"new400"
            fixture(c,400,True)
            args[3] = str(c)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0,report.main(args))
            self.assertEqual("complete",report.read(out/"report.json")["status"])
            (a/"repeat_01/mask.npz").write_bytes(b"other")
            with self.assertRaisesRegex(ValueError,"hash mismatch"):
                report.snapshot(a,225)

    def test_partial_test_scores_and_checkpoint(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy is optional for reading intermediate prediction archives")
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/"225"
            fixture(root,225,False)
            pending=root/"repeat_02"
            pending.mkdir()
            save(root/"progress.json",{"stage":"recovery1_0","phase_image":105,"phase_images":15000,"checkpoint_image":100})
            truth=np.zeros(10000,dtype=np.int8)
            predictions=np.ones_like(truth)
            predictions[:6000]=0
            np.savez_compressed(pending/"test_stdp_0_0.npz",predicted=predictions,truth=truth)
            predictions[6000:6700]=0
            np.savez_compressed(pending/"test_astdp_0_0.npz",predicted=predictions,truth=truth)
            (pending/"test_stdp_0_1.npz").write_bytes(b"archive still being written")
            view=report.snapshot(root,225)
            self.assertEqual(100,view["progress"]["checkpoint_image"])
            self.assertEqual(1,view["completed_repeats"])
            self.assertEqual([{"images":15000,"stdp":60.,"astdp":67.,"paired_difference_pp":7.}],
                             view["active_repeat"]["test_points"])

    def test_empty_and_wrong_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            self.assertEqual("awaiting_config",report.snapshot(root/"missing",225)["status"])
            fixture(root/"225",225,False)
            path=root/"225/repeat_01/metrics.json"
            row=report.read(path)
            row["recovery"]["stdp"][0]["images"]+=1
            save(path,row)
            with self.assertRaisesRegex(ValueError,"different recovery budget"):
                report.snapshot(root/"225",225)


if __name__=="__main__":
    unittest.main()

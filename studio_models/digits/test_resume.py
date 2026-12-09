"""Verify bit-exact image-boundary continuation on the real MNIST smoke subset."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

from . import protocol
from .resume import Journal, output_lock

class ImageResume(unittest.TestCase):
    def test_resume_across_training_recovery_and_evaluation(self):
        config = json.loads(Path(__file__).with_name("smoke.json").read_text())
        config["baseline_selection"] = "best_epoch_end"
        config["bins"] = 40
        build = protocol.ROOT / "build"
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build,prefix="mnist-resume-") as temporary:
            out = Path(temporary) / "interrupted"
            reference = Path(temporary) / "uninterrupted"
            original = Journal.images
            for phase, limit in [(1,7),(9,4),(10,5)]:
                def interrupt(journal, stage, length, w, th, rule, obs, calculate):
                    def simulate(row):
                        if journal.phase == phase and row == limit:
                            raise KeyboardInterrupt("simulated interruption")
                        return calculate(row)
                    return original(journal,stage,length,w,th,rule,obs,simulate)
                with patch.object(Journal,"images",interrupt), self.assertRaises(KeyboardInterrupt):
                    protocol.run(config,out,resume=phase!=1,checkpoint_every=3)
                progress = json.loads((out/"progress.json").read_text())
                self.assertEqual((progress["phase"],progress["checkpoint_image"]),(phase,limit//3*3))
            with self.assertRaisesRegex(ValueError,"configuration"):
                protocol.run(dict(config,outputs=400),out,resume=True)
            with output_lock(out,True), self.assertRaisesRegex(ValueError,"owns"):
                protocol.run(config,out,resume=True)
            actual = protocol.run(config,out,resume=True,checkpoint_every=4)
            expected = protocol.run(config,reference,checkpoint_every=8)
            self.assertGreater(actual["observations"]["output_spikes"],0)
            for field in ("observations","repeats","baseline_percent","baseline_candidates","selected_baseline_epoch",
                          "normalized","faulty","equal_budget","table2_report"):
                self.assertEqual(actual[field],expected[field])
            for final in reference.rglob("*.npz"):
                rel = final.relative_to(reference)
                if ".mnist-state" in rel.parts:
                    continue
                with np.load(final,allow_pickle=False) as a, np.load(out/rel,allow_pickle=False) as b:
                    self.assertEqual(a.files,b.files)
                    for key in a.files:
                        np.testing.assert_array_equal(a[key],b[key],err_msg=f"{rel} {key}")
            self.assertEqual(json.loads((out/"progress.json").read_text())["status"],"complete")

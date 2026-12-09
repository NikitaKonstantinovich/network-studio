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
    def test_batched_evaluation_preserves_cursor_and_input_order(self):
        build = protocol.ROOT / "build"
        build.mkdir(exist_ok=True)
        length, every = 23, 7
        initial = dict(training_images=0,evaluation_images=0,input_spikes=0,output_spikes=0)
        weights, theta = np.zeros((2,3)),np.zeros(3)
        all_rows = np.arange(length,dtype=np.int32)
        expected = np.stack([all_rows,2*all_rows,3*all_rows],axis=1)
        def scalar(_):
            raise AssertionError("batched evaluation called scalar path")
        with tempfile.TemporaryDirectory(dir=build,prefix="mnist-batch-") as temporary:
            out = Path(temporary)
            first = Journal(out,False,every,{"test":1},length)
            calls = []
            def interrupted(start,stop):
                calls.append((start,stop))
                if start == 11:
                    raise KeyboardInterrupt()
                return all_rows[start:stop]+10, expected[start:stop]
            obs = initial.copy()
            with self.assertRaises(KeyboardInterrupt):
                first.images("eval",length,weights,theta,None,obs,scalar,calculate_batch=interrupted,batch_size=4)
            self.assertEqual(calls,[(0,4),(4,7),(7,11),(11,14)])
            self.assertEqual(obs,initial)
            progress = json.loads((out/"progress.json").read_text())
            self.assertEqual(progress["checkpoint_image"],7)
            resumed = Journal(out,True,every,{"test":1},length)
            ranges = []
            def batch(start,stop):
                ranges.append((start,stop))
                return all_rows[start:stop]+10, expected[start:stop]
            actual = resumed.images("eval",length,weights,theta,None,obs,scalar,calculate_batch=batch,batch_size=3)
            self.assertEqual(ranges,[(7,10),(10,13),(13,14),(14,17),(17,20),(20,21),(21,23)])
            np.testing.assert_array_equal(actual,expected)
            self.assertEqual(obs,dict(training_images=0,evaluation_images=length,
                                       input_spikes=int((all_rows+10).sum()),output_spikes=int(expected.sum())))
            del actual
            with self.assertRaisesRegex(ValueError,"frozen"):
                resumed.images("train",length,weights,theta,"stdp",obs,scalar,calculate_batch=batch,batch_size=3)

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

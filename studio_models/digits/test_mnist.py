"""Run from the checkout root with python -m unittest studio_models.digits.test_mnist."""
import unittest

import numpy as np

from .data import load_data
from .network import (Reference, TRACE_DECAY, assign_labels, encode, normalize, predict,
                      q98, topology, updates)


class MNISTChecks(unittest.TestCase):
    def test_topology(self):
        for n, feed, inhib in ((225, 176400, 50400), (400, 313600, 159600)):
            self.assertEqual(topology(n)["excitatory"], feed)
            self.assertEqual(topology(n)["lateral_inhibitory_no_self"], inhib)

    def test_fixture_is_real_and_disjoint(self):
        train, labels, test, truth, train_ids, test_ids = load_data("smoke")
        self.assertEqual((train.shape, test.shape), ((20, 784), (10, 784)))
        np.testing.assert_array_equal(np.bincount(labels), np.full(10, 2))
        np.testing.assert_array_equal(np.bincount(truth), np.ones(10))
        self.assertEqual((train_ids[0], labels[0], test_ids[0], truth[0]), (0, 5, 0, 7))

    def test_poisson_rates(self):
        spikes = encode([0, 127, 255], 100, 100000, 200.)
        expected = -np.expm1(-.2 * np.array([0, 127/255, 1]))
        self.assertFalse(spikes[:, 0].any())
        sigma = np.sqrt(expected * (1 - expected) / len(spikes))
        self.assertTrue(np.all(np.abs(spikes.mean(axis=0) - expected) <= 5 * sigma))
        np.testing.assert_array_equal(spikes, encode([0, 127, 255], 100, 100000, 200.))

    def test_combined_events_and_faults(self):
        w = np.array([[0., .3], [.8, .4]])
        mask = w != 0
        self.assertAlmostEqual(q98(w), .776)  # interpolates entries 2 and 3 at rank 2.94
        q = q98(w)
        updates(w, mask, [True, False], [True, True], np.array([.6, .2]),
                np.array([.7, .9]), "astdp", q)
        expected = [[0, .3 + .01*.6*(.3/q)**2 - .0001*.9],
                    [.8 + .01*.2*(.8/q)**2, .4 + .01*.2*(.4/q)**2]]
        np.testing.assert_allclose(w, expected, rtol=0, atol=1e-15)
        updates(w, mask, [True, False], [True, False], np.ones(2), np.ones(2), "astdp", 0)
        self.assertEqual(w[0,0], 0)
        self.assertEqual(w[1,0], expected[1][0])

    def test_column_normalization_and_bound(self):
        w = np.array([[0., .3], [.8, .03], [.2, .02]])
        mask = w != 0
        normalize(w, mask, target=1.5)
        np.testing.assert_allclose(w.sum(axis=0), [1.5, 1.5], atol=1e-14)
        np.testing.assert_allclose(w[:, 0], [0, 1., .5])
        self.assertTrue(np.all((w <= 1) & (w >= 0)))
        w.fill(0)
        with self.assertRaisesRegex(ValueError, "infeasible"):
            normalize(w, mask, target=1.5)

    def test_classes_exclude_silent_cells_and_mean_over_examples(self):
        counts = np.array([[2,1,0], [0,1,0], [0,3,0]])
        cls = assign_labels(counts, np.array([0,0,1]))
        np.testing.assert_array_equal(cls, [0,1,-1])
        np.testing.assert_array_equal(predict(np.array([[5,1,30], [0,2,10], [0,0,20]]), cls),
                                      [0,1,-1])

    def test_trace_update_one_bin_delay_and_frozen_inference(self):
        w = np.full((784, 1), .1)
        mask = np.ones_like(w, bool)
        spikes = np.zeros((2,784), bool)
        spikes[0,:200] = True
        theta = np.zeros(1)
        reference = Reference(1, 2)
        self.assertEqual(reference.present(spikes[:1], w, theta, mask, None)[0], 0)
        self.assertEqual(reference.present(spikes, w, theta, mask, None)[0], 1)
        np.testing.assert_array_equal(w, .1)
        np.testing.assert_array_equal(theta, 0.)
        self.assertEqual(reference.present(spikes, w, theta, mask, "stdp")[0], 1)
        np.testing.assert_allclose(w[:200], .1 + .01 * TRACE_DECAY, rtol=0, atol=1e-15)
        np.testing.assert_allclose(w[200:], .1)
        np.testing.assert_allclose(theta, .05)


    def test_recurrent_inhibition_blocks_next_response(self):
        w = np.zeros((784, 2))
        w[:14, 0] = 1
        w[14:28, 1] = 1
        spikes = np.zeros((3, 784), bool)
        spikes[1, 14:28] = True
        def counts():
            return Reference(2, 3).present(spikes, w, np.zeros(2), np.ones_like(w, bool), None)
        np.testing.assert_array_equal(counts(), [0, 1])
        spikes[0, :14] = True
        np.testing.assert_array_equal(counts(), [1, 0])

    def test_editing_calcium_rhs_changes_trajectory(self):
        import json
        from pathlib import Path
        from .feedback import Feedback
        raw = json.loads(Path(__file__).with_name("calcium.json").read_text())["astro_model"]
        original = Feedback(raw)
        raw["states"][1]["rhs"] = "(drive - 2 * calcium) / tauCa"
        edited = Feedback(raw)
        s1, s2 = original.start(1), edited.start(1)
        for i in range(80):
            gain1 = original.step(s1, np.array([i == 0]), i)
            gain2 = edited.step(s2, np.array([i == 0]), i)
        self.assertGreater(gain1[0], gain2[0])

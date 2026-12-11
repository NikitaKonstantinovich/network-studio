"""Regression checks for the MNIST design compiler's execution and checkpoint dispatch."""
import unittest

import numpy as np

from .designed import (CANONICAL, DISPATCH_CORE, PRE_DESIGN_CORE, DesignedReference,
                       authored_rules, checkpoint_hash)


def config_for(recipes):
    return {"outputs": 225, "network_design": {
        "populations": [{"id": "p", "kind": "poisson_pixels", "size": 784},
                        {"id": "y", "kind": "adaptive_lif", "size": 225}],
        "projections": [{"id": "xy", "kind": "plastic_excitation", "source": "p", "target": "y",
                         "pattern": "all_to_all"},
                        {"id": "yy", "kind": "lateral_inhibition", "source": "y", "target": "y",
                         "pattern": "all_except_self"}],
        "rules": [{"id": role, "role": role, "projection": "xy", **recipe}
                  for role, recipe in recipes.items()]}}


class DesignedMNISTChecks(unittest.TestCase):
    def test_dispatch_and_checkpoint_compatibility(self):
        self.assertIsNone(authored_rules({}))
        self.assertIsNone(authored_rules(config_for(CANONICAL)))
        self.assertEqual(checkpoint_hash(DISPATCH_CORE, {}), PRE_DESIGN_CORE)
        other = "0" * 64
        self.assertEqual(checkpoint_hash(other, {}), other)
        self.assertNotEqual(checkpoint_hash(DISPATCH_CORE, config_for(CANONICAL)), PRE_DESIGN_CORE)
        recipes = {**CANONICAL, "astdp": {**CANONICAL["astdp"], "eta_post": .037}}
        self.assertEqual(authored_rules(config_for(recipes)), recipes)

    def test_custom_baseline_and_recovery_with_coincident_events(self):
        recipes = {"stdp": {"eta_pre": .003, "eta_post": .04, "power": .5},
                   "astdp": {"eta_pre": .01, "eta_post": .025, "power": 0.}}
        engine = DesignedReference(2, 1, recipes)
        initial = np.array([[.4, 0.], [.9, .25]])
        alive = initial > 0
        pre, post = np.array([True, False]), np.array([True, True])
        xp, xy = np.array([.5, .2]), np.array([.25, .75])
        q = float(np.quantile(initial, .98))
        self.assertEqual(engine.percentile(initial, "stdp"), q)
        self.assertEqual(engine.percentile(initial, "astdp"), 0.)
        weights = initial.copy()
        engine.apply_update(weights, alive, pre, post, xp, xy, "stdp", q)
        expected = [[.4 + .04*.5*(.4/q)**.5 - .003*.25, 0.],
                    [.9 + .04*.2*(.9/q)**.5, .25 + .04*.2*(.25/q)**.5]]
        np.testing.assert_allclose(weights, expected, rtol=0, atol=1e-15)
        weights = initial.copy()
        engine.apply_update(weights, alive, pre, post, xp, xy, "astdp", 0.)
        np.testing.assert_allclose(weights, [[.4 + .025*.5 - .01*.25, 0.],
                                             [.9 + .025*.2, .25 + .025*.2]], rtol=0, atol=1e-15)
        weights = initial.copy()
        engine.apply_update(weights, alive, pre, post, xp, xy, "stdp", 0.)
        np.testing.assert_allclose(weights, [[.4 - .003*.25, 0.], [.9, .25]], rtol=0, atol=1e-15)

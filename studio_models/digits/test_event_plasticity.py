"""Optional generated-GeNN test. Runs entirely on the single-threaded CPU backend."""
import tempfile
import unittest
from pathlib import Path

import numpy as np

from . import event_plasticity
from .network import TRACE_DECAY, updates


class EmittedPairTest(unittest.TestCase):
    def test_event_driven_delivery_and_updates(self):
        try:
            import pygenn as pg
        except ImportError:
            self.skipTest("Requires PyGeNN and a C++ compiler")
        pre = np.array([[0, 0], [1, 1], [0, 1], [1, 0], [0, 0], [1, 1], [0, 0]], dtype=np.uint8)
        post = np.array([[1, 0, 0], [1, 0, 1], [0, 0, 0], [1, 1, 1], [0, 0, 1], [1, 1, 0], [0, 0, 0]], dtype=np.uint8)
        mask = np.array([[True, False, True], [True, True, False]])
        initial = np.array([[.000001, 0, .18], [.9999, .63, 0.]])
        gain = np.array([0., 1., 3.])
        # Run all branches consecutively with held stimulus. This checks both
        # overlapping and isolated events, clipping, faults and evaluation mode.
        modes = [(0,None,.3), (1,"stdp",.3), (2,"astdp",.3), (2,"astdp",0.), (3,"calcium",.3)]
        pre = np.tile(pre, (len(modes),1))
        post = np.tile(post, (len(modes),1))
        sim = pg.GeNNModel("double","CheckMaskedEvents",backend="single_threaded_cpu")
        sim.dt = 1.
        replay = pg.create_neuron_model("Replay", params=[("bins","int")],
            vars=[("fired","int"),("frame","int"),("last","scalar"),("trace","scalar"),
                  ("inputTotal","scalar"),("gain","scalar")], extra_global_params=[("raster","uint8_t*")],
            sim_code="""
                inputTotal = Isyn;
                last = trace * exp(-dt / 20.0);
                fired = frame < bins && raster[frame * num_neurons + id];
                trace = fired ? 1.0 : last;
                frame++;
            """, threshold_condition_code="fired != 0")
        def add(name, raster, gains):
            g = sim.add_neuron_population(name, raster.shape[1], replay, {"bins":len(raster)},
                {"fired":0,"frame":0,"last":0.,"trace":0.,"inputTotal":0.,"gain":gains})
            g.extra_global_params["raster"].set_init_values(raster.ravel())
            return g
        a = add("Sources", pre, 0.)
        b = add("Outputs", post, gain)
        weight_model = event_plasticity.model()
        feed = sim.add_synapse_population("Contacts","DENSE",a,b,
            pg.init_weight_update(weight_model, {"rule":0,"percentile":.3},
                {"w":initial.ravel(),"alive":mask.ravel().astype(np.uint8)},
                pre_var_refs={"preFired":"fired","xpre":"last"},
                post_var_refs={"postFired":"fired","xpost":"last","ca":"gain"}),
            pg.init_postsynaptic("DeltaCurr"))
        feed.set_wu_param_dynamic("rule")
        feed.set_wu_param_dynamic("percentile")
        w = initial.copy()
        x, y = np.zeros(2), np.zeros(3)
        with tempfile.TemporaryDirectory(dir=self.temp_root()) as tmp:
            sim.build(tmp)
            sim.load()
            try:
                # Emission at bin i is processed by the synapse on the next step.
                sim.step_time()
                for i,(sp_src,sp_dst) in enumerate(zip(pre,post)):
                    mode, rule, q = modes[i//7]
                    feed.set_dynamic_param_value("rule",mode)
                    feed.set_dynamic_param_value("percentile",q)
                    delivery = w[sp_src.astype(bool)].sum(axis=0)
                    x *= TRACE_DECAY
                    y *= TRACE_DECAY
                    if rule:
                        updates(w,mask,sp_src,sp_dst,x,y,rule,q,gain)
                    x[sp_src.astype(bool)] = 1
                    y[sp_dst.astype(bool)] = 1
                    sim.step_time()
                    feed.vars["w"].pull_from_device()
                    b.vars["inputTotal"].pull_from_device()
                    np.testing.assert_allclose(feed.vars["w"].view.reshape(w.shape),w,rtol=0,atol=8e-15)
                    np.testing.assert_allclose(b.vars["inputTotal"].view.ravel(),delivery,rtol=0,atol=8e-15)
            finally:
                sim.unload()

    @staticmethod
    def temp_root():
        path = Path(__file__).resolve().parents[2]/"build"
        path.mkdir(exist_ok=True)
        return path


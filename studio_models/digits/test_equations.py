"""Numerical contract for the manual editor example. GPU tests run on request with --gpu."""
import copy
import sys
import unittest

import numpy as np

from .equation_network import EquationReference, Population
from .designed import CANONICAL
from ..mnist_equations import blank_type, check_type, CoupledModels, FORMAT


def manual_models():
    models = {k:blank_type(k) for k in ("neuron","astrocyte","synapse")}
    nu, astro, syn = models.values()
    nu.update(id="MyNeuron", states=[dict(name="v",unit="mV",initial=0,rhs="-v/tauM + (exc+max(inh,-5*mV)+glia*mV)/ms")],
              parameters=[dict(name="tauM",unit="ms",value=15),dict(name="threshold",unit="mV",value=6)],
              events=[dict(when="v >= threshold",direction="level",set=[dict(name="v",expr="0")])])
    astro.update(id="MyAstro", states=[dict(name="ca",unit="1",initial=0,rhs="(firing-ca)/tauCa")],
                 parameters=[dict(name="tauCa",unit="ms",value=30)])
    astro["outputs"][0]["expr"] = "ca"
    syn.update(id="MySynapse", states=[dict(name="sTrace",unit="1",initial=0,rhs="-sTrace/tauS")],
               parameters=[dict(name="tauS",unit="ms",value=5)],
               events=[dict(when="pre > 0",direction="level",set=[dict(name="sTrace",expr="sTrace+1")])])
    syn["outputs"][0]["expr"] = "(pre+0.1*sTrace)*w*mV"
    syn["outputs"][1]["expr"] = "etaPost*post*xpre*factor*(1+repair*glia)-etaPre*pre*xpost"
    return dict(models,format=FORMAT,carry="")


class Equations(unittest.TestCase):
    def test_validation(self):
        spec = manual_models()
        self.assertEqual(CoupledModels(spec).initial_carry,0.)
        for k in ("neuron","astrocyte","synapse"):
            with self.assertRaises(ValueError):
                check_type(blank_type(k),k)
        spec["synapse"]["outputs"][0]["expr"] = "pre*w"
        with self.assertRaisesRegex(ValueError,"единицы"):
            CoupledModels(spec)

    def test_instantaneous_models(self):
        spec = manual_models()
        for k in ("neuron","astrocyte","synapse"):
            spec[k].update(states=[],parameters=[],events=[])
        spec["neuron"]["events"] = [dict(when="exc>0*mV",set=[])]
        spec["astrocyte"]["outputs"][0]["expr"] = "firing"
        for o,expr in zip(spec["synapse"]["outputs"],("pre*w*mV","0")):
            o["expr"] = expr
        engine = EquationReference(CoupledModels(spec),None)
        w = np.ones((1,1))
        counts = engine.present(np.array([[True],[True],[False]]),w,np.zeros(1),w.astype(bool),None)
        np.testing.assert_array_equal(counts,[2])

    def test_checkpoint_identity(self):
        from .resume import implementation_hash
        from .equation_network import execution_digest
        from .designed import PRE_DESIGN_CORE
        self.assertEqual(execution_digest(implementation_hash(),{}),PRE_DESIGN_CORE)
        cfg = {"equation_models":manual_models()}
        self.assertNotEqual(execution_digest(implementation_hash(),cfg),PRE_DESIGN_CORE)

    def test_simultaneous_events(self):
        astro = manual_models()["astrocyte"]
        astro["states"] = [dict(name="a",unit="1",initial=2,rhs="b/ms"),
                           dict(name="b",unit="1",initial=3,rhs="a/ms")]
        astro["events"] = [dict(when="a>=5",direction="rising",set=[dict(name="b",expr="a+1")])]
        astro["outputs"][0]["expr"] = "b"
        pop = Population(check_type(astro,"astrocyte"),1)
        _, outputs = pop.step(dict(firing=0.,drive=0.,training=1.),0)
        self.assertEqual(outputs["gain"][0],6.)

    def test_feedback_and_freeze(self):
        spec = manual_models()
        spec["carry"] = "v"
        spec["neuron"]["states"][0]["rhs"] = "(exc+glia*mV)/ms"
        spec["neuron"]["parameters"][1]["value"] = 1.5
        spec["synapse"]["outputs"][0]["expr"] = "pre*w*mV"
        spec["synapse"]["outputs"][1]["expr"] = "0.01*glia"
        raster = np.ones((6,2),bool)
        def run(spec,rule):
            engine = EquationReference(CoupledModels(spec),CANONICAL)
            mask = np.array([[True],[False]])
            w = np.array([[.9],[0.]])
            state = np.array([0.])
            return engine.present(raster,w,state,mask,rule), w, state
        counts,w,state = run(spec,"stdp")
        self.assertGreater(counts[0],0)
        self.assertGreater(w[0,0],.9)
        self.assertEqual(w[1,0],0.)
        self.assertGreater(state[0],0.)
        _,fixed,carry = run(spec,None)
        self.assertEqual(fixed[0,0],.9)
        self.assertEqual(carry[0],0.)
        muted = copy.deepcopy(spec)
        muted["astrocyte"]["outputs"][0]["expr"] = "0"
        self.assertEqual(run(muted,"stdp")[1][0,0],.9)
        muted["synapse"]["outputs"][0]["expr"] = "0"
        self.assertEqual(run(muted,"stdp")[0][0],0)

    @unittest.skipUnless("--gpu" in sys.argv, "use --gpu to compile and exercise CUDA")
    def test_gpu_parity(self):
        from .equation_genn import EquationGenn
        from .data import ROOT
        spec = manual_models()
        spec["carry"] = "v"
        models = CoupledModels(spec)
        n,bins = 6,12
        gpu = EquationGenn(models,None,n,bins,ROOT/"build/mnist-genn")
        cpu = EquationReference(models,None)
        gen = np.random.default_rng(42)
        mask = gen.random((784,n))>.2
        w = gen.uniform(.03,.4,size=mask.shape)*mask
        u = w.copy()
        carry,other = np.zeros(n),np.zeros(n)
        try:
            for rule in ("stdp",None,"astdp",None):
                raster = gen.random((bins,784))<.06
                x = cpu.present(raster,w,carry,mask,rule)
                y = gpu.present(raster,u,other,mask,rule)
                self.assertGreater(x.sum(),0)
                np.testing.assert_array_equal(x,y)
                np.testing.assert_allclose(w,u,rtol=0,atol=2e-12)
                np.testing.assert_allclose(carry,other,rtol=0,atol=2e-11)
        finally:
            gpu.suspend()


    @unittest.skipUnless("--gpu-full" in sys.argv, "use --gpu-full for both 250 ms CUDA Graphs")
    def test_graph_full_sizes(self):
        from .equation_genn import EquationGenn
        from .data import ROOT
        models = CoupledModels(manual_models())
        for n in (225,400):
            gen = np.random.default_rng(n)
            gpu = EquationGenn(models,None,n,250,ROOT/"build/mnist-genn")
            cpu = EquationReference(models,None)
            mask = np.zeros((784,n),bool)
            mask[:32] = True
            w = gen.uniform(.1,.8,size=mask.shape)*mask
            u = w.copy()
            try:
                for rule in ("stdp","astdp",None):
                    raster = np.zeros((250,784),bool)
                    raster[:,:32] = gen.random((250,32))<.4
                    x = cpu.present(raster,w,np.zeros(n),mask,rule)
                    y = gpu.present(raster,u,np.zeros(n),mask,rule)
                    self.assertGreater(x.sum(),0)
                    np.testing.assert_array_equal(x,y)
                    np.testing.assert_allclose(w,u,rtol=0,atol=2e-12)
                print("Matched full-size raster, spikes and final weights",n,gpu.info["cuda_graph"])
            finally:
                gpu.suspend()


if __name__ == "__main__":
    unittest.main(argv=[x for x in sys.argv if x not in ("--gpu","--gpu-full")])

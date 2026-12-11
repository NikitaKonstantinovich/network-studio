"""Compile the three validated MNIST models into GeNN's CUDA population and dense contact kernels."""
import hashlib
import importlib.metadata
import os
from pathlib import Path
import re
import subprocess
import time

import numpy as np

from . import genn_graph
from .designed import CANONICAL
from .genn_network import GennNetwork, push, read
from .network import INPUTS, q98

try:
    from ..engines import build_lock
except ImportError:
    from engines import build_lock


def block(model, prefix, bindings, outputs, clock, bad, spike=None):
    """Emit validated expressions only. Locals keep names independent across the three models."""
    def expr(value):
        return re.sub(r"\bt\b", clock, value.cpp)

    def finite(value):
        return f"if (!({value} >= -1.7976931348623157e308 && {value} <= 1.7976931348623157e308)) {bad} = 1;"

    lines = ["{"]
    for name, value in model.values.items():
        lines.append(f"const scalar a_{name} = {float(value)!r};")
    for name, value in bindings.items():
        lines.append(f"const scalar a_{name} = {value};")
    for name in model.states:
        lines.append(f"scalar a_{name} = {prefix}{name};")
    for i, (cond, _, mode) in enumerate(model.events):
        if mode != "level":
            lines.append(f"const bool before{i} = {expr(cond)};")
    for name, rhs in model.rhs.items():
        lines.append(f"const scalar d_{name} = {expr(rhs)};")
    for name in model.states:
        lines.append(f"a_{name} += dt * d_{name};")
    for i, (cond, _, mode) in enumerate(model.events):
        test = expr(cond)
        if mode == "rising":
            test = f"(!before{i} && {test})"
        elif mode == "falling":
            test = f"(before{i} && !{test})"
        lines.append(f"const bool hit{i} = {test};")
    for i, (_, actions, _) in enumerate(model.events):
        lines.append(f"if (hit{i}) {{")
        if spike:
            lines.append(spike+" = 1;")
        for name, value in actions:
            lines.append(f"a_{name} = {expr(value)};")
        lines.append("}")
    for name, value in model.outputs.items():
        dest = outputs[name]
        lines.extend([f"{dest} = {expr(value)};", finite(dest)])
    for name in model.states:
        lines.extend([f"{prefix}{name} = a_{name};", finite("a_"+name)])
    return "\n".join([*lines, "}"])


class EquationGenn(GennNetwork):
    def __init__(self, models, recipes, n, bins, directory, device_id=0):
        from pygenn import (GeNNModel, create_neuron_model, create_weight_update_model,
                            init_weight_update, init_postsynaptic, cuda_backend)
        self.n, self.bins, self.bundle = n, bins, models
        self.recipes = recipes or CANONICAL
        nu, astro, syn = (models.types[k] for k in ("neuron","astrocyte","synapse"))
        self.target_initial = {prefix+k:v for prefix, m in (("nv_",nu),("av_",astro)) for k,v in m.initial.items()}
        syn_initial = {"sv_"+k:v for k,v in syn.initial.items()}
        neuron_code = block(nu, "nv_", dict(exc="Isyn", inh="lateralInput", glia="gainOut", training="trainMode"),
                            {}, "frame", "badNeuron", "nextSpike")
        astro_code = block(astro, "av_", dict(firing="fired", drive="Isyn", training="trainMode"),
                           {"gain":"gainOut"}, "frame", "badAstro")
        syn_code = block(syn, "sv_", dict(pre="preFired",post="postFired",w="w",xpre="preOld",
                          xpost="postOld",glia="gainRef",etaPre="depress",etaPost="potent",factor="scaleFactor",
                          repair="(mode == 2)", training="(mode != 0)"), {"current":"signal","delta":"change"},
                          "(preFrame - 1)", "badContact")
        reset_syn = "\n".join(f"{k} = {float(v)!r};" for k,v in syn_initial.items())
        version = importlib.metadata.version("pygenn")
        device = subprocess.check_output(["nvidia-smi","-i",str(device_id),"--query-gpu=name,compute_cap,driver_version",
                                          "--format=csv,noheader"],text=True).strip()
        compiler = subprocess.check_output(["nvcc","--version"],text=True).strip()
        signature = (version,device,device_id,compiler,n,bins,astro_code,neuron_code,syn_code,reset_syn,
                     self.target_initial,genn_graph.fingerprint())
        key = hashlib.sha256(Path(__file__).read_bytes()+repr(signature).encode()).hexdigest()[:18]
        self.model = model = GeNNModel("double","Equations"+key,backend="cuda",
                              device_select_method=cuda_backend.DeviceSelect.MANUAL,manual_device_id=device_id)
        model.dt = 1
        source = create_neuron_model("PixelRaster", params=[("length","int")],
            vars=[("frame","int"),("fired","int"),("trace","scalar"),("oldTrace","scalar")],
            extra_global_params=[("raster","uint8_t*")], sim_code="""
                oldTrace = trace * exp(-dt / 20.0);
                fired = (frame < length) && (raster[frame * num_neurons + id] != 0);
                trace = fired ? 1.0 : oldTrace;
                frame++;
            """, threshold_condition_code="fired != 0")
        self.source = model.add_neuron_population("Sources",INPUTS,source,{"length":bins},
                                                  {"frame":0,"fired":0,"trace":0.,"oldTrace":0.})
        self.source.extra_global_params["raster"].set_init_values(np.zeros(INPUTS*bins,np.uint8))
        target_vars = [("frame","int"),("fired","int"),("count","int"),("trace","scalar"),("oldTrace","scalar"),
                       ("gainOut","scalar"),("badNeuron","int"),("badAstro","int")]
        target = create_neuron_model("NeuronWithAstro",params=[("length","int"),("trainMode","int")],
            vars=target_vars+[(k,"scalar") for k in self.target_initial],additional_input_vars=[("lateralInput","scalar",0.)],
            sim_code="if (frame < length) {\nint nextSpike = 0;\n"+astro_code+"\n"+neuron_code+"""
                fired = nextSpike;
                count += fired;
                oldTrace = trace * exp(-dt / 20.0);
                trace = fired ? 1.0 : oldTrace;
            } else { fired = 0; }
            frame++;
            """,threshold_condition_code="fired != 0")
        self.lif = model.add_neuron_population("Readout",n,target,{"length":bins,"trainMode":0},
                                               {**{k:0 for k,_ in target_vars},**self.target_initial})
        self.lif.set_param_dynamic("trainMode")
        contact = create_weight_update_model("AuthorContact",params=[("mode","int"),"percentile","power","depress","potent"],
            vars=[("w","scalar"),("alive","uint8_t"),("badContact","uint8_t")]+[(k,"scalar") for k in syn_initial],
            pre_neuron_var_refs=[("preFrame","int"),("preFired","int"),("preOld","scalar")],
            post_neuron_var_refs=[("postFired","int"),("postOld","scalar"),("gainRef","scalar")],
            synapse_dynamics_code="if (preFrame == 1) { badContact = 0;\n"+reset_syn+"""
            }
            if (preFrame > 0 && alive) {
                const scalar scaleFactor = power == 0.0 ? 1.0 : (percentile > 0.0 ? pow(w / percentile, power) : 0.0);
                scalar signal = 0.0;
                scalar change = 0.0;
            """+syn_code+"""
                if (signal != 0.0) addToPost(signal);
                if (mode != 0) w = fmin(1.0, fmax(0.0, w + change));
            }""")
        self.feed = model.add_synapse_population("Feedforward","DENSE",self.source,self.lif,
            init_weight_update(contact,{"mode":0,"percentile":0.,"power":0.,"depress":0.,"potent":0.},
                 {"w":0.,"alive":1,"badContact":0,**syn_initial},
                 pre_var_refs={"preFrame":"frame","preFired":"fired","preOld":"oldTrace"},
                 post_var_refs={"postFired":"fired","postOld":"oldTrace","gainRef":"gainOut"}),
            init_postsynaptic("DeltaCurr"))
        for k in ("mode","percentile","power","depress","potent"):
            self.feed.set_wu_param_dynamic(k)
        inhib = create_weight_update_model("LateralInhibition",pre_spike_syn_code="if (id_pre != id_post) { addToPost(-120.0); }")
        lateral = model.add_synapse_population("Lateral","DENSE",self.lif,self.lif,init_weight_update(inhib),init_postsynaptic("DeltaCurr"))
        lateral.post_target_var = "lateralInput"
        cache = Path(directory).resolve()/key
        self._stock_root, self._graph_root, self._graph, self._graph_strict = cache, None, None, False
        self.info = {"backend":"genn","engine":"pygenn "+version,"gpu":device,"precision":"float64",
                     "integration":"author equations, simultaneous Euler, dt=1 ms","cache_key":key,
                     "model_ids":{k:m.name for k,m in models.types.items()},"weight_updates":"author_equations",
                     "evaluation":"same authored CUDA models, frozen weights",
                     "cuda_graph":{"enabled":False,"reason":"ordinary GeNN stepping"}}
        with build_lock(cache):
            marker = cache/"complete"
            hit = marker.is_file() and marker.read_text()==key
            t0 = time.perf_counter()
            model.build(path_to_model=str(cache),never_rebuild=hit,always_rebuild=not hit)
            if bins==250 and n in (225,400) and os.name=="nt" and version=="5.5.0" and os.getenv("NETWORK_STUDIO_MNIST_GRAPH","1")!="0":
                try:
                    self._graph_root, info = genn_graph.build_sidecar(model,cache,True)
                    self.info["cuda_graph"] = dict(info,enabled=False)
                except (ValueError,OSError,RuntimeError,AttributeError,ImportError) as exc:
                    self.info["cuda_graph"]["reason"] = str(exc)
            t1 = time.perf_counter()
            self.restore()
            marker.write_text(key)
        self.info.update(cache_hit=hit,build_or_cache_check_s=t1-t0,load_s=time.perf_counter()-t1)

    def present(self, spikes, weights, theta, mask, rule):
        if spikes.shape != (self.bins, INPUTS):
            raise ValueError("Размер входного растра отличается от размера модели.")
        recipe = self.recipes[rule or "stdp"]
        self.lif.set_dynamic_param_value("trainMode", int(rule is not None))
        for key,value in (("mode",{None:0,"stdp":1,"astdp":2}[rule]),("depress",recipe["eta_pre"]),
                          ("potent",recipe["eta_post"]),("power",recipe["power"]),
                          ("percentile",q98(weights) if recipe["power"] else 0.)):
            self.feed.set_dynamic_param_value(key,value)
        push(self.source.extra_global_params["raster"],spikes)
        for var in self.source.vars.values():
            push(var,0)
        carry = "nv_"+self.bundle.carry if self.bundle.carry else None
        for key,var in self.lif.vars.items():
            push(var,theta if key==carry else self.target_initial.get(key,0))
        push(self.feed.vars["w"],weights)
        push(self.feed.vars["alive"],mask)
        if self._graph is None:
            for _ in range(self.bins+1):
                self.model.step_time()
        else:
            self._graph.advance(self.model)
        for kind, var in (("neuron",self.lif.vars["badNeuron"]),("astrocyte",self.lif.vars["badAstro"]),
                          ("synapse",self.feed.vars["badContact"])):
            var.pull_from_device()
            if np.any(var.view):
                raise ValueError(f"{self.bundle.types[kind].name} · нечисловое состояние или выход на GPU.")
        if rule is not None:
            weights[...] = read(self.feed.vars["w"],weights.shape)
            if carry:
                theta[...] = read(self.lif.vars[carry],theta.shape)
        return read(self.lif.vars["count"],theta.shape)

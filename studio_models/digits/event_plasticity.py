"""GeNN synapse model visiting only spiking rows/columns of the MNIST matrix."""


# Pre and post delivery can coincide. The pre pass owns every such edge, so
# delivery and both plasticity terms always see one old weight and two old traces.
_FACTOR = """
    scalar factor = 1.0;
    if (rule == 2) {
        const scalar ratio = percentile > 0.0 ? w / percentile : 0.0;
        factor = ratio * ratio;
    }
    if (rule == 3) factor += ca;
"""
PRE = """
    if (alive) {
        addToPost(w);
        if (rule != 0) {
            if (postFired) {
""" + _FACTOR + """
                w = fmin(1.0, fmax(0.0, w + 0.01 * xpre * factor - 0.0001 * xpost));
            }
            else {
                w = fmin(1.0, fmax(0.0, w - 0.0001 * xpost));
            }
        }
    }
"""
POST = """
    if (alive && rule != 0 && !preFired) {
""" + _FACTOR + """
        w = fmin(1.0, fmax(0.0, w + 0.01 * xpre * factor));
    }
"""


def model():
    from pygenn import create_weight_update_model
    return create_weight_update_model("MaskedEventSTDP", params=[("rule", "int"), "percentile"],
        vars=[("w", "scalar"), ("alive", "uint8_t")],
        pre_neuron_var_refs=[("preFired", "int"), ("xpre", "scalar")],
        post_neuron_var_refs=[("postFired", "int"), ("xpost", "scalar"), ("ca", "scalar")],
        pre_spike_syn_code=PRE, post_spike_syn_code=POST)


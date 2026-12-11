"""Validated numeric learning rules for MNIST, with the original protocol as the canonical fast path."""
import hashlib
from pathlib import Path

import numpy as np

try:
    from ..mnist_design import compile_design
except ImportError:  # standalone mnist.py
    from mnist_design import compile_design

from .network import ETA_POST, ETA_PRE, Reference, q98, updates


CANONICAL = {
    "stdp": {"eta_pre": ETA_PRE, "eta_post": ETA_POST, "power": 0.0},
    "astdp": {"eta_pre": ETA_PRE, "eta_post": ETA_POST, "power": 2.0},
}


def authored_rules(config):
    recipes = compile_design(config)
    return None if recipes == CANONICAL else recipes


# Only this exact, parity-tested refactor of protocol.py and the two Reference
# method hooks is compatible with the earlier released legacy state. Future edits
# to any hashed numerical source yield a different digest and cannot use the alias.
PRE_DESIGN_CORE = "c868b47111b8802a6b3fb2cabad5964acf34c469a2840591e588d9b76dad7ca6"
DISPATCH_CORE = "4d13e69a2fda371938babd8fa7376b941320386f3d764b463cbe98c8c90a6732"


def checkpoint_hash(core, config):
    if "network_design" not in config:
        return PRE_DESIGN_CORE if core == DISPATCH_CORE else core
    digest = hashlib.sha256(bytes.fromhex(core))
    folder = Path(__file__).parent
    for name in ("../mnist_design.py", "designed.py", "designed_genn.py"):
        digest.update((folder / name).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


class DesignedReference(Reference):
    def __init__(self, n, bins, recipes, feedback=None):
        super().__init__(n, bins, feedback=feedback)
        self.recipes = recipes
        self.info.update(weight_updates="authored_power_rule", learning_rules=recipes)

    def percentile(self, weights, rule):
        recipe = self.recipes.get(rule)
        return q98(weights) if recipe is not None and recipe["power"] > 0 else 0.

    def apply_update(self, weights, mask, pre, post, xpre, xpost, rule, percentile, gain=None):
        if rule == "calcium":
            return updates(weights, mask, pre, post, xpre, xpost, rule, percentile, gain)
        recipe = self.recipes[rule]
        ipre, ipost = np.flatnonzero(pre), np.flatnonzero(post)
        # Both event terms refer to the same weight before either update.
        if ipost.size:
            plus = recipe["eta_post"] * xpre[:, None]
            power = recipe["power"]
            if power > 0:
                if percentile == 0:
                    plus = 0.
                else:
                    with np.errstate(over="ignore"):
                        scale = (weights[:, ipost] / percentile) ** power
                        plus = np.multiply(scale, plus, where=plus != 0, out=np.zeros_like(scale))
        if ipre.size:
            weights[ipre] -= recipe["eta_pre"] * xpost
        if ipost.size:
            weights[:, ipost] += plus
            weights[:, ipost] = np.where(mask[:, ipost], np.clip(weights[:, ipost], 0, 1), 0)
        if ipre.size:
            weights[ipre] = np.where(mask[ipre], np.clip(weights[ipre], 0, 1), 0)

"""FP64 reference. Network weights are indexed [source, target]."""
import math
import numpy as np

INPUTS = 784
DT = 1.0  # ms
TRACE_DECAY = math.exp(-DT / 20)
MEM_DECAY = math.exp(-DT / 100)
THETA_DECAY = math.exp(-DT / 1e7)
ETA_POST, ETA_PRE = .01, .0001


def topology(outputs):
    return {"sources": INPUTS, "adaptive_lif": outputs, "excitatory": INPUTS * outputs,
            "lateral_inhibitory_no_self": outputs * (outputs - 1)}


def encode(pixels, seed, bins, peak_hz):
    # A fixed bin reports one event if the Poisson process fires at least once.
    p = -np.expm1(-np.asarray(pixels, dtype=np.float64) * (peak_hz / 255) * DT / 1000)
    return np.random.Generator(np.random.PCG64(int(seed))).random((bins, len(p))) < p


def q98(weights):
    return float(np.quantile(weights, .98, method="linear"))


def normalize(weights, mask, target=78.4):
    """Rescale incoming columns. Saturated contacts stay at w_max=1."""
    weights[~mask] = 0
    if np.any(np.count_nonzero(weights, axis=0) < math.ceil(target)):
        raise ValueError("Incoming normalization infeasible: too few positive surviving weights")
    remaining = np.full(weights.shape[1], target)
    free = weights > 0
    # Most columns need just one pass. Only overflowing columns continue.
    while np.any(free):
        sums = np.where(free, weights, 0).sum(axis=0)
        scale = np.divide(remaining, sums, out=np.zeros_like(sums), where=sums > 0)
        proposed = weights * scale
        capped = free & (proposed > 1)
        done = ~capped.any(axis=0)
        np.copyto(weights, proposed, where=free & done)
        weights[capped] = 1
        remaining -= capped.sum(axis=0)
        free &= ~capped & ~done
    if not np.allclose(weights.sum(axis=0), target, atol=1e-9, rtol=0):
        raise ValueError("Could not satisfy incoming normalization")


def updates(weights, mask, pre, post, xpre, xpost, rule, percentile, gain=None):
    """Compute simultaneous pre/post terms using old weights and decayed traces."""
    ipre, ipost = np.flatnonzero(pre), np.flatnonzero(post)
    if ipost.size:
        factor = 1
        if rule == "astdp":
            factor = (weights[:, ipost] / percentile) ** 2 if percentile > 0 else 0
        elif rule == "calcium":
            factor = 1 + gain[ipost]
        potentiation = ETA_POST * xpre[:, None] * factor
    if ipre.size:
        weights[ipre] -= ETA_PRE * xpost
    if ipost.size:
        weights[:, ipost] += potentiation
        weights[:, ipost] = np.where(mask[:, ipost], np.clip(weights[:, ipost], 0, 1), 0)
    if ipre.size:
        weights[ipre] = np.where(mask[ipre], np.clip(weights[ipre], 0, 1), 0)


def assign_labels(counts, labels):
    means = np.zeros((10, counts.shape[1]))
    for digit in range(10):
        rows = counts[labels == digit]
        if len(rows):
            means[digit] = rows.mean(axis=0)
    classes = np.argmax(means, axis=0)
    return np.where(means.max(axis=0) > 0, classes, -1)


def predict(counts, classes):
    scores = np.array([counts[:, classes == c].mean(axis=1) if np.any(classes == c)
                       else np.zeros(len(counts)) for c in range(10)])
    return np.where(scores.max(axis=0) > 0, scores.argmax(axis=0), -1)


class Reference:
    def __init__(self, n, bins, directory=None, feedback=None):
        self.feedback = feedback
        self.n = n
        self.info = {"backend": "cpu", "engine": "numpy " + np.__version__, "gpu": None,
                     "precision": "float64", "integration": "fixed grid, exponential leak + jumps, dt=1 ms"}

    apply_update = staticmethod(updates)

    def percentile(self, weights, rule):
        return q98(weights) if rule == "astdp" else 0.

    def present(self, spikes, weights, theta, mask, rule):
        n = len(theta)
        voltage = np.full(n, -65.0)
        refractory = np.zeros(n, np.int32)
        xpre = np.zeros(len(mask))
        xpost = np.zeros(n)
        counts = np.zeros(n, np.int32)
        astro = self.feedback.start(n) if rule == "calcium" else None
        current = np.zeros(n)
        percentile = self.percentile(weights, rule)
        for frame, pre in enumerate(spikes):
            # Presynaptic input and inhibition reach targets one grid bin after emission.
            can_fire = refractory == 0
            voltage = np.where(can_fire, -65 + (voltage + 65) * MEM_DECAY + current, -60)
            theta *= THETA_DECAY if rule else 1
            post = can_fire & (voltage >= -52 + theta)
            refractory = np.maximum(refractory - 1, 0)
            refractory[post] = 5
            voltage[post] = -60
            if rule:
                theta[post] += .05
            counts += post
            current = weights[pre].sum(axis=0) - 120 * (post.sum() - post.astype(int))
            xpre *= TRACE_DECAY
            xpost *= TRACE_DECAY
            if rule:
                gain = self.feedback.step(astro, post, frame) if astro is not None else None
                self.apply_update(weights, mask, pre, post, xpre, xpost, rule, percentile, gain)
            xpre[pre] = 1
            xpost[post] = 1
        return counts

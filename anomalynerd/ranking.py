"""Ranked mode: the few most suspicious places in a numeric series, each with its evidence score.

The flag mode reports only what clears a strict cutoff, and on long noisy series that is often nothing. The
ranked mode keeps the same kinds of evidence (a point far from its neighbours, a step much larger than the
typical step, a sustained change of level) but measures each at every position and ranks the positions, so a
reader always gets the best candidates and the size of the evidence behind each. No language model is used.

Evidence at position i, each divided by the cutoff at which the flag mode calls that kind of evidence MEDIUM,
so that the three kinds are on one scale (a score of 1 is what the flag mode would report):
- point: distance of x[i] from the median of its neighbourhood, in robust standard deviations of those
  distances (cutoff 3.5);
- jump: the step x[i] - x[i-1], in robust standard deviations of the steps (cutoff 4, the flag mode's k_mad);
- shift: difference between the median of the next `shift_window` values and of the previous ones, in robust
  standard deviations of the series (cutoff 3).
The score of a position is the largest of the three. Positions are chosen from the top, leaving `exclusion`
points on each side of every chosen position.
"""
from __future__ import annotations

import numpy as np

POINT_CUT, JUMP_CUT, SHIFT_CUT = 3.5, 4.0, 3.0


def _rolling_median(x, w):
    import pandas as pd
    return pd.Series(x).rolling(w, center=True, min_periods=max(3, w // 4)).median().to_numpy()


def evidence(values, point_window=51, shift_window=100):
    """Return (score, kind) arrays: the evidence at each position and which kind gave it."""
    x = np.asarray(values, float)
    n = len(x)
    score = np.zeros((3, n))
    resid = x - _rolling_median(x, point_window)
    ok = np.isfinite(resid)
    if ok.sum() > 10:
        mad = np.median(np.abs(resid[ok] - np.median(resid[ok]))) * 1.4826
        mad = mad if mad > 0 else (np.std(resid[ok]) or 1.0)
        score[0] = np.where(ok, np.abs(resid) / mad / POINT_CUT, 0.0)
    step = np.diff(x, prepend=x[0])
    if n > 3:
        dm = np.median(step[1:])
        dmad = np.median(np.abs(step[1:] - dm)) * 1.4826 or (np.std(step[1:]) or 1.0)
        score[1] = np.abs(step - dm) / dmad / JUMP_CUT
    w = shift_window
    if n > 3 * w:
        sd = np.median(np.abs(x - np.median(x))) * 1.4826 or (np.std(x) or 1.0)
        import pandas as pd
        med = pd.Series(x).rolling(w, min_periods=w // 2).median().to_numpy()
        before = med                                   # median of x[i-w+1 .. i]
        after = np.roll(med, -w)                       # median of x[i+1 .. i+w]
        d = np.abs(after - before) / sd / SHIFT_CUT
        d[:w] = 0; d[-w:] = 0
        score[2] = np.nan_to_num(d)
    return score.max(axis=0), score.argmax(axis=0)


KINDS = ("point", "jump", "shift")


def rank(values, top=3, exclusion=100, point_window=51, shift_window=100):
    """The `top` most suspicious positions: a list of (position, score, kind), strongest first."""
    s, kind = evidence(values, point_window, shift_window)
    s = s.copy()
    out = []
    for _ in range(top):
        i = int(np.argmax(s))
        if not np.isfinite(s[i]) or s[i] <= 0:
            break
        out.append((i, float(s[i]), KINDS[int(kind[i])]))
        s[max(0, i - exclusion): i + exclusion + 1] = -np.inf
    return out

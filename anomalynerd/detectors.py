"""Detectors T1..T5. Each takes a TidyTable and returns a list[Flag].

Design rules:
- robust (median/MAD) thresholds, not fixed cutoffs, so the tool travels across datasets
- every flag is a SUGGESTION to look, never a verdict
- missing values are skipped, never treated as 0
"""
from __future__ import annotations
from itertools import product
import math
from statistics import median
from .model import TidyTable, Flag, Axis, is_num


def _safe_pstdev(values):
    """Population SD that cannot overflow on extreme-but-finite values.

    statistics.pstdev squares the deviations, so a garbage 1e308 cell raises
    OverflowError and kills the whole report. Scale by the max magnitude,
    compute on O(1) numbers, rescale. Returns 0.0 for fewer than two values,
    matching pstdev of a single element."""
    vals = [float(v) for v in values]
    if len(vals) < 2:
        return 0.0
    scale = max(abs(v) for v in vals)
    if not math.isfinite(scale) or scale == 0:
        return 0.0
    from statistics import pstdev
    return pstdev([v / scale for v in vals]) * scale


def _sq(v):
    """v*v that saturates to inf on huge floats instead of raising
    (float ** 2 raises OverflowError(34); float * float saturates)."""
    return v * v


# Honesty channel: when extreme values make a fit non-determinable (overflow
# saturates to inf, or inf/inf yields NaN), detectors record a note instead of
# silently reporting nothing. The bounded runner drains these into the report's
# could-not-check list; direct callers can read them via drain_notes().
_NOTES = []


def _note(msg):
    _NOTES.append(msg)


def drain_notes():
    """Return and clear the notes recorded since the last drain."""
    notes = list(_NOTES)
    del _NOTES[:]
    return notes


def _mad(values):
    """Median absolute deviation of the values. Returns 0.0 when there are fewer than two values."""
    if len(values) < 2:
        return 0.0
    m = median(values)
    return median([abs(v - m) for v in values]) or 0.0


def index_like_axes(t):
    """Return axis names that look like a row-INDEX/ID rather than a meaningful variable:
    a numeric axis whose values are (nearly) 1..N consecutive with one row each. On such an
    axis a 'jump' or 'level shift' is meaningless (the x is just a serial number) — only
    per-point outliers make sense. Newcomb's 'measurement' 1..66 is the canonical case."""
    out = set()
    n = len(t.rows)
    for ax_name, ax in t.axes.items():
        if ax.kind != "numeric":
            continue
        vals = [r.get(ax_name) for r in t.rows if isinstance(r.get(ax_name), (int, float))]
        if len(vals) < 5 or len(set(vals)) != len(vals):
            continue  # must be one row per value
        s = sorted(vals)
        if s[0] not in (0, 1):
            continue  # a serial index starts at 0 or 1; consecutive years (1956..2022) are a real axis
        steps = {round(s[i + 1] - s[i], 6) for i in range(len(s) - 1)}
        if steps == {1.0} or (len(steps) == 1 and s == list(range(int(s[0]), int(s[0]) + len(s)))):
            out.add(ax_name)
    return out


def _other_axis_combos(t: TidyTable, along: str):
    """All coordinate combinations of axes other than `along` (and entity axis kept separate)."""
    others = [a for a in t.axes if a != along]
    level_lists = [t.levels(a) for a in others]
    for combo in product(*level_lists) if level_lists else [()]:
        yield dict(zip(others, combo))


def _jump_is_endpoint_of_climb(ys, jump_index):
    """True when the step at `jump_index` is the FINAL step of an otherwise steady monotonic
    climb/fall: the jump dwarfs the other steps, those other steps are a tight same-direction
    progression, and the jump is terminal. This distinguishes a smooth climb that ends in a
    blow-up (7 -> 10000: describe as the relationship's endpoint) from a genuine jump such as a
    jump-then-plateau (1.6 -> 196 -> 209 -> 214: a real anomaly to keep). Deliberately strict:
    an ACCELERATING series (each step bigger) fails the 'steady others' test and stays a jump."""
    from statistics import median, pstdev, mean
    steps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
    if len(steps) < 2 or jump_index != len(steps) - 1:
        return False                                   # must be the terminal step
    abs_steps = [abs(s) for s in steps]
    others = [abs_steps[i] for i in range(len(abs_steps)) if i != jump_index]
    med_other = median(others) if others else 0.0
    if not (med_other == 0.0 or max(abs_steps) > 8 * med_other):
        return False                                   # jump must dwarf the other steps
    other_signed = [steps[i] for i in range(len(steps)) if i != jump_index]
    if len({s > 0 for s in other_signed if s != 0}) > 1:
        return False                                   # other steps must share one direction
    m = mean(other_signed) if other_signed else 0.0
    if steps[jump_index] * m <= 0:
        return False                                   # final jump must continue the same direction
    cv = (_safe_pstdev(other_signed) / abs(m)) if other_signed and m != 0 else 999.0
    return cv < 0.5                                     # ...and be a tight, consistent climb


# ---------------------------------------------------------------- T1
def _sig_digits(v) -> int:
    """Number of significant digits in the printed form of a number (0.01 has 1, 0.1596 has 4)."""
    text = f"{abs(v):.12g}".lower()
    if "e" in text:
        text = text.split("e")[0]
    digits = text.replace(".", "").lstrip("0")
    return len(digits.rstrip("0")) if "." not in text else len(digits)


def detect_numeric_jumps(t: TidyTable, k_mad=4.0, ratio=3.0, min_points=3):
    """Flag adjacent steps along a numeric axis that jump far more than the typical step."""
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind != "numeric":
            continue
        levels = ax.sorted_levels(t.levels(ax_name))
        if len(levels) < min_points:
            continue
        for fixed in _other_axis_combos(t, ax_name):
            series = [(lv, t.value_at(**{ax_name: lv}, **fixed)) for lv in levels]
            pts = [(lv, v) for lv, v in series if is_num(v)]
            if len(pts) < min_points:
                continue
            steps = [pts[i + 1][1] - pts[i][1] for i in range(len(pts) - 1)]   # SIGNED steps
            abs_steps = [abs(s) for s in steps]
            typ = _mad(abs_steps) or (median(abs_steps) if abs_steps else 0.0)
            med_step = median(steps) if steps else 0.0   # typical signed step = local trend
            step_mad = _mad(steps) or typ
            for i in range(len(pts) - 1):
                (a, va), (b, vb) = pts[i], pts[i + 1]
                step = abs(vb - va)
                r = (max(va, vb) / min(va, vb)) if min(va, vb) > 0 else float("inf")
                # A jump is interesting only if the step deviates from the LOCAL TREND
                # (the typical signed step), not merely from zero. On a smooth trend every
                # step ~ med_step, so deviation is small and nothing fires. A real jump is
                # both far from the trend AND a large ratio.
                trend_dev = abs((vb - va) - med_step) / step_mad if step_mad > 0 else 0.0
                big = (trend_dev > k_mad) and (r >= ratio)
                if big:
                    mids = _suggest_midpoints(a, b)
                    ys_slice = [v for _, v in pts]
                    endpoint_climb = _jump_is_endpoint_of_climb(ys_slice, i)
                    flags.append(Flag(
                        type="numeric_jump", table=t.name, axis=ax_name,
                        coords=fixed,
                        detail={"from": a, "to": b, "values": [va, vb],
                                "ratio": round(r, 2), "step": round(step, 3),
                                "typical_step": round(typ, 3),
                                "trend_dev_sd": round(trend_dev, 1),
                                "in_monotonic_relationship": endpoint_climb},
                        strength=r if r != float("inf") else 999.0,
                        support=1.0,
                        suggestion=(
                            f"{t.metric_name} {'rises' if vb >= va else 'falls'} steeply at the "
                            f"end of a steady {'climb' if vb >= va else 'decline'} between "
                            f"{ax_name}={a} and {ax_name}={b} (the endpoint of the relationship, "
                            f"not a separate anomaly)."
                            if endpoint_climb else
                            f"Large jump in {t.metric_name} between {ax_name}={a} and {ax_name}={b}"
                            + (f"; consider testing {ax_name}={mids}." if mids else ".")),
                    ))
    return flags


def _suggest_midpoints(a, b):
    """Return two evenly spaced values between two numeric levels, rounded to four places. Returns None if either level is not a number."""
    try:
        a, b = float(a), float(b)
    except Exception:
        return None
    lo, hi = min(a, b), max(a, b)
    gap = hi - lo
    mids = [round(lo + gap * f, 4) for f in (1/3, 2/3)]
    # nice round intermediates if the endpoints look like 0.12 / 0.15
    step = round(gap / 3, 4)
    if step > 0:
        cand = [round(lo + step, 4), round(lo + 2 * step, 4)]
        return cand
    return mids


# ---------------------------------------------------------------- T2
def detect_monotonicity(t: TidyTable, expected: dict[str, str] | None = None, min_points=3):
    """expected: {axis_name: 'increasing'|'decreasing'}. If absent, flag only large non-monotonic swings."""
    expected = expected or {}
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind not in ("numeric", "ordered_cat"):
            continue
        levels = ax.sorted_levels(t.levels(ax_name))
        if len(levels) < min_points:
            continue
        for fixed in _other_axis_combos(t, ax_name):
            pts = [(lv, t.value_at(**{ax_name: lv}, **fixed)) for lv in levels]
            pts = [(lv, v) for lv, v in pts if is_num(v)]
            if len(pts) < min_points:
                continue
            vals = [v for _, v in pts]
            rng = max(vals) - min(vals) or 1.0
            exp = expected.get(ax_name)
            reversals = []
            for i in range(len(pts) - 1):
                d = pts[i + 1][1] - pts[i][1]
                wrong = (exp == "increasing" and d < 0) or (exp == "decreasing" and d > 0)
                if wrong and abs(d) / rng > 0.05:
                    reversals.append({"from": pts[i][0], "to": pts[i + 1][0],
                                      "values": [pts[i][1], pts[i + 1][1]]})
            if exp and reversals:
                flags.append(Flag(
                    type="monotonicity", table=t.name, axis=ax_name, coords=fixed,
                    detail={"expected": exp, "reversals": reversals,
                            "sequence": [v for _, v in pts]},
                    strength=max(abs(r["values"][1] - r["values"][0]) for r in reversals) / rng,
                    support=1.0,
                    suggestion=f"{t.metric_name} was expected to be {exp} along {ax_name} but reverses; check why.",
                ))
    return flags


# ---------------------------------------------------------------- T3
def detect_win_reversals(t: TidyTable, tie_eps=0.02, min_points=3):
    """Along each ordered axis, does the best entity flip back and forth?"""
    flags = []
    if not t.entity_axis:
        return flags
    ent = t.entity_axis
    entities = t.levels(ent)
    for ax_name, ax in t.axes.items():
        if ax_name == ent or ax.kind not in ("numeric", "ordered_cat"):
            continue
        levels = ax.sorted_levels(t.levels(ax_name))
        if len(levels) < min_points:
            continue
        non_ent = [a for a in t.axes if a not in (ent, ax_name)]
        level_lists = [t.levels(a) for a in non_ent]
        for combo in (product(*level_lists) if level_lists else [()]):
            fixed = dict(zip(non_ent, combo))
            winners = []
            for lv in levels:
                scored = []
                for e in entities:
                    v = t.value_at(**{ax_name: lv, ent: e}, **fixed)
                    if is_num(v):
                        scored.append((e, v))
                if not scored:
                    winners.append(None); continue
                if len(scored) < 2:
                    # one entry at this level: nothing to compete with, so no winner
                    winners.append(None); continue
                scored.sort(key=lambda x: x[1], reverse=not t.lower_is_better)
                best_v = scored[0][1]
                # tie guard: if 2nd within eps, still take best but note
                winners.append((lv, scored[0][0], best_v))
            seq = [w for w in winners if w]
            names = [w[1] for w in seq]
            distinct = list(dict.fromkeys(names))
            # reversal = a winner returns, or 3+ distinct winners
            returns = any(names[i] != names[i - 1] and names[i] in names[:i - 1]
                          for i in range(2, len(names)))
            if len(distinct) >= 3 or returns:
                flags.append(Flag(
                    type="win_reversal", table=t.name, axis=ax_name, coords=fixed,
                    detail={"winner_sequence": [f"{w[1]}@{w[0]}" for w in seq],
                            "distinct_winners": distinct},
                    strength=float(len(distinct)),
                    support=1.0,
                    suggestion=f"Best {ent} changes along {ax_name} (winners: {distinct}); "
                               f"characterize where each wins.",
                ))
    return flags


# ---------------------------------------------------------------- T4
def detect_cat_exceptions(t: TidyTable, min_support=4):
    """For an ordered categorical axis: cat_i 'should' out-rank cat_j almost always; flag the exceptions."""
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind != "ordered_cat" or not ax.order:
            continue
        order = [c for c in ax.order if c in t.levels(ax_name)]
        if len(order) < 2:
            continue
        others = [a for a in t.axes if a != ax_name]
        level_lists = [t.levels(a) for a in others]
        for i in range(len(order) - 1):
            hi, lo = order[i], order[i + 1]
            wins = fails = 0
            exceptions = []
            for combo in (product(*level_lists) if level_lists else [()]):
                fixed = dict(zip(others, combo))
                vhi = t.value_at(**{ax_name: hi}, **fixed)
                vlo = t.value_at(**{ax_name: lo}, **fixed)
                if not (is_num(vhi) and is_num(vlo)):
                    continue
                # "should" direction: earlier-in-order tends to have the better metric
                better_first = (vhi < vlo) if t.lower_is_better else (vhi > vlo)
                if better_first:
                    wins += 1
                elif vhi != vlo:
                    fails += 1
                    exceptions.append({"coords": fixed, "values": {hi: vhi, lo: vlo}})
            total = wins + fails
            if total >= min_support and 0 < fails <= max(1, total // 4):
                flags.append(Flag(
                    type="cat_exception", table=t.name, axis=ax_name,
                    coords={"pair": [hi, lo]},
                    detail={"holds": wins, "fails": fails, "exceptions": exceptions},
                    strength=wins / total,
                    support=wins / total,
                    suggestion=f"'{hi}' usually ranks better than '{lo}' ({wins}/{total}); "
                               f"{fails} exception(s) — you may want to investigate.",
                ))
    return flags


_PLACEHOLDERS = {"-", "--", "\u2013", "\u2014", "n/a", "na"}


def _is_placeholder(label):
    """A '-' or 'n/a' cell used as a row label: a missing value, not a real entity."""
    return isinstance(label, str) and label.strip().lower() in _PLACEHOLDERS


_UNCERTAINTY_WORDS = {"unc", "uncertainty", "uncertainties", "se", "sem", "stderr", "stdev", "std", "sd"}


def _is_uncertainty_label(label):
    """True for a column named as a measurement uncertainty (unc, std, stderr, standard error).
    Such a column is often one fixed number for every row, which is not an ignored axis."""
    import re as _re
    if not isinstance(label, str):
        return False
    low = _re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
    words = set(low.split())
    if low in ("standard error", "standard deviation", "std err", "std dev", "std error"):
        return True
    return bool(words) and words <= _UNCERTAINTY_WORDS


def _levels_are_metric_names(levels):
    """True when every level names a data split and a metric (e.g. 'Dev PPL', 'Test PPL'):
    the rows of a sideways table, not settings of an experiment."""
    from .ingest import _LOWER_BETTER_WORDS, _HIGHER_BETTER_WORDS, _HIGHER_BETTER_SUBSTR
    import re as _re
    levels = list(levels)
    if len(levels) < 2 or not all(isinstance(lv, str) for lv in levels):
        return False
    splits = {"dev", "test", "val", "valid", "validation", "train", "training"}
    def _is_metric(s):
        low = s.lower()
        words = set(_re.findall(r"[a-z]+", low))
        has_metric = bool(words & (_LOWER_BETTER_WORDS | _HIGHER_BETTER_WORDS)
                          or any(w in low for w in _HIGHER_BETTER_SUBSTR))
        return has_metric and bool(words & splits)
    return all(_is_metric(lv) for lv in levels)


# ---------------------------------------------------------------- T5
def detect_duplicates_and_flatness(t: TidyTable, min_decimals=2):
    """Two signals, kept distinct:

    FLATNESS: an entity's value is identical across every level of an axis that is
    supposed to matter -> "is this axis being ignored?" (e.g. MethodA identical across
    all knowledge settings). This is the RIGHT home for legitimate constant-across-axis
    repeats, so they are NOT reported as copy/paste.

    DUPLICATE (copy/paste): the SAME specific value appears for the SAME entity at two
    levels of an axis along which that entity OTHERWISE varies. Example: MethodA 'p_1
    known' = 379.180 at BOTH the 5-day and 10-day horizons, even though MethodA's value
    changes across horizon elsewhere. That is the true copy/paste signal, and it does not
    fire on MethodB being naturally constant across knowledge."""
    flags = []
    # ---- flatness first; remember which (entity, axis) pairs are 'ignored' ----
    ignored = set()  # (entity_value, axis) that are legitimately constant
    if t.entity_axis:
        ent = t.entity_axis
        for ax_name in t.axes:
            if ax_name == ent or len(t.levels(ax_name)) < 2:
                continue
            if _levels_are_metric_names(t.levels(ax_name)):
                # e.g. rows 'Dev PPL' / 'Test PPL' of a sideways table: the same number under
                # two different metrics is not an ignored setting
                continue
            non = [a for a in t.axes if a not in (ent, ax_name)]
            level_lists = [t.levels(a) for a in non]
            for e in t.levels(ent):
                if _is_placeholder(e):
                    continue
                all_const = True; any_series = False
                for combo in (product(*level_lists) if level_lists else [()]):
                    fixed = dict(zip(non, combo)); fixed[ent] = e
                    vals = [t.value_at(**{ax_name: lv}, **fixed) for lv in t.levels(ax_name)]
                    vals = [v for v in vals if is_num(v)]
                    if len(vals) >= 2:
                        any_series = True
                        if len(set(round(v, 6) for v in vals)) != 1:
                            all_const = False
                if any_series and all_const:
                    ignored.add((e, ax_name))
                    # report flatness once (representative)
                    flags.append(Flag(
                        type="flatness", table=t.name, axis=ax_name, coords={ent: e},
                        detail={"note": f"{e} constant across all {ax_name} levels",
                                **({"uncertainty_column": True} if _is_uncertainty_label(e) else {})},
                        strength=1.0, support=1.0,
                        suggestion=(f"{e} is identical across all {ax_name} settings — is {ax_name} being ignored?"
                                    + (" (a reported uncertainty is often one fixed value, so this is a low-priority note)"
                                       if _is_uncertainty_label(e) else "")),
                    ))

    # ---- duplicates: per entity, per axis it otherwise varies on ----
    if t.entity_axis:
        ent = t.entity_axis
        for ax_name in t.axes:
            if ax_name == ent or _levels_are_metric_names(t.levels(ax_name)):
                continue
            non = [a for a in t.axes if a not in (ent, ax_name)]
            level_lists = [t.levels(a) for a in non]
            for e in t.levels(ent):
                if (e, ax_name) in ignored or _is_placeholder(e):
                    continue  # this axis legitimately doesn't affect e -> not copy/paste
                for combo in (product(*level_lists) if level_lists else [()]):
                    fixed = dict(zip(non, combo)); fixed[ent] = e
                    seen = {}
                    for lv in t.levels(ax_name):
                        v = t.value_at(**{ax_name: lv}, **fixed)
                        if not is_num(v):
                            continue
                        dec = len(f"{v}".split(".")[1]) if "." in f"{v}" else 0
                        if dec < min_decimals or _sig_digits(v) < 3:
                            continue
                        seen.setdefault(round(v, 6), []).append(lv)
                    for val, lvs in seen.items():
                        if len(lvs) >= 2:
                            flags.append(Flag(
                                type="duplicate", table=t.name, axis=ax_name,
                                coords={ent: e, **{k: v for k, v in fixed.items() if k != ent}},
                                detail={"value": val, "levels": lvs},
                                strength=float(len(lvs)), support=1.0,
                                suggestion=f"{e} has identical value {val} at {ax_name}={lvs} "
                                           f"(but varies elsewhere) — check for copy/paste.",
                            ))
    return flags


def _coincidence_bits(values, shared, spread, decimals, cap=5.0):
    """Powers of ten of evidence that a number shared by two rows is not a coincidence.

    Two limits apply and the smaller wins. The first is the column's spread divided by the
    number's printed resolution. The second is the column itself: when other rows of the same
    column already repeat values (layer counts, hidden sizes, a design choice), the share of
    equal pairs among the other pairs bounds how surprising one more repeat is."""
    import math
    from collections import Counter
    bits = math.log10(max(spread / (10.0 ** (-decimals)), 1.0))
    counts = Counter(round(v, 6) for v in values)
    n = len(values)
    pairs = n * (n - 1) / 2
    equal_other = sum(c * (c - 1) / 2 for c in counts.values()) - 1
    if pairs > 1 and equal_other > 0:
        bits = min(bits, -math.log10(equal_other / (pairs - 1)))
    return max(0.0, min(cap, bits))


def detect_copied_rows(t: TidyTable, min_cells=3, min_distinct=3, min_bits=6.0):
    """Flag two rows (or two columns) of a table that share several identical numbers.

    A row copied over another is a classic error. A row is one combination of the table's row
    axes; a column is one level of the entity axis (the measured method or column header), or,
    for a table with no entity axis, the second axis. For every pair of rows, count the cells
    where both hold the same number. Each such cell is weighed by how unlikely a coincidence is:
    the column's range divided by the number's printed resolution, in powers of ten (a column
    that spans 0.01 to 0.10 in steps of 0.01 gives one power of ten per cell, one that spans 40
    to 90 with two decimals gives four). A pair is flagged when it shares at least `min_cells`
    cells, at least `min_distinct` different values (a repeated constant is not a copy), most of
    the cells that both rows have, and at least `min_bits` powers of ten in all. The same test
    runs on pairs of columns."""
    import math
    flags = []
    names = list(t.axes)
    if len(names) < 2:
        return flags
    ent = t.entity_axis if t.entity_axis in names else names[-1]
    others = [n for n in names if n != ent]
    cells = {}
    for r in t.rows:
        v = r.get("value")
        if is_num(v):
            cells[(tuple(r.get(n) for n in others), r.get(ent))] = v
    row_keys = list(dict.fromkeys(k[0] for k in cells))
    col_keys = list(dict.fromkeys(k[1] for k in cells))
    seen = set()

    def label(key, axes):
        return " / ".join(str(x) for x in key) if isinstance(key, tuple) else str(key)

    for by_rows in (True, False):
        series = row_keys if by_rows else col_keys
        index = col_keys if by_rows else row_keys
        if len(series) < 2 or len(index) < min_cells or len(series) > 400 or len(index) > 400:
            continue

        def get(s_, i_):
            return cells.get((s_, i_)) if by_rows else cells.get((i_, s_))

        rng = {}
        col_values = {}
        for i_ in index:
            vs = [get(s_, i_) for s_ in series if get(s_, i_) is not None]
            col_values[i_] = vs
            rng[i_] = (max(vs) - min(vs)) if len(vs) >= 2 else 0.0
        for x in range(len(series)):
            for y in range(x + 1, len(series)):
                sa, sb = series[x], series[y]
                if any(_is_placeholder(z) for z in (sa if isinstance(sa, tuple) else (sa,))) or \
                   any(_is_placeholder(z) for z in (sb if isinstance(sb, tuple) else (sb,))):
                    continue
                both = [i_ for i_ in index if get(sa, i_) is not None and get(sb, i_) is not None]
                same = [i_ for i_ in both if round(get(sa, i_), 6) == round(get(sb, i_), 6)]
                if len(same) < min_cells or len(same) < 0.6 * len(both):
                    continue
                vals = [round(get(sa, i_), 6) for i_ in same]
                if len(set(vals)) < min_distinct:
                    continue
                bits = 0.0
                for i_ in same:
                    text = f"{get(sa, i_)}"
                    dec = len(text.split(".")[1]) if "." in text and "e" not in text else 0
                    bits += _coincidence_bits(col_values[i_], get(sa, i_), rng[i_], dec)
                if bits < min_bits:
                    continue
                key = (frozenset((str(sa), str(sb))), frozenset(str(i_) for i_ in same))
                if key in seen:
                    continue
                seen.add(key)
                axis_name = " / ".join(others) if by_rows else ent
                la, lb = label(sa, others), label(sb, others)
                coords = ({n: v for n, v in zip(others, sb)} if by_rows else {ent: sb})
                flags.append(Flag(
                    type="duplicate", table=t.name, axis=axis_name, coords=coords,
                    detail={"kind": "row_copy", "copied_from": la, "target": lb,
                            "cells": [str(i_) for i_ in same], "values": vals,
                            "of_cells": len(both), "bits": round(bits, 1)},
                    strength=float(len(same)), support=len(same) / len(both),
                    suggestion=f"{lb} repeats {len(same)} of {len(both)} numbers of {la} exactly "
                               f"({', '.join(f'{v:g}' for v in vals[:6])}) \u2014 check for copy/paste.",
                ))
    return flags


def _decimals(v):
    text = f"{v:.10g}"
    return len(text.split(".")[1]) if "." in text and "e" not in text else 0


def _poisson_tail_log10(k, mu):
    """log10 of P(X >= k) for X ~ Poisson(mu), computed from the leading terms."""
    import math
    if mu <= 0:
        return -math.inf if k > 0 else 0.0
    terms = [math.exp(-mu + i * math.log(mu) - math.lgamma(i + 1)) for i in range(k, k + 60)]
    total = sum(terms)
    return math.log10(total) if total > 0 else -300.0


def _shared_values_by(t: TidyTable, names, min_group=6, min_shared=4, min_share=0.3, alpha=1e-3):
    """Core of detect_shared_values for one choice of grouping axes.

Flag two groups of repeated measurements that share several identical numbers.

    Raw measurements are listed several to a group (one value per animal, subject or run). A
    block of values pasted from one group into another leaves the same numbers in both, though
    not necessarily in the same position. For every pair of groups that each hold at least
    `min_group` values, count the distinct numbers they have in common, leaving out values that
    half the groups (and at least three) hold, which are design levels. A pair is flagged when it shares at least
    `min_shared` numbers, at least `min_share` of the smaller group, and chance would give
    that overlap with probability below `alpha` divided by the number of pairs (Bonferroni).
    Under chance each value of one group matches one of the other with probability: the other
    group's size times the printed resolution over the pair's joint spread. A table with one
    value per combination of its axes, the usual results table, has no groups of repeated
    measurements and is left alone."""
    from collections import Counter, defaultdict
    if not names:
        return []
    groups = defaultdict(list)
    for r in t.rows:
        v = r.get("value")
        if is_num(v):
            groups[tuple(r.get(n) for n in names)].append(v)
    big = {k: vs for k, vs in groups.items() if len(vs) >= min_group}
    if len(big) < 2:
        return []
    flags, keys = [], list(big)
    sets = {k: {round(v, 6) for v in big[k]} for k in keys}
    every = [v for vs in big.values() for v in vs]
    count_all = Counter(round(v, 6) for vs in groups.values() for v in vs)
    n_all = sum(count_all.values())
    proportion = bool(every) and sum(1 for v in every if 0.0 <= v <= 1.0) >= 0.95 * len(every)
    # A value that half the groups (and at least three) hold is a design level (a dose, a year, an x grid), not a copy.
    design = set()
    if len(keys) >= 3:
        tally = defaultdict(int)
        for k in keys:
            for v in sets[k]:
                tally[v] += 1
        design = {v for v, c in tally.items() if c >= max(3, 0.5 * len(keys))}
    import math
    cut = math.log10(alpha / (len(keys) * (len(keys) - 1) / 2))
    for x in range(len(keys)):
        for y in range(x + 1, len(keys)):
            ka, kb = keys[x], keys[y]
            if any(_is_placeholder(z) for z in ka + kb):
                continue
            sa, sb = sets[ka] - design, sets[kb] - design
            common = sorted(v for v in sa & sb if not (proportion and _small_fraction(v)))
            if len(common) < min_shared or len(common) < min_share * min(len(sa), len(sb)):
                continue
            # Chance of the overlap: each value of one group lands on a value of the other with
            # probability (other group's size x printed resolution / joint spread).
            joint = big[ka] + big[kb]
            span = max(joint) - min(joint)
            if span <= 0:
                continue
            dec = max(_decimals(v) for v in big[ka] + big[kb])
            expected = len(sa) * len(sb) * (10.0 ** (-dec)) / span
            # Values the column repeats anyway (log counts, rounded scores) coincide more often
            # than the printed resolution suggests. Each shared value's chance of appearing in
            # both groups is estimated from how often it occurs in the rest of the column, after
            # removing one occurrence in each of the two groups, so a value pasted once from one
            # group into the other adds nothing to its own estimate.
            for v in common:
                c = count_all[v] - 2
                if c > 0 and n_all > 2:
                    f = c / (n_all - 2)
                    expected += (1 - (1 - f) ** len(big[ka])) * (1 - (1 - f) ** len(big[kb]))
            log_p = _poisson_tail_log10(len(common), expected)
            if log_p > cut:
                continue
            bits = -log_p
            la, lb = " / ".join(map(str, ka)), " / ".join(map(str, kb))
            flags.append(Flag(
                type="duplicate", table=t.name, axis=" / ".join(names),
                coords={n: v for n, v in zip(names, kb)},
                detail={"kind": "shared_values", "group_a": la, "group_b": lb,
                        "values": common, "of_values": min(len(sa), len(sb)), "bits": round(bits, 1)},
                strength=float(len(common)), support=len(common) / min(len(sa), len(sb)),
                suggestion=f"{lb} and {la} share {len(common)} identical values "
                           f"({', '.join(f'{v:g}' for v in common[:6])}) \u2014 check for copy/paste.",
            ))
    return flags


def _small_fraction(v, max_den=20):
    """True when v is a/b for some b <= max_den, to the printed precision (a share of a small count)."""
    from fractions import Fraction
    dec = _decimals(v)
    f = Fraction(v).limit_denominator(max_den)
    return abs(float(f) - v) <= 0.5 * 10.0 ** (-dec) + 1e-12


def detect_shared_values(t: TidyTable, min_group=6, min_shared=4, min_share=0.3, alpha=1e-3,
                         max_levels=100, max_pair_groups=200):
    """Flag two groups of repeated measurements that share several identical numbers.

    Raw measurements are listed several to a group (one value per animal, subject or run). A
    block of values pasted from one group into another leaves the same numbers in both, though
    not necessarily in the same position. The groups are the combinations of the table's axes.
    In a raw data file each subject has its own identifier (a column with at least 30 levels and
    at most 10 rows each), so those combinations hold one or a few values each; then the groups are formed instead from each categorical column that splits
    the rows into at most `max_levels` groups of `min_group` or more values on average (a
    colony, a treatment, a site), and from each pair of such columns with at most
    `max_pair_groups` combinations. The cutoff is divided by the number of groupings tried.
    For every pair of groups, count the distinct numbers they have in common, leaving out values
    that half the groups (and at least three) hold, which are design levels, and, in a column of
    proportions (95% of values in [0, 1]), values that are a fraction with a denominator of at most 20, which coincide by
    chance. A pair is flagged when it shares at least `min_shared` numbers, at least
    `min_share` of the smaller group, and chance would give that overlap with probability below
    `alpha` divided by the number of pairs (Bonferroni). Under chance each value of one group
    matches one of the other with probability: the other group's size times the printed
    resolution over the pair's joint spread. A table with one value per combination of its axes,
    the usual results table, has no groups of repeated measurements and is left alone."""
    from collections import Counter
    names = list(t.axes)
    if not names:
        return []
    sizes = Counter(tuple(r.get(n) for n in names) for r in t.rows if is_num(r.get("value")))
    if sum(1 for c in sizes.values() if c >= min_group) >= 2:
        return _shared_values_by(t, names, min_group, min_shared, min_share, alpha)
    n = sum(sizes.values())
    # only a raw data file: some column names a subject, with at least 30 levels and at most
    # 10 rows each, so a results table of methods by datasets is never regrouped
    if not any(getattr(ax, "kind", "") != "numeric" and len(t.levels(a)) >= 30 and n / len(t.levels(a)) <= 10
               for a, ax in t.axes.items()):
        return []
    cand = []
    for a, ax in t.axes.items():
        if getattr(ax, "kind", "") == "numeric":
            continue
        L = len(t.levels(a))
        if 2 <= L <= max_levels and n / L >= min_group:
            cand.append((a, L))
    groupings = [[a] for a, _ in cand]
    for i in range(len(cand)):
        for j in range(i + 1, len(cand)):
            if cand[i][1] * cand[j][1] <= max_pair_groups and n / (cand[i][1] * cand[j][1]) >= min_group:
                groupings.append([cand[i][0], cand[j][0]])
    if not groupings:
        return []
    flags, seen = [], set()
    for g in groupings:
        for f in _shared_values_by(t, g, min_group, min_shared, min_share, alpha / len(groupings)):
            key = frozenset(f.detail.get("values", []))
            if key in seen:
                continue
            seen.add(key)
            flags.append(f)
    return flags


_DERIVED_LEVEL = __import__("re").compile(r"\b(ratio|reduction|speed-?up|improvement|gap|delta|difference)\b", __import__("re").I)


def detect_grid_outliers(t: TidyTable, z_cut=6.0, min_rows=3, min_cols=3, min_fill=0.7,
                         max_flags=1, min_range_frac=0.15):
    """Flag a cell that stands out from what its own row and its own column predict.

    A table of methods by datasets (or settings by metrics) has no numeric axis, so the
    per-series checks above never look at it, and only a gross value is caught by the
    whole-table pass. Here the table is fitted with a row effect plus a column effect (Tukey's
    median polish, which a single bad cell cannot bend), and a cell is flagged when what is left
    after both effects are removed is far larger than the typical leftover. A weak baseline or an
    easy dataset is absorbed by its row or column effect, so only a cell that is odd for both
    stands out. At most `max_flags` cells are reported, so a table that is simply irregular is
    left alone."""
    flags = []
    names = list(t.axes)
    if len(names) != 2:
        return flags
    a0, a1 = names
    rows = [x for x in t.levels(a0) if not (isinstance(x, str) and _DERIVED_LEVEL.search(x))]
    cols = [x for x in t.levels(a1) if not (isinstance(x, str) and _DERIVED_LEVEL.search(x))]
    if len(rows) < min_rows or len(cols) < min_cols:
        return flags
    keep_r, keep_c = set(rows), set(cols)
    cell = {}
    for r in t.rows:
        v = r.get("value")
        if not is_num(v):
            continue
        key = (r.get(a0), r.get(a1))
        if key[0] not in keep_r or key[1] not in keep_c:
            continue
        if key in cell:
            return flags
        cell[key] = v
    if len(cell) < min_fill * len(rows) * len(cols):
        return flags
    vals = list(cell.values())
    rng = max(vals) - min(vals)
    if rng <= 0:
        return flags
    scale_vals, is_log = _logspace_if_wide(vals)
    if is_log:
        cell_t = {k: math.log10(v) for k, v in cell.items()}
        rng_t = max(cell_t.values()) - min(cell_t.values())
    else:
        cell_t, rng_t = dict(cell), rng
    res = dict(cell_t)
    for _ in range(10):
        for rr in rows:
            keys = [(rr, c) for c in cols if (rr, c) in res]
            if keys:
                m = median([res[k] for k in keys])
                for k in keys:
                    res[k] -= m
        for c in cols:
            keys = [(rr, c) for rr in rows if (rr, c) in res]
            if keys:
                m = median([res[k] for k in keys])
                for k in keys:
                    res[k] -= m
    rv = list(res.values())
    center = median(rv)
    mad = median([abs(x - center) for x in rv])
    sd = max(1.4826 * mad, 0.01 * rng_t)
    out = [(abs(x - center) / sd, k) for k, x in res.items()
           if abs(x - center) / sd > z_cut and abs(x - center) > min_range_frac * rng_t]
    if not out or len(out) > max_flags:
        return flags
    for z, k in sorted(out, reverse=True):
        coords = {a0: k[0], a1: k[1]}
        v = cell[k]
        flags.append(Flag(
            type="point_outlier", table=t.name, axis=None, coords=coords,
            detail={"value": v, "mode": "grid_residual", "log_scale": is_log, "z": round(z, 1)},
            strength=float(z), support=1.0,
            suggestion=f"{t.metric_name} {v:g} at {coords} is far from what its row and column predict "
                       f"({z:.1f} robust SDs after both are removed) \u2014 you may want to investigate.",
        ))
    return flags


ALL_DETECTORS = [
    detect_numeric_jumps, detect_win_reversals,
    detect_monotonicity, detect_cat_exceptions, detect_duplicates_and_flatness,
    detect_copied_rows,
    detect_shared_values,
    detect_grid_outliers,
]


# ---------------------------------------------------------------- T6
def detect_level_shifts(t: TidyTable, baseline_frac=0.30, min_baseline=5,
                        z_thresh=3.0, persist=3, expect_flat=None):
    """Flag a SUSTAINED departure from an early stable baseline (a regime/level shift).

    This is the ozone-hole pattern: a long-stable series (baseline level +/- spread)
    that drifts to a new level and STAYS there. Single sharp jumps are T1's job; this
    catches slow, persistent shifts that no single step reveals. For each numeric axis,
    the first `baseline_frac` of the ordered series defines the baseline. Its center is the
    median, so a shift starting inside that window cannot pull the center toward itself
    and hide. The spread is the residual SD of a line fit to the baseline; the MAD is used
    only when that residual is zero. Later points that sit > z_thresh spreads away for
    >= `persist` consecutive steps are flagged. detail["baseline_mean"] keeps its name for
    compatibility but holds the median.
    """
    from statistics import mean, pstdev
    expect_flat = set(expect_flat or [])
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind != "numeric":
            continue
        levels = ax.sorted_levels(t.levels(ax_name))
        if len(levels) < min_baseline + persist:
            continue
        # build per-entity (or single) series along this axis
        others = [a for a in t.axes if a != ax_name]
        from itertools import product as _p
        level_lists = [t.levels(a) for a in others]
        for combo in (_p(*level_lists) if level_lists else [()]):
            fixed = dict(zip(others, combo))
            series = [(lv, t.value_at(**{ax_name: lv}, **fixed)) for lv in levels]
            pts = [(lv, v) for lv, v in series if is_num(v)]
            if len(pts) < min_baseline + persist:
                continue
            nb = max(min_baseline, int(len(pts) * baseline_frac))
            base_pts = pts[:nb]
            base_vals = [v for _, v in base_pts]
            # Median center: when the true shift begins INSIDE the baseline window, a mean
            # is pulled toward the shifted points and the shift can be missed (a 2x
            # sustained shift at 25% of the series was not flagged). The median resists up
            # to ~50% contamination. The MAD is only a fallback spread (see ref_sd below).
            mu = median(base_vals)
            mad = median([abs(v - mu) for v in base_vals]) * 1.4826
            sd = mad or (abs(mu) * 0.05) or 1.0

            # TREND GUARD: if the baseline is itself trending (not flat), fit its linear
            # trend and judge later points against the EXTRAPOLATED trend, not a flat mean.
            # A steady monotonic rise (e.g. CO2) must NOT be called a 'shift'.
            xs = [float(_x(lv)) for lv, _ in base_pts]
            slope, intercept, resid_sd = _lin_fit(xs, base_vals)
            # TREND vs FLAT: use R^2 of the baseline linear fit. A genuine trend (CO2) is a
            # near-perfect line (high R^2); a flat-but-noisy baseline (ozone) has low R^2 even
            # if it has a slight slope. Raw slope alone is too sensitive.
            base_var = _sq(_safe_pstdev(base_vals))
            if base_var == 0:
                r2 = 0.0
            elif not (math.isfinite(base_var) and math.isfinite(_sq(resid_sd))):
                _note(f"detect_level_shifts: baseline fit not determinable on table "
                      f"{t.name!r} (extreme values); no shift claims made for this series")
                r2 = 0.0
            else:
                r2 = max(0.0, 1.0 - _sq(resid_sd) / base_var)
            baseline_is_trend = (r2 >= 0.6) and (abs(slope) * (xs[-1] - xs[0]) > 2 * (resid_sd or 1e-9)) if len(xs) > 1 else False
            # spread to compare against = residual SD around the (possibly sloped) baseline
            ref_sd = resid_sd or sd

            def predict(lv):
                try:
                    return intercept + slope * float(_x(lv))
                except Exception:
                    return mu

            run = []; best_run = []
            for lv, v in pts[nb:]:
                expected = predict(lv) if baseline_is_trend else mu
                if abs(v - expected) > z_thresh * ref_sd:
                    run.append((lv, v))
                    if len(run) > len(best_run):
                        best_run = run[:]
                else:
                    run = []
            if len(best_run) >= persist:
                shifted_mean = mean([v for _, v in best_run])
                ref = predict(best_run[len(best_run)//2]) if baseline_is_trend else mu
                z = abs(shifted_mean - ref) / ref_sd
                # Confidence: a shift off a FLAT baseline is a strong signal (ozone).
                # A "shift" off a TRENDING baseline is often just curvature/acceleration
                # (CO2) -> low-confidence candidate, not a HIGH alarm. Encode via `support`
                # and a distinct wording so the scorer can down-rank it.
                if baseline_is_trend:
                    conf = "candidate"; supp = 0.4
                    kind = "departs from its established trend"
                else:
                    conf = "clear"; supp = 1.0
                    kind = f"holds ~{mu:.0f}"
                # DESCRIPTION vs JUDGMENT: a level shift is a legitimate response to the axis
                # (e.g. dose) by default, so it is DESCRIBED, not called an anomaly. It becomes
                # an investigation prompt only when the axis was declared flat/random.
                ax_expected_flat = ax_name in expect_flat
                if not baseline_is_trend and not ax_expected_flat:
                    supp = 0.3   # describe only; the scorer keeps this LOW (not an anomaly)
                tail = (" — likely just a continuing/accelerating trend; low confidence."
                        if baseline_is_trend else
                        (" — this axis was expected to be flat or random, so you may want to "
                         "investigate." if ax_expected_flat else "."))
                flags.append(Flag(
                    type="level_shift", table=t.name, axis=ax_name, coords=fixed,
                    detail={"baseline_mean": round(mu, 2), "baseline_sd": round(ref_sd, 2),
                            "baseline_span": [pts[0][0], pts[nb - 1][0]],
                            "baseline_trend": bool(baseline_is_trend), "confidence": conf,
                            "expected_flat": bool(ax_expected_flat),
                            "shifted_mean": round(shifted_mean, 2),
                            "shift_span": [best_run[0][0], best_run[-1][0]],
                            "n_persist": len(best_run), "z": round(z, 1)},
                    strength=z, support=supp,
                    suggestion=(f"{t.metric_name} {kind} (baseline "
                                f"{pts[0][0]}-{pts[nb-1][0]}) then sits ~{shifted_mean:.0f} "
                                f"from {best_run[0][0]} onward ({z:.0f} SDs, {len(best_run)} points)"
                                + tail),
                ))
    return flags


def _x(v):
    try:
        return float(v)
    except Exception:
        return 0.0


def _logspace_if_wide(ys):
    """If a column's positive values are GENUINELY SPREAD across many orders of magnitude
    (e.g. dataset sizes, counts, runtimes populated evenly from 10 to 1,000,000), a value
    10x larger is not an outlier — the data naturally covers decades, so compare in log
    space. But if most values cluster tightly and only one or two are extreme, those extremes
    are real outliers and must NOT be hidden by a log transform. We distinguish the two by
    removing up to two extreme values and checking whether the REMAINING values still span a
    wide range: if they do, the spread is genuine (use log); if they collapse to a tight
    cluster, the extremes are outliers (keep linear). Returns (transformed_ys, is_log)."""
    import math
    pos = [y for y in ys if isinstance(y, (int, float)) and y > 0]
    if len(pos) < len(ys) or len(pos) < 5:
        return ys, False
    span = math.log10(max(pos) / min(pos)) if min(pos) > 0 else 0.0
    if span < 2.0:                      # not wide at all
        return ys, False
    # strip up to two extremes from each end; is the CORE still spread across decades?
    srt = sorted(pos)
    core = srt[2:-2] if len(srt) >= 7 else srt[1:-1]
    core_span = (math.log10(max(core) / min(core))
                 if core and min(core) > 0 else 0.0)
    if core_span >= 1.5:                # genuine decade-spread data -> log is appropriate
        return [math.log10(y) for y in ys], True
    return ys, False                    # clustered + extremes -> keep linear so outliers show


def _lin_fit(xs, ys):
    """Simple least-squares slope/intercept + residual SD. Returns (0,mean,sd) if degenerate.

    Both series are scaled by their max magnitude before fitting, so extreme-but-finite
    cells (a garbage 1e308 from a bad parse) cannot overflow the squared sums or produce
    inf/inf slopes; slope, intercept, and residual SD are rescaled afterwards."""
    from statistics import mean, pstdev
    xs = [float(x) for x in xs]
    ys = [float(y) for y in ys]
    xscale = max((abs(x) for x in xs), default=0.0)
    yscale = max((abs(y) for y in ys), default=0.0)
    if not math.isfinite(xscale) or xscale == 0:
        xscale = 1.0
    if not math.isfinite(yscale) or yscale == 0:
        yscale = 1.0
    xs = [x / xscale for x in xs]
    ys = [y / yscale for y in ys]
    n = len(xs)
    if n < 2 or len(set(xs)) < 2:
        return (0.0,
                (mean(ys) * yscale if ys else 0.0),
                (pstdev(ys) * yscale if len(ys) > 1 else 0.0))
    mx = mean(xs); my = mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx if sxx else 0.0
    intercept = my - slope * mx
    resid = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
    resid_sd = pstdev(resid) if len(resid) > 1 else 0.0
    return slope * (yscale / xscale), intercept * yscale, resid_sd * yscale


def _pearson(xs, ys):
    """Pearson linear correlation r in [-1, 1], or None if either series is constant
    (correlation with a no-variance series is undefined)."""
    from statistics import mean
    n = len(xs)
    if n < 2:
        return None
    # scale both series so extreme-but-finite values cannot overflow the
    # squared sums into inf/inf (NaN) - correlation is scale-invariant
    xscale = max((abs(x) for x in xs), default=0.0) or 1.0
    yscale = max((abs(y) for y in ys), default=0.0) or 1.0
    xs = [x / xscale for x in xs]
    ys = [y / yscale for y in ys]
    mx = mean(xs); my = mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / (sxx ** 0.5 * syy ** 0.5)


def _rank(values):
    """Average (fractional) ranks, so ties share the mean of the ranks they span."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0            # 1-based average rank for the tie block
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _spearman(xs, ys):
    """Spearman rank correlation rho in [-1, 1] (monotonic association), or None if either
    series is constant. Uses average ranks so ties are handled correctly."""
    if len(xs) < 2:
        return None
    return _pearson(_rank(xs), _rank(ys))


def _bootstrap_corr_ci(xs, ys, stat, iters=2000, conf=0.95, seed=0):
    """Non-parametric bootstrap confidence interval for a correlation statistic.

    Resamples the PAIRED (x, y) observations with replacement `iters` times, recomputes
    `stat` (e.g. _pearson or _spearman) each time, and returns the (lower, upper) percentile
    interval at the given confidence level. Makes no distributional assumption, which suits
    the small, non-normal series in results tables. Returns None when there are too few points
    (<4) or the statistic is undefined on too many resamples (e.g. a near-constant column).
    """
    import random as _random
    n = len(xs)
    if n < 4 or stat(xs, ys) is None:
        return None
    rng = _random.Random(seed)
    vals = []
    for _ in range(iters):
        idx = [rng.randrange(n) for _ in range(n)]
        bx = [xs[i] for i in idx]
        by = [ys[i] for i in idx]
        c = stat(bx, by)
        if c is not None:                       # skip resamples where a column came out constant
            vals.append(c)
    if len(vals) < iters // 2:                  # too unstable to report an honest interval
        return None
    vals.sort()
    lo_q = (1 - conf) / 2
    hi_q = 1 - lo_q
    lo = vals[max(0, int(lo_q * len(vals)) - 1)]
    hi = vals[min(len(vals) - 1, int(hi_q * len(vals)))]
    return (round(lo, 3), round(hi, 3))


def _monotonic_direction(ys):
    """Classify the series as strictly/weakly increasing, decreasing, or neither, from the
    sign of its consecutive differences. 'non_decreasing'/'non_increasing' allow ties."""
    diffs = [b - a for a, b in zip(ys, ys[1:])]
    if not diffs:
        return "flat"
    pos = sum(1 for d in diffs if d > 0)
    neg = sum(1 for d in diffs if d < 0)
    zero = sum(1 for d in diffs if d == 0)
    if neg == 0 and pos > 0:
        return "increasing" if zero == 0 else "non_decreasing"
    if pos == 0 and neg > 0:
        return "decreasing" if zero == 0 else "non_increasing"
    return "none"


ALL_DETECTORS.append(detect_level_shifts)


# ---------------------------------------------------------------- T7
def detect_point_outliers(t: TidyTable, z_thresh=3.5, min_points=5, whole_sd=8.0, whole_range=0.5):
    """Flag a SINGLE point that sits far from its peers (the advisor's 'one against the majority').

    Two modes along each numeric axis (per entity/held-fixed slice):
      (a) trend outlier: fit a robust line, flag a point whose residual is a large outlier
          (> z_thresh robust-SDs) while the rest fit well  -> Anscombe III.
      (b) leverage/level outlier: if the axis is nearly constant except one point, or one
          y sits far from the median of the rest -> Anscombe IV / lone deviant.
    Only fires when exactly a FEW points (<=2) are outliers, i.e. a genuine minority."""
    from statistics import median, pstdev
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind != "numeric":
            continue
        others = [a for a in t.axes if a != ax_name]
        from itertools import product as _p
        level_lists = [t.levels(a) for a in others]
        for combo in (_p(*level_lists) if level_lists else [()]):
            fixed = dict(zip(others, combo))
            # Use ALL raw observations matching `fixed` (not deduped axis levels): a covariate
            # axis like Anscombe's x can have many rows at the same x. value_at() would collapse
            # them, so read rows directly.
            pts = []
            for r in t.rows:
                if all(r.get(k) == v for k, v in fixed.items()) and is_num(r.get("value")) and is_num(r.get(ax_name)):
                    pts.append((float(r[ax_name]), r["value"]))
            pts.sort()
            if len(pts) < min_points:
                continue
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            # MONOTONIC-RELATIONSHIP GUARD (description vs judgment): if y rises or falls
            # monotonically with x (high |Spearman|), then a point being far from the others is
            # explained by the relationship itself, not an anomaly. A monotonic climb's top point
            # is the end of a trend, not an outlier. Suppress point-outlier on such a slice; the
            # trend/relationship detector describes it instead.
            if len(set(xs)) >= 2:
                _rho = _spearman(xs, ys)
                _mono = _monotonic_direction(ys)
                if (_rho is not None and abs(_rho) >= 0.9
                        and _mono in ("increasing", "decreasing", "non_decreasing", "non_increasing")):
                    continue
            # If almost all x share one value and a single point sits at a far-off x, that
            # lone point has extreme leverage (it alone determines any fitted slope). Flag it.
            xcount = {}
            for x in xs:
                xcount[x] = xcount.get(x, 0) + 1
            if len(xcount) == 2:
                common_x = max(xcount, key=xcount.get)
                rare = [x for x in xcount if x != common_x]
                if xcount[common_x] >= max(4, len(xs) - 1) and len(rare) == 1 and xcount[rare[0]] == 1:
                    rx = rare[0]
                    ri = xs.index(rx)
                    flags.append(Flag(
                        type="point_outlier", table=t.name, axis=ax_name, coords=fixed,
                        detail={"at": rx, "value": ys[ri], "mode": "leverage",
                                "common_axis_value": common_x, "n_at_common": xcount[common_x]},
                        strength=8.0, support=1.0,
                        suggestion=f"All {ax_name} values are {common_x:g} except one point at {ax_name}={rx:g} "
                                   f"({t.metric_name}={ys[ri]:g}); this lone high-leverage point alone drives "
                                   f"any trend — verify it.",
                    ))
                    continue  # leverage case handled; skip residual mode for this slice
            # DOMINANT-CLUSTER OUTLIER (check RAW values first, before any line fit): if most
            # values sit in a tight cluster near a common level and 1-2 sit far outside it, those
            # few are the obvious anomaly. This catches both a perfectly flat background with one
            # spike (thyroid feat2: 0,...,0,0.25) AND a near-flat background with a dominant spike
            # that decays (feat3/feat4: 0.24, 0.005, 0.003, 0, 0...). A linear fit would tilt and
            # hide these; MAD-scaling goes blind on near-constant data.
            srt = sorted(ys)
            # "background" = the majority (drop up to 2 extremes from each end), its spread + center
            core = srt[:len(srt) - 2] if len(srt) > 4 else srt
            core_lo, core_hi = min(core), max(core)
            core_center = median(core)
            core_spread = core_hi - core_lo
            data_range = max(ys) - min(ys)
            outside = []
            if data_range > 0:
                for i, v in enumerate(ys):
                    # far outside the core cluster: more than max(6*core_spread, 40% of range)
                    thresh = max(6 * core_spread, 0.4 * data_range)
                    if abs(v - core_center) > thresh and (v < core_lo or v > core_hi):
                        outside.append(i)
            if 1 <= len(outside) <= 2:
                for i in outside:
                    flags.append(Flag(
                        type="point_outlier", table=t.name, axis=ax_name, coords=fixed,
                        detail={"at": pts[i][0], "value": pts[i][1], "mode": "vs_cluster",
                                "majority_value": round(core_center, 4)},
                        strength=8.0, support=1.0,
                        suggestion=f"Single {t.metric_name} value {pts[i][1]:g} at {ax_name}={pts[i][0]:g} "
                                   f"stands out from the rest (which cluster near {core_center:g}) "
                                   f"— you may want to investigate.",
                    ))
                continue
            # residuals from a linear fit (falls back to median if x is ~constant)
            if len(set(xs)) >= 2:
                slope, intercept, _ = _lin_fit(xs, ys)
                resid = [y - (intercept + slope * x) for x, y in pts]
                # TREND-ENDPOINT GUARD: if the data is a strong smooth trend (high R^2), the
                # largest residual is usually the newest point of an accelerating curve, NOT a
                # true outlier (e.g. latest-year CO2). Don't flag boundary points of a good-fit
                # trend. Only genuine INTERIOR spikes survive.
                base_var = _sq(_safe_pstdev(ys)) if len(ys) > 1 else 0.0
                resid_var = _sq(_safe_pstdev(resid)) if len(resid) > 1 else 0.0
                if base_var == 0:
                    r2 = 0.0
                elif not (math.isfinite(base_var) and math.isfinite(resid_var)):
                    _note(f"detect_point_outliers: trend fit not determinable on table "
                          f"{t.name!r} (extreme values); trend-endpoint guard off for this series")
                    r2 = 0.0
                else:
                    r2 = max(0.0, 1.0 - resid_var / base_var)
                is_trend = r2 >= 0.9
            else:
                med = median(ys); resid = [y - med for y in ys]
                is_trend = False
            # robust scale: MAD of residuals
            rmed = median(resid)
            mad = median([abs(r - rmed) for r in resid]) or 0.0
            scale = 1.4826 * mad
            if not math.isfinite(scale):
                _note(f"detect_point_outliers: residual scale not finite on table {t.name!r} "
                      f"(extreme values); no outlier claims made for this series")
                continue
            if scale == 0:
                continue  # constant series already handled by the near-constant check above
            zs = [(abs(r - rmed) / scale, i) for i, r in enumerate(resid)]
            outliers = [(z, i) for z, i in zs if z > z_thresh]
            # On a strong smooth trend, drop outliers that are the FIRST/LAST point (endpoints
            # of an accelerating curve are expected, not anomalous — e.g. latest-year CO2).
            if is_trend:
                outliers = [(z, i) for z, i in outliers if 0 < i < len(pts) - 1]
            if 1 <= len(outliers) <= 2:  # a genuine minority
                for z, i in outliers:
                    lv = t.levels(ax_name)[i] if i < len(t.levels(ax_name)) else pts[i][0]
                    flags.append(Flag(
                        type="point_outlier", table=t.name, axis=ax_name, coords=fixed,
                        detail={"at": pts[i][0], "value": pts[i][1], "z": round(z, 1),
                                "peers_median": round(median(ys), 3)},
                        strength=z, support=1.0,
                        suggestion=f"Single {t.metric_name} value {pts[i][1]:g} at {ax_name}={pts[i][0]:g} "
                                   f"is far from the rest ({z:.0f} robust-SDs) — lone outlier — you may want to investigate.",
                    ))

    # ---- categorical mode: an ablation-style table (one metric value per category) ----
    # A results table like (setting -> accuracy) has an UNORDERED categorical axis, so the
    # numeric modes above never run. But a lone bad value among the categories (e.g. one
    # ablation row at 0.30 while the rest are ~0.90) is exactly a 'one against the majority'
    # outlier. Check each unordered-categorical axis that carries a single value per level.
    for ax_name, ax in t.axes.items():
        if ax.kind != "unordered_cat":
            continue
        others = [a for a in t.axes if a != ax_name]
        from itertools import product as _p
        level_lists = [t.levels(a) for a in others]
        for combo in (_p(*level_lists) if level_lists else [()]):
            fixed = dict(zip(others, combo))
            levels = t.levels(ax_name)
            pairs = [(lv, t.value_at(**{ax_name: lv}, **fixed)) for lv in levels]
            pairs = [(lv, v) for lv, v in pairs if is_num(v)]
            if len(pairs) < min_points:
                continue
            ys = [v for _, v in pairs]
            # If the column spans many orders of magnitude (dataset sizes, counts), decide
            # outlier status in log space so naturally decade-spanning columns are not flagged.
            ys_eval, is_log = _logspace_if_wide(ys)
            data_range = max(ys_eval) - min(ys_eval)
            if data_range == 0:
                continue
            srt = sorted(ys_eval)
            # the "background" cluster = the middle, trimming up to one extreme from EACH end
            # (the outlier may be the smallest OR the largest value, so trim both sides).
            trim = 1 if len(srt) >= 5 else 0
            core = srt[trim:len(srt) - trim] if trim else srt
            core_lo, core_hi = min(core), max(core)
            core_center = median(core)
            core_spread = core_hi - core_lo
            thresh = max(6 * core_spread, 0.4 * data_range)
            outside = [i for i, ev in enumerate(ys_eval)
                       if abs(ev - core_center) > thresh and (ev < core_lo or ev > core_hi)]
            if 1 <= len(outside) <= 2:
                for i in outside:
                    lv, v = pairs[i]
                    flags.append(Flag(
                        type="point_outlier", table=t.name, axis=ax_name, coords={**fixed, ax_name: lv},
                        detail={"at": lv, "value": v, "mode": "categorical",
                                "log_scale": is_log},
                        strength=8.0, support=1.0,
                        suggestion=f"Single {t.metric_name} value {v:g} at {ax_name}='{lv}' "
                                   f"stands out from the rest — you may want to investigate.",
                    ))

    # ---- whole-table pass: a lone GROSS outlier in a table whose slices are each too small
    # for the per-slice passes above. A table like (3 settings x 2 methods) has only 3 points
    # per series, below min_points, so an obvious outlier (e.g. 443 among values near 60-90)
    # is missed. Pool EVERY metric value in the table and flag a single value that stands out
    # outside the rest. The threshold is deliberately high (gross outliers only) so this does
    # not add false positives on normal tables. Skipped if an outlier was already flagged.
    if not any(f.type == "point_outlier" for f in flags):
        allvals = [(r, r.get("value")) for r in t.rows
                   if isinstance(r.get("value"), (int, float))]
        ys = [v for _, v in allvals]
        # MONOTONIC GUARD: if the table is a single ordered series and y moves monotonically
        # along that axis, a lone "gross" value is the end of a monotonic climb/fall, not an
        # anomaly. Skip the whole-table outlier pass and let the trend detector describe it.
        _skip_mono = False
        num_axes = [a for a, ax in t.axes.items() if ax.kind in ("numeric", "ordered_cat")]
        if len(num_axes) == 1 and len(ys) >= 5:
            ax0 = num_axes[0]
            ser = [(r.get(ax0), v) for r, v in allvals if is_num(r.get(ax0))]
            if len(ser) >= 5:
                ser.sort(key=lambda p: float(p[0]))
                sy = [v for _, v in ser]
                rho = _spearman([float(x) for x, _ in ser], sy)
                if (rho is not None and abs(rho) >= 0.9
                        and _monotonic_direction(sy) in ("increasing", "decreasing",
                                                          "non_decreasing", "non_increasing")):
                    _skip_mono = True
        if _skip_mono:
            ys = []  # disable the pass for this monotonic table
        if len(ys) >= 5:
            ys_eval, is_log = _logspace_if_wide(ys)
            srt = sorted(ys_eval)
            core = srt[1:-1] if len(srt) >= 5 else srt
            core_center = median(core)
            core_mad = median([abs(c - core_center) for c in core]) or 0.0
            scale = 1.4826 * core_mad
            data_range = (max(ys_eval) - min(ys_eval)) or 1.0
            # gross = far beyond the core by robust-SDs AND a big fraction of the whole range
            outside = []
            for i, ev in enumerate(ys_eval):
                far_sd = scale > 0 and abs(ev - core_center) / scale > whole_sd
                far_rng = abs(ev - core_center) > whole_range * data_range
                if far_sd and far_rng:
                    outside.append(i)
            if len(outside) == 1:
                r, v = allvals[outside[0]]
                coords = {k: val for k, val in r.items() if k != "value"}
                col_scale = _column_wide_scale_difference(t, allvals, ys_eval, outside[0])
                note = (" Every value in this column is on the same side, so the column may simply "
                        "be a different task or scale; check the column rather than this cell."
                        if col_scale else "")
                flags.append(Flag(
                    type="point_outlier", table=t.name, axis=None, coords=coords,
                    detail={"value": v, "mode": "whole_table", "log_scale": is_log,
                            "column_scale": col_scale},
                    strength=9.0, support=1.0,
                    suggestion=f"Single {t.metric_name} value {v:g} at {coords} stands out "
                               f"from every other value in the table — you may want to investigate."
                               + note,
                ))
    return flags


def _column_wide_scale_difference(t, allvals, ys_eval, idx):
    """True when the flagged cell is not alone: every number in its column lies beyond the same
    quartile of the whole table, so the column is a different task or scale (a GLUE table puts
    CoLA at 63-68 beside MNLI at 88-90). Needs a wide table (3+ columns, 3+ rows). A cell whose
    ROW is low across the table is not covered, so a system that is low everywhere stays flagged."""
    col_axis = t.entity_axis
    if col_axis not in t.axes:
        return False
    row_axes = [a for a in t.axes if a != col_axis]
    if len(row_axes) != 1 or len(t.levels(col_axis)) < 3 or len(t.levels(row_axes[0])) < 3:
        return False
    r0 = allvals[idx][0]
    col = [i for i, (r, _) in enumerate(allvals) if r.get(col_axis) == r0.get(col_axis)]
    if len(col) < 3:
        return False
    srt = sorted(ys_eval)
    q1 = srt[len(srt) // 4]
    q3 = srt[(3 * len(srt)) // 4]
    if ys_eval[idx] < q1:
        return all(ys_eval[i] < q1 for i in col)
    if ys_eval[idx] > q3:
        return all(ys_eval[i] > q3 for i in col)
    return False


ALL_DETECTORS.append(detect_point_outliers)


# ---------------------------------------------------------------- T8
def detect_trends(t: TidyTable, r2_min=0.5, min_points=6, index_axes=None, expect_flat=None):
    """Flag a statistically significant MONOTONIC TREND along an ordered axis.

    Motivation (1970 draft lottery): the monthly mean draft rank steadily DECLINES across
    the year, when a fair lottery should be flat/random. No single jump or level-shift
    captures 'the whole series slopes when it shouldn't.'

    IMPORTANT honesty point: a strong trend is only an *anomaly* if the axis is EXPECTED to
    be flat/random. For a genuine input->output relationship (Anscombe x->y) or a naturally
    trending series (CO2 over time), a trend is normal, not a problem. The tool cannot know
    which is which, so by default a trend is a LOW-confidence *candidate* worded 'if X should
    be flat/random, investigate.' If the caller marks an axis in `expect_flat`, a strong trend
    there becomes a real HIGH/MEDIUM finding.
    """
    from statistics import pstdev
    index_axes = set(index_axes or [])   # trends ARE allowed on index axes
    expect_flat = set(expect_flat or [])
    flags = []
    for ax_name, ax in t.axes.items():
        if ax.kind not in ("numeric", "ordered_cat"):
            continue
        levels = ax.sorted_levels(t.levels(ax_name))
        if len(levels) < min_points:
            continue
        others = [a for a in t.axes if a != ax_name]
        from itertools import product as _p
        level_lists = [t.levels(a) for a in others]
        for combo in (_p(*level_lists) if level_lists else [()]):
            fixed = dict(zip(others, combo))
            # position along the ordered axis: numeric value, else rank in the order
            pts = []
            for i, lv in enumerate(levels):
                v = t.value_at(**{ax_name: lv}, **fixed)
                if is_num(v):
                    x = float(_x(lv)) if ax.kind == "numeric" else float(i)
                    pts.append((x, v, lv))
            if len(pts) < min_points:
                continue
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            slope, intercept, resid_sd = _lin_fit(xs, ys)
            var = _sq(_safe_pstdev(ys)) if len(ys) > 1 else 0.0
            if var == 0:
                continue
            if not (math.isfinite(var) and math.isfinite(_sq(resid_sd))):
                _note(f"detect_trends: fit not determinable on table {t.name!r} "
                      f"(extreme values); no trend claims made for this series")
                r2 = 0.0
            else:
                r2 = max(0.0, 1.0 - _sq(resid_sd) / var)
            total_change = slope * (xs[-1] - xs[0])
            rng = max(ys) - min(ys) or 1.0
            # Linear strength (Pearson) and monotonic association (Spearman) are DIFFERENT
            # questions. A relationship can be perfectly monotonic yet poorly linear
            # (e.g. y rises every step but one huge last value makes Pearson low while
            # Spearman stays 1.0). Report both, and the plain direction of the monotonic step
            # pattern (ties -> non-decreasing/non-increasing).
            pearson = _pearson(xs, ys)
            spearman = _spearman(xs, ys)
            # Non-parametric bootstrap confidence intervals for the correlations, so the caption
            # can report not just the point estimate but how uncertain it is on this many points.
            pearson_ci = _bootstrap_corr_ci(xs, ys, _pearson)
            spearman_ci = _bootstrap_corr_ci(xs, ys, _spearman)
            mono = _monotonic_direction(ys)
            is_monotonic = mono in ("increasing", "decreasing", "non_decreasing", "non_increasing")
            strong_linear = r2 >= r2_min and abs(total_change) > 0.5 * rng
            # Emit a relationship pattern when the series is either a strong linear trend OR a
            # clear monotonic relationship (|Spearman| high) that spans a real part of the range.
            strong_monotonic = (is_monotonic and spearman is not None
                                and abs(spearman) >= 0.9 and abs(ys[-1] - ys[0]) > 0.5 * rng)
            if strong_linear or strong_monotonic:
                direction = "declines" if (slope < 0 or mono in ("decreasing", "non_increasing")) else "rises"
                is_expected_flat = ax_name in expect_flat
                # DESCRIPTION vs JUDGMENT: a relationship is just a description. It becomes an
                # anomaly (an investigation prompt) ONLY when the axis was declared flat/random.
                supp = 1.0 if is_expected_flat else 0.3
                well_linear = pearson is not None and abs(pearson) >= 0.95
                flags.append(Flag(
                    type="trend", table=t.name, axis=ax_name, coords=fixed,
                    detail={"slope": round(slope, 3), "r2": round(r2, 3),
                            "pearson": None if pearson is None else round(pearson, 3),
                            "spearman": None if spearman is None else round(spearman, 3),
                            "pearson_ci": pearson_ci, "spearman_ci": spearman_ci,
                            "monotonic": mono, "well_fit_by_line": bool(well_linear),
                            "from": pts[0][2], "to": pts[-1][2],
                            "start_value": round(ys[0], 2), "end_value": round(ys[-1], 2),
                            "expected_flat": is_expected_flat},
                    strength=r2,
                    support=supp,
                    suggestion=_relationship_suggestion(
                        t.metric_name, ax_name, direction, ys, pearson, spearman,
                        well_linear, is_expected_flat, pearson_ci, spearman_ci),
                ))
    return flags


def _relationship_suggestion(metric, ax_name, direction, ys, pearson, spearman,
                             well_linear, is_expected_flat, pearson_ci=None, spearman_ci=None):
    """Describe the relationship first; only append an investigation prompt (with a reason)
    when the axis was expected to be flat. Keeps description separate from judgment. When a
    bootstrap confidence interval is available for the reported correlation, it is shown so the
    reader sees how uncertain the estimate is on this many points."""
    def _ci(ci):
        return f", 95% CI [{ci[0]:.2f}, {ci[1]:.2f}]" if ci else ""
    verb = "increases" if direction == "rises" else "decreases"
    desc = f"{metric} {verb} as {ax_name} increases"
    if pearson is not None:
        if well_linear:
            desc += f" (roughly linear, Pearson r={pearson:.2f}{_ci(pearson_ci)})"
        elif spearman is not None:
            desc += (f" (monotonic, Spearman rho={spearman:.2f}{_ci(spearman_ci)}; "
                     f"not well described by a straight line, Pearson r={pearson:.2f}{_ci(pearson_ci)})")
    desc += f"; {metric} goes from {ys[0]:.0f} to {ys[-1]:.0f}."
    if is_expected_flat:
        desc += f" {ax_name} was expected to be flat or random, so you may want to investigate."
    return desc


ALL_DETECTORS.append(detect_trends)

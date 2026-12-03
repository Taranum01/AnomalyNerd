"""Checks that recompute a number from others in the same table, or test it against a hard bound.

Unlike the pattern detectors, these do not ask whether a value looks unusual. They ask whether
it agrees with something the table itself states:

- a Total row or column of counts must equal the sum of what it totals;
- an Average or Mean row or column must equal the mean of what it averages;
- an estimate must lie inside its own printed interval;
- a proportion, probability or p-value must lie in [0, 1] (or [0, 100] when printed as a percent).

Each comparison allows for the rounding of every printed number, so a total that is off by less
than the rounding of its inputs is accepted. Totals and averages are only flagged where the same
rule holds elsewhere in the table: a table whose Average column uses another convention (weights,
a subset of columns) fails the rule in most rows and is left alone. A flag here means two printed
numbers cannot both be right.
"""
import re

from .ingest import _parse_number
from .model import MISSING, Flag

_TOTAL = re.compile(r"^\s*(?:grand\s+)?(?:total|sum)\s*[:.]?\s*$", re.I)
_MEAN = re.compile(r"^\s*(?:avg|average|mean)\s*[:.]?\s*$", re.I)
_BOUNDED = re.compile(r"\b(?:p[- ]?values?|p[- ]?val|accuracy|acc|precision|recall|f1|f-1|auc|auroc|probability|prob)\b", re.I)
_CHANGE = re.compile(r"\u0394|\\delta|delta|diff|change|gain|improv|drop|\bvs\b", re.I)
_INTERVAL = re.compile(r"^\s*([+-]?\d*\.?\d+)\s*[\[(]\s*([+-]?\d*\.?\d+)\s*(?:,|;|\u2013|--|to)\s*([+-]?\d*\.?\d+)\s*[\])]\s*$")


def _decimals(raw):
    m = re.search(r"\.(\d+)", raw or "")
    return len(m.group(1)) if m else 0


def _cell(raw):
    v = _parse_number(raw) if isinstance(raw, str) else MISSING
    if v is MISSING or v is None:
        return None
    return float(v), _decimals(raw), raw.strip()


def _is_blank(raw):
    from .ingest import _MISSING_TOKENS
    return (raw or "").strip().lower() in _MISSING_TOKENS


def _half(d):
    return 0.5 * 10.0 ** (-d)


def _label(row):
    for c in row:
        if isinstance(c, str) and c.strip() and _cell(c) is None:
            return c.strip()
    return ""


def _flag(table, kind, coords, detail, text):
    return Flag(type="arithmetic", table=getattr(table, "name", "") or "", axis=None,
                coords=coords, detail={"kind": kind, **detail}, strength=1.0, support=1.0,
                suggestion=text)


def _sum_or_mean(kind, target, parts):
    """Compare a printed total/mean with the one recomputed from its printed parts."""
    vals = [p[0] for p in parts]
    got = sum(vals) if kind == "total" else sum(vals) / len(vals)
    if kind == "total":
        # totals are only checked on counts, which are exact
        return abs(target[0] - got) < 1e-9 * max(1.0, abs(got)), got
    slack = sum(_half(p[1]) for p in parts) / len(parts) + _half(target[1]) + 1e-9 * max(1.0, abs(got))
    return abs(target[0] - got) <= slack, got


def _row_rules(table, header, rows):
    """Total/Average ROWS checked down each column; Total/Average COLUMNS checked across each row."""
    checks = []   # (consistent, flag-or-None, rule)
    # rows labelled Total/Average: the rows above them since the previous such row
    start = 0
    for i, row in enumerate(rows):
        lab = _label(row)
        kind = "total" if _TOTAL.match(lab) else "mean" if _MEAN.match(lab) else None
        if not kind:
            continue
        block = rows[start:i]
        start = i + 1
        if len(block) < 2:
            continue
        for j in range(len(header)):
            if j >= len(row):
                continue
            target = _cell(row[j])
            raws = [r[j] if j < len(r) else "" for r in block]
            # a blank or a dash ("---") adds nothing; any other text means the column is not summable
            if any(_cell(x) is None and not _is_blank(x) for x in raws):
                continue
            parts = [_cell(x) for x in raws if _cell(x) is not None]
            if target is None or len(parts) < 2:
                continue
            if kind == "total" and not all(float(p[0]).is_integer() and p[0] >= 0 for p in parts + [target]):
                continue
            ok, got = _sum_or_mean(kind, target, parts)
            f = None if ok else _flag(
                table, f"{kind}_row", {"row": lab, "column": header[j]},
                {"printed": target[2], "recomputed": round(got, 6)},
                f"{lab} of {header[j]} is printed as {target[2]}, but the {len(parts)} rows above "
                f"{'add up to' if kind == 'total' else 'average'} {got:.{max(target[1], 0)}f}; one of these numbers is wrong.")
            checks.append((ok, f, ("row", kind, i)))
    # columns headed Total/Average: the other numeric cells of each row
    for j, h in enumerate(header):
        hk = "total" if _TOTAL.match(h or "") else "mean" if _MEAN.match(h or "") else None
        if not hk:
            continue
        for i, row in enumerate(rows):
            if j >= len(row):
                continue
            target = _cell(row[j])
            parts = [_cell(c) for k, c in enumerate(row) if k != j]
            parts = [p for p in parts if p is not None]
            if target is None or len(parts) < 2:
                continue
            if hk == "total" and not all(float(p[0]).is_integer() and p[0] >= 0 for p in parts + [target]):
                continue
            ok, got = _sum_or_mean(hk, target, parts)
            lab = _label(row)
            f = None if ok else _flag(
                table, f"{hk}_column", {"row": lab, "column": h},
                {"printed": target[2], "recomputed": round(got, 6)},
                f"{h} for {lab} is printed as {target[2]}, but the other {len(parts)} numbers in the row "
                f"{'add up to' if hk == 'total' else 'average'} {got:.{max(target[1], 0)}f}; one of these numbers is wrong.")
            checks.append((ok, f, ("col", hk, j)))
    flags = []
    by_rule = {}
    for ok, f, rule in checks:
        by_rule.setdefault((rule[0], rule[1]), []).append((ok, f))
    for res in by_rule.values():
        good = sum(1 for ok, _ in res if ok)
        bad = [f for ok, f in res if not ok]
        # the rule must hold somewhere else in the table and fail in at most a third of the places
        if bad and good >= 1 and len(bad) <= max(1, len(res) // 3):
            flags += bad
    return flags


def _bounds(table, header, rows):
    flags = []
    for j, h in enumerate(header):
        if not h or not _BOUNDED.search(h) or _CHANGE.search(h):
            continue
        cells = [(_label(r), _cell(r[j])) for r in rows if j < len(r)]
        cells = [(lab, c) for lab, c in cells if c is not None]
        if len(cells) < 4:
            continue
        vals = [c[0] for _, c in cells]
        inside01 = sum(1 for v in vals if 0 <= v <= 1)
        inside100 = sum(1 for v in vals if 0 <= v <= 100)
        percent = "%" in h or sum(1 for v in vals if v > 1) > len(vals) / 2
        lo, hi = (0.0, 100.0) if percent else (0.0, 1.0)
        if (inside100 if percent else inside01) < len(vals) - 1:
            continue   # not one stray value: the column is on some other scale
        for lab, c in cells:
            if not lo <= c[0] <= hi:
                flags.append(_flag(table, "out_of_bounds", {"row": lab, "column": h},
                                   {"printed": c[2], "bounds": [lo, hi]},
                                   f"{h} for {lab} is {c[2]}, outside [{lo:g}, {hi:g}], which every other value "
                                   f"in the column respects; this value cannot be right as printed."))
    return flags


def _intervals(table, header, rows):
    flags = []
    for r in rows:
        for j, raw in enumerate(r):
            m = _INTERVAL.match(raw) if isinstance(raw, str) else None
            if not m:
                continue
            x, a, b = (float(g) for g in m.groups())
            lo, hi = min(a, b), max(a, b)
            if not lo <= x <= hi:
                col = header[j] if j < len(header) else f"col{j}"
                flags.append(_flag(table, "estimate_outside_interval", {"row": _label(r), "column": col},
                                   {"printed": raw.strip()},
                                   f"{col} for {_label(r)} is {raw.strip()}: the estimate lies outside its own interval."))
    return flags


def arithmetic_checks(table):
    """Run every recomputation check on one extracted table (header + rows of strings)."""
    header = [h if isinstance(h, str) else "" for h in (table.header or [])]
    rows = [[c if isinstance(c, str) else "" for c in r] for r in (table.rows or [])]
    if not header or len(rows) < 2:
        return []
    return _row_rules(table, header, rows) + _bounds(table, header, rows) + _intervals(table, header, rows)

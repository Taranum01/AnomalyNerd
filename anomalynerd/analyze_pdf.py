"""End-to-end PDF analysis for AnomalyNerd.

Ties the pieces together:
    1. parse_pdf()        -> tables (with extraction status) + reported-stat strings
    2. analyze()          -> the 8 scientific-pattern detectors on each usable table
    3. statcheck/grim/digit_tests -> statistical + digit checks
    4. a report that leads with WHAT WAS CHECKED and, crucially, WHAT COULD NOT BE CHECKED.

Design principle: say what you don't know. The report always contains a
"Could not check" section listing every skipped table (with the reason) and every test
that was not applicable (with the reason). A clean PDF with no findings still produces a
report that explains exactly what was and was not examined.
"""
from __future__ import annotations
from dataclasses import dataclass, field

from .pdf_ingest import parse_pdf
from .analyze import analyze, is_pathological, score, PRIORITY_NOTE
from .stat_tests import statcheck, grim, grimmer, digit_tests
from .cross_table import find_cross_table_inconsistencies


@dataclass
class PdfAnalysis:
    """Everything found in one article: parsed tables, flags per table, statistical findings, and what could not be checked."""
    path: str
    parse: object                      # PdfParse or LatexParse
    table_flags: dict = field(default_factory=dict)   # (page,idx) -> list[Flag]
    stat_findings: list = field(default_factory=list) # list[StatFinding]
    could_not_check: list = field(default_factory=list)
    non_table_count: int = 0           # clear metadata/prose blocks omitted from that list
    detector_runs: dict = field(default_factory=dict)
    source_kind: str = "pdf"           # "pdf" | "latex" | "docx" | "xlsx"
    cross_table_flags: list = field(default_factory=list)
    takeaways: dict = field(default_factory=dict)   # (page, idx) -> list of sentences


_UNIT = {"docx": "table", "xlsx": "sheet", "html": "table"}   # what a "page" number means per format
_LABEL = {"latex": "LaTeX source", "docx": "Word document", "xlsx": "Excel workbook", "html": "HTML document"}


import re as _re

_PARAM_COUNT = _re.compile(r"^\s*\d[\d.,]*\s*[MB]\s*$")


_UNIT_CELL = _re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKMGTB])\s*$")


def _unit_mismatches(table, min_cells=5):
    """Flag a likely unit typo: in a column where every value carries the same unit suffix
    (e.g. M) except one (e.g. G), and that one's number lies inside the range of the others,
    the odd unit is probably a typo (79.8G among 1.9M to 154.7M). A column that mixes units
    because the values really span them (125M to 175B) is not flagged: there the odd values
    fall outside the others' range."""
    from .model import Flag
    flags = []
    header = list(table.header or [])
    rows = table.rows or []
    for j, col in enumerate(header):
        cells = []
        for r in rows:
            m = _UNIT_CELL.match(r[j]) if j < len(r) and isinstance(r[j], str) else None
            if m:
                cells.append((r, r[j].strip(), float(m.group(1)), m.group(2)))
        if len(cells) < min_cells:
            continue
        units = {}
        for c in cells:
            units.setdefault(c[3], []).append(c)
        if len(units) != 2:
            continue
        (u_main, main), (u_odd, odd) = sorted(units.items(), key=lambda kv: -len(kv[1]))
        if len(odd) != 1 or len(main) < min_cells - 1:
            continue
        r, raw, num, _ = odd[0]
        lo, hi = min(c[2] for c in main), max(c[2] for c in main)
        if not lo <= num <= hi:
            continue
        label = next((c for c in r if isinstance(c, str) and c.strip() and not _UNIT_CELL.match(c)), "")
        flags.append(Flag(
            type="unit_mismatch", table=getattr(table, "name", "") or "", axis=col,
            coords={"row": label, "column": col},
            detail={"value": raw, "unit": u_odd, "column_unit": u_main, "range": [lo, hi]},
            strength=1.0, support=1.0,
            suggestion=(f"{col} is '{raw}' for {label}, but every other value in the column is in "
                        f"{u_main} ({lo:g}{u_main} to {hi:g}{u_main}); check the unit."),
        ))
    return flags


_RAW_NUMBER = _re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*[%*]?\s*$")


def _copied_rows_raw(table, min_cells=3, min_distinct=3, min_bits=6.0):
    """Look for two named rows that share several identical numbers, in the table as it was read
    (cells as text). This catches a copied row in a table whose tidy form was too tangled for
    the pattern detectors, for example one with a header spread over several lines. The test is
    the one in detectors.detect_copied_rows: each shared number counts for the powers of ten that
    separate it from a coincidence, given the spread of its column and its printed decimals."""
    import math
    from .model import Flag
    from .detectors import _coincidence_bits
    rows = [list(r) for r in (table.rows or [])]
    if len(rows) < 2 or len(rows) > 400:
        return []
    named = {}
    for i, r in enumerate(rows):
        label = str(r[0]).strip() if r else ""
        if label and label not in ("-", "--"):
            named.setdefault(label, []).append(i)
    keep = [v[0] for v in named.values() if len(v) == 1]
    width = max((len(r) for r in rows), default=0)
    num = {}
    for i in keep:
        for j in range(1, width):
            if j < len(rows[i]):
                m = _RAW_NUMBER.match(str(rows[i][j]))
                if m:
                    num[(i, j)] = m.group(1)
    col_vals = {}
    for (i, j), txt in num.items():
        col_vals.setdefault(j, []).append(float(txt))
    flags = []
    for x in range(len(keep)):
        for y in range(x + 1, len(keep)):
            a, b = keep[x], keep[y]
            both = [j for j in range(1, width) if (a, j) in num and (b, j) in num]
            same = [j for j in both if float(num[(a, j)]) == float(num[(b, j)])]
            if len(same) < min_cells or len(same) < 0.6 * len(both):
                continue
            vals = [float(num[(a, j)]) for j in same]
            if len(set(vals)) < min_distinct:
                continue
            bits = 0.0
            for j in same:
                txt = num[(a, j)]
                dec = len(txt.split(".")[1]) if "." in txt else 0
                spread = max(col_vals[j]) - min(col_vals[j]) if len(col_vals[j]) >= 2 else 0.0
                bits += _coincidence_bits(col_vals[j], float(txt), spread, dec)
            if bits < min_bits:
                continue
            la, lb = str(rows[a][0]).strip(), str(rows[b][0]).strip()
            flags.append(Flag(
                type="duplicate", table=f"table {getattr(table, 'index_on_page', 0)}", axis="row", coords={"row": lb},
                detail={"kind": "row_copy", "copied_from": la, "target": lb, "values": vals,
                        "of_cells": len(both), "bits": round(bits, 1)},
                strength=float(len(same)), support=len(same) / len(both),
                suggestion=f"{lb} repeats {len(same)} of {len(both)} numbers of {la} exactly "
                           f"({', '.join(f'{v:g}' for v in vals[:6])}) \u2014 check for copy/paste.",
            ))
    return flags


def _replicate_copies(table, min_cells=3, min_distinct=3, min_bits=6.0, max_rows=20000):
    """Look for replicate rows that repeat each other's measurements.

    Replicates are rows whose text cells are all the same (same species and treatment, say)
    and that carry no replicate number. Such rows are skipped by the named-row check, because
    their label is not unique. Some columns repeat within a group by design, such as a value
    measured once per subject and written on each of its rows; a column is treated that way
    when it is equal in at least half of all replicate pairs of the table, and is left out.
    A pair is flagged when it shares at least `min_cells` of the remaining numbers, at least
    60% of those both rows have, `min_distinct` different values, and `min_bits` powers of ten
    of evidence against a coincidence, weighed as in detect_copied_rows; a value that a tenth
    of its column holds (a floor, a cap, a default) adds no evidence."""
    from collections import defaultdict
    from .model import Flag
    from .detectors import _coincidence_bits
    rows = [[str(c) for c in r] for r in (table.rows or [])]
    if len(rows) < 2 or len(rows) > max_rows:
        return []
    width = max(len(r) for r in rows)
    num = {}
    for i, r in enumerate(rows):
        for j, c in enumerate(r):
            m = _RAW_NUMBER.match(c)
            if m:
                num[(i, j)] = m.group(1)
    groups = defaultdict(list)
    for i, r in enumerate(rows):
        label = tuple(c.strip() for j, c in enumerate(r) if (i, j) not in num)
        if any(label):
            groups[label].append(i)
    pairs = [(a, b) for g in groups.values() if 2 <= len(g) <= 50
             for x, a in enumerate(g) for b in g[x + 1:]]
    if not pairs:
        return []
    by_design = set()
    for j in range(width):
        both = [(a, b) for a, b in pairs if (a, j) in num and (b, j) in num]
        if both and sum(1 for a, b in both if float(num[(a, j)]) == float(num[(b, j)])) >= 0.5 * len(both):
            by_design.add(j)
    col_vals = defaultdict(list)
    for (i, j), txt in num.items():
        col_vals[j].append(float(txt))
    flags = []
    for a, b in pairs:
        both = [j for j in range(width) if j not in by_design and (a, j) in num and (b, j) in num]
        same = [j for j in both if float(num[(a, j)]) == float(num[(b, j)])]
        if len(same) < min_cells or len(same) < 0.6 * len(both):
            continue
        vals = [float(num[(a, j)]) for j in same]
        if len(set(vals)) < min_distinct:
            continue
        bits = 0.0
        for j in same:
            txt = num[(a, j)]
            v = float(txt)
            # a value a tenth of the column holds is a floor, a cap or a default (a trial stopped
            # at 600 s, a count of zero); rows that share it are not evidence of a copy
            others = sum(1 for w in col_vals[j] if w == v) - 2   # not counting the pair itself
            if len(col_vals[j]) > 2 and others >= 0.1 * (len(col_vals[j]) - 2):
                continue
            dec = len(txt.split(".")[1]) if "." in txt else 0
            spread = max(col_vals[j]) - min(col_vals[j]) if len(col_vals[j]) >= 2 else 0.0
            bits += _coincidence_bits(col_vals[j], v, spread, dec)
        if bits < min_bits:
            continue
        lab = " / ".join(c for c in next(k for k, g in groups.items() if a in g) if c)
        flags.append(Flag(
            type="duplicate", table=f"table {getattr(table, 'index_on_page', 0)}", axis="row",
            coords={"row": f"{lab} (rows {a + 1} and {b + 1})"},
            detail={"kind": "row_copy", "copied_from": f"row {a + 1}", "target": f"row {b + 1}",
                    "values": vals, "of_cells": len(both), "bits": round(bits, 1)},
            strength=float(len(same)), support=len(same) / len(both),
            suggestion=f"rows {a + 1} and {b + 1} ({lab}) repeat {len(same)} of {len(both)} measurements "
                       f"exactly ({', '.join(f'{v:g}' for v in vals[:6])}) \u2014 check for copy/paste.",
        ))
    return flags


def _copied_columns(table, min_rows=20, min_distinct=10):
    """Flag two columns whose numbers are identical on every row where both have one.

    Counts or design columns can repeat each other; to count, both columns must hold at least
    `min_rows` shared numbers with at least `min_distinct` different values, and neither may be
    a running index (a constant step from row to row). The comparison is exact and runs in time
    linear in the table, so it also covers tables too long for the row-by-row checks."""
    from collections import defaultdict
    from .model import Flag
    rows = [[str(c) for c in r] for r in (table.rows or [])]
    header = list(table.header or [])
    if len(rows) < min_rows:
        return []
    width = max(len(r) for r in rows)
    cols = {}
    for j in range(width):
        vals = {}
        for i, r in enumerate(rows):
            if j < len(r):
                m = _RAW_NUMBER.match(r[j])
                if m:
                    vals[i] = float(m.group(1))
        if len(vals) >= min_rows and len(set(vals.values())) >= min_distinct:
            seq = [vals[i] for i in sorted(vals)]
            steps = {round(b - a, 9) for a, b in zip(seq, seq[1:])}
            if len(steps) > 1:
                cols[j] = vals
    sig = defaultdict(list)
    for j, vals in cols.items():
        sig[tuple(sorted(vals.items()))[:min_rows]].append(j)
    flags = []
    names = lambda j: (header[j] if j < len(header) and str(header[j]).strip() else f"column {j + 1}")
    for cand in sig.values():
        for x in range(len(cand)):
            for y in range(x + 1, len(cand)):
                a, b = cand[x], cand[y]
                shared = set(cols[a]) & set(cols[b])
                if len(shared) >= min_rows and all(cols[a][i] == cols[b][i] for i in shared):
                    flags.append(Flag(
                        type="duplicate", table=f"table {getattr(table, 'index_on_page', 0)}", axis="column",
                        coords={"column": names(b)},
                        detail={"kind": "column_copy", "copied_from": names(a), "target": names(b),
                                "rows": len(shared)},
                        strength=float(len(shared)), support=1.0,
                        suggestion=f"{names(b)} repeats {names(a)} exactly on all {len(shared)} rows "
                                   f"\u2014 check for copy/paste.",
                    ))
    return flags


_GENE_LIKE = _re.compile(r"^[A-Za-z][A-Za-z0-9._-]{1,14}(?:\s*[/;,|]\s*[A-Za-z][A-Za-z0-9._-]{1,14})*$")
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_AS_DATE = _re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}(?: 00:00:00)?|\d{1,2}[- ](?:%s)[a-z]*|(?:%s)[a-z]*[- ]\d{1,2}(?:[- ]\d{2,4})?)$" % (_MONTHS, _MONTHS),
    _re.I)
_AS_SERIAL = _re.compile(r"^\d{5}$")
_AS_FLOAT = _re.compile(r"^\d\.\d+E\+\d+$", _re.I)


def _gene_name_conversions(table, min_cells=20, min_gene_share=0.9, max_bad_share=0.1):
    """Flag a spreadsheet's conversion of gene symbols into dates or numbers.

    Spreadsheets read SEPT2 as 2 September, MARCH1 as 1 March, DEC1 as 1 December, and
    2310009E13 as a floating-point number, and a file saved afterwards holds the converted
    value. In a column of gene symbols, a cell that is a date (or a month-and-day text such as
    1-Mar or Sep-02), a five-digit serial number that is a date from 1995 to 2030, or a number in scientific
    notation is such a conversion. A column counts as a gene column when at least `min_cells` cells are filled and
    at least 90% of the cells that are not converted look like symbols (a letter first, letters
    and digits after, at most 15 characters, and not a date), or lists of symbols joined by /, ;
    or a comma (GNAS/GNASAS); at most 10% of its cells may be
    converted, otherwise the column is a column of dates by design."""
    from .model import Flag
    rows = [[str(c) for c in r] for r in (table.rows or [])]
    header = list(table.header or [])
    flags = []
    if len(rows) < min_cells:
        return flags
    width = max(len(r) for r in rows)
    for j in range(width):
        cells = [(i, r[j].strip()) for i, r in enumerate(rows) if j < len(r) and r[j].strip()]
        if len(cells) < min_cells:
            continue
        # a serial number counts only if it is a date between 1995 and 2030 (serials 34700 to
        # 47500), the years in which the gene lists were typed; other five-digit numbers are IDs
        bad = [(i, c) for i, c in cells if _AS_DATE.match(c) or _AS_FLOAT.match(c)
               or (_AS_SERIAL.match(c) and 34700 <= int(c) <= 47500)]
        good = [(i, c) for i, c in cells if (i, c) not in bad]
        if not bad or len(bad) > max_bad_share * len(cells):
            continue
        symbols = [c for _, c in good if _GENE_LIKE.match(c) and not _AS_DATE.match(c) and any(ch.isalpha() for ch in c)]
        if len(good) == 0 or len(symbols) < min_gene_share * len(good):
            continue
        name = header[j] if j < len(header) and str(header[j]).strip() else f"column {j + 1}"
        for i, c in bad:
            flags.append(Flag(
                type="gene_name_conversion", table=f"table {getattr(table, 'index_on_page', 0)}", axis="column",
                coords={"column": name, "row": i + 1},
                detail={"value": c, "column_symbols": len(symbols), "converted": len(bad)},
                strength=1.0, support=1.0,
                suggestion=f"{name} row {i + 1} is '{c}' in a column of gene symbols; a spreadsheet may have "
                           f"turned a gene name (SEPT, MARCH, DEC and similar) into a date or number.",
            ))
    return flags


def _sentinel_codes(table, min_values=30, min_count=5, min_share=0.005, max_share=0.35, far_sd=3.5):
    """Flag a number that stands for a missing value (0, -1, 99, 999, -999, 9999, ...).

    Datasets often write "no value" as a number. In a column of measurements it shows up as one
    value that repeats and lies far from everything else: 0 among blood pressures near 70, -200
    among sensor readings between 0 and 3000, 9999 among temperatures. A column is checked when
    at least `min_values` of its cells are numbers and at least 95% of its non-empty cells are
    numbers. Its most common value v is flagged when v is a code-like number (0, or an integer
    or decimal made of nines, with an optional minus sign, or -1), it occurs at least
    `min_count` times and in between `min_share` and `max_share` of the column (at most 5% if
    it is zero, since more zeros than that are a real class of values), and it lies
    below the smallest or above the largest of the other values and farther than `far_sd` (3.5, the cutoff of the outlier check)
    robust standard deviations (1.4826 times the median absolute deviation) from their median.
    Columns that hold counts, where zero is a real value next to its neighbours, or ordered
    indexes, are not affected, because zero lies close to the rest of such a column."""
    import statistics
    from collections import Counter
    from .model import Flag
    rows = [[str(c) for c in r] for r in (table.rows or [])]
    header = list(table.header or [])
    flags = []
    if len(rows) < min_values:
        return flags
    width = max(len(r) for r in rows)
    code_like = _re.compile(r"^(?:0|-1|-?9+(?:\.9+)?)$")
    for j in range(width):
        cells = [r[j].strip() for r in rows if j < len(r) and r[j].strip()]
        nums = []
        for c in cells:
            m = _RAW_NUMBER.match(c)
            if m:
                nums.append((c, float(m.group(1))))
        if len(nums) < min_values or len(nums) < 0.95 * len(cells):
            continue
        counts = Counter(v for _, v in nums)
        for v, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            if n < min_count:
                break
            # a zero used as a code is a small minority; a larger share is a real class of zero values
            limit = 0.05 if v == 0 else max_share
            if not code_like.match(f"{v:g}") or not (min_share <= n / len(nums) <= limit):
                continue
            others = [x for _, x in nums if x != v]
            if len(others) < min_values // 2:
                continue
            med = statistics.median(others)
            mad = statistics.median([abs(x - med) for x in others])
            if mad == 0 or not (v < min(others) or v > max(others)):
                continue
            sd = 1.4826 * mad
            if abs(v - med) < far_sd * sd:
                continue
            text = next(c for c, x in nums if x == v).lstrip("+")
            name = header[j] if j < len(header) and str(header[j]).strip() else f"column {j + 1}"
            flags.append(Flag(
                type="sentinel_code", table=f"table {getattr(table, 'index_on_page', 0)}", axis="column",
                coords={"column": name},
                detail={"value": v, "count": n, "of": len(nums), "others_median": round(med, 4)},
                strength=float(n), support=n / len(nums),
                suggestion=f"{name} holds {n} of {len(nums)} values equal to {text}, far from the other values "
                           f"(median {med:g}); a number may stand for a missing value.",
            ))
    return flags


def _has_fused_cells(table):
    """True when a cell still holds two separate numbers after repair, so rows are misaligned."""
    from .pdf_ingest import is_fused
    return any(is_fused(c) for r in (table.rows or []) for c in r)


def _is_param_count_column(tidy):
    """True when the metric column is a list of model sizes (7B, 30B, 937M): every number in
    it carries an M or B suffix and the header names parameters or is blank. The largest
    size always stands out, so outlier flags on such a column are not reported."""
    name = (tidy.metric_name or "").lower()
    leaf = name.rsplit(".", 1)[-1]
    if not ("param" in name or _re.fullmatch(r"col\d+", leaf)):
        return False
    from .model import is_num
    raws = [str(r.get("_raw", "")) for r in tidy.rows if is_num(r.get("value"))]
    return len(raws) >= 2 and all(_PARAM_COUNT.match(s) for s in raws)


def _loc(kind, page, idx):
    """Human-readable location of a table: 'page 3 (#0)' for PDFs, 'table 2' for Word,
    'sheet 1' for Excel, '#0' when there is no page (LaTeX)."""
    unit = _UNIT.get(kind)
    if unit and page:
        return f"{unit} {page}"
    return f"page {page} (#{idx})" if page else f"table #{idx}"


def analyze_pdf(path: str, expect_flat=None, fused_recovery=None) -> PdfAnalysis:
    """Parse a PDF and analyze its tables and reported statistics."""
    parse = parse_pdf(path, fused_recovery=fused_recovery)
    return _analyze_parse(path, parse, expect_flat, source_kind="pdf")


def validate_detector_seconds(detector_seconds) -> float:
    """Return detector_seconds as a float, or raise ValueError if it is not a usable limit.

    run_bounded enforces the same (0, 300] range, but per metric, where
    _analyze_parse downgrades the failure to a could_not_check line -- so an
    invalid limit used to disable every detector while the report still said
    "no anomalies". Reject it before any parsing instead."""
    try:
        seconds = float(detector_seconds)
    except (TypeError, ValueError):
        raise ValueError(
            f"detector time limit must be in (0,300] seconds, got {detector_seconds!r}") from None
    if isinstance(detector_seconds, bool) or not 0 < seconds <= 300:
        raise ValueError(
            f"detector time limit must be in (0,300] seconds, got {detector_seconds!r}")
    return seconds


def analyze_source(path: str, expect_flat=None, detector_seconds=4.0, checkpoint_dir=None, fused_recovery=None) -> PdfAnalysis:
    """Analyze a PDF, LaTeX, Word (.docx) or Excel (.xlsx) file, dispatching on extension. LaTeX source gives
    far cleaner table extraction than a compiled PDF, so prefer it when available."""
    detector_seconds = validate_detector_seconds(detector_seconds)
    low = path.lower()
    if low.endswith((".tex", ".txt")):
        from .latex_ingest import parse_latex
        parse = parse_latex(path)
        # LatexParse has no n_pages; give the shared report a sensible attribute
        if not hasattr(parse, "n_pages"):
            parse.n_pages = 0
        return _analyze_parse(path, parse, expect_flat, source_kind="latex", detector_seconds=detector_seconds, checkpoint_dir=checkpoint_dir)
    if low.endswith(".docx"):
        from .office_ingest import parse_docx
        parse = parse_docx(path)
        return _analyze_parse(path, parse, expect_flat, source_kind="docx", detector_seconds=detector_seconds, checkpoint_dir=checkpoint_dir)
    if low.endswith(".xlsx"):
        from .office_ingest import parse_xlsx
        parse = parse_xlsx(path)
        return _analyze_parse(path, parse, expect_flat, source_kind="xlsx", detector_seconds=detector_seconds, checkpoint_dir=checkpoint_dir)
    if low.endswith((".html", ".htm")):
        from .html_ingest import parse_html
        parse = parse_html(path)
        return _analyze_parse(path, parse, expect_flat, source_kind="html", detector_seconds=detector_seconds, checkpoint_dir=checkpoint_dir)
    parse = parse_pdf(path, fused_recovery=fused_recovery)
    return _analyze_parse(path, parse, expect_flat, source_kind="pdf", detector_seconds=detector_seconds, checkpoint_dir=checkpoint_dir)


def _analyze_parse(path, parse, expect_flat, source_kind="pdf", detector_seconds=4.0, checkpoint_dir=None) -> PdfAnalysis:
    """Analyze an already parsed article (PDF or LaTeX). Runs the detectors on each usable table within a time limit, then the statistical checks."""
    detector_seconds = validate_detector_seconds(detector_seconds)
    res = PdfAnalysis(path=path, parse=parse)
    res.source_kind = source_kind

    # 1+2: pattern detectors on each usable table. A wide table may have been split into
    # several single-metric tidy tables (t.tidies); run the detectors on each so unlike
    # quantities are never compared.
    for t in parse.tables:
        page = getattr(t, "page", 0)
        where = _loc(source_kind, page, t.index_on_page)
        tidies = getattr(t, "tidies", None) or ([t.tidy] if t.tidy is not None else [])
        if t.status in ("ok", "partial") and tidies and _has_fused_cells(t):
            res.could_not_check.append(
                f"{where} ({t.n_rows}x{t.n_cols}): some cells hold two numbers, so rows are "
                f"misaligned; not analyzed")
            continue
        if t.status in ("ok", "partial") and tidies:
            for mi, tidy in enumerate(tidies):
                key = (page, t.index_on_page, mi)
                size_column = _is_param_count_column(tidy)
                try:
                    from .bounded import run_bounded
                    flags, runs = run_bounded(tidy, seconds=detector_seconds, checkpoint_dir=checkpoint_dir, expect_flat=expect_flat)
                    res.detector_runs[key] = runs
                    for run in runs:
                        if run["status"] != "completed":
                            res.could_not_check.append(f"{where} metric {tidy.metric_name}: {run['detector']} {run['status']} ({run.get('reason','')}); limit {detector_seconds}s")
                        for note in run.get("notes", []):
                            res.could_not_check.append(f"{where} metric {tidy.metric_name}: {note}")
                except Exception as e:
                    flags = []
                    res.could_not_check.append(
                        f"{where} metric '{tidy.metric_name}': detectors failed "
                        f"({type(e).__name__}); not analyzed")
                if size_column:
                    # model sizes span decades by design, so the largest one always "stands
                    # out"; drop outlier flags but keep duplicate/flatness (copy-paste) checks
                    flags = [f for f in flags if f.type != "point_outlier"]
                res.table_flags[key] = flags
                if not is_pathological(tidy):
                    res.stat_findings += digit_tests(tidy)
            unit_flags = score(_unit_mismatches(t))
            if unit_flags:
                res.table_flags.setdefault((page, t.index_on_page, 0), []).extend(unit_flags)
            try:
                from .arithmetic import arithmetic_checks
                arith_flags = score(arithmetic_checks(t))
            except Exception:
                arith_flags = []
            if arith_flags:
                res.table_flags.setdefault((page, t.index_on_page, 0), []).extend(arith_flags)
            have = {f.detail.get("target") for k, fl in res.table_flags.items()
                    if tuple(k[:2]) == (page, t.index_on_page) for f in fl
                    if f.detail.get("kind") == "row_copy"}
            have_text = " ".join(f.suggestion for k, fl in res.table_flags.items()
                                 if tuple(k[:2]) == (page, t.index_on_page) for f in fl
                                 if f.detail.get("kind") == "row_copy")
            try:
                copy_flags = [f for f in score(_copied_rows_raw(t))
                              if f.detail.get("target") not in have and f.detail.get("target") not in have_text]
            except Exception:
                copy_flags = []
            if copy_flags:
                res.table_flags.setdefault((page, t.index_on_page, 0), []).extend(copy_flags)
            try:
                more = score(_replicate_copies(t) + _copied_columns(t) + _gene_name_conversions(t) + _sentinel_codes(t))
            except Exception:
                more = []
            if more:
                res.table_flags.setdefault((page, t.index_on_page, 0), []).extend(more)
        elif t.status == "non_table":
            # metadata/cover-sheet/prose block mis-detected as a table: not a results table,
            # so drop it silently (counted below) rather than cluttering "could not check".
            res.non_table_count += 1
        else:
            res.could_not_check.append(f"{where} ({t.n_rows}x{t.n_cols}): {t.reason}")

    # 2a: a suggested takeaway per table, from the flags already found (never re-run detectors)
    from .takeaway import table_takeaway
    for t in parse.tables:
        tidies = getattr(t, "tidies", None) or ([t.tidy] if t.tidy is not None else [])
        if t.status not in ("ok", "partial") or not tidies:
            continue
        page = getattr(t, "page", 0)
        keys = [(page, t.index_on_page, mi) for mi in range(len(tidies))]
        if not all(k in res.table_flags for k in keys):
            continue   # the table was not analyzed (for example misaligned rows)
        try:
            sentences = table_takeaway(tidies, [res.table_flags[k] for k in keys])
        except Exception:
            sentences = []   # a takeaway is optional; never let it break the report
        if sentences:
            res.takeaways[(page, t.index_on_page)] = sentences

    # 2b: cross-table consistency - the same metric at the same coordinates reported in two
    # tables of this source should agree within rounding of the printed values.
    all_tidies = []
    for t in parse.tables:
        if t.status in ("ok", "partial"):
            tidies = getattr(t, "tidies", None) or ([t.tidy] if t.tidy is not None else [])
            all_tidies.extend(tidies)
    try:
        xt_flags, xt_notes = find_cross_table_inconsistencies(all_tidies)
        res.cross_table_flags = score(xt_flags)
        for n in xt_notes:
            res.could_not_check.append(f"cross-table: {n}")
    except Exception as e:
        res.could_not_check.append(f"cross-table consistency check failed ({type(e).__name__}); not run")

    # 3: statcheck + GRIM on extracted supported strings only, never entire manuscript validation
    res.stat_findings += statcheck(parse.stat_strings)
    res.stat_findings += grim(parse.stat_strings)
    res.stat_findings += grimmer(parse.stat_strings)

    for sf in res.stat_findings:
        if sf.status == "not_applicable":
            res.could_not_check.append(f"{sf.kind}: {sf.detail}")

    res.could_not_check.extend(getattr(parse, "notes", []))
    return res


# ----------------------------------------------------------------- report
def format_report(res: PdfAnalysis) -> str:
    """Format a PdfAnalysis as a plain-text report."""
    p = res.parse
    L = []
    kind = getattr(res, "source_kind", "pdf")
    label = _LABEL.get(kind, "PDF")
    L.append(f"AnomalyNerd {label} report for '{p.path.split('/')[-1]}'")
    L.append("=" * 64)
    usable = [t for t in p.tables if t.status in ("ok", "partial")]
    if kind in ("latex", "docx", "xlsx", "html"):
        L.append(f"Tables found: {len(p.tables)}   Tables analyzed: {len(usable)}   "
                 f"Reported statistics found: {len(p.stat_strings)}")
    else:
        L.append(f"Pages: {p.n_pages}   Tables detected: {len(p.tables)}   "
                 f"Tables extraction-usable: {len(usable)}   "
                 f"Reported statistics found: {len(p.stat_strings)}")
    counts = {}
    for runs in res.detector_runs.values():
        for run in runs: counts[run['status']] = counts.get(run['status'],0)+1
    L.append("Detector coverage: " + ", ".join(f"{k}={v}" for k,v in sorted(counts.items())))
    L.append("Extraction coverage: " + ", ".join(f"{status}={sum(t.status == status for t in p.tables)}" for status in ('ok','partial','skipped','non_table')))
    L.append("Raw flags are review suggestions, not research errors. Repeated baselines may be intentional.")
    L.append(PRIORITY_NOTE)
    if getattr(p, 'included_files', None): L.append("Included source files: " + ", ".join(p.included_files))
    L.append("")

    # ---- findings: pattern anomalies ----
    any_flag = False
    L.append("WHAT I CHECKED AND FOUND")
    L.append("-" * 64)
    for t in usable:
        pg = getattr(t, "page", 0)
        tidies = getattr(t, "tidies", None) or ([t.tidy] if t.tidy is not None else [])
        for mi, tidy in enumerate(tidies):
            flags = res.table_flags.get((pg, t.index_on_page, mi), [])
            if pg and kind in _UNIT:
                hdr = f"Table in {_loc(kind, pg, t.index_on_page)}, metric '{tidy.metric_name}'"
            elif pg:
                hdr = f"Table on page {pg} (#{t.index_on_page}), metric '{tidy.metric_name}'"
            else:
                tname = tidy.name if getattr(tidy, "name", "") else f"#{t.index_on_page}"
                hdr = f"Table '{tname}', metric '{tidy.metric_name}'"
            if mi == 0 and t.caveats:
                hdr += "  [caveats: " + "; ".join(t.caveats) + "]"
            L.append(hdr)
            if not flags:
                L.append("    no raw flags from completed detectors; see coverage for incomplete checks")
            for f in flags:
                mark = {"HIGH": "!!", "MEDIUM": "! ", "LOW": "  "}[f.priority]
                L.append(f"  {mark}[{f.priority}] {f.type} along '{f.axis}': {f.suggestion}")
                any_flag = any_flag or f.priority in ("HIGH", "MEDIUM")
        takeaway = res.takeaways.get((pg, t.index_on_page))
        if takeaway:
            from .takeaway import LABEL
            L.append(f"  {LABEL}:")
            for sentence in takeaway:
                L.append(f"    - {sentence}")

    # ---- cross-table consistency findings ----
    if res.cross_table_flags:
        L.append("")
        L.append("Cross-table consistency (same metric, same coordinates, two tables):")
        for f in res.cross_table_flags:
            mark = {"HIGH": "!!", "MEDIUM": "! ", "LOW": "  "}[f.priority]
            L.append(f"  {mark}[{f.priority}] {f.suggestion}")
            any_flag = any_flag or f.priority in ("HIGH", "MEDIUM")

    # ---- statistical + digit findings ----
    stat_hits = [s for s in res.stat_findings if s.status == "finding"]
    stat_ok = [s for s in res.stat_findings if s.status == "ok"]
    if stat_hits or stat_ok:
        L.append("")
        L.append("Statistical / digit checks:")
        for s in stat_hits:
            L.append(f"  !![{s.severity.upper()}] {s.kind}: {s.detail}")
        for s in stat_ok:
            L.append(f"    [ok] {s.kind}: {s.detail}")

    # ---- the honesty section ----
    L.append("")
    L.append("WHAT I COULD NOT CHECK (and why)")
    L.append("-" * 64)
    if not res.could_not_check:
        L.append("  (no recorded extraction/detector gaps; applicability limits still apply)")
    else:
        for c in res.could_not_check:
            L.append(f"  - {c}")

    # ---- bottom line ----
    L.append("")
    if any_flag or stat_hits:
        L.append("Bottom line: some entries are worth a closer look (see above). "
                 "AnomalyNerd points; it does not diagnose — a human should verify each.")
    else:
        L.append("Bottom line: no high- or medium-priority anomalies in the tables I could "
                 "read. Note the 'could not check' list above for coverage limits.")
    return "\n".join(L)

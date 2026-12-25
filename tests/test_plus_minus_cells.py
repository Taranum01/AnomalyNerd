"""Mean ± spread cells outside LaTeX input.

The LaTeX reader keeps the central value of "0.91 ± 0.03", and _parse_number
already does the same for "0.91 (0.03)" / "0.91 [0.88, 0.94]". But a CSV (or
HTML/PDF/office) cell written with ± parsed as missing, so a whole accuracy
column read as None and the report said "No anomalies flagged" even with a
0.40 among 0.91-0.93 values.
"""
import pytest

from anomalynerd.ingest import _parse_number, read_csv
from anomalynerd.model import MISSING


@pytest.mark.parametrize("cell,expected", [
    ("0.91 ± 0.03", 0.91),
    ("0.91±0.03", 0.91),
    ("0.91 ∓ 0.03", 0.91),
    ("0.91 +/- 0.03", 0.91),
    ("0.91 +- 0.03", 0.91),
    (r"0.91 \pm 0.03", 0.91),
    ("-1.8 ± 0.2", -1.8),
    ("91.2 ± 0.3%", 91.2),
    ("91.2% ± 0.3", 91.2),
    ("1,234.5 ± 12.0", 1234.5),
    ("1.2e3 ± 0.1e3", 1200.0),
    ("1.5M ± 0.1M", 1.5e6),
])
def test_plus_minus_cell_keeps_central_value(cell, expected):
    assert _parse_number(cell) == pytest.approx(expected)


@pytest.mark.parametrize("cell", [
    "± 0.03",          # spread with no central value
    "0.91 ±",          # dangling separator
    "0.91 ± abc",      # non-numeric spread
    "0.91 - 0.03",     # a range / subtraction, not mean ± spread
])
def test_incomplete_plus_minus_stays_missing(cell):
    assert _parse_number(cell) is MISSING


def test_csv_accuracy_column_with_spreads_is_analyzed(tmp_path):
    p = tmp_path / "results.csv"
    p.write_text(
        "method,accuracy\n"
        "A,0.91 ± 0.03\nB,0.92 ± 0.02\nC,0.40 ± 0.02\nD,0.93 ± 0.01\n",
        encoding="utf-8",
    )
    t = read_csv(str(p))
    assert [r["value"] for r in t.rows] == pytest.approx([0.91, 0.92, 0.40, 0.93])

"""A cell that is odd for both its row and its column is flagged; interactions and derived rows are not."""
import random

from anomalynerd.analyze import analyze
from anomalynerd.detectors import detect_grid_outliers
from anomalynerd.model import Axis, TidyTable


def _grid(extra=None, rows=6, cols=6, seed=1, labels=None):
    rng = random.Random(seed)
    data = []
    for m in range(rows):
        for d in range(cols):
            data.append({"method": (labels or {}).get(m, f"m{m}"), "data": f"d{d}",
                         "value": 60 + 3 * m + 2 * d + rng.uniform(-1, 1)})
    for k, v in (extra or {}).items():
        data[k]["value"] += v
    axes = {"method": Axis("method", "unordered_cat"), "data": Axis("data", "unordered_cat")}
    return TidyTable("grid", axes, "method", "acc", False, data)


def test_one_odd_cell_is_flagged():
    flags = detect_grid_outliers(_grid({8: 9.0}))
    assert len(flags) == 1 and flags[0].coords == {"method": "m1", "data": "d2"}
    assert [f for f in analyze(_grid({8: 9.0})) if f.type == "point_outlier" and f.priority in ("HIGH", "MEDIUM")]


def test_a_weak_row_is_not_an_outlier():
    t = _grid()
    for r in t.rows:
        if r["method"] == "m3":
            r["value"] -= 25.0
    assert detect_grid_outliers(t) == []


def test_two_odd_cells_are_left_alone():
    assert detect_grid_outliers(_grid({8: 9.0, 20: -9.0})) == []


def test_derived_rows_are_not_part_of_the_fit():
    t = _grid(labels={5: "Improvement"})
    for r in t.rows:
        if r["method"] == "Improvement":
            r["value"] = r["value"] * 0.1
    assert detect_grid_outliers(t) == []


def test_small_or_sparse_tables_are_skipped():
    assert detect_grid_outliers(_grid({3: 20.0}, rows=2, cols=6)) == []

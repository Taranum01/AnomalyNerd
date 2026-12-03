import csv

from anomalynerd.detectors import detect_shared_values
from anomalynerd.ingest import read_csv


def _write(tmp_path, groups):
    path = tmp_path / "raw.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["treatment", "genotype", "time"])
        for (tr, ge), values in groups.items():
            for v in values:
                w.writerow([tr, ge, v])
    return read_csv(str(path), metric_col="time")


A = [2.29, 5.58, 5.18, 3.80, 1.58, 1.31, 1.56, 3.42, 2.53, 2.44]
B = [3.19, 1.55, 3.15, 5.36, 1.74, 1.31, 1.56, 3.42, 2.53, 2.44]
C = [4.12, 2.87, 6.03, 3.33, 2.71, 4.95, 3.61, 5.27, 2.18, 4.44]
D = [3.07, 4.81, 2.96, 5.72, 3.88, 2.62, 4.17, 3.24, 5.49, 2.35]


def test_block_pasted_between_groups_is_flagged(tmp_path):
    t = _write(tmp_path, {("SPF", "WT"): A, ("ExGF", "WT"): B, ("GF", "WT"): C, ("Abx", "WT"): D})
    flags = detect_shared_values(t)
    assert len(flags) == 1
    assert sorted(flags[0].detail["values"]) == [1.31, 1.56, 2.44, 2.53, 3.42]


def test_independent_groups_are_not_flagged(tmp_path):
    t = _write(tmp_path, {("SPF", "WT"): A, ("GF", "WT"): C, ("Abx", "WT"): D})
    assert detect_shared_values(t) == []


def test_shared_design_levels_are_not_flagged(tmp_path):
    doses = [1, 2, 5, 10, 20, 50]
    t = _write(tmp_path, {("a", "x"): doses, ("b", "x"): doses, ("c", "x"): doses})
    assert detect_shared_values(t) == []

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


def _raw(tmp_path, rows):
    path = tmp_path / "subjects.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["colony", "subject", "time"])
        w.writerows(rows)
    return read_csv(str(path), metric_col="time")


def test_raw_data_with_subject_ids_is_grouped_by_colony(tmp_path):
    import random
    rng = random.Random(1)
    rows = []
    for c in "ABCD":
        for s in range(10):
            for _ in range(2):
                rows.append([c, f"{c}{s}", round(rng.uniform(0, 600), 2)])
    pasted = [r[2] for r in rows if r[0] == "A"][:8]
    k = 0
    for r in rows:
        if r[0] == "C" and k < 8:
            r[2] = pasted[k]; k += 1
    flags = detect_shared_values(_raw(tmp_path, rows))
    assert len(flags) == 1
    assert {flags[0].detail["group_a"], flags[0].detail["group_b"]} == {"A", "C"}


def test_values_the_column_repeats_anyway_are_not_flagged(tmp_path):
    import math, random
    rng = random.Random(2)
    rows = []
    for c in "AB":
        for s in range(30):
            rows.append([c, f"{c}{s}", round(math.log(rng.randint(5, 15)), 5)])
    assert detect_shared_values(_raw(tmp_path, rows)) == []

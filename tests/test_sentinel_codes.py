import random
from types import SimpleNamespace

from anomalynerd.analyze_pdf import _sentinel_codes


def T(cols, header):
    rows = [list(r) for r in zip(*cols)]
    return SimpleNamespace(header=header, rows=rows, index_on_page=0)


def _bp(n=300, zeros=12, seed=1):
    rng = random.Random(seed)
    vals = [str(round(rng.gauss(70, 12))) for _ in range(n)]
    for i in range(zeros):
        vals[i * 7] = "0"
    return vals


def test_zero_far_below_a_measurement_is_flagged():
    f = _sentinel_codes(T([_bp()], ["blood_pressure"]))
    assert len(f) == 1 and f[0].detail["value"] == 0 and f[0].detail["count"] == 12


def test_minus_999_among_sensor_readings_is_flagged():
    rng = random.Random(2)
    vals = [f"{rng.gauss(1400, 200):.1f}" for _ in range(200)]
    for i in range(20):
        vals[i * 9] = "-999"
    f = _sentinel_codes(T([vals], ["sensor"]))
    assert len(f) == 1 and f[0].detail["value"] == -999


def test_zeros_in_a_count_column_are_not_flagged():
    rng = random.Random(3)
    vals = [str(max(0, round(rng.gauss(2, 2)))) for _ in range(300)]
    assert _sentinel_codes(T([vals], ["visits"])) == []


def test_a_clean_column_is_quiet():
    assert _sentinel_codes(T([_bp(zeros=0)], ["blood_pressure"])) == []


def test_a_rare_zero_in_a_proportion_is_not_a_sentinel():
    rng = random.Random(4)
    vals = [f"{rng.uniform(0.5, 0.99):.3f}" for _ in range(200)]
    vals[3] = "0"
    assert _sentinel_codes(T([vals], ["accuracy"])) == []


def test_many_zeros_are_a_real_class_not_a_code():
    rng = random.Random(5)
    vals = [f"{rng.gauss(0.6, 0.1):.3f}" for _ in range(100)]
    for i in range(0, 100, 4):
        vals[i] = "0"
    assert _sentinel_codes(T([vals], ["richness"])) == []

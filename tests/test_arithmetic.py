from types import SimpleNamespace

from anomalynerd.arithmetic import arithmetic_checks


def T(header, rows):
    return SimpleNamespace(header=header, rows=rows, name="t")


def kinds(flags):
    return sorted(f.detail["kind"] for f in flags)


def test_total_row_that_does_not_add_up_is_flagged():
    t = T(["Class", "Train", "Test"],
          [["a", "120", "30"], ["b", "80", "20"], ["c", "50", "10"], ["Total", "250", "61"]])
    f = arithmetic_checks(t)
    assert kinds(f) == ["total_row"]
    assert f[0].coords["column"] == "Test"


def test_total_row_that_adds_up_is_quiet():
    t = T(["Class", "Train", "Test"],
          [["a", "120", "30"], ["b", "80", "20"], ["Total", "200", "50"]])
    assert arithmetic_checks(t) == []


def test_average_column_allows_rounding():
    t = T(["Model", "A", "B", "C", "Avg"],
          [["m1", "70.1", "80.2", "90.3", "80.2"], ["m2", "60.0", "61.0", "62.0", "61.0"],
           ["m3", "50.5", "51.5", "52.5", "51.5"], ["m4", "40.0", "50.0", "60.0", "55.0"]])
    f = arithmetic_checks(t)
    assert kinds(f) == ["mean_column"] and f[0].coords["row"] == "m4"


def test_average_with_another_convention_is_left_alone():
    # a weighted average fails the plain mean in most rows, so the rule is not assumed
    t = T(["Model", "A", "B", "Avg"],
          [["m1", "10", "20", "18"], ["m2", "30", "40", "38"], ["m3", "50", "60", "58"]])
    assert arithmetic_checks(t) == []


def test_probability_above_one_is_flagged():
    t = T(["Method", "Accuracy"], [["a", "0.91"], ["b", "0.88"], ["c", "1.12"], ["d", "0.79"]])
    assert kinds(arithmetic_checks(t)) == ["out_of_bounds"]


def test_accuracy_change_column_is_not_bounded():
    t = T(["Method", "Accuracy gain"], [["a", "0.91"], ["b", "-0.08"], ["c", "1.12"], ["d", "0.79"]])
    assert arithmetic_checks(t) == []


def test_estimate_outside_its_interval_is_flagged():
    t = T(["Model", "AUC"], [["a", "0.91 [0.88, 0.94]"], ["b", "0.71 [0.74, 0.80]"]])
    assert kinds(arithmetic_checks(t)) == ["estimate_outside_interval"]


def test_total_row_skips_dashes():
    t = T(["Class", "N"], [["a", "10"], ["b", "---"], ["c", "5"], ["Total", "16"]])
    assert kinds(arithmetic_checks(t)) == []   # only one column: the rule is not shown to hold elsewhere
    t = T(["Class", "N", "M"], [["a", "10", "1"], ["b", "---", "2"], ["c", "5", "---"], ["Total", "16", "3"]])
    f = arithmetic_checks(t)
    assert kinds(f) == ["total_row"] and f[0].coords["column"] == "N"

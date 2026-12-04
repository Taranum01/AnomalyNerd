from types import SimpleNamespace

from anomalynerd.analyze_pdf import _copied_columns, _replicate_copies


def T(header, rows):
    return SimpleNamespace(header=header, rows=rows, index_on_page=0)


def test_replicate_rows_that_repeat_each_other_are_flagged():
    rows = [["sp A", "ctrl", "1.234", "5.678", "9.012", "3.456"],
            ["sp A", "ctrl", "1.411", "5.902", "8.771", "3.129"],
            ["sp B", "ctrl", "2.345", "6.789", "7.123", "4.567"],
            ["sp B", "ctrl", "2.345", "6.789", "7.123", "4.567"],
            ["sp C", "ctrl", "2.901", "6.012", "7.654", "4.003"],
            ["sp C", "ctrl", "2.733", "6.311", "7.950", "4.218"]]
    f = _replicate_copies(T(["species", "trt", "a", "b", "c", "d"], rows))
    assert len(f) == 1 and "rows 3 and 4" in f[0].suggestion


def test_a_value_written_on_every_row_of_a_subject_is_not_a_copy():
    rows = []
    for s, mass in (("s1", "0.1207"), ("s2", "0.0931"), ("s3", "0.1102")):
        for k, t in enumerate(("12.31", "45.02", "33.87", "21.44")):
            rows.append([s, mass, f"{k}", t])
    assert _replicate_copies(T(["id", "mass", "obs", "time"], rows)) == []


def test_a_copied_column_in_a_long_table_is_flagged():
    import random
    rng = random.Random(3)
    rows = [[str(i), f"{rng.uniform(0, 9):.4f}", f"{rng.uniform(0, 9):.4f}"] for i in range(500)]
    for r in rows:
        r.append(r[1])
    f = _copied_columns(T(["frame", "a", "b", "c"], rows))
    assert len(f) == 1 and f[0].detail["target"] == "c" and f[0].detail["copied_from"] == "a"


def test_a_running_index_is_not_a_copied_column():
    rows = [[str(i), str(i), f"{i * 0.37:.2f}"] for i in range(50)]
    assert _copied_columns(T(["frame", "n", "x"], rows)) == []

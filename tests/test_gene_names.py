from types import SimpleNamespace

from anomalynerd.analyze_pdf import _gene_name_conversions


def T(rows, header=("Gene", "logFC")):
    return SimpleNamespace(header=list(header), rows=rows, index_on_page=0)


GENES = ["TP53", "BRCA1", "MYC", "GAPDH", "EGFR", "KRAS", "PTEN", "AKT1", "CDK2", "RB1",
         "VEGFA", "IL6", "TNF", "STAT3", "JUN", "FOS", "NOTCH1", "SOX2", "CD44", "HIF1A", "MTOR", "ATM"]


def test_gene_names_turned_into_dates_are_flagged():
    rows = [[g, "1.2"] for g in GENES + [g + "B" for g in GENES]]
    rows[3][0] = "2026-09-01 00:00:00"
    rows[7][0] = "2-Mar"
    rows[11][0] = "43160"
    f = _gene_name_conversions(T(rows))
    assert sorted(x.coords["row"] for x in f) == [4, 8, 12]


def test_a_column_of_dates_is_not_a_gene_column():
    rows = [[f"2026-01-{d:02d} 00:00:00", "1"] for d in range(1, 25)]
    assert _gene_name_conversions(T(rows, ("Date", "n"))) == []


def test_a_clean_gene_list_is_quiet():
    assert _gene_name_conversions(T([[g, "1"] for g in GENES])) == []


def test_a_numeric_id_column_is_not_flagged():
    assert _gene_name_conversions(T([[str(10000 + i), "1"] for i in range(30)], ("id", "n"))) == []


def test_five_digit_ids_that_are_not_recent_dates_are_not_flagged():
    rows = [[g, "1"] for g in GENES + [g + "B" for g in GENES]]
    rows[2][0] = "27166"
    assert _gene_name_conversions(T(rows)) == []

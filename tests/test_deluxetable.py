from anomalynerd.latex_ingest import parse_latex

TEX = r"""\documentclass{aastex}\begin{document}
\begin{deluxetable}{crr}
\tablecaption{Scores by setting\label{tbl-1}}
\tablewidth{0pt}
\tablehead{\colhead{group} & \colhead{size} & \colhead{score}}
\startdata
a & 1 & 10.1 \\
a & 2 & 10.4 \\
a & 3 & 10.2 \\
b & 1 & 12.0 \\
b & 2 & 12.3 \\
b & 3 & 12.1 \\
\enddata
\end{deluxetable}
\end{document}"""


def test_deluxetable_is_read():
    parsed = parse_latex(TEX)
    assert len(parsed.tables) == 1
    t = parsed.tables[0]
    assert t.status == "ok"
    assert t.header == ["group", "size", "score"]
    assert len(t.rows) == 6
    assert "Scores by setting" in t.reason


def test_latin1_source_is_read(tmp_path):
    path = tmp_path / "old.tex"
    body = TEX.replace("Scores by setting", "Scores by M\xfcller setting")
    path.write_bytes(body.encode("latin-1"))
    parsed = parse_latex(str(path))
    assert len(parsed.tables) == 1
    assert parsed.tables[0].status == "ok"
    assert not parsed.include_issues

"""An invalid --detector-seconds must be an input error, not a clean report.

run_bounded rejects limits outside (0, 300], but _analyze_parse catches that
per metric and downgrades it to a could_not_check line, so a typo'd limit
(nan, -1, 9999) silently disabled every detector and the report still said
"no anomalies" with exit 0. Validate up front instead.
"""
import math

import pytest

from anomalynerd.analyze_pdf import analyze_source
from anomalynerd.pdf_cli import main as pdf_main

BAD = [math.nan, -1.0, 0.0, 301.0, math.inf]


@pytest.mark.parametrize("seconds", BAD)
def test_analyze_source_rejects_bad_detector_seconds_before_parsing(seconds):
    # A path that does not exist: the limit must be rejected before any
    # parsing is attempted, not downgraded per metric after it.
    with pytest.raises(ValueError, match="detector time limit"):
        analyze_source("no-such-file.html", detector_seconds=seconds)


@pytest.mark.parametrize("seconds", ["nan", "-1", "0", "301", "inf"])
def test_pdf_cli_rejects_bad_detector_seconds(seconds, tmp_path, capsys):
    page = tmp_path / "page.html"
    page.write_text("<table><tr><th>Model</th><th>Score</th></tr>"
                    "<tr><td>a</td><td>1</td></tr></table>")
    with pytest.raises(SystemExit) as exc:
        pdf_main([str(page), "--detector-seconds", seconds])
    assert exc.value.code == 2
    assert "detector-seconds" in capsys.readouterr().err


def test_valid_detector_seconds_still_analyzes(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<table><tr><th>Model</th><th>Score</th></tr>"
                    "<tr><td>a</td><td>1</td></tr>"
                    "<tr><td>b</td><td>2</td></tr>"
                    "<tr><td>c</td><td>30</td></tr></table>")
    assert pdf_main([str(page), "--detector-seconds", "4"]) == 0

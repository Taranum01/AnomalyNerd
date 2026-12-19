"""User-facing errors for bad CLI input.

Before these fixes a mistyped path raised FileNotFoundError with a traceback,
a mistyped --metric printed a bare KeyError repr ('nope'), and a mistyped
--entity was silently ignored. Each test pins one of the clearer answers.
"""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from anomalynerd.ingest import read_csv
from anomalynerd.cli import main as cli_main


class CliErrorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.good = self._write("good.csv", "method,rmse\na,1.0\nb,2.0\n")

    def _write(self, name, text, encoding="utf-8"):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding=encoding, newline="") as f:
            f.write(text)
        return path

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    # ---- a path that cannot be read ----

    def test_missing_file_is_a_clear_error_not_a_traceback(self):
        path = os.path.join(self.dir.name, "nope.csv")
        with self.assertRaises(ValueError) as caught:
            read_csv(path)
        self.assertIn("Cannot read", str(caught.exception))
        self.assertIn("no such file", str(caught.exception))

    def test_missing_file_through_the_cli_exits_2_with_one_line(self):
        code, out, err = self._run([os.path.join(self.dir.name, "nope.csv"), "--metric", "rmse"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("Error: Cannot read"), err)
        self.assertNotIn("Traceback", err)

    def test_a_directory_path_is_reported_as_a_directory(self):
        with self.assertRaises(ValueError) as caught:
            read_csv(self.dir.name)
        self.assertIn("directory", str(caught.exception))

    def test_a_file_that_is_not_utf8_says_so(self):
        path = os.path.join(self.dir.name, "latin.csv")
        with open(path, "wb") as f:
            f.write("method,rmse\ncaf\xe9,1.0\n".encode("latin-1"))
        with self.assertRaises(ValueError) as caught:
            read_csv(path)
        self.assertIn("UTF-8", str(caught.exception))

    # ---- a column name that does not exist ----

    def test_unknown_metric_names_the_column_and_lists_the_real_ones(self):
        with self.assertRaises(ValueError) as caught:
            read_csv(self.good, metric_col="nope")
        message = str(caught.exception)
        self.assertIn("'nope'", message)
        self.assertIn("'method'", message)
        self.assertIn("'rmse'", message)

    def test_unknown_metric_through_the_cli_exits_2(self):
        code, out, err = self._run([self.good, "--metric", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("No column named 'nope'", err)
        self.assertNotIn("Traceback", err)

    def test_unknown_entity_is_reported_instead_of_ignored(self):
        with self.assertRaises(ValueError) as caught:
            read_csv(self.good, metric_col="rmse", entity_col="mothod")
        self.assertIn("No column named 'mothod'", str(caught.exception))

    def test_unknown_entity_through_the_cli_exits_2(self):
        code, _, err = self._run([self.good, "--metric", "rmse", "--entity", "mothod"])
        self.assertEqual(code, 2)
        self.assertIn("No column named 'mothod'", err)

    def test_unknown_ignore_column_is_reported(self):
        with self.assertRaises(ValueError) as caught:
            read_csv(self.good, metric_col="rmse", ignore_cols=["unc"])
        self.assertIn("Cannot ignore 'unc'", str(caught.exception))

    def test_unknown_ignore_column_through_the_cli_exits_2(self):
        code, _, err = self._run([self.good, "--metric", "rmse", "--ignore", "unc"])
        self.assertEqual(code, 2)
        self.assertIn("Cannot ignore 'unc'", err)

    # ---- the messages that were already right stay right ----

    def test_empty_table_still_says_it_has_no_data_rows(self):
        path = self._write("empty.csv", "method,rmse\n")
        with self.assertRaises(ValueError) as caught:
            read_csv(path)
        self.assertIn("no data rows", str(caught.exception))

    def test_a_table_with_no_header_still_says_so(self):
        path = self._write("blank.csv", "\n\n")
        with self.assertRaises(ValueError) as caught:
            read_csv(path)
        self.assertIn("no header", str(caught.exception))

    def test_a_valid_table_with_a_valid_metric_still_loads(self):
        table = read_csv(self.good, metric_col="rmse", entity_col="method")
        self.assertEqual(table.metric_name, "rmse")

    def test_a_valid_table_through_the_cli_still_exits_0(self):
        code, out, err = self._run([self.good, "--metric", "rmse", "--lower-better"])
        self.assertEqual(code, 0)
        self.assertIn("AnomalyNerd:", out)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()

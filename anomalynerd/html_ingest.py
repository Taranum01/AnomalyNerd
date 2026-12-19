"""HTML input for AnomalyNerd.

Reads every <table> out of a local .html/.htm file (an exported results page, a blog post, an
arXiv HTML paper) and scans the text outside the tables for reported statistics, exactly like
the Word path. Like Word and Excel, an HTML table stores real cells, so extraction is exact:
colspan/rowspan spans are expanded to the grid a reader sees, and each table passes the same
quality gate (pdf_ingest._assess_and_tidy, structured=True). Tables that are too small or have
no numeric column are reported as not analyzed, never dropped silently.

Only the Python standard library is used (html.parser), so this adds no dependency. Nothing is
fetched: remote images, scripts, stylesheets and links in the file are ignored, and relative
references are never followed.
"""
from __future__ import annotations
import re
from html.parser import HTMLParser

from .pdf_ingest import PdfParse, _assess_and_tidy, _extract_stat_strings
from .office_ingest import _trim_grid, _finalize

MAX_HTML_CELLS = 100_000  # expanded cell slots allowed across the whole document


class HTMLCellLimitError(ValueError):
    """Expanding the HTML tables would exceed the document cell budget."""


_SKIP_TAGS = {"script", "style", "noscript", "template"}


class _TableHTMLParser(HTMLParser):
    """Collect <table> grids (spans expanded) and the prose text outside any table."""

    def __init__(self, *, max_cells=MAX_HTML_CELLS):
        super().__init__(convert_charrefs=True)
        self.max_cells = max_cells
        self._finished_cells = 0  # cells of tables already read
        self._width = 0           # widest row seen so far in the table under construction
        self.tables = []          # list of finished grids (list[list[str]])
        self.text_parts = []      # prose outside tables
        self._skip_depth = 0      # inside script/style/...
        self._table_depth = 0     # >0 inside a table (nested tables are read flat)
        self._grid = None         # grid under construction
        self._spans = None        # pending rowspans: col -> (rows_left, text)
        self._row = None          # current row cells: list of (col, text) fills
        self._cell = None         # current cell text parts
        self._cell_span = (1, 1)  # colspan, rowspan of the current cell
        self._col = 0

    def _check_cells(self, width):
        """Refuse before allocating: every row, earlier ones included, is padded to the widest row."""
        width = max(self._width, width)
        if self._finished_cells + (len(self._grid) + 1) * width > self.max_cells:
            raise HTMLCellLimitError("expanded HTML cell budget exceeded")
        self._width = width

    # -- helpers --------------------------------------------------------------
    # </td>, </th>, </tr> and the section end tags may all be omitted in HTML,
    # so a cell or row is also closed by whatever starts next: the following
    # cell, row or section, the end of the table, or the end of the file.
    def _close_cell(self):
        if self._cell is None or self._row is None:
            self._cell = None
            return
        text = " ".join("".join(self._cell).split())
        colspan, rowspan = self._cell_span
        # find the next free column, honouring spans carried down from above
        col = self._col
        while col in self._spans:
            col += 1
        self._check_cells(col + colspan)
        for dc in range(colspan):
            if rowspan > 1:
                # counted down at the END of each following row, so the origin row
                # itself is not consumed
                self._spans[col + dc] = (rowspan, text)
        while len(self._row) <= col + colspan - 1:
            self._row.append("")
        for dc in range(colspan):
            self._row[col + dc] = text
        self._col = col + colspan
        self._cell = None

    def _close_row(self):
        self._close_cell()
        if self._row is None:
            return
        # materialize the row: carried spans fill their columns, blanks elsewhere
        width = max([len(self._row)] + [c + 1 for c in self._spans] + [0])
        self._check_cells(width)
        cells = [""] * width
        for i, v in enumerate(self._row):
            cells[i] = v
        done = []
        for c in sorted(self._spans):
            left, text = self._spans[c]
            if c < width and not cells[c]:
                cells[c] = text
            left -= 1
            if left <= 0:
                done.append(c)
            else:
                self._spans[c] = (left, text)
        for c in done:
            del self._spans[c]
        self._grid.append(cells)
        self._row = None

    def _close_table(self):
        self._close_row()
        self._finished_cells += len(self._grid) * self._width
        grid = _trim_grid([r for r in self._grid])
        if grid:
            self.tables.append(grid)
        self._grid = None
        self._spans = None
        self._table_depth = 0

    def finish(self):
        """Flush a table still open at the end of the file (a truncated export)."""
        if self._grid is not None:
            self._close_table()

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "table":
            if self._table_depth == 0:
                self._grid = []
                self._width = 0
                self._spans = {}
            self._table_depth += 1
            return
        if self._table_depth == 0 or self._grid is None:
            return
        if tag == "tr":
            self._close_row()
            self._row = []
            self._col = 0
        elif tag in ("thead", "tbody", "tfoot"):
            self._close_row()
        elif tag in ("td", "th"):
            self._close_cell()
            if self._row is None:   # a cell with no <tr>: the row is implied
                self._row = []
                self._col = 0
            a = dict(attrs)
            try:
                colspan = max(1, min(1000, int(a.get("colspan", "1"))))
                rowspan = max(1, min(1000, int(a.get("rowspan", "1"))))
            except ValueError:
                colspan = rowspan = 1
            self._cell = []
            self._cell_span = (colspan, rowspan)

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag == "table":
            if self._table_depth <= 1 and self._grid is not None:
                self._close_table()
            else:
                self._table_depth = max(0, self._table_depth - 1)
            return
        if self._table_depth == 0 or self._grid is None:
            return
        if tag in ("td", "th"):
            self._close_cell()
        elif tag in ("tr", "thead", "tbody", "tfoot"):
            self._close_row()

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif self._table_depth == 0:
            self.text_parts.append(data)


def _read_text(path: str) -> str:
    """Decode the file: charset from a <meta> tag when declared, else UTF-8. Bad bytes are
    replaced, never fatal."""
    with open(path, "rb") as f:
        raw = f.read()
    head = raw[:4096].decode("ascii", errors="ignore")
    m = re.search(r'charset=["\']?\s*([a-zA-Z0-9_\-]+)', head)
    encoding = m.group(1) if m else "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def parse_html(path: str) -> PdfParse:
    """Parse a local HTML file: every <table> becomes a candidate results table, and the prose
    between tables is scanned for reported statistics."""
    notes = []
    parser = _TableHTMLParser()
    try:
        parser.feed(_read_text(path))
        parser.close()
        parser.finish()
    except HTMLCellLimitError:
        return PdfParse(path=path, n_pages=0, tables=[], stat_strings=[],
                        notes=[f"expanded HTML table cell limit ({MAX_HTML_CELLS}) exceeded; document not analyzed (no partial results kept)"])
    except Exception as exc:   # html.parser is lenient; guard the unexpected honestly
        return PdfParse(path=path, n_pages=0, tables=[], stat_strings=[],
                        notes=[f"the HTML could not be parsed ({type(exc).__name__}); not analyzed"])
    raw_tables = [(ti, grid) for ti, grid in enumerate(parser.tables, start=1)]
    text = "\n".join(t for t in (p.strip() for p in parser.text_parts) if t)
    stats = _extract_stat_strings(text) if text else []
    return _finalize(path, raw_tables, stats, notes,
                     n_pages=len(raw_tables), text_pages=1 if text else 0)

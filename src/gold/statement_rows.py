"""Turn a financial statement's HTML table into one line per row, each with its column names, for search."""

import re

from bs4 import BeautifulSoup

SYMBOLS = re.compile(r"^[\s$%()€£¥—–-]*$")  # a cell with no figure or word, such as a lone "$" or ")"


def expand(row):
    """The texts of a row's cells, a cell repeated over the columns it spans (colspan)."""
    cells = []
    for cell in row.find_all(["th", "td"]):
        text = " ".join(cell.get_text(" ").split())
        cells += [text] * int(cell.get("colspan", 1) or 1)
    return cells


def column_names(header_rows):
    """Each column's name: its texts in the header rows, top to bottom, such as "Fiscal Year 2019".

    In a header row, an empty cell takes the text on its left: the parser often gives a "$" its own column, so a year
    stands one cell left of its figures.
    """
    grid = []
    for row in header_rows:
        cells = expand(row)
        grid.append([text or (cells[i - 1] if i else "") for i, text in enumerate(cells)])
    width = max((len(cells) for cells in grid), default=0)
    names = []
    for i in range(width):
        parts = [cells[i] for cells in grid if i < len(cells) and cells[i]]
        names.append(" ".join(dict.fromkeys(parts)))  # a spanned name repeated over rows is kept once
    return names


def is_label(row):
    """A row whose only text is in its first cell, such as "ASSETS" or "Current assets:": a group, not figures.

    A single text further right, such as "Fiscal Year" over the year columns, names columns instead.
    """
    texts = [bool(cell.get_text(strip=True)) for cell in row.find_all(["th", "td"])]
    return texts[:1] == [True] and not any(texts[1:])


def statement_rows(html):
    """One line per row with figures: `group | label | column: value | column: value`.

    The header rows are the leading rows with no <td>, except a row with a single text spanning the table, such as
    "ASSETS". That row, and a row with a label and no figures, such as "Current assets:", is a group: it is put in
    front of the rows under it, up to a row whose label starts with "Total". Cells with only "$" or brackets are
    skipped. A table with no rows gives no lines.
    """
    rows = BeautifulSoup(html, "html.parser").find_all("tr")
    n_header = next((i for i, row in enumerate(rows) if row.find("td")), len(rows))
    names = column_names([row for row in rows[:n_header] if not is_label(row)])
    lines, group = [], ""
    for i, row in enumerate(rows):
        cells = expand(row)
        if not cells or (i < n_header and not is_label(row)):
            continue  # a header row: its texts are the column names
        label = cells[0]
        values = [(names[i] if i < len(names) else "", text) for i, text in enumerate(cells[1:], start=1)
                  if not SYMBOLS.match(text) and text != label]
        if not label or not values:
            group = label.rstrip(":") or group
            continue
        figures = " | ".join(f"{name}: {text}" if name else text for name, text in values)
        lines.append(f"{group + ' | ' if group else ''}{label} | {figures}")
        if label.lower().startswith("total"):  # such as "Total current assets": the group ends
            group = ""
    return lines

"""Tests for the lines of a financial statement's rows. No Spark needed: run `pytest` from the repository root."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gold"))

from statement_rows import statement_rows  # noqa: E402


def test_years_spanned_heading_and_dollar_cells():
    html = ("<table><tr><th></th><th colspan=\"3\">Fiscal Year</th></tr>"
            "<tr><th></th><th>2019</th><th>2018</th><th>2017</th></tr>"
            "<tr><td>Net sales</td><td>$ 16,865.2</td><td>$ 15,740.4</td><td>$ 15,619.8</td></tr>"
            "<tr><td>Cost of sales</td><td>11,108.4</td><td>10,304.8</td><td>10,052.0</td></tr></table>")
    assert statement_rows(html) == [
        "Net sales | Fiscal Year 2019: $ 16,865.2 | Fiscal Year 2018: $ 15,740.4 | Fiscal Year 2017: $ 15,619.8",
        "Cost of sales | Fiscal Year 2019: 11,108.4 | Fiscal Year 2018: 10,304.8 | Fiscal Year 2017: 10,052.0",
    ]


def test_dollar_column_shifts_the_year_and_a_spanning_label_is_a_group():
    html = ("<table><tr><th></th><th colspan=\"2\">December 31,</th><th colspan=\"2\">December 31,</th></tr>"
            "<tr><th></th><th>2016</th><th></th><th>2017</th><th></th></tr>"
            "<tr><th colspan=\"5\">ASSETS</th></tr>"
            "<tr><td>Current assets:</td><td></td><td></td><td></td><td></td></tr>"
            "<tr><td>Inventories</td><td>$</td><td>11,461</td><td>$</td><td>16,047</td></tr>"
            "<tr><td>Total current assets</td><td></td><td>45,781</td><td></td><td>60,197</td></tr>"
            "<tr><td>Goodwill</td><td></td><td>3,784</td><td></td><td>13,350</td></tr></table>")
    assert statement_rows(html) == [
        "Current assets | Inventories | December 31, 2016: 11,461 | December 31, 2017: 16,047",
        "Current assets | Total current assets | December 31, 2016: 45,781 | December 31, 2017: 60,197",
        "Goodwill | December 31, 2016: 3,784 | December 31, 2017: 13,350",  # the group ended at "Total"
    ]


def test_a_table_with_no_header_has_no_column_names():
    html = "<table><tr><td>Revenue</td><td>100</td><td>90</td></tr></table>"
    assert statement_rows(html) == ["Revenue | 100 | 90"]


def test_a_table_with_no_rows_or_no_figures_gives_no_lines():
    assert statement_rows("<table></table>") == []
    assert statement_rows("<table><tr><th>2019</th></tr><tr><td>Revenue:</td><td>$</td></tr></table>") == []

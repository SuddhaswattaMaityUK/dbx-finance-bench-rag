"""Tests for src/retrieval/scoring.py: the FinanceBench scores, no Databricks needed."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "retrieval"))

from scoring import answered, doc_hit, evidence_recall, mrr, number_match, page_hit  # noqa: E402

SOURCES = [  # what an agent returns, best first
    {"parent_id": "3M_2019_10K#121", "doc_name": "3M_2019_10K", "page_start": 58, "page_end": 58},
    {"parent_id": "3M_2018_10K#118", "doc_name": "3M_2018_10K", "page_start": 60, "page_end": 60},
    {"parent_id": "3M_2018_10K#117", "doc_name": "3M_2018_10K", "page_start": 59, "page_end": 61},
]


def test_retrieval_scores():
    assert doc_hit(SOURCES, "3M_2018_10K") == 1.0
    assert doc_hit(SOURCES, "BOEING_2022_10K") == 0.0
    assert page_hit(SOURCES, "3M_2018_10K", [60]) == 1.0
    assert page_hit(SOURCES, "3M_2018_10K", [58]) == 0.0  # page 58, but of the 2019 filing
    assert mrr(SOURCES, "3M_2018_10K", [60]) == 0.5  # the second source is the first to hold it
    assert mrr(SOURCES, "3M_2018_10K", [99]) == 0.0
    assert evidence_recall(SOURCES, "3M_2018_10K", [60, 61, 70]) == pytest.approx(2 / 3)


@pytest.mark.parametrize("answer, expected, score", [
    ("3M's purchases of PP&E were $1,577 million in 2018 [1].", "$1577.00", 1.0),
    ("Capital expenditure was $1.577 billion [1].", "$1577.00", 1.0),  # other units
    ("It was $1,373 million in 2017 [1].", "$1577.00", 0.0),  # the wrong year's number
    ("The quick ratio was 0.66 [2].", "0.66", 1.0),
    ("The operating margin was 24.3% in FY2022 [1].", "24.26%", 1.0),  # rounded
    ("Net loss was $(5,053) million [1].", "-$5053 million", 1.0),  # negative in parentheses
    ("Dividends grew 4% [3].", "0.04", 1.0),  # a percentage against a fraction
    ("The sources do not contain the answer [1].", "$1577.00", 0.0),  # [1] is a citation, not a number
    ("Yes, it is capital intensive [1].", "Yes. The company is capital intensive.", None),  # prose: not scored
    # only the final figure counts, not the inputs of the calculation
    ("Capex was $1,577 million in 2018 and $1,373 million in 2017 [1]. The change was 14.9%.", "$1577.00", 0.0),
    ("COGS was $16,830 million [7] and average inventory $2,694 million [1].\nTurnover = 16,830 / 2,694 = 6.25.\n"
     "The inventory turnover ratio for FY2019 is 6.25.", "6.25", 1.0),
    # a prose answer is not scored: its first number (982) is an input, not the answer
    ("The number of stores fell by 1.32% [1].", "Yes, a decline of 1.32% from 982 stores to 969.", None),
])
def test_number_match(answer, expected, score):
    assert number_match(answer, expected) == score


def test_answered():
    assert answered("Capital expenditure was $1,577 million [1].") == 1.0
    assert answered("The sources do not contain the answer.") == 0.0
    assert answered("") == 0.0  # a failed request: no answer


def test_a_failed_request_scores_zero():
    """A failed request is scored as no sources and an empty answer: 0.0, so it counts against the agent."""
    assert [doc_hit([], "3M_2018_10K"), page_hit([], "3M_2018_10K", [60]), mrr([], "3M_2018_10K", [60]),
            evidence_recall([], "3M_2018_10K", [60]), number_match("", "$1577.00"), answered("")] == [0.0] * 6
    assert number_match("", "Yes. The company is capital intensive.") is None  # a prose answer stays unscored

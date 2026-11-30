"""The FinanceBench scores of an agent's answer: plain Python, no LLM, unit-tested in tests/test_scoring.py.

Retrieval: did the sources the agent returns (the parents, best first) cover FinanceBench's evidence pages?
Answer: when FinanceBench's answer is a number (such as "$1577.00" or "24.26%"), is it the answer's final figure,
allowing for rounding and units? A prose answer ("Yes, a decline of 1.32% from 982 stores …") is not scored: its first
number is often an input or a year, not the answer, and judging prose needs a reader.

A request that failed scores as no sources and an empty answer: 0.0 on every score (number_match stays None for a text
answer), so a failure counts against the agent instead of being left out of its mean.
"""

import re

REL_TOL = 0.01  # 1%: FinanceBench rounds, and so do the filings
SCALES = {"trillion": 1e12, "billion": 1e9, "bn": 1e9, "million": 1e6, "mm": 1e6, "thousand": 1e3}
NUMBER = re.compile(r"(\()?(-)?\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(%|percent|trillion|billion|bn|million|mm|thousand)?",
                    re.IGNORECASE)
CITATION = re.compile(r"\[\d+(?:,\s*\d+)*\]")  # [1], [2, 3]: the agent's source markers, not numbers
FIGURE = re.compile(  # an answer that is only a number: "$1577.00", "24.26%", "-$5053 million"
    r"^\s*[-(]?\s*\$?\s*-?\s*[\d,]*\.?\d+\s*(%|percent|trillion|billion|bn|million|mm|thousand)?\s*\)?\.?\s*$",
    re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")  # a full stop then a space, or a line break: not 6.25
NO_ANSWER = ("do not contain", "does not contain", "not in the sources")  # how the system prompt says "I don't know"


# Retrieval


def covers(source: dict, doc_name: str, evidence_pages: list[int]) -> bool:
    """The source is from the question's filing and its pages hold an evidence page."""
    return source["doc_name"] == doc_name and any(
        source["page_start"] <= page <= source["page_end"] for page in evidence_pages)


def doc_hit(sources: list[dict], doc_name: str) -> float:
    """1.0 when any source is from the question's filing."""
    return float(any(source["doc_name"] == doc_name for source in sources))


def page_hit(sources: list[dict], doc_name: str, evidence_pages: list[int]) -> float:
    """1.0 when any source holds an evidence page."""
    return float(any(covers(source, doc_name, evidence_pages) for source in sources))


def mrr(sources: list[dict], doc_name: str, evidence_pages: list[int]) -> float:
    """1 / the rank of the first source holding an evidence page: 1.0 when it is first, 0.5 second, 0.0 never."""
    return next((1 / rank for rank, source in enumerate(sources, start=1)
                 if covers(source, doc_name, evidence_pages)), 0.0)


def evidence_recall(sources: list[dict], doc_name: str, evidence_pages: list[int]) -> float:
    """The share of the evidence pages that some source holds."""
    found = {page for source in sources if source["doc_name"] == doc_name
             for page in evidence_pages if source["page_start"] <= page <= source["page_end"]}
    return len(found) / len(evidence_pages)


# Answer


def numbers(text: str) -> list[tuple[float, bool]]:
    """Every number in a text, as (value, is_percent): million and billion applied, (1,234) read as negative."""
    found = []
    for paren, minus, digits, unit in NUMBER.findall(CITATION.sub(" ", text)):
        value = float(digits.replace(",", "")) * SCALES.get(unit.lower(), 1) * (-1 if paren or minus else 1)
        found.append((value, unit.lower() in ("%", "percent")))
    return found


def close(a: float, b: float) -> bool:
    return abs(a - b) <= REL_TOL * max(abs(a), abs(b)) or abs(a - b) < 1e-9


def same_number(expected: tuple[float, bool], got: tuple[float, bool]) -> bool:
    """Equal within REL_TOL, allowing the units to differ: $1,577 million = $1.577 billion = 1577.00 (in millions)."""
    (e, e_pct), (g, g_pct) = expected, got
    factors = [100, 0.01] if e_pct != g_pct else [1000.0 ** k for k in range(-4, 5)]  # 24% = 0.24
    return any(close(e, g * f) for f in factors)


def final_numbers(answer: str) -> list[tuple[float, bool]]:
    """The numbers of the answer's last sentence that has any: its final figure, not the inputs of a calculation."""
    with_numbers = [numbers(sentence) for sentence in SENTENCE_END.split(answer.strip())]
    return next((found for found in reversed(with_numbers) if found), [])


def number_match(answer: str, expected_answer: str) -> float | None:
    """1.0 when the answer's final figure is the expected answer's number, 0.0 when not, None when the expected answer
    is not a number.

    Only the last sentence with a number counts: an answer that lists every input of a calculation, or several
    candidates, does not pass on one of them. None (a prose answer) is not a score: MLflow leaves it out of the mean.
    """
    if not FIGURE.match(expected_answer):
        return None
    expected = numbers(expected_answer)[0]
    return float(any(same_number(expected, got) for got in final_numbers(answer)))


def answered(answer: str) -> float:
    """1.0 when the agent answered, 0.0 when it said the sources do not contain the answer or gave no answer at all."""
    return 0.0 if not answer.strip() or any(phrase in answer.lower() for phrase in NO_ANSWER) else 1.0

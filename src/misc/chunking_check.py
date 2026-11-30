"""Check a chunking without running the pipeline: how often plain vector search finds the evidence page.

For each of the 150 FinanceBench questions, the question is embedded and every child of its filing in
gold_embeddings is ranked by cosine similarity, as plain vector search would. The top TOP_K children's parents are
what an agent gives the LLM: parent_hit, the share of questions with an evidence page in one of them, is a quick
proxy for an agent's page_hit, with no keywords, no reranker and no LLM. On 2026-11-30, the children as they were
gave a child_hit of 0.58, where the agent with plain vector search (a_ann) had a page_hit of 0.573.

Two uses:
  python src/misc/chunking_check.py              # the children in gold_embeddings, with and without each kind
  python src/misc/chunking_check.py --candidate  # also a candidate: new children built in SQL, embedded on the fly

The candidate is how the row children of the financial statements were tested before gold_chunk built them: one
child per row of each table in a statement's section (CANDIDATE below). Change CANDIDATE to try another idea; it
must give child_id, doc_name, page_start, page_end and text. Embedding the candidate costs a few cents (about
13,000 rows for the 84 filings of the questions) and takes a few minutes on the warehouse.

Run with Databricks credentials (DATABRICKS_HOST and a token, or a configured profile): pip install databricks-sdk.
Only SELECT is needed, and the use of the embedding endpoint: nothing is written.
"""

import sys
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementState

WAREHOUSE_ID = "e0a76349473c22b9"  # Serverless Starter Warehouse
GOLD = "workspace.finance_bench_gold"
QUESTIONS = "workspace.finance_bench_ml.financebench_questions"
ENDPOINT = "databricks-gte-large-en"  # the model gold_embed used
TOP_K = 10  # the agents search 10 children

# A candidate: one child per row of a table in a financial statement's section (as tested on 2026-11-30)
STATEMENT = """CASE
  WHEN lower(p.header) RLIKE 'comprehensive' THEN NULL
  WHEN lower(p.header) RLIKE 'balance sheets?|financial position|financial condition'
    THEN 'Balance sheet (statement of financial position)'
  WHEN lower(p.header) RLIKE 'cash flows?' THEN 'Cash flow statement (statement of cash flows)'
  WHEN lower(p.header) RLIKE 'statements? of (consolidated )?(income|operations|earnings)|income statements?'
    THEN 'Income statement (statement of income, statement of operations, P&L)'
  END"""
CANDIDATE = f"""
SELECT concat(child_id, '#', pos) AS child_id, parent_id, doc_name, page_start, page_end,
       concat(doc_name, ' | ', header, ' | ', statement, '\\n', columns, '\\n',
              regexp_replace(regexp_replace(row_html, '</t[dh]>', ' | '), '<[^>]+>', '')) AS text
FROM (
  SELECT c.child_id, c.parent_id, c.doc_name, c.page_start, c.page_end, p.header, {STATEMENT} AS statement,
         array_join(regexp_extract_all(c.text, '<th[^>]*>([^<]*[A-Za-z0-9][^<]*)</th>', 1), ' | ') AS columns,
         posexplode(regexp_extract_all(c.text, '(<tr>.*?</tr>)', 1)) AS (pos, row_html)
  FROM {GOLD}.gold_children c JOIN {GOLD}.gold_parents p USING (parent_id)
  WHERE c.kind = 'table' AND c.doc_name IN (SELECT doc_name FROM {QUESTIONS}))
WHERE statement IS NOT NULL AND row_html RLIKE '<td'"""


def cosine(a: str, b: str) -> str:
    dot = f"aggregate(zip_with({a}, {b}, (x, y) -> x * y), 0D, (s, v) -> s + v)"
    norm = lambda v: f"sqrt(aggregate(transform({v}, x -> x * x), 0D, (s, n) -> s + n))"  # noqa: E731
    return f"{dot} / ({norm(a)} * {norm(b)})"


def check_sql(candidate: bool) -> str:
    """One row per set of child kinds and question type (and all), with three measures:

    - child_hit: a child on an evidence page is among the top TOP_K children;
    - parent_hit: an evidence page is in a parent of the top TOP_K children: what an agent gives the LLM, and the
      proxy for its page_hit (many children of one parent, such as a statement's rows, leave fewer parents);
    - parents: how many different parents the top TOP_K children have.
    """
    extra = f"""UNION ALL
  SELECT child_id, parent_id, doc_name, 'candidate' AS kind, page_start, page_end,
         ai_query('{ENDPOINT}', text) AS embedding
  FROM ({CANDIDATE})""" if candidate else ""
    return f"""
WITH questions AS (
  SELECT financebench_id, doc_name, question_type, ai_query('{ENDPOINT}', question) AS qv,
         transform(filter(evidence, e -> e.doc_name = doc_name), e -> int(e.evidence_page_num) + 1) AS pages
  FROM {QUESTIONS}),
children AS (
  SELECT child_id, parent_id, doc_name, kind, page_start, page_end, embedding FROM {GOLD}.gold_embeddings
  WHERE doc_name IN (SELECT doc_name FROM questions)
  {extra}),
scored AS (
  SELECT q.financebench_id, q.question_type, q.pages, c.kind, c.parent_id, {cosine('q.qv', 'c.embedding')} AS score,
         exists(q.pages, p -> p BETWEEN c.page_start AND c.page_end) AS evidence
  FROM questions q JOIN children c USING (doc_name)),
kind_sets AS (  -- all the kinds, and each kind left out in turn
  SELECT concat('all but ', kind) AS kind_set, filter(kinds, k -> k != kind) AS kinds
  FROM (SELECT collect_set(kind) AS kinds FROM scored) LATERAL VIEW explode(kinds) t AS kind
  UNION ALL SELECT 'all', collect_set(kind) FROM scored),
top AS (
  SELECT * FROM (
    SELECT k.kind_set, s.financebench_id, s.question_type, s.pages, s.parent_id, s.evidence,
           row_number() OVER (PARTITION BY k.kind_set, s.financebench_id ORDER BY s.score DESC) AS rank
    FROM scored s JOIN kind_sets k ON array_contains(k.kinds, s.kind))
  WHERE rank <= {TOP_K}),
per_question AS (
  SELECT t.kind_set, t.financebench_id, t.question_type, max(t.evidence) AS child_hit,
         count(DISTINCT t.parent_id) AS parents,
         max(exists(t.pages, pg -> pg BETWEEN p.page_start AND p.page_end)) AS parent_hit
  FROM top t JOIN {GOLD}.gold_parents p USING (parent_id) GROUP BY ALL)
SELECT kind_set, coalesce(question_type, 'all') AS question_type, count(*) AS questions,
       round(avg(int(child_hit)), 3) AS child_hit, round(avg(int(parent_hit)), 3) AS parent_hit,
       round(avg(parents), 1) AS parents
FROM per_question GROUP BY kind_set, ROLLUP(question_type) ORDER BY kind_set, question_type"""


if __name__ == "__main__":
    w = WorkspaceClient()
    r = w.statement_execution.execute_statement(warehouse_id=WAREHOUSE_ID, wait_timeout="0s",
                                                statement=check_sql("--candidate" in sys.argv[1:]))
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        time.sleep(10)
        r = w.statement_execution.get_statement(r.statement_id)
    assert r.status.state == StatementState.SUCCEEDED, r.status.error
    columns = [c.name for c in r.manifest.schema.columns]
    rows = r.result.data_array or []
    widths = [max(len(str(v)) for v in [c] + [row[i] for row in rows]) for i, c in enumerate(columns)]
    for row in [columns] + rows:
        print("  ".join(str(v).ljust(n) for v, n in zip(row, widths)))

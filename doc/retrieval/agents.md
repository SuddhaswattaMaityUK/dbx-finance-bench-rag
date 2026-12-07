# FinanceBench RAG Agent: retrieval, generation and evaluation

Stages 3 and 4, after indexing. Job `retrieval`, schema `finance_bench_ml`.

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The job retrieval](../images/ml_flow.png)

![The job retrieval in Databricks, every task succeeded](../databricks_ui/retrieval_job_run.png)
<sub>The run in dev on 2026-11-29: the vector index took 39 min, scoring 58 min (150 questions × 4 agents, before `d`
was retired).</sub>

![The job retrieval in Databricks: questions, vector_index, deploy_agents, score_agents, teardown, all succeeded](../databricks_ui/retrieval_pipeline.png)
<sub>The run in dev with six agents: the vector index took 34 min, deploying 10 min, scoring 1 h 9 min (150 questions ×
6 agents), teardown 1 min.</sub>

What the job leaves in `finance_bench_ml`:

| Asset | What |
| --- | --- |
| `financebench_questions`, volume `questions` | the benchmark |
| `agent_scores` | the scores: one row per run, agent and question |
| models `financebench_rag_*` | the agents (Catalog Explorer also lists each under Functions) |
| `children_index` | the vector index, only during a run: teardown deletes it |

Everything else is in the MLflow experiment: the traces, with every request, response and error.

## The agent

![One question through an agent](../images/agent.png)

One file, [src/retrieval/agent.py](../../src/retrieval/agent.py): an MLflow `ResponsesAgent`, one LangChain pipeline.
Children are searched, their **parents** are read (LangChain's `MultiVectorRetriever`), the LLM answers and cites them.

![An MLflow trace: predict, retrieve, MultiVectorRetriever, format_sources, ChatDatabricks](../databricks_ui/agent_trace.png)
<sub>A trace on the `c_rerank_children` endpoint: each LangChain step is a span. Retrieval 1.3 s, the LLM 3.8 s.</sub>

## Six agents, one file

![The agents, each adding one step](../images/agents.png)

| Agent | Before the search (stage 0) | Extra cost per question |
| --- | --- | --- |
| `a_ann` | – | – |
| `b_hybrid` | – | – |
| `c_rerank_children` | – | the Databricks Reranker |
| ~~`d_rerank_both`~~ retired | – | the reranker + **1 LLM call** over whole sections |
| `e_hyde` | an LLM writes a passage as a filing would answer; its embedding is searched | the reranker + 1 short LLM call |
| `f_multi_query` | an LLM writes 3 search queries; each is searched and reranked, the lists fused (reciprocal rank fusion) | the reranker × 3 + 1 short LLM call |
| `g_calculator` | as `f`; then the LLM works out every sum with a `calculate` tool (arithmetic only), up to 5 rounds | as `f` + 1 LLM call per round |

**Scoring and proving** (run of 2026-12-01, from the MLflow experiment's `score_*_filtered` runs; 0 errors):

| Agent | What it does | page_hit | evidence_recall | mrr | right number (52) | answered | median s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `a_ann` | Plain vector search | 0.767 | 0.686 | 0.478 | 0.481 | 0.820 | 4.2 |
| `b_hybrid` | + keyword search | 0.773 | 0.703 | 0.508 | 0.577 | 0.840 | 3.6 |
| `c_rerank_children` | + the Databricks Reranker | 0.867 | 0.810 | 0.619 | 0.635 | 0.860 | 5.2 |
| `e_hyde` | `c`, searching a passage an LLM writes | 0.907 | 0.870 | **0.640** | 0.731 | 0.920 | 11.2 |
| `f_multi_query` | `c`, with 3 searches an LLM writes, merged | 0.927 | **0.906** | 0.580 | **0.808** | **0.980** | 7.0 |
| `g_calculator` | `f` + a calculator tool | **0.933** | 0.902 | 0.601 | 0.731 | 0.947 | 8.4 |

**What the statements' row children changed** (the run before them, 2026-11-30 22:00, against this one): gold now
also has one child per row of each balance sheet, cash flow statement and income statement
([src/gold/chunk.ipynb](../../src/gold/chunk.ipynb)).

| Agent | What it does | page_hit | evidence_recall | right number (52) | answered |
| --- | --- | --- | --- | --- | --- |
| `a_ann` | Plain vector search | 0.573 → 0.767 | 0.533 → 0.686 | 0.481 → 0.481 | 0.773 → 0.820 |
| `b_hybrid` | + keyword search | 0.560 → 0.773 | 0.523 → 0.703 | 0.519 → 0.577 | 0.773 → 0.840 |
| `c_rerank_children` | + the Databricks Reranker | 0.760 → 0.867 | 0.717 → 0.810 | 0.615 → 0.635 | 0.853 → 0.860 |
| `e_hyde` | `c`, searching a passage an LLM writes | 0.767 → 0.907 | 0.740 → 0.870 | 0.750 → 0.731 | 0.893 → 0.920 |
| `f_multi_query` | `c`, with 3 searches an LLM writes | 0.847 → 0.927 | 0.804 → 0.906 | **0.654 → 0.808** | 0.893 → 0.980 |
| `g_calculator` | `f` + a calculator tool | 0.833 → 0.933 | 0.791 → 0.902 | 0.692 → 0.731 | 0.933 → 0.947 |

Every agent finds the evidence more often, but only the multi-query agents turn it into many more right numbers. A
metric question such as Amazon's days payable outstanding needs the balance sheet (accounts payable, inventory) and
the income statement (cost of sales). One search, made from the whole question, lands on one of them; `f`'s three
searches find a row in each. On that question `f` now reads both statements and answers 93.84 days (expected 93.86),
where before it said the sources did not hold the figures.

The gain is largest on the vague questions too: "domain-relevant" ones ("Is 3M capital intensive?") found the evidence
page for 76% with `c`, 84% with `e`, 92% with `f`. HyDE keeps the question for the keywords and the Reranker, so an
invented number in its passage cannot steer them.

`e`, `f` and `g` search with text an LLM writes, so their scores move a few points from run to run; one right number
is about 2 points.

**The calculator did not help.** `g` uses `f`'s retrieval, then does its sums with a tool. In the run before the row
children it got 36 of 52 right numbers against `f`'s 34, but on the questions where both found the evidence page, 26
against 27; in this run, 38 against 42. The answers they differ on are not arithmetic slips: one of them takes a
different figure from the filing (for example $787.2 million for the year-end net receivables of $1,615.9 million).

**MRR is lower than page_hit** because the evidence is often second or third: an MD&A section that discusses the
same figure ranks above the statement. The LLM reads all the parents found (6 to 8), and `f` gives the right number
about as often with the evidence 1st as 4th, so the order matters little here; it would if fewer parents were read.

**Why `d` was retired.** Its LLM list reranker puts every parent, each a whole section, in one prompt: about 188 s per
answer against 34 s for `c`. Its endpoint, sent several questions at once, refused 68 of 150 (429, "too many
concurrent requests"). On the 82 it answered it found the evidence less often than `c` (0.67 against 0.76) and gave
the right number less often (0.58 against 0.63); only the evidence's rank was better (MRR 0.55 against 0.45).
`agent.py` keeps the option (`rerank_parents`): [deploy_agents](../../src/retrieval/deploy_agents.ipynb) says how to
turn it back on.

## Deployment

![From agent.py to six deployed agents](../images/deployment.png)

Each agent: a copy of `agent.py` with its own config → a Unity Catalog model in `finance_bench_ml` → a **new** serving
endpoint and Review App. Each takes about 7 minutes, most of it building the container, so all are started together
and then waited on: 6 agents in 10.7 minutes on 2026-11-30, where 5 one at a time took about 35. Teardown
deletes them after scoring: without the index they cannot answer, and updating an endpoint in a later run failed 7
times in 9 ("Credentials required by served entity … failed to generate"), while every new one worked. `score_agents`
finds each endpoint from its model's deployments (`agents.get_deployments`).

![The agents' models in Unity Catalog](../databricks_ui/registered_models.png)

![Agent versions in the MLflow experiment: v1 and v2 of each agent](../databricks_ui/agent_versions.png)
<sub>2026-11-29, with `d` still deployed. Each run of `deploy_agents` registers a new version of every agent and points its
endpoint at it.</sub>

`agents.deploy` also turns on a log of every request and response, a `<model>_payload` table per endpoint.
`deploy_agents` turns it off and teardown drops the tables: the MLflow traces hold the same.

The endpoints are listed under **Legacy** on the Agents page: Databricks now calls agents on Model Serving
(`agents.deploy`) legacy, in favour of Agent Runtime (Databricks Apps). They are kept here because an endpoint costs
nothing once deleted and little while it serves a run; an app is billed while it runs.

## MLflow

Experiment `/Shared/financebench_agents`:

| Where | What |
| --- | --- |
| runs `agent_<name>` | the deployed model: code, config, resources |
| runs `score_<name>` | one scoring run: the scores' means as metrics |
| Traces | one per question: what was retrieved, what the LLM saw and said, or the error |

![The MLflow experiment's runs: score_<name> runs with their dataset, agent_<name> runs with their registered model](../databricks_ui/training_runs.png)
<sub>The experiment's runs: each `retrieval` run adds an `agent_<name>` run per agent, linked to its model version in
Unity Catalog, and a `score_<name>` run per agent, on the dataset of questions.</sub>

![An MLflow trace of f_multi_query: the question, the answer and its sources](../databricks_ui/multi_query_retrieval.png)
<sub>One trace of `f_multi_query`: Kraft Heinz's FY2019 inventory turnover, COGS from the income statement and the
inventories from the balance sheet, 6.25, in 6.7 s.</sub>

## Evaluation

![How the agents are scored](../images/scoring.png)

No LLM judge: [scoring.py](../../src/retrieval/scoring.py), unit-tested.

| Score | Question it answers |
| --- | --- |
| `page_hit` | Was an evidence page retrieved? |
| `mrr` | How high was it ranked? (1.0 = first) |
| `evidence_recall` | How much of the evidence was retrieved? |
| `doc_hit` | Was the right filing retrieved? |
| `number_match` | Does the answer state FinanceBench's number? (1% tolerance, units converted) |
| `answered` | Did the agent answer at all? |

**A failed request scores 0.0** on every score, so it counts against the agent, and it fails the task once the scores
are written. Questions are sent 4 at a time (what a Small endpoint serves), and a refused one is tried again up to 10
times.

Results: `agent_scores`, one row per run, agent and question:

| Column | Example |
| --- | --- |
| `run_id`, `agent`, `filtered`, `scored_at` | `0d92…`, `c_rerank_children`, true, 2026-11-29 22:17 |
| `financebench_id`, `question_type`, `doc_name` | `financebench_id_00460`, novel-generated, `BESTBUY_2024Q2_10Q` |
| `question`, `expected_answer` | Was there any change in the number of Best Buy stores …?, Yes, … 1.32% from 982 stores … to 969 … |
| `evidence_pages` | [17] |
| `state` | `OK` (or `ERROR`: the error is in the trace) |
| `answer` | According to source [1], … 907 Best Buy stores, and … 930 … a decrease of 23 Best Buy stores [1]. |
| `sources` | `[{BESTBUY_2024Q2_10Q#45, BESTBUY_2024Q2_10Q, 17, 18}, …]`: the parents the LLM read, best first |
| `seconds` | 222.7 |
| `doc_hit`, `page_hit`, `mrr`, `evidence_recall`, `number_match`, `answered` | 1.0, 1.0, 1.0, 1.0, **0.0**, 1.0 |
| `trace_id` | `tr-ec2c…` |

The evidence page was found and ranked first, but the answer gives other store counts than FinanceBench and no 1.32%:
`number_match` is 0.0.

![The evaluation runs in MLflow, one per agent](../databricks_ui/evaluation_runs.png)
<sub>The scoring runs in the MLflow experiment, 2026-11-29. `d`'s metrics there leave out its 68 failed questions: the
scoring that counts them as 0.0 came after.</sub>

![MLflow evaluation runs across all runs: the five scores' means per run](../databricks_ui/scoring.png)
<sub>All scoring runs, earliest to latest. The top six rows are the run of 2026-12-01 with the statements' row
children; the six below them, the run before.</sub>

<details>
<summary>SQL: the agents side by side, latest run</summary>

```sql
WITH latest AS (SELECT agent, max_by(run_id, scored_at) AS run_id
                FROM workspace.finance_bench_ml.agent_scores GROUP BY agent)
SELECT agent, count(*) AS questions, count_if(state = 'ERROR') AS errors,
       round(avg(page_hit), 3) AS page_hit, round(avg(mrr), 3) AS mrr, round(avg(number_match), 3) AS number_match,
       round(percentile(CASE WHEN state = 'OK' THEN seconds END, 0.5), 1) AS median_seconds
FROM workspace.finance_bench_ml.agent_scores JOIN latest USING (agent, run_id)
GROUP BY agent ORDER BY number_match DESC;
```
</details>

## Budget

![What keeps the costs down](../images/costs.png)

![Is the list reranker worth it?](../images/budget.png)

| Lever | Saves |
| --- | --- |
| Embed once | vectors reused by the index; no embedding to rebuild it |
| Triggered index | no sync pipeline between runs |
| Teardown | the Vector Search endpoint and index are deleted after every run, and rebuilt from the stored vectors on the next |
| Agents per run | their endpoints exist only while a run needs them, then are deleted |
| No LLM judge | no judge call per question |
| `MAX_QUESTIONS` | a small run (such as 20) before a full one, when testing a change |
| Llama 3.3 70B | an open, Databricks-hosted model |

What a run cost: `python doc/results/bill.py 2026-11-29` (a day, UTC, list prices; the billing table lags a few hours).
2026-11-29, with two runs of the job `retrieval`: **$9.25** (44.1 DBUs), of which the SQL warehouse (reading parents) $4.31,
Vector Search $1.90, the agents' endpoints $1.42 and the job's compute $1.27.

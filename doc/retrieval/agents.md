# FinanceBench RAG Agent: retrieval, generation and evaluation

Stages 3 and 4, after indexing. Job `retrieval`, schema `finance_bench_ml`.

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The job retrieval](../images/ml_flow.png)

![The job retrieval in Databricks, every task succeeded](../databricks_ui/retrieval_job_run.png)
<sub>The run in dev on 2026-11-29: the vector index took 39 min, scoring 58 min (150 questions × 4 agents, before `d`
was retired).</sub>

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

**Results** (one run, 2026-11-30, from the MLflow experiment's `score_*_filtered` runs; 0 errors):

| Agent | page_hit | evidence_recall | mrr | right number (52) | answered | median s |
| --- | --- | --- | --- | --- | --- | --- |
| `a_ann` | 0.573 | 0.533 | 0.354 | 0.481 | 0.773 | 3.9 |
| `b_hybrid` | 0.560 | 0.523 | 0.335 | 0.519 | 0.773 | 3.9 |
| `c_rerank_children` | 0.760 | 0.717 | 0.450 | 0.615 | 0.853 | 4.5 |
| `e_hyde` | 0.767 | 0.740 | 0.449 | **0.750** | 0.893 | 7.8 |
| `f_multi_query` | **0.847** | **0.804** | **0.469** | 0.654 | 0.893 | 5.8 |
| `g_calculator` | 0.833 | 0.791 | 0.451 | 0.692 | **0.933** | 7.4 |

The gain is on the vague questions: "domain-relevant" ones ("Is 3M capital intensive?") found the evidence page for
60% with `c`, 68% with `e`, 84% with `f`. Multi-query also finds more of the evidence spread over several pages.
HyDE keeps the question for the keywords and the Reranker, so an invented number in its passage cannot steer them.

`e`, `f` and `g` search with text an LLM writes, so their scores move from run to run: in the run before, `f` found
the evidence page for 0.887 and gave the right number for 0.712, `e` for 0.820 and 0.712. One right number is about
2 points, so `e`'s lead on right numbers here is 5 questions and not settled; `f`'s lead on finding the evidence held
in both runs.

**The calculator did not help.** `g` uses `f`'s retrieval, then does its sums with a tool. It got 36 of the 52 number
questions right against `f`'s 34, but on the 36 where both found the evidence page, 26 against 27. The answers they
differ on are not arithmetic slips: in 4 of the 5, one of them took a different figure from the filing (for example $787.2 million for
the year-end net receivables of $1,615.9 million), or, once, `f` said it could not find a figure that `g` found. The
remaining errors are in reading the right line of a table, so the next lever is chunking and table reading, not
arithmetic.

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

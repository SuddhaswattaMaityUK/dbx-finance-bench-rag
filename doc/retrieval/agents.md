# FinanceBench RAG Agent: retrieval, generation and evaluation

Stages 3 and 4, after indexing. Job `retrieval`, schema `finance_bench_ml`.

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The job retrieval](../images/ml_flow.png)

## The agent

![One question through an agent](../images/agent.png)

One file, [src/retrieval/agent.py](../../src/retrieval/agent.py): an MLflow `ResponsesAgent`, one LangChain pipeline.
Children are searched, their **parents** are read (LangChain's `MultiVectorRetriever`), the LLM answers and cites them.

## Four agents, one file

![The four agents](../images/agents.png)

| Agent | Extra cost per question |
| --- | --- |
| `a_ann` | – |
| `b_hybrid` | – |
| `c_rerank_children` | the Databricks Reranker |
| `d_rerank_both` | the reranker + **1 LLM call** |

## Deployment

![From agent.py to four deployed agents](../images/deployment.png)

Each agent: a copy of `agent.py` with its own config → a Unity Catalog model in `finance_bench_ml` → a serving
endpoint (scaled to zero when idle) and a Review App.

## MLflow

Experiment `/Shared/financebench_agents`:

| Where | What |
| --- | --- |
| runs `agent_<name>` | the deployed model: code, config, resources |
| runs `score_<name>` | the scores of one scoring run |
| Traces | one per question: what was retrieved, what the LLM saw and said |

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

Results: `agent_scores` (one row per agent and run), `agent_question_scores` (one row per question).

<details>
<summary>SQL: the agents side by side</summary>

```sql
SELECT agent, filtered, questions, round(page_hit_mean, 3) AS page_hit, round(mrr_mean, 3) AS mrr,
       round(number_match_mean, 3) AS number_match, scored_at
FROM workspace.finance_bench_ml.agent_scores ORDER BY scored_at DESC, number_match DESC;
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
| Scale to zero | idle agents cost nothing |
| No LLM judge | no judge call per question |
| `MAX_QUESTIONS` | a small run (such as 20) before a full one, when testing a change |
| Llama 3.3 70B | an open, Databricks-hosted model |

What a run cost: `python doc/results/bill.py 2026-11-29` (a day, UTC, list prices; the billing table lags a few hours).

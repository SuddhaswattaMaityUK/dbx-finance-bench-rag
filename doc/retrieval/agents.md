# FinanceBench RAG Agent: retrieval, generation and evaluation

Stages 3 and 4, after indexing. Job `retrieval`, schema `finance_bench_ml`.

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The job retrieval](../images/ml_flow.png)

![The job retrieval in Databricks, every task succeeded](../databricks_ui/retrieval_job_run.png)
<sub>The last run in dev, 2026-11-29: the vector index took 39 min, scoring 58 min (150 questions × 4 agents).</sub>

What the job leaves in `finance_bench_ml`:

<img src="../databricks_ui/ml_schema.png" alt="The schema finance_bench_ml in Catalog Explorer" width="360">

| Asset | What |
| --- | --- |
| `financebench_questions`, volume `questions` | the benchmark |
| `children_index` | the vector index (deleted by teardown after each run) |
| `agent_endpoints` | each deployment: agent, model version, endpoint |
| `agent_scores`, `agent_question_scores` | the scores |
| models `financebench_rag_*` | the four agents |
| tables `financebench_rag_*_payload` | each endpoint's requests and responses, logged by the deployment |

## The agent

![One question through an agent](../images/agent.png)

One file, [src/retrieval/agent.py](../../src/retrieval/agent.py): an MLflow `ResponsesAgent`, one LangChain pipeline.
Children are searched, their **parents** are read (LangChain's `MultiVectorRetriever`), the LLM answers and cites them.

![An MLflow trace: predict, retrieve, MultiVectorRetriever, format_sources, ChatDatabricks](../databricks_ui/agent_trace.png)
<sub>A trace on the `c_rerank_children` endpoint: each LangChain step is a span. Retrieval 1.3 s, the LLM 3.8 s.</sub>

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

![The four agents' models in Unity Catalog](../databricks_ui/registered_models.png)

![Agent versions in the MLflow experiment: v1 and v2 of each agent](../databricks_ui/agent_versions.png)
<sub>Each run of `deploy_agents` registers a new version of every agent and points its endpoint at it.</sub>

![The table agent_endpoints](../databricks_ui/agent_endpoints_table.png)
<sub>`agent_endpoints`: one row per agent and deployment. `score_agents` scores the latest.</sub>

The endpoints are listed under **Legacy** on the Agents page: Databricks now calls agents on Model Serving
(`agents.deploy`) legacy, in favour of Agent Runtime (Databricks Apps). They are kept here because they scale to zero:
an app is billed while it runs.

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

![The evaluation runs in MLflow, one per agent](../databricks_ui/evaluation_runs.png)
<sub>The same scores in the MLflow experiment: `score_<agent>_filtered`, one run per agent.</sub>

![A row of agent_question_scores: the request and the agent's response, with its sources](../databricks_ui/question_scores_row.png)
<sub>One row of `agent_question_scores`: the request (question and filing) and the response. `custom_outputs.sources`
lists the parents given to the LLM, best first: the retrieval scores are computed from it.</sub>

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

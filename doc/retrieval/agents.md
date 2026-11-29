# FinanceBench RAG Agent: retrieval, MLflow and scoring

The ML stage, after gold. The job `retrieval` builds a search index on the gold chunks, deploys one **agent** per
retrieval method, sends every agent the same FinanceBench questions, and **scores** the answers, with everything tracked
in **MLflow**. All of it runs within a **budget**: each part that costs money is either used once, stopped when idle,
or switched on only where the scores show it pays.

It writes only to the ML schema, `workspace.finance_bench_ml`, and reads gold.

## The whole flow

**Reading the flowcharts:** rounded ends = start or end, rectangle = a step, diamond = a decision (yes / no), cylinder = stored data, parallelogram = input or output.

![The ML stage: gold, the ML schema, Model Serving and MLflow](../../doc/images/ml_flow.png)

<sub>Source: [doc/diagrams/ml_flow.mmd](../../doc/diagrams/ml_flow.mmd), rendered by [doc/diagrams/render.sh](../../doc/diagrams/render.sh).</sub>

| Task | Does | Writes |
| --- | --- | --- |
| `questions` | Loads FinanceBench's questions, with their answers and evidence pages | `financebench_questions` |
| `vector_index` | Starts (or creates) the Vector Search endpoint, syncs (or creates) the index | `children_index` |
| `deploy_agents` | Logs, registers and deploys one agent per method | 4 models, 4 endpoints, `agent_endpoints` |
| `score_agents` | Sends every agent the same questions and scores the answers | MLflow runs and traces, `agent_scores`, `agent_question_scores` |
| `teardown` | Stops the Vector Search endpoint, even if a task failed | – |

## The agent

One file, [src/retrieval/agent.py](../../src/retrieval/agent.py), an MLflow `ResponsesAgent`. A question goes through one
LangChain pipeline:

![One question through the agent](../../doc/images/agent.png)

<sub>Source: [doc/diagrams/agent.mmd](../../doc/diagrams/agent.mmd), rendered by [doc/diagrams/render.sh](../../doc/diagrams/render.sh).</sub>

The reranking steps and the answer are the ones that cost per question beyond the search itself.

- **Children** are found by `ChildIndex`, a LangChain `VectorStore` on the Vector Search index. A hybrid search adds a
  keyword match to the vector match, which helps with company names and line items.
- **Parents** come from LangChain's **parent-child retrieval**, `MultiVectorRetriever`: the children's `parent_id`s,
  each once, in rank order, read from `ParentStore` (`gold_parents`, through a SQL warehouse). The LLM reads whole
  sections and tables; the search only had to find a small piece of them.
- **The answer** cites its sources as `[n]`. The response carries `custom_outputs.sources`: the parents the LLM read,
  with their filing and pages. That is what the scores are computed from.

### Four agents, one file

Each agent is the same code with a different `model_config`. Each changes one thing from the one before it, so their
scores show what each change is worth:

| Agent | Search | Stage 1: rerank children | Stage 2: rerank parents | Extra cost per question |
| --- | --- | --- | --- | --- |
| `a_ann` | vectors only | – | – | – |
| `b_hybrid` | vectors + keywords | – | – | – |
| `c_rerank_children` | vectors + keywords | Databricks Reranker | – | the reranker |
| `d_rerank_both` | vectors + keywords | Databricks Reranker | `LLMListwiseRerank` | the reranker + **1 LLM call** |

## Deployment

![From agent.py to four deployed agents](../../doc/images/deployment.png)

<sub>Source: [doc/diagrams/deployment.mmd](../../doc/diagrams/deployment.mmd), rendered by [doc/diagrams/render.sh](../../doc/diagrams/render.sh).</sub>

- **Models from code.** `log_model` saves a copy of `agent.py` with the agent's config; it is not run as a script. A
  serving endpoint imports it, `ModelConfig` hands it that agent's settings, and `set_model` registers the agent.
- **Resources.** Each model lists what it may use (the embedding and LLM endpoints, the index, the warehouse,
  `gold_parents`), and Databricks gives its endpoint credentials for exactly those.
- **One model per agent,** so each has its own endpoint. Every deploy adds a new version; a running agent keeps the
  copy it was deployed with until the next deploy.
- **The Review App** that `agents.deploy` creates is a chat page per agent, for trying questions by hand.

## Tracking with MLflow

Everything is in the experiment `/Shared/financebench_agents`:

| What | Where | Holds |
| --- | --- | --- |
| Deployed agents | runs `agent_<name>` | The logged model: the copy of `agent.py`, its config, requirements, resources |
| Scoring runs | runs `score_<name>[_filtered]` | Parameters (agent, endpoint, questions) and the mean of every score |
| Traces | the experiment's Traces tab | One per question: the retriever span with the parents it returned, the LLM span with its prompt and answer |
| Registered models | Catalog → `finance_bench_ml` → Models | One model per agent, a version per deploy |

A trace answers "why did this agent get this question wrong": whether the evidence page was ever retrieved, and what the
LLM was given.

## Scoring

The point of the stage: **which retrieval method answers FinanceBench best, for what it costs.**
[score_agents.ipynb](../../src/retrieval/score_agents.ipynb) sends every agent the same questions through its serving
endpoint, exactly as a user would, and scores each response with
[scoring.py](../../src/retrieval/scoring.py), unit-tested in [tests/test_scoring.py](../../tests/test_scoring.py).

![How the agents are scored](../../doc/images/scoring.png)

<sub>Source: [doc/diagrams/scoring.mmd](../../doc/diagrams/scoring.mmd), rendered by [doc/diagrams/render.sh](../../doc/diagrams/render.sh).</sub>

### What is scored

FinanceBench gives each question its filing, its evidence pages and its answer, so the scores need **no LLM judge**:

| Score | Measures | Covers |
| --- | --- | --- |
| `doc_hit` | A source is from the question's filing | Every question |
| `page_hit` | A source holds an evidence page | Every question |
| `mrr` | 1 / the rank of the first source with evidence: did it come first? | Every question |
| `evidence_recall` | The share of the evidence pages found | Every question |
| `number_match` | The answer states FinanceBench's number: 1% tolerance, units converted ($1,577 million = $1.577 billion), negatives in parentheses | Questions whose answer has a number |
| `answered` | The agent answered instead of saying the sources do not have it | Every question |

`number_match` is `None` for a text answer (yes/no, explanations), and MLflow leaves those out of its mean, so a text
question neither passes nor fails it.

### How to choose an agent

1. **Retrieval first.** Compare `page_hit` and `mrr`: an agent that does not find the evidence cannot answer from it.
2. **Then the answer.** `number_match` among the agents whose retrieval is close.
3. **Then the cost.** Take the cheapest agent within a point or two of the best (see [Budget constraints](#budget-constraints)).
4. **Look at the misses.** `agent_question_scores` shows which questions each agent fails, by `question_type`; the trace
   shows whether the evidence was ever found.

```sql
-- The agents side by side, latest run first
SELECT agent, filtered, questions, round(page_hit_mean, 3) AS page_hit, round(mrr_mean, 3) AS mrr,
       round(number_match_mean, 3) AS number_match, scored_at
FROM workspace.finance_bench_ml.agent_scores ORDER BY scored_at DESC, number_match DESC;

-- What one agent missed in its latest run
SELECT financebench_id, question_type, page_hit, number_match, response
FROM workspace.finance_bench_ml.agent_question_scores
WHERE agent = 'c_rerank_children' AND (page_hit = '0.0' OR number_match = '0.0')
  AND scored_at = (SELECT max(scored_at) FROM workspace.finance_bench_ml.agent_question_scores
                   WHERE agent = 'c_rerank_children');
```

Two settings: `MAX_QUESTIONS` (20 for a quick run, `None` for all) and `FILTERED` (`True`: the agent is given the
question's filing, which tests finding the page; `False`: it searches every filing, which also tests finding the
filing). Both runs are kept, with `filtered` as a column.

## Budget constraints

The project runs on a small budget (Databricks Free Edition), so every part that costs money is paid once, stopped
when idle, or switched on only where the scores show it is worth it.

| Lever | What it saves |
| --- | --- |
| **Embed once** | Vectors live in `gold_embeddings`, embedded once per child and again only when its text changes. The index uses them (self-managed embeddings), so rebuilding the index costs no embedding |
| **Triggered index** | The index syncs only when `vector_index` runs, not continuously: no sync pipeline billed between runs |
| **Teardown** | The Vector Search endpoint is billed per hour while it exists; `teardown` stops it after every run, even a failed one |
| **Scale to zero** | The agents' serving endpoints stop when idle |
| **No LLM judge** | Scores are plain Python: no judge model call per question and score |
| **Small runs first** | `MAX_QUESTIONS = 20` before a full run of about 148 questions |
| **Open models** | Answers and reranking use a Databricks-hosted Llama 3.3 70B |
| **Repair only what broke** | Silver re-parses only parts that lost pages to the parser's rate limit; gold re-chunks and re-embeds only what changed |

### Example: is the list reranker worth it?

Agent `d_rerank_both` adds `LLMListwiseRerank`: an LLM reads the parents and orders them, keeping the best 4. It is
the only method with an **extra LLM call per question**, so it has to earn it:

| | `c_rerank_children` | `d_rerank_both` |
| --- | --- | --- |
| LLM calls per question | 1 (the answer) | **2** (the reranking + the answer) |
| What the answer LLM reads | Every parent of the top 10 children (usually 3 to 6) | The best 4 |
| When it is worth it | – | If `mrr` and `number_match` beat agent c by more than the extra call costs |

The decision comes from `agent_scores`, not from intuition: if d's scores are within a point of c's, the reranking is
not worth a second LLM call on every question, and agent c is the one to keep. If d is clearly better, the extra call
is the price of the better answers. The same reasoning applies to stage 1 (agent c against agent b) and to hybrid search
(agent b against agent a).

Stage 2 has a second effect worth measuring: with only 4 parents, the answer prompt is shorter, which can offset part
of the reranking call. The largest parents run to 140,000 characters, so the prompt length varies a lot between
questions.

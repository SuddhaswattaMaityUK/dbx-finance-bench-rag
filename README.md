# FinanceBench RAG Agent

From 368 SEC filings to deployed, scored RAG agents on Databricks, in four stages, tracked in MLflow, on a small budget.

## Scoring and proving

**The best agent finds the evidence page for 93% of the 150 questions, and gives the right figure for 81% of the
questions whose answer is a number (42 of 52), in about 7 seconds an answer.**

| Agent | What it does | Finds the evidence page | Finds all evidence pages | Right number (52) | Answers | Seconds |
| --- | --- | --- | --- | --- | --- | --- |
| `a_ann` | Plain vector search over the filing's pieces | 0.77 | 0.69 | 0.48 | 0.82 | 4.2 |
| `b_hybrid` | `a` plus keyword search | 0.77 | 0.70 | 0.58 | 0.84 | 3.6 |
| `c_rerank_children` | `b`, then the Databricks Reranker reorders the pieces found | 0.87 | 0.81 | 0.63 | 0.86 | 5.2 |
| `e_hyde` | `c`, but searches with a passage an LLM writes as the filing might answer | 0.91 | 0.87 | 0.73 | 0.92 | 11.2 |
| **`f_multi_query`** | **`c`, with the question rewritten by an LLM into 3 searches, the results merged** | **0.93** | **0.91** | **0.81** | **0.98** | 7.0 |
| `g_calculator` | `f`, and the LLM does its sums with a calculator tool | 0.93 | 0.90 | 0.73 | 0.95 | 8.4 |

<sub>Run of 2026-12-01 in dev, 150 FinanceBench questions, each searched in its own filing, 0 failed requests. "Finds
the evidence page": one of FinanceBench's evidence pages is in what the LLM reads (`page_hit`). "Finds all": the share
of them (`evidence_recall`). "Right number": the 52 questions whose answer is a number, against the answer's final
figure (`number_match`; one question is about 2 points). "Answers": the agent gives an answer rather than "the
sources do not contain it". Seconds: median per answer, 4 questions at a time. No LLM judge. A full run takes about
2 hours and costs a few dollars at list price ([doc/results/bill.py](doc/results/bill.py)).</sub>

**What helped**
- **A child per row of the financial statements** (gold chunking): a question asks for line items such as accounts
  payable or COGS, and a whole statement, embedded as one table of numbers, rarely matched it. With a searchable
  piece per row (`Current liabilities | Accounts payable | 2016: 25,309 | 2017: 34,616`), every agent found the
  evidence more often (plain vector search from 0.57 to 0.77), and `f` went from 34 to 42 right numbers of 52.
- **The Databricks Reranker** (`c` against `b`): evidence page from 0.77 to 0.87.
- **Rewriting the question into 3 searches** (`f` against `c`): a metric question needs figures from two
  statements, and one search finds one. Evidence page 0.87 to 0.93, right numbers 33 to 42.

**What did not**
- **Keyword search** (`b` against `a`): about the same evidence found; filings repeat the same terms everywhere.
- **A calculator** (`g` against `f`): 38 right numbers against 42. The errors are figures read from the wrong line or
  year, not arithmetic.
- **An LLM reranker over whole sections** (`d`, retired): 5× slower, refused 68 of 150 requests under load, and
  scored lower.
- **Asking the LLM to show its working** in the prompt: no change beyond noise.

**Next:** the remaining misses are mostly a second statement not found, or the wrong line read from a table found.
Details per agent: [doc/retrieval/agents.md](doc/retrieval/agents.md).

![Scores per agent](doc/images/results_scores.png)

![Quality against cost](doc/images/results_cost.png)

![The project in numbers](doc/images/results_pipeline.png)

## Tech stack

| | Used for |
| --- | --- |
| **Databricks** (serverless jobs, Unity Catalog, Delta Lake) | The whole pipeline: bronze, silver and gold tables, streams on Delta's change data feed, governed in Unity Catalog |
| **Databricks AI functions** (`ai_parse_document`, `ai_query`) | Parsing the PDFs into elements, and embedding every chunk with `databricks-gte-large-en`, in SQL and Spark |
| **Mosaic AI Vector Search** | The index of the chunks: vector and keyword (hybrid) search, and the Databricks Reranker |
| **LangChain** | The agents: parent-child retrieval (`MultiVectorRetriever`), the text splitter, query rewriting, the tool loop |
| **Llama 3.3 70B** on Databricks Model Serving | The LLM that rewrites questions and writes the answers |
| **MLflow 3** | Agents logged from code, traces of every question, evaluation runs with the scores, the experiment comparing the agents |
| **Databricks Agents** (`databricks.agents`) | Deploying each agent as a Model Serving endpoint with a Review App |
| **MLOps** (MLflow + Unity Catalog + Databricks Agents) | Every `retrieval` run is one loop: log each agent with MLflow → register a new version in Unity Catalog → deploy it as an endpoint → score it with `mlflow.genai.evaluate` → compare in the experiment → tear the endpoints down. Not yet: monitoring a live endpoint, or promoting the best version automatically |
| **Databricks Asset Bundles + GitHub Actions** (CI/CD) | Tests on every push; a branch deploys to `dev`, a merge to `master` deploys to `prod` |
| **Python**: PySpark pandas UDFs, BeautifulSoup, pytest, Chonkie, matplotlib, Mermaid | Chunking and table parsing on the executors, unit tests, the chunk visualizer, the charts and diagrams |

## How it works

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The four stages: ingestion, indexing, retrieval and generation, evaluation](doc/images/overview.png)

## 1. Ingestion

Bronze and silver. Safe to rerun: pages lost to the parser's rate limit are parsed again.

![Ingestion: from PDFs to parsed elements](doc/images/ingestion.png)

![The job ingest_financebench in Databricks: download, bronze_pdfs, bronze_split, silver_parse, gold_chunk, gold_embed, all succeeded](doc/databricks_ui/ingestion_graph_pipeline.png)
<sub>In Databricks: a run of `ingest_financebench` in prod, 2026-11-28, 10 min 18 s. A rerun takes only the new parts,
so `silver_parse` took 5 min.</sub>

![The four schemas in Unity Catalog: bronze, silver, gold and ml](doc/databricks_ui/all_schemas.png)
<sub>In Databricks: the four schemas in the catalog `workspace`, each with its tables and volumes; `finance_bench_ml` holds
the questions, the scores and the agents' 6 models.</sub>

## 2. Indexing

Gold and the vector index. A section is a parent, what the LLM reads; its children are what is searched: pieces of
its text, its tables, and, for the financial statements, one child per row, so a search can land on a single line
item such as accounts payable. Each child is embedded once; the index reuses the vectors.

![Indexing: from parsed elements to the vector index](doc/images/indexing.png)

![The vector index in Unity Catalog: Delta Sync on gold_embeddings, 1,024 dimensions, 194,638 rows](doc/databricks_ui/vector_index_overview.png)
<sub>In Databricks: the index `children_index`, synced from `gold_embeddings` when the job triggers it.</sub>

## 3. Retrieval and generation

One agent per retrieval method, each adding one step to the one before, deployed with MLflow.

![The agents, each adding one step](doc/images/agents.png)

![One question through an agent](doc/images/agent.png)

![An MLflow trace of c_rerank_children answering a FinanceBench question](doc/databricks_ui/agent_trace.png)
<sub>In Databricks: one question's MLflow trace. Each step of the LangChain pipeline is a span: `MultiVectorRetriever`
1.3 s, the LLM 3.8 s, 5.2 s in all.</sub>

![An MLflow trace of f_multi_query answering Kraft Heinz's FY2019 inventory turnover ratio](doc/databricks_ui/multi_query_retrieval.png)
<sub>In Databricks: `f_multi_query` answering a metric question that needs two statements. It finds COGS in the income
statement and both years' inventories in the balance sheet, and gives 6.25 in 6.7 s; its sources say which parent
and page each figure came from.</sub>

## 4. Evaluation

Every agent gets the same FinanceBench questions. No LLM judge: the scores are plain Python.

![How the agents are scored](doc/images/scoring.png)

![MLflow evaluation runs: one per agent, with its scores](doc/databricks_ui/evaluation_runs.png)
<sub>In Databricks: the scoring runs in the MLflow experiment `financebench_agents`, one per agent.</sub>

![MLflow evaluation runs across all runs: the five scores' means per run, and the table of runs](doc/databricks_ui/scoring.png)
<sub>In Databricks: every scoring run so far, earliest to latest. The top six rows are the run of 2026-12-01 in
[Scoring and proving](#scoring-and-proving); the six below them, the run before the statements' row children.</sub>

## Budget

![What keeps the costs down](doc/images/costs.png)

![Is the list reranker worth it?](doc/images/budget.png)

## Status

| Stage | Job | Status |
| --- | --- | --- |
| 1. Ingestion | `ingest_financebench` | Run in prod: 368 filings, 53,901 pages, 366 parsed |
| 2. Indexing | `ingest_financebench` (chunk, embed), `retrieval` (vector index) | Run: 234,745 children embedded and indexed (40,107 of them rows of the financial statements) |
| 3. Retrieval and generation | `retrieval` | 6 agents, deployed together for each run (`d_rerank_both` retired) |
| 4. Evaluation | `retrieval` | Run in dev 2026-12-01: 150 questions × 6 agents, 0 errors, see [Scoring and proving](#scoring-and-proving) |

![The job retrieval in Databricks: questions, vector_index, deploy_agents, score_agents, teardown, all succeeded](doc/databricks_ui/retrieval_job_run.png)
<sub>The last run of `retrieval` in dev, 2026-11-29: 1 h 47 min, every task succeeded.</sub>

The vector index is built by the `retrieval` job, not the ingestion one, so its endpoint (billed by the hour) is created and deleted in the same run.

## Run it

```bash
databricks bundle run ingest_financebench -t dev   # ingestion and indexing: parse, chunk, embed
databricks bundle run retrieval -t dev             # vector index, the agents, their scores, delete the endpoint
python -m pytest                                   # unit tests
```

Pushing a branch deploys to `dev`; merging to `master` deploys to `prod` ([doc/setup.md](doc/setup.md)).

## More

| | |
| --- | --- |
| [doc/retrieval/agents.md](doc/retrieval/agents.md) | Retrieval, generation and evaluation: the agents, MLflow, scoring, budget |
| [doc/pipeline.md](doc/pipeline.md) | Ingestion and indexing: schemas, steps, settings, rebuilds |
| [doc/setup.md](doc/setup.md) | Install, deploy, CI/CD, grants |
| [doc/code_standard.md](doc/code_standard.md) | How the code is written |
| [doc/databricks_ui/](doc/databricks_ui/) | Screenshots of the project in the Databricks UI |
| [doc/diagrams/](doc/diagrams/) | The diagrams' sources; `render.sh` makes the PNGs |
| [doc/results/charts.py](doc/results/charts.py) | Draws the results charts from the pipeline and scoring tables |
| [src/misc/cleanup.ipynb](src/misc/cleanup.ipynb) | Job `cleanup`, run by hand: drops what only the jobs' service principal can (tables, volumes, models) |
| [src/misc/chunking_debug.ipynb](src/misc/chunking_debug.ipynb) | One filing step by step: elements, sections, its children drawn by Chonkie's `Visualizer`, a check against gold, and what a question finds. Read-only, run by hand |
| [src/misc/chunking_check.py](src/misc/chunking_check.py) | All 150 questions: how often plain vector search finds the evidence, with each kind of child left out, or with a candidate chunking built in SQL |
| [doc/results/bill.py](doc/results/bill.py) | The bill for a day: DBUs and list-price dollars by product, SKU, job and endpoint |

# FinanceBench RAG Agent

From 368 SEC filings to deployed, scored RAG agents on Databricks, in four stages, tracked in MLflow, on a small budget.

## Results

![The project in numbers](doc/images/results_pipeline.png)

Agent scores and cost against quality: added after the first scoring run ([doc/results/charts.py](doc/results/charts.py) draws them from the scoring tables).

## How it works

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The four stages: ingestion, indexing, retrieval and generation, evaluation](doc/images/overview.png)

## 1. Ingestion

Bronze and silver. Safe to rerun: pages lost to the parser's rate limit are parsed again.

![Ingestion: from PDFs to parsed elements](doc/images/ingestion.png)

## 2. Indexing

Gold and the vector index. Each child is embedded once; the index reuses the vectors.

![Indexing: from parsed elements to the vector index](doc/images/indexing.png)

## 3. Retrieval and generation

One agent per retrieval method, each adding one step to the one before, deployed with MLflow.

![The four agents](doc/images/agents.png)

![One question through an agent](doc/images/agent.png)

## 4. Evaluation

Every agent gets the same FinanceBench questions. No LLM judge: the scores are plain Python.

![How the agents are scored](doc/images/scoring.png)

## Budget

![What keeps the costs down](doc/images/costs.png)

![Is the list reranker worth it?](doc/images/budget.png)

## Status

| Stage | Job | Status |
| --- | --- | --- |
| 1. Ingestion | `ingest_financebench` | Run in prod: 368 filings, 53,901 pages, 366 parsed |
| 2. Indexing | `ingest_financebench` (chunk, embed), `retrieval` (vector index) | Run: 194,638 children embedded and indexed |
| 3. Retrieval and generation | `retrieval` | 4 agents deployed in dev |
| 4. Evaluation | `retrieval` | First scoring run in dev: results above when it finishes |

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
| [doc/diagrams/](doc/diagrams/) | The diagrams' sources; `render.sh` makes the PNGs |
| [doc/results/charts.py](doc/results/charts.py) | Draws the results charts from the pipeline and scoring tables |

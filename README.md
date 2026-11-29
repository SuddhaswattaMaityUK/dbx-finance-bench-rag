# FinanceBench RAG Agent

From 368 SEC filings to deployed, scored RAG agents on Databricks: data engineering, ML agents, MLflow tracking, on a small budget.

## Results

![The data pipeline in numbers](doc/images/results_pipeline.png)

Agent scores and cost against quality: added after the first scoring run ([doc/results/charts.py](doc/results/charts.py) draws them from the scoring tables).

## How it works

<sub>Rounded ends = start or end · rectangle = a step · diamond = a decision · cylinder = stored data · parallelogram = input or output</sub>

![The project, end to end](doc/images/overview.png)

## 1. Data pipeline

Job `ingest_financebench`. Safe to rerun: it repairs what broke and only pays for what changed.

![The data pipeline](doc/images/pipeline.png)

## 2. Agents

Job `retrieval`. One agent per retrieval method, each adding one step to the one before.

![The four agents](doc/images/agents.png)

![One question through an agent](doc/images/agent.png)

## 3. Scoring

Every agent gets the same FinanceBench questions. No LLM judge: the scores are plain Python.

![How the agents are scored](doc/images/scoring.png)

## 4. Budget

![What keeps the costs down](doc/images/costs.png)

![Is the list reranker worth it?](doc/images/budget.png)

## Status

| Stage | Status |
| --- | --- |
| Data pipeline | Run in prod: 368 filings, 366 parsed, 194,638 children embedded |
| Agents and scoring | Written; first run in dev |

## Run it

```bash
databricks bundle run ingest_financebench -t dev   # the data pipeline
databricks bundle run retrieval -t dev             # index, deploy the agents, score them, stop the endpoint
python -m pytest                                   # unit tests
```

Pushing a branch deploys to `dev`; merging to `master` deploys to `prod` ([doc/setup.md](doc/setup.md)).

## More

| | |
| --- | --- |
| [doc/retrieval/agents.md](doc/retrieval/agents.md) | The agents, MLflow, scoring and budget |
| [doc/pipeline.md](doc/pipeline.md) | The data pipeline: schemas, steps, settings, rebuilds |
| [doc/setup.md](doc/setup.md) | Install, deploy, CI/CD, grants |
| [doc/code_standard.md](doc/code_standard.md) | How the code is written |
| [doc/diagrams/](doc/diagrams/) | The diagrams' sources; `render.sh` makes the PNGs |
| [doc/results/charts.py](doc/results/charts.py) | Draws the results charts from the pipeline and scoring tables |

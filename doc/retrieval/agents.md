# FinanceBench RAG Agent: retrieval, MLflow and scoring

The ML stage, after gold. The job `retrieval` builds a search index on the gold chunks, deploys one **agent** per
retrieval method, sends every agent the same FinanceBench questions, and **scores** the answers, with everything tracked
in **MLflow**. All of it runs within a **budget**: each part that costs money is either used once, stopped when idle,
or switched on only where the scores show it pays.

It writes only to the ML schema, `workspace.finance_bench_ml`, and reads gold.

## The whole flow

```mermaid
flowchart LR
    subgraph GOLD["Gold (data engineering)"]
        GE[("gold_embeddings<br/>a vector per child")]
        GP[("gold_parents<br/>sections and tables")]
    end
    subgraph ML["ML schema: finance_bench_ml"]
        Q[("financebench_questions<br/>150 questions")]
        IX[("children_index<br/>Vector Search, triggered")]
        UC[["4 Unity Catalog models<br/>financebench_rag_*"]]
        S1[("agent_scores")]
        S2[("agent_question_scores")]
    end
    subgraph SERVE["Model Serving"]
        A1(["agent a_ann"])
        A2(["agent b_hybrid"])
        A3(["agent c_rerank_children"])
        A4(["agent d_rerank_both"])
    end
    subgraph MLF["MLflow: /Shared/financebench_agents"]
        RUNS["runs: one per agent and score"]
        TR["traces: one per question"]
    end

    GE -->|"vector_index: sync"| IX
    UC -->|"deploy_agents: agents.deploy"| A1 & A2 & A3 & A4
    A1 & A2 & A3 & A4 -->|"search children"| IX
    A1 & A2 & A3 & A4 -->|"read parents"| GP
    Q -->|"score_agents: the same questions"| A1 & A2 & A3 & A4
    A1 & A2 & A3 & A4 -->|"responses: answer + sources"| SC{{"scoring.py<br/>no LLM judge"}}
    SC --> S1 & S2
    SC --> RUNS
    A1 & A2 & A3 & A4 -.-> TR

    classDef gold fill:#fef3c7,stroke:#b45309,color:#451a03
    classDef ml fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef serve fill:#dbeafe,stroke:#1d4ed8,color:#0b1b3f
    classDef mlflow fill:#f3e8ff,stroke:#7e22ce,color:#2e1065
    classDef score fill:#ffe4e6,stroke:#be123c,color:#4c0519
    class GE,GP gold
    class Q,IX,UC,S1,S2 ml
    class A1,A2,A3,A4 serve
    class RUNS,TR mlflow
    class SC score
```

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

```mermaid
flowchart LR
    IN(["question<br/>+ doc_name"]) --> EMB["embed the question<br/>gte-large-en"]
    EMB --> CH["search the children<br/>ANN or HYBRID"]
    CH --> RR1{"stage 1<br/>Databricks Reranker?"}
    RR1 -->|"yes: top 50 → 10"| PC
    RR1 -->|no| PC["MultiVectorRetriever<br/>children → parents"]
    PC --> RR2{"stage 2<br/>LLMListwiseRerank?"}
    RR2 -->|"yes: keep the best 4"| LLM
    RR2 -->|no| LLM["answer from the parents<br/>Llama 3.3 70B, cites [n]"]
    LLM --> OUT(["answer<br/>+ sources: documents, pages"])

    classDef io fill:#dbeafe,stroke:#1d4ed8,color:#0b1b3f
    classDef step fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef paid fill:#ffedd5,stroke:#c2410c,color:#431407
    class IN,OUT io
    class EMB,CH,PC step
    class RR1,RR2,LLM paid
```

Orange steps are the ones that cost per question beyond the search itself.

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

```mermaid
flowchart LR
    F["agent.py<br/>one file"] -->|"log_model, with a model_config"| M1["MLflow model a"] & M2["MLflow model b"] & M3["MLflow model c"] & M4["MLflow model d"]
    M1 & M2 & M3 & M4 -->|register_model| U["Unity Catalog<br/>finance_bench_ml.financebench_rag_*"]
    U -->|"agents.deploy, scale_to_zero"| E["4 serving endpoints<br/>+ Review Apps"]
    E -->|"agent, version, endpoint"| T[("agent_endpoints")]

    classDef code fill:#dbeafe,stroke:#1d4ed8,color:#0b1b3f
    classDef mlflow fill:#f3e8ff,stroke:#7e22ce,color:#2e1065
    classDef ml fill:#dcfce7,stroke:#15803d,color:#052e16
    class F code
    class M1,M2,M3,M4,U mlflow
    class E,T ml
```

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

```mermaid
flowchart LR
    Q[("financebench_questions<br/>for filings in gold")] --> D["evaluation rows<br/>inputs + expectations"]
    D --> EV["mlflow.genai.evaluate<br/>per agent endpoint"]
    EV --> R["response<br/>answer + sources"]
    R --> RS["retrieval scores<br/>doc_hit, page_hit, mrr, evidence_recall"]
    R --> AS["answer scores<br/>number_match, answered"]
    RS & AS --> T1[("agent_scores<br/>a row per agent and run")]
    RS & AS --> T2[("agent_question_scores<br/>a row per question")]
    EV -.-> MF["MLflow run + traces"]

    classDef ml fill:#dcfce7,stroke:#15803d,color:#052e16
    classDef score fill:#ffe4e6,stroke:#be123c,color:#4c0519
    classDef mlflow fill:#f3e8ff,stroke:#7e22ce,color:#2e1065
    class Q,D,T1,T2 ml
    class EV,R,RS,AS score
    class MF mlflow
```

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

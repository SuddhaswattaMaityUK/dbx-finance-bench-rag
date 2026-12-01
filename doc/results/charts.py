"""The benchmark charts in the README: reads the pipeline and scoring tables, writes PNGs to doc/images/.

Run after a scoring run, with Databricks credentials (DATABRICKS_HOST and a token, or a configured profile):
    pip install databricks-sdk matplotlib
    python doc/results/charts.py
Then commit the PNGs. The charts:
    results_pipeline.png  the project in numbers
    results_scores.png    each agent's scores, latest filtered run (one panel per score)
    results_cost.png      each agent's answer score against its median response time
The scores are the means of agent_scores' rows (one per question): a failed request is in them, as 0.0.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementState

WAREHOUSE_ID = "e0a76349473c22b9"  # Serverless Starter Warehouse
OUT = Path(__file__).resolve().parents[1] / "images"
AGENTS = ["a_ann", "b_hybrid", "c_rerank_children", "d_rerank_both", "e_hyde", "f_multi_query", "g_calculator"]
COLORS = dict(zip(AGENTS, ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]))  # fixed slots
TEXT, TEXT_2, GRID = "#191919", "#666666", "#e5e5e5"
NAMES = {  # what each agent does, for readers who do not know the code names
    "a_ann": "a: vector search", "b_hybrid": "b: + keywords", "c_rerank_children": "c: + reranker",
    "d_rerank_both": "d: + LLM reranker", "e_hyde": "e: c + HyDE passage",
    "f_multi_query": "f: c + 3 rewritten searches", "g_calculator": "g: f + calculator",
}
# Label offsets in points, set by hand for the 2026-12-01 run so close neighbours do not collide
LABEL_OFFSETS = {"a_ann": (10, -10), "b_hybrid": (-12, 0), "c_rerank_children": (10, -12), "f_multi_query": (-12, 8),
                 "g_calculator": (10, -14), "e_hyde": (10, 10)}
SCORES = [("page_hit_mean", "Evidence page found"), ("mrr_mean", "Rank of the evidence (MRR)"),
          ("evidence_recall_mean", "Evidence pages found"), ("number_match_mean", "Right number in the answer")]

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11, "text.color": TEXT, "axes.labelcolor": TEXT_2,
                     "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.edgecolor": GRID, "figure.dpi": 100})
w = WorkspaceClient()


def query(sql: str) -> list[list]:
    r = w.statement_execution.execute_statement(warehouse_id=WAREHOUSE_ID, statement=sql, wait_timeout="50s")
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        r = w.statement_execution.get_statement(r.statement_id)
    assert r.status.state == StatementState.SUCCEEDED, r.status.error
    return r.result.data_array or []


def pipeline_numbers():
    (row,) = query("""
    SELECT (SELECT count(*) FROM workspace.finance_bench_bronze.bronze_pdfs),
           (SELECT sum(pages) FROM workspace.finance_bench_bronze.bronze_pdf_parts),
           (SELECT count(*) FROM workspace.finance_bench_gold.gold_parents),
           (SELECT count(*) FROM workspace.finance_bench_gold.gold_embeddings),
           (SELECT count(*) FROM workspace.finance_bench_ml.financebench_questions)""")
    tiles = [("SEC filings", row[0]), ("pages parsed", row[1]), ("parent sections", row[2]),
             ("children embedded", row[3]), ("benchmark questions", row[4])]
    fig, axes = plt.subplots(1, len(tiles), figsize=(13, 1.8))
    fig.subplots_adjust(left=0.01, right=0.99, top=0.78, bottom=0.02, wspace=0.05)
    for ax, (label, value) in zip(axes, tiles):
        ax.axis("off")
        ax.text(0.5, 0.62, f"{int(value):,}", ha="center", va="center", fontsize=28, fontweight="bold", color=TEXT)
        ax.text(0.5, 0.2, label, ha="center", va="center", fontsize=12, color=TEXT_2)
    fig.suptitle("The project in numbers", x=0.01, ha="left", fontsize=14, fontweight="bold")
    fig.savefig(OUT / "results_pipeline.png", dpi=200, bbox_inches="tight", facecolor="white")


def latest_scores() -> dict[str, dict]:
    """Each agent's latest filtered run: {agent: {score: mean, 'questions', 'errors', 'seconds'}}. Empty before any.

    'seconds' is the median time of the answered questions: a refused request takes no time and says nothing of cost.
    """
    if not w.tables.exists("workspace.finance_bench_ml.agent_scores").table_exists:
        return {}
    names = ["questions", "errors", "seconds"] + [s for s, _ in SCORES]
    rows = query(f"""
    WITH latest AS (SELECT agent, max_by(run_id, scored_at) AS run_id FROM workspace.finance_bench_ml.agent_scores
                    WHERE filtered GROUP BY agent)
    SELECT agent, count(*), count_if(state = 'ERROR'), percentile(CASE WHEN state = 'OK' THEN seconds END, 0.5),
           {', '.join(f"avg({score[:-len('_mean')]})" for score, _ in SCORES)}
    FROM workspace.finance_bench_ml.agent_scores JOIN latest USING (agent, run_id) GROUP BY agent""")
    return {r[0]: dict(zip(names, map(float, r[1:]))) for r in rows}


def label(agent: str, scores: dict) -> str:
    """The agent's name, and its failed requests if any: their scores are 0.0."""
    errors, questions = int(scores[agent]["errors"]), int(scores[agent]["questions"])
    return f"{NAMES[agent]}\n({errors} of {questions} failed)" if errors else NAMES[agent]


def scores_chart(scores: dict):
    agents = [a for a in AGENTS if a in scores]
    fig, axes = plt.subplots(1, len(SCORES), figsize=(14, 3.6), sharey=True)
    for ax, (score, title) in zip(axes, SCORES):
        values = [scores[a][score] for a in agents]
        bars = ax.barh([label(a, scores) for a in agents], values, color=[COLORS[a] for a in agents], height=0.62,
                       edgecolor="white", linewidth=2)
        for bar, value in zip(bars, values):  # every bar labelled: some colours are low-contrast on white
            ax.text(value + 0.02, bar.get_y() + bar.get_height() / 2, f"{value:.2f}", va="center", fontsize=11)
        ax.set_xlim(0, 1.15)
        ax.set_title(title, loc="left", fontsize=12, color=TEXT)
        ax.xaxis.grid(True, color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.tick_params(length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
    axes[0].invert_yaxis()  # a_ann on top, in the agents' order
    n = int(next(iter(scores.values()))["questions"])
    fig.suptitle(f"Scores per agent, {n} FinanceBench questions (1.0 is best)", x=0.01, ha="left",
                 fontsize=14, fontweight="bold")
    fig.tight_layout()
    fig.savefig(OUT / "results_scores.png", dpi=200, bbox_inches="tight", facecolor="white")


def cost_chart(scores: dict):
    """Agents whose run had no failed request: a run with failures was overloaded, so its times compare with none."""
    agents = [a for a in AGENTS if a in scores and not scores[a]["errors"]]
    seconds = {a: scores[a]["seconds"] for a in agents}
    fig, ax = plt.subplots(figsize=(8, 4.6))
    for a in agents:
        x, y = seconds[a], scores[a]["number_match_mean"]
        ax.scatter(x, y, s=140, color=COLORS[a], edgecolor="white", linewidth=2, zorder=3)
        ax.annotate(NAMES[a], (x, y), xytext=LABEL_OFFSETS.get(a, (10, 6)), textcoords="offset points", fontsize=11,
                    color=TEXT, va="center", ha="right" if LABEL_OFFSETS.get(a, (10, 6))[0] < 0 else "left")
    ax.set_xlabel("Median seconds per answer, measured under parallel load (lower is cheaper)")
    ax.set_ylabel("Right number in the answer")
    ax.set_ylim(0, 1.05)
    ax.set_xlim(0, max(seconds.values()) * 1.3)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.set_title("Quality against cost: top left is best", loc="left", fontsize=14, fontweight="bold")
    fig.tight_layout()
    fig.savefig(OUT / "results_cost.png", dpi=200, bbox_inches="tight", facecolor="white")


if __name__ == "__main__":
    pipeline_numbers()
    print("results_pipeline.png")
    scores = latest_scores()
    if scores:
        scores_chart(scores)
        cost_chart(scores)
        print("results_scores.png, results_cost.png")
    else:
        print("no scores yet: run the job retrieval first")

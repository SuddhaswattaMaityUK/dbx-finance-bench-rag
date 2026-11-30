"""The FinanceBench RAG agent, logged to MLflow as code and deployed with databricks.agents (see deploy_agents.ipynb).

One file for every retrieval method: deploy_agents logs it once per method, each time with its own model_config.

A question goes:
  0. Optionally a pre-retrieval step (query_transform) changes what is searched: "hyde", an LLM writes a short passage
     as a filing would put the answer, and its embedding is searched; "multi_query", an LLM writes 3 search queries,
     each searched. "none": the question is searched.
  1. ChildIndex: a search of the Vector Search index on gold_embeddings (ANN, or HYBRID: vectors plus keywords),
     optionally reranked by the Databricks Reranker (stage 1). The children, best first. With several queries, each
     is searched and the lists are merged by reciprocal rank fusion.
  2. MultiVectorRetriever (LangChain's parent-child retrieval): the children's parent_ids, each once, in rank order,
     read from ParentStore (gold_parents, through a SQL warehouse). The parents: whole sections and tables.
  3. Optionally LLMListwiseRerank (stage 2): an LLM orders the parents and keeps the best num_parents.
  4. The LLM answers from the parents, citing them as [n]; with calculator, it works out every sum with the
     calculate tool (a few rounds of tool calls) instead of in its head. The response's custom_outputs.sources lists
     the parents (document and pages) in the order given to the LLM: score_agents scores retrieval from it.

Steps 0 to 4 run as one LangChain pipeline (FinanceBenchRAG.chain): transform | retrieve | format | prompt | LLM.
"""

import ast
import json
import operator
import re
import uuid
from concurrent.futures import ThreadPoolExecutor

import mlflow
from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementParameterListItem
from databricks.sdk.service.vectorsearch import RerankerConfig, RerankerConfigRerankerParameters
from databricks_langchain import ChatDatabricks
from langchain_classic.retrievers import ContextualCompressionRetriever
from langchain_classic.retrievers.document_compressors import LLMListwiseRerank
from langchain_classic.retrievers.multi_vector import MultiVectorRetriever
from langchain_core.documents import Document
from langchain_core.messages import ToolMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda, RunnablePassthrough
from langchain_core.stores import BaseStore
from langchain_core.tools import tool
from langchain_core.vectorstores import VectorStore
from mlflow.models import ModelConfig
from mlflow.pyfunc import ResponsesAgent
from mlflow.types.responses import ResponsesAgentRequest, ResponsesAgentResponse

config = ModelConfig(development_config={  # for running this file by hand; deploy_agents logs the real config
    "method": "c_rerank_children", "query_transform": "none", "calculator": False, "query_type": "HYBRID",
    "rerank_children": True, "rerank_parents": False,
    "num_children": 10, "num_parents": 4,
    "index_name": "workspace.finance_bench_ml.children_index",  # the Vector Search index on gold_embeddings
    "parents_table": "workspace.finance_bench_gold.gold_parents",
    "embedding_endpoint": "databricks-gte-large-en",
    "llm_endpoint": "databricks-meta-llama-3-3-70b-instruct",  # a Databricks-hosted model, with tool calling
    "warehouse_id": "e0a76349473c22b9",
})
# The agent's settings: the model_config it was logged with (one per retrieval method), read once
METHOD = config.get("method")  # which agent this is, such as c_rerank_children
QUERY_TRANSFORM = config.get("query_transform")  # stage 0: none, hyde or multi_query
CALCULATOR = config.get("calculator")  # stage 4: the LLM works out sums with the calculate tool
QUERY_TYPE = config.get("query_type")  # ANN: vectors only. HYBRID: vectors plus keywords
RERANK_CHILDREN = config.get("rerank_children")  # stage 1: the Databricks Reranker reorders the children
RERANK_PARENTS = config.get("rerank_parents")  # stage 2: an LLM reorders the parents and keeps NUM_PARENTS
NUM_CHILDREN = config.get("num_children")  # children found; their distinct parents are returned
NUM_PARENTS = config.get("num_parents")  # parents kept by stage 2
INDEX_NAME = config.get("index_name")
PARENTS_TABLE = config.get("parents_table")
EMBEDDING_ENDPOINT = config.get("embedding_endpoint")  # must be the model gold_embed used
LLM_ENDPOINT = config.get("llm_endpoint")
WAREHOUSE_ID = config.get("warehouse_id")  # the SQL warehouse ParentStore reads gold_parents through

QUERIES = 3  # multi_query: the search queries the LLM writes
LIST_MARKER = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s+")  # "1. ", "- ": not the 3 of "3M" or a year
RRF_K = 60  # reciprocal rank fusion: a child scores 1 / (RRF_K + its rank) in each list it is in
TOOL_ROUNDS = 5  # calculator: rounds of tool calls before the LLM must answer
OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
             ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
CHILD_COLUMNS = ["child_id", "parent_id", "doc_name", "kind", "text", "page_start", "page_end"]
SYSTEM_PROMPT = """You answer questions about SEC filings using only the sources given.
Cite each fact as [n], the number of its source. Give numbers with their units and period, as in the source.
When the answer must be calculated (a ratio, margin, change, growth rate or average), find each input in the sources,
show the calculation on one line, and work it out: do not stop at the inputs.
When the question asks whether something changed, give the change as a number and as a percentage.
End with one sentence that states the final answer: the figure with its unit, rounded as the question asks.
If the sources do not contain the answer, say so instead of guessing."""
HYDE_PROMPT = ChatPromptTemplate.from_template(
    """Write a short passage, as it would appear in a company's SEC filing (10-K, 10-Q or 8-K), that answers the
question below. Use the words a filing would use, such as its line items and section names. Write only the passage.

Question: {question}""")
MULTI_QUERY_PROMPT = ChatPromptTemplate.from_template(
    """Write {queries} different search queries to find, in a company's SEC filing, the passages needed to answer the
question below. If it needs several facts (years, segments, line items), give each query one of them. Use the words a
filing would use. Write one query per line, with nothing else.

Question: {question}""").partial(queries=str(QUERIES))
CALCULATOR_PROMPT = """
Work out every calculation with the calculate tool, one expression at a time, and use its results, never your own."""
PROMPT = ChatPromptTemplate.from_messages([
    ("system", SYSTEM_PROMPT + (CALCULATOR_PROMPT if CALCULATOR else "")),
    ("human", "Sources:\n\n{sources}\n\nQuestion: {question}"),
])



@tool
def calculate(expression: str) -> str:
    """Work out an arithmetic expression of numbers, + - * / ** and brackets, such as (65984 / 65398) ** (1 / 2) - 1.
    Write numbers without commas, units or % signs. Returns the result, or the error."""
    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](value(node.left), value(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](value(node.operand))
        raise ValueError(f"not arithmetic: {ast.unparse(node)}")
    try:  # the error goes back to the LLM, which can write the expression again
        return f"{value(ast.parse(expression.replace(',', ''), mode='eval').body):.6g}"
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError) as error:
        return f"error: {error}"


mlflow.langchain.autolog()  # the retriever and the LLM calls become spans of the endpoint's traces
w = WorkspaceClient()  # in Model Serving: the endpoint's credentials for the resources it was logged with


class ChildIndex(VectorStore):
    """The children: the index searched as the config says. Each hit keeps its score in its metadata."""

    def similarity_search(self, query: str, k: int = NUM_CHILDREN, doc_name: str | None = None,
                          searches: list[tuple[str, str]] | None = None, **kwargs) -> list[Document]:
        """The question's children: one search, or one per (text to embed, keyword text) of stage 0, then fused."""
        searches = searches or [(query, query)]
        if len(searches) == 1:
            return self.search(*searches[0], k=k, doc_name=doc_name)
        with ThreadPoolExecutor(len(searches)) as pool:
            lists = list(pool.map(lambda s: self.search(*s, k=k, doc_name=doc_name), searches))
        fused, documents = {}, {}  # reciprocal rank fusion: high in several lists beats first in one
        for children in lists:
            for rank, child in enumerate(children, start=1):
                fused[child.id] = fused.get(child.id, 0) + 1 / (RRF_K + rank)
                documents.setdefault(child.id, child)
        best = sorted(fused, key=fused.get, reverse=True)[:k]
        return [Document(page_content=documents[i].page_content, id=i,
                         metadata={**documents[i].metadata, "score": fused[i]}) for i in best]

    @staticmethod
    def search(embed_text: str, keyword_text: str, k: int, doc_name: str | None) -> list[Document]:
        """One search: embed_text's vector, plus keyword_text for HYBRID's keywords and the reranker."""
        vector = w.serving_endpoints.query(name=EMBEDDING_ENDPOINT, input=[embed_text]).data[0].embedding
        response = w.vector_search_indexes.query_index(
            index_name=INDEX_NAME, columns=CHILD_COLUMNS, num_results=k, query_vector=vector,
            query_text=keyword_text if QUERY_TYPE == "HYBRID" else None, query_type=QUERY_TYPE,
            reranker=RerankerConfig(  # stage 1: the Databricks Reranker reorders the top 50 children
                model="databricks_reranker", parameters=RerankerConfigRerankerParameters(columns_to_rerank=["text"]),
            ) if RERANK_CHILDREN else None,
            filters_json=json.dumps({"doc_name": doc_name}) if doc_name else None,
        )
        names = [column.name for column in response.manifest.columns]  # CHILD_COLUMNS, then "score"
        hits = [dict(zip(names, row)) for row in response.result.data_array or []]  # rows come as arrays
        for hit in hits:  # the API may send numbers as strings or floats
            hit.update(page_start=int(hit["page_start"]), page_end=int(hit["page_end"]), score=float(hit["score"]))
        return [Document(page_content=hit.pop("text"), id=hit["child_id"], metadata=hit) for hit in hits]

    def add_texts(self, texts, metadatas=None, *, ids=None, **kwargs):
        raise NotImplementedError("the index syncs from gold_embeddings")

    @classmethod
    def from_texts(cls, texts, embedding, metadatas=None, *, ids=None, **kwargs):
        raise NotImplementedError("the index syncs from gold_embeddings")


class ParentStore(BaseStore[str, Document]):
    """The parents: gold_parents, read by parent_id through the SQL warehouse. Read-only: gold_chunk writes it."""

    def mget(self, keys: list[str]) -> list[Document | None]:
        if not keys:
            return []
        rows = w.statement_execution.execute_statement(
            warehouse_id=WAREHOUSE_ID, wait_timeout="30s",
            statement=f"SELECT parent_id, doc_name, page_start, page_end, text FROM {PARENTS_TABLE} "
                      f"WHERE parent_id IN ({', '.join(f':p{i}' for i in range(len(keys)))})",
            parameters=[StatementParameterListItem(name=f"p{i}", value=key) for i, key in enumerate(keys)],
        ).result.data_array or []  # every value comes as a string
        by_id = {r[0]: Document(page_content=r[4], id=r[0],
                                metadata={"doc_name": r[1], "page_start": int(r[2]), "page_end": int(r[3])})
                 for r in rows}
        return [by_id.get(key) for key in keys]  # in the order asked, so the search's ranking is kept

    def mset(self, key_value_pairs):
        raise NotImplementedError("gold_parents is written by gold_chunk")

    def mdelete(self, keys):
        raise NotImplementedError("gold_parents is written by gold_chunk")

    def yield_keys(self, *, prefix=None):
        raise NotImplementedError("not needed for retrieval")


class FinanceBenchRAG(ResponsesAgent):
    """The agent: one LangChain pipeline, {question, doc_name} -> + searches -> + documents -> + sources -> + answer."""

    def __init__(self):
        self.llm = ChatDatabricks(endpoint=LLM_ENDPOINT, max_tokens=2048)
        self.query_llm = ChatDatabricks(endpoint=LLM_ENDPOINT, max_tokens=300)  # stage 0: short outputs
        self.llm_with_calculator = self.llm.bind_tools([calculate])
        self.parent_reranker = LLMListwiseRerank.from_llm(llm=self.llm, top_n=NUM_PARENTS)  # stage 2
        self.chain = (
            RunnablePassthrough.assign(searches=RunnableLambda(self.transform))  # stage 0: what is searched
            | RunnablePassthrough.assign(documents=RunnableLambda(self.retrieve))  # the parents, best first
            | RunnablePassthrough.assign(sources=RunnableLambda(self.format_sources))  # numbered, for the prompt
            | RunnablePassthrough.assign(answer=RunnableLambda(self.answer) if CALCULATOR  # the answer, citing [n]
                                         else PROMPT | self.llm | StrOutputParser())
        )

    def transform(self, inputs: dict) -> list[tuple[str, str]]:
        """Stage 0: the searches, as (text to embed, keyword text). HyDE's keywords stay the question's: an invented
        passage's numbers would match the wrong tables. Each multi_query query is searched as it is."""
        question = inputs["question"]
        if QUERY_TRANSFORM == "hyde":
            return [((HYDE_PROMPT | self.query_llm | StrOutputParser()).invoke({"question": question}), question)]
        if QUERY_TRANSFORM == "multi_query":
            lines = (MULTI_QUERY_PROMPT | self.query_llm | StrOutputParser()).invoke({"question": question})
            queries = [LIST_MARKER.sub("", line).strip() for line in lines.splitlines() if line.strip()]
            return [(q, q) for q in queries[:QUERIES] or [question]]
        return [(question, question)]

    def retrieve(self, inputs: dict) -> list[Document]:
        """The parent-child retrieval: children from ChildIndex, their parents from ParentStore, then stage 2."""
        parents = MultiVectorRetriever(  # LangChain's parent-child retrieval: search children, return their parents
            vectorstore=ChildIndex(), docstore=ParentStore(), id_key="parent_id",
            search_kwargs={"k": NUM_CHILDREN, "doc_name": inputs.get("doc_name"),  # doc_name: one filing, or all
                           "searches": inputs["searches"]},
        )
        if RERANK_PARENTS:
            parents = ContextualCompressionRetriever(base_compressor=self.parent_reranker, base_retriever=parents)
        return parents.invoke(inputs["question"])

    def answer(self, inputs: dict) -> str:
        """Stage 4 with the calculator: the LLM calls calculate as often as it needs, then answers."""
        messages = PROMPT.format_messages(sources=inputs["sources"], question=inputs["question"])
        for _ in range(TOOL_ROUNDS):
            reply = self.llm_with_calculator.invoke(messages)
            messages.append(reply)
            if not reply.tool_calls:
                return reply.content
            messages += [ToolMessage(calculate.invoke(call["args"]), tool_call_id=call["id"])
                         for call in reply.tool_calls]
        return self.llm.invoke(messages).content  # out of rounds: answer with the results so far

    @staticmethod
    def format_sources(inputs: dict) -> str:
        return "\n\n".join(f"[{n}] {d.metadata['doc_name']}, pages {d.metadata['page_start']}-"
                           f"{d.metadata['page_end']}\n{d.page_content}"
                           for n, d in enumerate(inputs["documents"], start=1))

    def predict(self, request: ResponsesAgentRequest) -> ResponsesAgentResponse:  # traced by MLflow as the AGENT span
        result = self.chain.invoke({"question": request.input[-1].content,
                                    "doc_name": (request.custom_inputs or {}).get("doc_name")})
        return ResponsesAgentResponse(
            output=[self.create_text_output_item(text=result["answer"], id=str(uuid.uuid4()))],
            custom_outputs={"method": METHOD,
                            "sources": [{"parent_id": d.id, **d.metadata} for d in result["documents"]]},
        )


mlflow.models.set_model(FinanceBenchRAG())

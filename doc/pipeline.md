# Ingestion and indexing: reference

The details behind the pictures in the [README](../README.md): the schemas, each step of the job `ingest_financebench`, its settings and how to rebuild a layer.

![Ingestion](images/ingestion.png)

![Indexing](images/indexing.png)

![The job ingest_financebench in Databricks, every task succeeded](databricks_ui/ingestion_graph_pipeline.png)
<sub>A run of `ingest_financebench` in prod, 2026-11-28: 10 min 18 s, only the new parts parsed.</sub>

## Environments: dev and prod share the schemas

Dev and prod use the **same** schemas, so there is one set of tables instead of a copy per target. Dev downloads only 28 short PDFs, so a dev run is cheap.

| | dev (every push to a branch) | prod (merge to `master`) |
| --- | --- | --- |
| Bronze schema | `workspace.finance_bench_bronze` | `workspace.finance_bench_bronze` |
| Silver schema | `workspace.finance_bench_silver` | `workspace.finance_bench_silver` |
| Gold schema | `workspace.finance_bench_gold` | `workspace.finance_bench_gold` |
| ML schema | `workspace.finance_bench_ml` | `workspace.finance_bench_ml` |
| PDFs | 28 earnings releases (`pdf_match`, `pdf_limit`) | all 368 |

![The four schemas in Unity Catalog, with their tables and volumes](databricks_ui/all_schemas.png)

The schemas are constants in the notebooks, and the dev sample is the bundle variables `pdf_match` and `pdf_limit` in [databricks.yml](../databricks.yml). Job names and notebooks are still separate per target (dev jobs are prefixed with `[dev <user>]`).

**What sharing means.** A dev run is a real run: it writes to the real tables. Pushing a branch only deploys, and nothing runs until someone runs a job. So do not run the same job in dev and in prod at the same time: they would parse the same parts twice, and parsing is billed.

**Stage 1, ingestion:** steps 1 to 3. **Stage 2, indexing:** steps 4 and 5, then the vector index (built by the job `retrieval`, see [retrieval/agents.md](retrieval/agents.md)).

## 1. Download

Downloads all FinanceBench PDFs into the volume `/Volumes/workspace/finance_bench_bronze/docs/pdfs/`. Files already in the volume are skipped.

Details: [doc/download/download.md](download/download.md)

## 2. Bronze: raw PDFs

Loads the PDFs, as is, into the Delta table `bronze_pdfs` (`path`, `modificationTime`, `length`, `content`) with Auto Loader. A checkpoint means each run loads only new files. The first run loaded all 368 PDFs. Then every PDF with more than 50 pages is cut into parts of at most 50 pages and stored in `bronze_pdf_parts`, so a part that fails to parse later can be retried alone.

**The current data:** 54 PDFs are cut into parts; the other 314 are one part each, some with more than 50 pages (up to 493). They were stored whole by an earlier version of `bronze_split`, and since only PDFs without parts are cut, they were never cut again. They still parse: pages the parser loses to its rate limit are parsed again on the next run. To cut them too, delete their rows from `bronze_pdf_parts` and `silver_parsed` and rerun; their parsing is then paid again.

Details: [doc/medallion/bronze/bronze.md](medallion/bronze/bronze.md)

## 3. Silver: the AI parser

Runs `ai_parse_document` on the parts of `bronze_pdf_parts` and saves the parser's output in `silver_parsed`, one row per part, with the document name (`doc_name`, such as `3M_2018_10K`, from the file name). **It repairs itself on a rerun.** The parser does not fail when it cannot convert a page: it leaves the page out and says why in `error_status`. A page lost to the parser's rate limit converts on a second try, so every run parses the parts that are new and the parts whose stored parse lost a page to the rate limit, and writes them with a `MERGE` on `path` and `part_no` (insert a new part, replace a repaired one). The results go to a staging table first, so the parser runs once per part. A part parsed cleanly is never parsed again, and a file the parser cannot convert at all ("Document conversion failed.", such as two of Intel's 8-Ks) is stored with its error and not retried. Change data feed is on, so gold sees the replaced parts. The notebook creates the schema and the table if they do not exist (the catalog must already exist). Its names and settings are constants hardcoded in the notebook's second cell, not job parameters. The notebook is [src/silver/parse_pdfs.ipynb](../src/silver/parse_pdfs.ipynb), and it explains each step.

## 4. Gold: parent-child chunks

Cuts the parsed elements into **parents** and **children**. A parent is a section: a new one starts at every title or section header, and it holds the section's text, tables and figure descriptions (page headers, footers and page numbers are dropped). It is what the LLM reads. The children are what is embedded and searched: the section's text cut by LangChain's `RecursiveCharacterTextSplitter` (about 2,000 characters, 200 overlap) in a pandas UDF, plus the tables. A table of up to 4,000 characters (`TABLE_CHUNK_SIZE`) is one child; a bigger one is cut between rows into groups, each repeating the table's header rows, by a small BeautifulSoup UDF (LangChain's HTML splitters either keep a table whole or cut it in the middle of a row). The tables of the financial statements (a section whose header names a balance sheet, a cash flow statement or an income statement) also give one child per row, such as `Balance sheet (statement of financial position)⏎Current Assets | Cash and cash equivalents | Balance at December 31, 2020: $ 484 | …`, by a pandas UDF over `statement_rows.py`: a question names line items, and a whole statement, mostly numbers, was a poor match for them (in plain vector search, the evidence page in the top 10 went from 58% to 77% of the 150 questions). Each child starts with its document and section header and keeps its `parent_id` and pages. It is a stream on silver's change data feed: a run takes the parts that silver inserted or replaced since the last run, chunks their documents again from all their parts (a section can cross parts) and replaces only those documents' rows in `gold_parents` and `gold_children`. The notebook is [src/gold/chunk.ipynb](../src/gold/chunk.ipynb).

## 5. Gold: embeddings

Gives every child a vector with `ai_query` on `databricks-gte-large-en` (1,024 numbers) and saves it in `gold_embeddings`: the child's columns and its `embedding`. A table child is embedded without its HTML tags, and the text sent to the model is cut at `MAX_EMBED_CHARS` (16,000) characters; the stored `text` is the child as it is. The vectors are not kept in `gold_children`, because `gold_chunk` replaces a document's children whenever a new part arrives: in their own table, a child is embedded once and again only when its text changes. A run first deletes the vectors whose child is gone or changed (a `MERGE` on `child_id` and `text`), then embeds the children with no vector, 20 documents (`DOCS_PER_BATCH`) per save point. Change data feed is on, so a Vector Search Delta Sync index with self-managed embeddings can sync from it. The notebook is [src/gold/embed.ipynb](../src/gold/embed.ipynb).

![The vector index's rows: child_id, parent_id, doc_name, kind, text, pages, embedding](databricks_ui/vector_index_sample.png)
<sub>The index `children_index` (built by the `retrieval` job): each child with its `parent_id`, `kind` (text, table or row), pages
and 1,024-number `embedding`. The children of one parent share its `parent_id`, such as `3M_2015_10K#107`.</sub>

## Settings, failures and rebuilds

Every name and setting (`CATALOG`, the schemas, `PART_PAGES`, `PDFS_PER_BATCH`, `CHUNK_SIZE`, ...) is a constant hardcoded at the top of its notebook or script ([doc/code_standard.md](code_standard.md)). To change one, change it there. The only parameters are the dev sample, because dev and prod need different values:

| Bundle variable | Task | Default | Meaning |
| --- | --- | --- | --- |
| `pdf_match`, `pdf_limit` | `download` | `.*`, `0` (dev: `EARNINGS`, `28`) | Download only the PDFs whose name matches, and only the first n (0 = all) |

Failures are not handled: a download, a PDF that cannot be cut or a parse that raises an error makes its task fail. Fix the cause and rerun. The one exception is the parser's rate limit: it does not raise an error, it leaves pages out, and silver parses those parts again on the next run.

- **Rerun or redeploy:** safe. Files already downloaded, loaded, cut or parsed are skipped, and parts that lost pages to the parser's rate limit are parsed again.
- **Gold rebuild:** drop `gold_parents`, `gold_children` and the volume `checkpoints` in the gold schema, and run. Nothing is parsed again, and a child whose text is the same keeps its vector in `gold_embeddings`.
- **Re-chunk after a change to the chunking** (with the same columns): give `CHECKPOINT` in `chunk.ipynb` a new folder name, push, and run (deleting the folder needs the service principal: the `cleanup` job can remove the old one afterwards). `gold_chunk` reads all of `silver_parsed` again and replaces every document's rows; `gold_embed` deletes the vectors of children that changed and embeds the new ones. If the columns change, drop `gold_parents` and `gold_children` too.
- **Embed again** (another model, say): drop `gold_embeddings` and run. Every child is embedded again, which is billed.
- **Silver rebuild:** drop `silver_parsed` and run, then give gold's `CHECKPOINT` a new folder name so gold starts on the new table. This parses every part again, which is billed per page. Bronze is not touched.
- **Bronze rebuild:** drop the bronze schema and run. The PDFs are downloaded again (free), and the parts are cut again. Deleting only the tables leaves the Auto Loader checkpoint, so nothing would be reloaded.

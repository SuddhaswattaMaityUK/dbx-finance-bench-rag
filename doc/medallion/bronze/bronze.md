# Ingestion, part 2: Bronze layer

The bronze layer has its own schema (`finance_bench_bronze`, shared by dev and prod) and two tasks of the `ingest_financebench` job. `bronze_pdfs` runs after [part 1, download](../../download/download.md) and loads the PDFs from the volume into the Delta table `bronze_pdfs`, as is. `bronze_split` then cuts the PDFs of more than 50 pages into parts and stores them in `bronze_pdf_parts`. Nothing is parsed or transformed: the parts are still raw bytes. Silver (parsed plain text) and gold (chunked text) come later.

```mermaid
flowchart TD
    V[("volume: pdfs/*.pdf<br/>from the download task")] -->|"bronze_pdfs: Auto Loader, binaryFile,<br/>checkpoint, only new files"| B[("bronze_pdfs<br/>whole PDFs as bytes")]
    B --> T{"bronze_split: does the PDF<br/>already have parts?"}
    T -- yes --> SK["skip: a rerun does nothing"]
    T -- no --> R{"More than PART_PAGES pages?"}
    R -- "yes: cut, one PDF per task,<br/>in parallel" --> P[("bronze_pdf_parts<br/>path, part_no, page_offset, pages, content")]
    R -- "no: one part, original bytes" --> P
```

The code and a step-by-step explanation are in the notebook [src/bronze/bronze_pdfs.ipynb](../../../src/bronze/bronze_pdfs.ipynb). The task is defined in [resources/ingest_job.yml](../../../resources/ingest_job.yml) and takes no parameters: the names are constants at the top of the notebook.

## Table

| Column | Meaning |
| --- | --- |
| `path` | Full volume path |
| `modificationTime` | File modification time |
| `length` | File size in bytes |
| `content` | Raw PDF bytes |

## How it loads

The load is incremental. It uses [Auto Loader](https://docs.databricks.com/aws/en/ingestion/cloud-object-storage/auto-loader/) (`cloudFiles`, `binaryFile` format) with `trigger(availableNow=True)`, so each run loads only the PDFs it has not seen, appends them and stops. Auto Loader records processed files in a checkpoint at `/Volumes/workspace/finance_bench_bronze/docs/_checkpoints/bronze_pdfs`.

The first run read and wrote 368 rows, one per PDF, in about 50 seconds on serverless compute.

## The parts: `bronze_pdf_parts`

Silver reads this table, never the whole PDFs. The task `bronze_split` ([src/bronze/split_pdfs.ipynb](../../../src/bronze/split_pdfs.ipynb), logic in [splitting.py](../../../src/bronze/splitting.py)) cuts every PDF with more than `PART_PAGES` pages (50) into parts and appends them. A PDF with `PART_PAGES` pages or fewer is one part.

| Column | Meaning |
| --- | --- |
| `path` | The path of the original PDF |
| `part_no` | 1, 2, 3, ... |
| `page_offset` | Pages before this part. The real page number is `page_offset + page_id + 1` |
| `pages` | Pages in this part |
| `content` | The bytes of the part (a PDF) |
| `split_at` | When it was cut |

**Why parts.** The parser throttles (`Request rate limit exceeded`) on long PDFs and a failed page throws away the whole parse. A 155-page filing lost 27 pages whole and came back complete in four parts. A part that fails is retried alone, at most 50 pages, and the 500-page limit of the parser no longer matters.

Only PDFs without parts are cut, so a rerun does nothing.

**The current data:** 54 PDFs are cut into parts; the other 314 are one part each, some with more than 50 pages (up to 493). They were stored whole by an earlier version of `bronze_split`, and since only PDFs without parts are cut, they were never cut again. They still parse: pages the parser loses to its rate limit are parsed again on the next run. To cut them too, delete their rows from `bronze_pdf_parts` and `silver_parsed` and rerun; their parsing is then paid again. The cutting is a Spark job with one PDF per task, so the PDFs are cut in parallel on the executors and their bytes never pass through the driver. A PDF that cannot be read fails the task.

## Running it

```bash
databricks bundle deploy -t dev
databricks bundle run ingest_financebench -t dev
```

## Requirements

The service principal needs the Unity Catalog grants listed in [setup.md](../../setup.md#one-time-setup), plus write access to the volume.

## Notes

- Files are tracked by path, so a PDF that changes upstream under the same name is not reloaded.
- To rebuild from scratch, drop the bronze schema and rerun. The PDFs are downloaded again (free) and cut again. To reload only `bronze_pdfs`, drop it and delete its checkpoint folder: dropping only the table leaves the checkpoint, so nothing would be reloaded.
- No file arrival trigger is needed. The `download` task writes the PDFs in the same job run.

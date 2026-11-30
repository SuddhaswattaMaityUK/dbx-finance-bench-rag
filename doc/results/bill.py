"""The bill for a day (or days): DBUs and list-price dollars from the system billing tables.

Run with Databricks credentials (DATABRICKS_HOST and a token, or a configured profile):
    pip install databricks-sdk
    python doc/results/bill.py                          # today, UTC
    python doc/results/bill.py 2026-11-29               # one day
    python doc/results/bill.py 2026-11-28 2026-11-29    # from the first day to the second, both included

Prints three tables: by product, by SKU, and by job or endpoint (what used it). Dollars are list prices
(system.billing.list_prices), not what the account is invoiced after discounts or free credits.
system.billing.usage lags: a run shows up a few hours after it ends, so check the "billed up to" line.
"""

import sys
from datetime import date, datetime, timezone

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import StatementParameterListItem, StatementState

WAREHOUSE_ID = "e0a76349473c22b9"  # Serverless Starter Warehouse
w = WorkspaceClient()

# Each usage row priced at the list price in force when it was used
PRICED = """
WITH priced AS (
  SELECT u.*, u.usage_quantity * p.pricing.default AS usd
  FROM system.billing.usage u
  LEFT JOIN system.billing.list_prices p
    ON u.sku_name = p.sku_name AND u.cloud = p.cloud AND u.usage_unit = p.usage_unit
   AND u.usage_end_time >= p.price_start_time
   AND (p.price_end_time IS NULL OR u.usage_end_time < p.price_end_time)
  WHERE u.usage_date BETWEEN :first AND :last)
"""
TABLES = {
    "By product": """
      SELECT billing_origin_product AS product, round(sum(usage_quantity), 2) AS dbus, round(sum(usd), 2) AS usd
      FROM priced GROUP BY ALL ORDER BY usd DESC""",
    "By SKU": """
      SELECT sku_name AS sku, round(sum(usage_quantity), 2) AS dbus, round(sum(usd), 2) AS usd
      FROM priced GROUP BY ALL ORDER BY usd DESC""",
    "By job or endpoint": """
      SELECT billing_origin_product AS product,
             coalesce(usage_metadata.job_name, usage_metadata.job_id, usage_metadata.endpoint_name,
                      usage_metadata.warehouse_id, '(workspace)') AS used_by,
             round(sum(usage_quantity), 2) AS dbus, round(sum(usd), 2) AS usd
      FROM priced GROUP BY ALL HAVING sum(usd) >= 0.01 ORDER BY usd DESC""",
}


def query(sql: str, first: str, last: str) -> tuple[list[str], list[list]]:
    r = w.statement_execution.execute_statement(
        warehouse_id=WAREHOUSE_ID, statement=sql, wait_timeout="50s",
        parameters=[StatementParameterListItem(name="first", value=first, type="DATE"),
                    StatementParameterListItem(name="last", value=last, type="DATE")])
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        r = w.statement_execution.get_statement(r.statement_id)
    assert r.status.state == StatementState.SUCCEEDED, r.status.error
    return [c.name for c in r.manifest.schema.columns], r.result.data_array or []


def show(title: str, columns: list[str], rows: list[list]) -> None:
    rows = [[v if v is not None else "" for v in row] for row in rows]
    widths = [max(len(str(v)) for v in [c] + [row[i] for row in rows]) for i, c in enumerate(columns)]
    print(f"\n{title}")
    for row in [columns] + rows:
        print("  " + "  ".join(str(v).rjust(n) if i >= len(columns) - 2 else str(v).ljust(n)
                               for i, (v, n) in enumerate(zip(row, widths))))


if __name__ == "__main__":
    first = sys.argv[1] if len(sys.argv) > 1 else datetime.now(timezone.utc).date().isoformat()
    last = sys.argv[2] if len(sys.argv) > 2 else first
    date.fromisoformat(first), date.fromisoformat(last)  # fails early on a mistyped date
    _, ((upto,),) = query("SELECT max(usage_end_time) FROM system.billing.usage", first, last)
    print(f"Bill {first} to {last} (UTC), list prices. Billed up to {upto}: later usage is not in yet.")
    for title, sql in TABLES.items():
        show(title, *query(PRICED + sql, first, last))
    _, ((dbus, usd),) = query(PRICED + "SELECT round(sum(usage_quantity), 2), round(sum(usd), 2) FROM priced",
                              first, last)
    print(f"\nTotal: {dbus or 0} DBUs, ${usd or 0}")

"""
RevIQ model validation.

Run automatically by build_model.py, or standalone against a built database:

    python model/validate_model.py

Severity:
  error - structural invariant or reconciliation; a failure fails the build.
  warn  - baseline drift against the audited source (DATA_AUDIT.md). Expected to change
          if the source data is refreshed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pandas as pd

TOL = 0.01  # USD tolerance for monetary equality

# Primary keys of every model table.
PRIMARY_KEYS = {
    "dim_date": ["date"],
    "dim_fiscal_quarter": ["fiscal_quarter"],
    "dim_snapshot": ["snapshot_date"],
    "dim_sales_hierarchy": ["hierarchy_key"],
    "bridge_hierarchy": ["ancestor_key", "descendant_key"],
    "dim_opportunity": ["opportunity_id"],
    "dim_account": ["account_id"],
    "dim_stage": ["stage_name"],
    "dim_currency": ["currency"],
    "fct_pipeline_snapshot": ["snapshot_date", "opportunity_id"],
    "fct_pipeline_movement": ["snapshot_date", "opportunity_id"],
    "fct_opportunity_outcome": ["opportunity_id"],
    "fct_forecast_submission": ["submission_date", "fiscal_quarter", "hierarchy_key"],
    "fct_target": ["fiscal_quarter", "hierarchy_key"],
}

# (child table, child column, parent table, parent column)
FOREIGN_KEYS = [
    ("fct_pipeline_snapshot", "opportunity_id", "dim_opportunity", "opportunity_id"),
    ("fct_pipeline_snapshot", "rep_hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
    ("fct_pipeline_snapshot", "account_id", "dim_account", "account_id"),
    ("fct_pipeline_snapshot", "snapshot_date", "dim_snapshot", "snapshot_date"),
    ("fct_pipeline_snapshot", "stage_name", "dim_stage", "stage_name"),
    ("fct_pipeline_snapshot", "currency", "dim_currency", "currency"),
    ("fct_pipeline_snapshot", "close_fiscal_quarter", "dim_fiscal_quarter", "fiscal_quarter"),
    ("fct_pipeline_snapshot", "close_date", "dim_date", "date"),
    ("fct_pipeline_movement", "opportunity_id", "dim_opportunity", "opportunity_id"),
    ("fct_opportunity_outcome", "opportunity_id", "dim_opportunity", "opportunity_id"),
    ("fct_opportunity_outcome", "rep_hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
    ("fct_opportunity_outcome", "close_fiscal_quarter", "dim_fiscal_quarter", "fiscal_quarter"),
    ("fct_forecast_submission", "hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
    ("fct_forecast_submission", "submission_date", "dim_snapshot", "snapshot_date"),
    ("fct_forecast_submission", "fiscal_quarter", "dim_fiscal_quarter", "fiscal_quarter"),
    ("fct_target", "hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
    ("fct_target", "fiscal_quarter", "dim_fiscal_quarter", "fiscal_quarter"),
    ("dim_opportunity", "account_id", "dim_account", "account_id"),
    ("dim_opportunity", "rep_hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
    ("dim_sales_hierarchy", "parent_hierarchy_key", "dim_sales_hierarchy", "hierarchy_key"),
]

# Baseline from DATA_AUDIT.md. Bookings by quarter equal the workbook's Sheet1 pivot.
BASELINE_COUNTS = {
    "fct_pipeline_snapshot": 189_674, "dim_opportunity": 20_334, "dim_account": 2_354,
    "fct_opportunity_outcome": 18_140, "fct_forecast_submission": 31_512, "fct_target": 1_616,
    "dim_sales_hierarchy": 202, "dim_snapshot": 78,
}
BASELINE_BOOKINGS_TOTAL = 379_025_800.11
BASELINE_BOOKINGS_BY_QUARTER = {
    "2024-Q1": 29_228_699.93, "2024-Q2": 36_267_300.02, "2024-Q3": 39_547_899.99, "2024-Q4": 33_202_799.89,
    "2025-Q1": 27_182_100.04, "2025-Q2": 28_475_100.04, "2025-Q3": 27_941_900.14, "2025-Q4": 27_264_500.06,
    "2026-Q1": 31_266_700.04, "2026-Q2": 35_658_500.09, "2026-Q3": 34_196_799.91, "2026-Q4": 28_793_499.96,
}

# SQL checks that must return 0 (count of violating rows).
ZERO_CHECKS = [
    ("LC-01", "lifecycle", "Every closed pipeline row has exactly one outcome row",
     """SELECT ABS((SELECT COUNT(*) FROM fct_pipeline_snapshot WHERE is_closed)
                - (SELECT COUNT(*) FROM fct_opportunity_outcome))"""),
    ("LC-02", "lifecycle", "Opportunities have no gaps between their first and last snapshot",
     """SELECT COUNT(*) FROM (
          SELECT o.opportunity_id
          FROM fct_pipeline_snapshot s JOIN dim_snapshot d USING (snapshot_date)
          JOIN dim_opportunity o USING (opportunity_id)
          GROUP BY o.opportunity_id HAVING MAX(d.snapshot_seq) - MIN(d.snapshot_seq) + 1 <> COUNT(*))"""),
    ("LC-03", "lifecycle", "Closed row is the opportunity's last row",
     """SELECT COUNT(*) FROM fct_opportunity_outcome o JOIN dim_opportunity d USING (opportunity_id)
        WHERE o.terminal_snapshot_date <> d.last_snapshot_date"""),
    ("LC-04", "lifecycle", "Actual close date falls in (previous snapshot, terminal snapshot]",
     """SELECT COUNT(*) FROM fct_opportunity_outcome o
        JOIN dim_snapshot s ON s.snapshot_date = o.terminal_snapshot_date
        WHERE o.actual_closed_date > s.snapshot_date
           OR (s.prev_snapshot_date IS NOT NULL AND o.actual_closed_date <= s.prev_snapshot_date)"""),
    ("LC-05", "lifecycle", "Open opportunities that disappear without closing",
     """SELECT COUNT(*) FROM dim_opportunity
        WHERE current_status = 'Open' AND last_snapshot_date <> (SELECT MAX(snapshot_date) FROM dim_snapshot)"""),
    ("DT-01", "dates", "No implausible dates (before 2000) in pipeline or opportunity tables",
     """SELECT (SELECT COUNT(*) FROM fct_pipeline_snapshot
                WHERE LEAST(close_date, last_modified_date, last_stage_change_date, last_activity_date) < DATE '2000-01-01')
             + (SELECT COUNT(*) FROM dim_opportunity
                WHERE LEAST(created_date, original_close_date) < DATE '2000-01-01')"""),
    ("FX-01", "currency", "ACV_USD = ACV_Local x rate (within 1 cent)",
     """SELECT COUNT(*) FROM fct_pipeline_snapshot s JOIN dim_currency c USING (currency)
        WHERE ABS(s.acv_local * c.rate_to_usd - s.acv_usd) > 0.01"""),
    ("HI-01", "hierarchy", "Cleaned manager IDs are unique per manager node",
     """SELECT COUNT(*) - COUNT(DISTINCT sales_manager_id) FROM dim_sales_hierarchy WHERE hierarchy_level = 'Manager'"""),
    ("HI-02", "hierarchy", "Every node has exactly one ancestor at its own level and at Global",
     """SELECT COUNT(*) FROM (
          SELECT descendant_key FROM bridge_hierarchy
          GROUP BY descendant_key
          HAVING COUNT(*) FILTER (WHERE ancestor_level = 'Global') <> 1 OR COUNT(*) FILTER (WHERE depth = 0) <> 1)"""),
    ("HI-03", "hierarchy", "Rep count of Global equals number of rep nodes",
     """SELECT ABS((SELECT rep_count FROM dim_sales_hierarchy WHERE hierarchy_level = 'Global')
                - (SELECT COUNT(*) FROM dim_sales_hierarchy WHERE hierarchy_level = 'Rep'))"""),
    ("BK-01", "bookings", "Outcome bookings equal won pipeline rows",
     f"""SELECT CASE WHEN ABS((SELECT SUM(booking_acv_usd) FROM fct_opportunity_outcome)
                       - (SELECT SUM(acv_usd) FROM fct_pipeline_snapshot WHERE is_won)) > {TOL} THEN 1 ELSE 0 END"""),
    ("BK-02", "bookings", "Global bookings via hierarchy bridge equal total bookings, by quarter",
     f"""SELECT COUNT(*) FROM (
           SELECT o.close_fiscal_quarter, SUM(o.booking_acv_usd) AS total
           FROM fct_opportunity_outcome o GROUP BY 1) a
         FULL JOIN (SELECT fiscal_quarter, bookings_acv_usd FROM vw_bookings_node_quarter
                    WHERE hierarchy_level = 'Global') g ON g.fiscal_quarter = a.close_fiscal_quarter
         WHERE ABS(COALESCE(a.total, 0) - COALESCE(g.bookings_acv_usd, 0)) > {TOL}"""),
    ("BK-03", "bookings", "Each level's bookings sum to the Global total, by quarter",
     f"""SELECT COUNT(*) FROM (
           SELECT fiscal_quarter, hierarchy_level, SUM(bookings_acv_usd) AS lvl
           FROM vw_bookings_node_quarter GROUP BY ALL) l
         JOIN (SELECT fiscal_quarter, bookings_acv_usd AS glob FROM vw_bookings_node_quarter
               WHERE hierarchy_level = 'Global') g USING (fiscal_quarter)
         WHERE ABS(l.lvl - g.glob) > {TOL}"""),
    ("TG-01", "targets", "Every parent target equals the sum of its children's targets",
     f"""SELECT COUNT(*) FROM fct_target p
         JOIN (SELECT t.fiscal_quarter, h.parent_hierarchy_key AS hierarchy_key, SUM(t.target_acv_usd) AS kids
               FROM fct_target t JOIN dim_sales_hierarchy h USING (hierarchy_key)
               WHERE h.parent_hierarchy_key IS NOT NULL GROUP BY ALL) c USING (fiscal_quarter, hierarchy_key)
         WHERE ABS(p.target_acv_usd - c.kids) > {TOL}"""),
    ("TG-02", "targets", "Targets exist for every node in every target quarter",
     """SELECT (SELECT COUNT(*) FROM dim_sales_hierarchy) * (SELECT COUNT(DISTINCT fiscal_quarter) FROM fct_target)
             - (SELECT COUNT(*) FROM fct_target)"""),
    ("FC-01", "forecast", "Additive forecast measures: parent = sum of children",
     f"""SELECT COUNT(*) FROM fct_forecast_submission p
         JOIN (SELECT f.submission_date, f.fiscal_quarter, h.parent_hierarchy_key AS hierarchy_key,
                      SUM(f.actuals_to_date_acv_usd) a, SUM(f.open_pipeline_acv_usd) o,
                      SUM(f.model_forecast_acv_usd) m, SUM(f.expected_future_pipeline_bookings_acv_usd) e
               FROM fct_forecast_submission f JOIN dim_sales_hierarchy h USING (hierarchy_key)
               WHERE h.parent_hierarchy_key IS NOT NULL GROUP BY ALL) c
           USING (submission_date, fiscal_quarter, hierarchy_key)
         WHERE ABS(p.actuals_to_date_acv_usd - c.a) > {TOL} OR ABS(p.open_pipeline_acv_usd - c.o) > {TOL}
            OR ABS(p.model_forecast_acv_usd - c.m) > {TOL} OR ABS(p.expected_future_pipeline_bookings_acv_usd - c.e) > {TOL}"""),
    ("FC-02", "forecast", "Layered call: parent rollup = sum of children's submitted",
     f"""SELECT COUNT(*) FROM fct_forecast_submission p
         JOIN (SELECT f.submission_date, f.fiscal_quarter, h.parent_hierarchy_key AS hierarchy_key,
                      SUM(f.submitted_forecast_acv_usd) s
               FROM fct_forecast_submission f JOIN dim_sales_hierarchy h USING (hierarchy_key)
               WHERE h.parent_hierarchy_key IS NOT NULL GROUP BY ALL) c
           USING (submission_date, fiscal_quarter, hierarchy_key)
         WHERE ABS(p.rollup_forecast_acv_usd - c.s) > {TOL}"""),
    ("FC-03", "forecast", "Submitted = rollup + management adjustment; commit <= submitted <= best case",
     f"""SELECT COUNT(*) FROM fct_forecast_submission
         WHERE ABS(rollup_forecast_acv_usd + management_adjustment_acv_usd - submitted_forecast_acv_usd) > {TOL}
            OR commit_forecast_acv_usd > submitted_forecast_acv_usd + {TOL}
            OR submitted_forecast_acv_usd > best_case_forecast_acv_usd + {TOL}"""),
    ("FC-04", "forecast", "Rep actuals-to-date reconcile to closed-won pipeline rows",
     f"""SELECT COUNT(*) FROM fct_forecast_submission f
         LEFT JOIN (
           SELECT d.snapshot_date AS submission_date, s.rep_hierarchy_key AS hierarchy_key,
                  s.close_fiscal_quarter AS fiscal_quarter, SUM(s.acv_usd) AS won
           FROM dim_snapshot d JOIN fct_pipeline_snapshot s
             ON s.is_won AND s.snapshot_date <= d.snapshot_date
            AND s.close_fiscal_quarter = d.fiscal_quarter
           GROUP BY ALL) w USING (submission_date, hierarchy_key, fiscal_quarter)
         WHERE f.hierarchy_level = 'Rep' AND ABS(f.actuals_to_date_acv_usd - COALESCE(w.won, 0)) > 1"""),
    ("FC-05", "forecast", "Rep open pipeline reconciles to the pipeline snapshot",
     f"""SELECT COUNT(*) FROM fct_forecast_submission f
         LEFT JOIN (SELECT snapshot_date AS submission_date, hierarchy_key, close_fiscal_quarter AS fiscal_quarter,
                           open_pipeline_acv_usd FROM vw_open_pipeline_rep) o
           USING (submission_date, hierarchy_key, fiscal_quarter)
         WHERE f.hierarchy_level = 'Rep' AND ABS(f.open_pipeline_acv_usd - COALESCE(o.open_pipeline_acv_usd, 0)) > 1"""),
    ("FC-06", "forecast", "Actuals to date never exceed the commit call",
     f"""SELECT COUNT(*) FROM fct_forecast_submission WHERE actuals_to_date_acv_usd > commit_forecast_acv_usd + {TOL}"""),
    ("WF-01", "waterfall", "Opening + movements = closing for every snapshot, rep and close quarter",
     f"""SELECT COUNT(*) FROM (
           SELECT snapshot_date, hierarchy_key, close_fiscal_quarter,
                  SUM(acv_usd) FILTER (WHERE component <> 'Closing') AS bridge,
                  COALESCE(SUM(acv_usd) FILTER (WHERE component = 'Closing'), 0) AS closing
           FROM vw_pipeline_waterfall GROUP BY ALL)
         WHERE ABS(COALESCE(bridge, 0) - closing) > {TOL}"""),
    ("WF-02", "waterfall", "Closing pipeline equals open pipeline in the snapshot",
     f"""SELECT COUNT(*) FROM vw_open_pipeline_rep o
         JOIN dim_snapshot d ON d.snapshot_date = o.snapshot_date AND d.snapshot_seq > 1
         LEFT JOIN (SELECT snapshot_date, hierarchy_key, close_fiscal_quarter, acv_usd FROM vw_pipeline_waterfall
                    WHERE component = 'Closing') w
           ON w.snapshot_date = o.snapshot_date AND w.hierarchy_key = o.hierarchy_key
          AND w.close_fiscal_quarter = o.close_fiscal_quarter
         WHERE ABS(o.open_pipeline_acv_usd - COALESCE(w.acv_usd, 0)) > {TOL}"""),
    ("WF-03", "waterfall", "Opening pipeline equals the previous snapshot's open pipeline",
     f"""SELECT COUNT(*) FROM (
           SELECT snapshot_date, prev_snapshot_date, hierarchy_key, close_fiscal_quarter, acv_usd
           FROM vw_pipeline_waterfall WHERE component = 'Opening') w
         LEFT JOIN vw_open_pipeline_rep o
           ON o.snapshot_date = w.prev_snapshot_date AND o.hierarchy_key = w.hierarchy_key
          AND o.close_fiscal_quarter = w.close_fiscal_quarter
         WHERE ABS(w.acv_usd - COALESCE(o.open_pipeline_acv_usd, 0)) > {TOL}"""),
    ("QT-01", "calendar", "Forecast quarter boundaries agree with dim_fiscal_quarter",
     """SELECT COUNT(*) FROM fct_forecast_submission f JOIN dim_fiscal_quarter q USING (fiscal_quarter)
        WHERE f.days_to_quarter_end <> DATE_DIFF('day', f.submission_date, q.quarter_end_date)"""),
]


def _row(check_id, category, severity, description, actual, expected) -> dict:
    if expected is None:
        passed = True
    elif isinstance(expected, float):
        passed = actual is not None and abs(float(actual) - expected) <= TOL
    else:
        passed = actual == expected
    return dict(check_id=check_id, category=category, severity=severity, description=description,
                actual=None if actual is None else str(actual), expected=None if expected is None else str(expected),
                passed=bool(passed))


def run(con: duckdb.DuckDBPyConnection, pre_checks: list[dict] | None = None) -> pd.DataFrame:
    out = []
    for c in pre_checks or []:
        out.append(_row(c["check_id"], c["category"], c["severity"], c["description"], c["actual"], c["expected"]))

    for i, (table, key) in enumerate(PRIMARY_KEYS.items(), 1):
        cols = ", ".join(key)
        n = con.execute(f"SELECT COUNT(*) FROM (SELECT {cols} FROM {table} GROUP BY {cols} HAVING COUNT(*) > 1)").fetchone()[0]
        nulls = con.execute(f"SELECT COUNT(*) FROM {table} WHERE " + " OR ".join(f"{k} IS NULL" for k in key)).fetchone()[0]
        out.append(_row(f"PK-{i:02d}", "keys", "error", f"{table}: primary key ({cols}) unique and not null", n + nulls, 0))

    for i, (ct, cc, pt, pc) in enumerate(FOREIGN_KEYS, 1):
        n = con.execute(f"SELECT COUNT(*) FROM {ct} c WHERE c.{cc} IS NOT NULL "
                        f"AND NOT EXISTS (SELECT 1 FROM {pt} p WHERE p.{pc} = c.{cc})").fetchone()[0]
        out.append(_row(f"FK-{i:02d}", "referential", "error", f"{ct}.{cc} -> {pt}.{pc}", n, 0))

    for cid, cat, desc, sql in ZERO_CHECKS:
        out.append(_row(cid, cat, "error", desc, con.execute(sql).fetchone()[0], 0))

    for table, n in BASELINE_COUNTS.items():
        actual = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        out.append(_row(f"BL-{table}", "baseline", "warn", f"{table} row count matches audit", actual, n))
    total = con.execute("SELECT ROUND(SUM(booking_acv_usd), 2) FROM fct_opportunity_outcome").fetchone()[0]
    out.append(_row("BL-bookings", "baseline", "warn", "Total gross bookings match audit / Sheet1 pivot", total,
                    BASELINE_BOOKINGS_TOTAL))
    q = dict(con.execute("SELECT close_fiscal_quarter, ROUND(SUM(booking_acv_usd), 2) FROM fct_opportunity_outcome "
                         "GROUP BY 1").fetchall())
    bad = [k for k, v in BASELINE_BOOKINGS_BY_QUARTER.items() if abs(q.get(k, 0) - v) > TOL]
    out.append(_row("BL-bookings-q", "baseline", "warn", "Quarterly bookings match Sheet1 pivot",
                    len(bad), 0))
    return pd.DataFrame(out)


if __name__ == "__main__":
    db = Path(__file__).resolve().parent / "output" / "reviq.duckdb"
    with duckdb.connect(str(db), read_only=True) as con:
        res = run(con)
    pd.set_option("display.width", 200, "display.max_colwidth", 90, "display.max_rows", 200)
    print(res.to_string(index=False))
    sys.exit(1 if ((~res.passed) & (res.severity == "error")).any() else 0)

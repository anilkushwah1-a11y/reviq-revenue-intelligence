"""
RevIQ - Revenue Intelligence Platform: model build.

Reads the three source datasets (read-only), cleans and conforms them, builds a
star schema in DuckDB, creates the governed semantic views and runs validation
checks. The output database is rebuilt from scratch on every run.

    python model/build_model.py            # reuses the Excel read cache if the workbook is unchanged
    python model/build_model.py --refresh  # forces a fresh read of the Excel workbook

Outputs (model/output/):
    reviq.duckdb        star schema + semantic views + metadata tables
    parquet/*.parquet   one file per table, for BI tools
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import openpyxl
import pandas as pd

MODEL_DIR = Path(__file__).resolve().parent
ROOT = MODEL_DIR.parent
sys.path.insert(0, str(MODEL_DIR))
import validate_model  # noqa: E402

OUT_DIR = MODEL_DIR / "output"
CACHE_DIR = OUT_DIR / "_cache"
PARQUET_DIR = OUT_DIR / "parquet"
DB_PATH = OUT_DIR / "reviq.duckdb"
SQL_VIEWS = MODEL_DIR / "sql" / "semantic_views.sql"

SRC_PIPELINE = ROOT / "Pipeline Snapshots.xlsx"
PIPELINE_SHEET = "SaaS_Pipeline_Fortnightly_Snaps"
SRC_FORECAST = ROOT / "SaaS_Forecast_Submissions.csv"
SRC_TARGETS = ROOT / "SaaS_ACV_Targets_2026_2027.csv"

# --------------------------------------------------------------------------------------
# Source contracts
# --------------------------------------------------------------------------------------
# Source column -> model column. Pipeline "Region"/"Sub_Region" are renamed to the
# platform convention Geo / Region / Country (decision 2026-12-24).
PIPELINE_COLUMNS = {
    "Pipeline_Snapshot_Date": "snapshot_date",
    "Opportunity_ID": "opportunity_id",
    "Opportunity_Name": "opportunity_name",
    "Opportunity_Type": "opportunity_type",
    "Account_ID": "account_id",
    "Account_Name": "account_name",
    "Industry": "industry",
    "Customer_Segment": "customer_segment",
    "Customer_Status": "customer_status",
    "Region": "geo",
    "Sub_Region": "region",
    "Country": "country",
    "Territory": "territory",
    "Sales_Rep_ID": "sales_rep_id",
    "Sales_Rep_Name": "sales_rep_name",
    "Sales_Manager_ID": "sales_manager_id_source",
    "Sales_Manager_Name": "sales_manager_name_source",
    "Regional_VP": "regional_vp",
    "Currency": "currency",
    "Exchange_Rate": "exchange_rate_to_usd",
    "ACV_Local": "acv_local",
    "ACV_USD": "acv_usd",
    "Contract_Term_Months": "contract_term_months",
    "Created_Date": "created_date",
    "Close_Date": "close_date",
    "Original_Close_Date": "original_close_date",
    "Actual_Closed_Date": "actual_closed_date",
    "Last_Modified_Date": "last_modified_date",
    "Last_Stage_Change_Date": "last_stage_change_date",
    "Last_Activity_Date": "last_activity_date",
    "Stage_Name": "stage_name",
    "Probability": "probability",
    "Forecast_Category": "forecast_category",
    "Is_Closed": "is_closed",
    "Is_Won": "is_won",
    "Close_Date_Push_Count": "close_date_push_count",
    "Quarter_Slippage_Count": "quarter_slippage_count",
    "Product_Family": "product_family",
    "Sales_Motion": "sales_motion",
    "Lead_Source": "lead_source",
    "Sales_Channel": "sales_channel",
    "Next_Step": "next_step",
    "Deal_Notes": "deal_notes",
    "Loss_Reason": "loss_reason",
}
# Columns added in Excel (not source data). Dropped: Create Year is wrong on 94% of rows.
DERIVED_EXCEL_COLUMNS = ["Year", "Qtr", "Create Year", "Create Qtr"]
PIPELINE_DATES = ["snapshot_date", "created_date", "close_date", "original_close_date",
                  "actual_closed_date", "last_modified_date", "last_stage_change_date",
                  "last_activity_date"]

HIERARCHY_RENAME = {
    "Hierarchy_Level": "hierarchy_level", "Hierarchy_Key": "hierarchy_key",
    "Parent_Hierarchy_Key": "parent_hierarchy_key", "Geo": "geo", "Region": "region",
    "Country": "country", "Sales_Manager_ID": "sales_manager_id_source",
    "Sales_Manager_Name": "sales_manager_name_source", "Sales_Rep_ID": "sales_rep_id",
    "Sales_Rep_Name": "sales_rep_name",
}
HIERARCHY_COLS = list(HIERARCHY_RENAME.values())
LEVELS = {"Global": 0, "Geo": 1, "Region": 2, "Country": 3, "Manager": 4, "Rep": 5}

FORECAST_MEASURES = [
    "actuals_to_date_acv_usd", "open_pipeline_acv_usd", "model_forecast_acv_usd",
    "rollup_forecast_acv_usd", "management_adjustment_acv_usd", "submitted_forecast_acv_usd",
    "commit_forecast_acv_usd", "best_case_forecast_acv_usd",
    "expected_future_pipeline_bookings_acv_usd",
]

# Stage order and grouping (open stages 1-7, then terminal outcomes).
STAGES = [
    ("Prospecting", 1, "Early"), ("Qualification", 2, "Early"), ("Discovery", 3, "Early"),
    ("Solution Evaluation", 4, "Mid"), ("Proposal", 5, "Mid"),
    ("Negotiation", 6, "Late"), ("Contracting", 7, "Late"),
    ("Closed Won", 8, "Closed Won"), ("Closed Lost", 9, "Closed Lost"),
]

# Manager-ID cleaning: source IDs use the first 3 letters of the country, so the US, UK
# and UAE all produce "UNI". Colliding IDs are re-keyed with these codes.
COUNTRY_CODES = {"United States": "USA", "United Kingdom": "GBR", "United Arab Emirates": "UAE"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def fiscal_quarter(s: pd.Series) -> pd.Series:
    """'YYYY-Qn' label (fiscal year = calendar year). NaT -> <NA>."""
    y = s.dt.year.astype("Int64").astype("string")
    q = s.dt.quarter.astype("Int64").astype("string")
    return y + "-Q" + q


def quarter_index(s: pd.Series) -> pd.Series:
    return s.dt.year * 4 + s.dt.quarter - 1


# --------------------------------------------------------------------------------------
# Extract
# --------------------------------------------------------------------------------------
def read_pipeline_source(refresh: bool) -> pd.DataFrame:
    """Read the snapshot sheet of the workbook (read-only), with a local parquet cache."""
    stat = SRC_PIPELINE.stat()
    signature = {"size": stat.st_size, "mtime": stat.st_mtime, "sheet": PIPELINE_SHEET}
    cache, meta = CACHE_DIR / "pipeline_raw.parquet", CACHE_DIR / "pipeline_raw.json"
    if not refresh and cache.exists() and meta.exists() and json.loads(meta.read_text()) == signature:
        log("Pipeline: workbook unchanged, using read cache")
        return pd.read_parquet(cache)

    log(f"Pipeline: reading '{PIPELINE_SHEET}' from {SRC_PIPELINE.name} (about 30-60 s)")
    wb = openpyxl.load_workbook(SRC_PIPELINE, read_only=True, data_only=True)
    try:
        if PIPELINE_SHEET not in wb.sheetnames:
            raise ValueError(f"Sheet '{PIPELINE_SHEET}' not found; sheets: {wb.sheetnames}")
        rows = wb[PIPELINE_SHEET].iter_rows(values_only=True)
        header = [str(h) for h in next(rows)]
        df = pd.DataFrame(list(rows), columns=header)
    finally:
        wb.close()
    df = df.dropna(how="all")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(cache, index=False)
    meta.write_text(json.dumps(signature))
    return df


# --------------------------------------------------------------------------------------
# Staging
# --------------------------------------------------------------------------------------
def stage_pipeline(raw: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in PIPELINE_COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError(f"Pipeline source is missing columns: {missing}")
    extra = [c for c in raw.columns if c not in PIPELINE_COLUMNS and c not in DERIVED_EXCEL_COLUMNS]
    if extra:
        log(f"WARNING: unexpected pipeline columns ignored: {extra}")

    p = raw[list(PIPELINE_COLUMNS)].rename(columns=PIPELINE_COLUMNS)
    for c in PIPELINE_DATES:
        p[c] = pd.to_datetime(p[c]).dt.normalize()
    for c in ["is_closed", "is_won"]:
        p[c] = p[c].astype(bool)
    for c in ["probability", "contract_term_months", "close_date_push_count", "quarter_slippage_count"]:
        p[c] = p[c].astype("int64")
    for c in ["acv_local", "acv_usd", "exchange_rate_to_usd"]:
        p[c] = p[c].astype("float64")
    for c in ["next_step", "loss_reason"]:
        p[c] = p[c].where(p[c].notna() & (p[c].astype("string").str.strip() != ""), None)

    p["rep_hierarchy_key"] = "Rep|" + p["sales_rep_id"]
    p["manager_hierarchy_key"] = ("Manager|" + p["geo"] + "|" + p["region"] + "|" + p["country"]
                                  + "|" + p["sales_manager_id_source"])
    return p.sort_values(["opportunity_id", "snapshot_date"]).reset_index(drop=True)


def stage_forecast() -> pd.DataFrame:
    f = pd.read_csv(SRC_FORECAST)
    f = f.rename(columns={**HIERARCHY_RENAME,
                          "Forecast_Submission_Date": "submission_date",
                          "Forecast_Quarter": "fiscal_quarter",
                          "Forecast_Horizon": "forecast_horizon"})
    f.columns = [c.lower() for c in f.columns]
    for c in ["submission_date", "quarter_start_date", "quarter_end_date"]:
        f[c] = pd.to_datetime(f[c])
    return f


def stage_targets() -> pd.DataFrame:
    t = pd.read_csv(SRC_TARGETS).rename(columns=HIERARCHY_RENAME)
    t.columns = [c.lower() for c in t.columns]
    for c in ["quarter_start_date", "quarter_end_date", "target_basis_as_of_date"]:
        t[c] = pd.to_datetime(t[c])
    return t


# --------------------------------------------------------------------------------------
# Dimensions
# --------------------------------------------------------------------------------------
def country_code(country: str) -> str:
    return COUNTRY_CODES.get(country) or "".join(ch for ch in country.upper() if ch.isalpha())[:3]


def build_dim_sales_hierarchy(t: pd.DataFrame, f: pd.DataFrame, p: pd.DataFrame):
    h = t[HIERARCHY_COLS].drop_duplicates("hierarchy_key").reset_index(drop=True)
    hf = f[HIERARCHY_COLS].drop_duplicates("hierarchy_key")
    if set(h.hierarchy_key) != set(hf.hierarchy_key):
        raise ValueError("Forecast and target files have different hierarchy nodes")
    pt = h.set_index("hierarchy_key").parent_hierarchy_key.fillna("")
    pf = hf.set_index("hierarchy_key").parent_hierarchy_key.fillna("")
    if not pt.reindex(pf.index).equals(pf):
        raise ValueError("Forecast and target files disagree on parent links")
    if set(h.hierarchy_level) - set(LEVELS):
        raise ValueError(f"Unknown hierarchy levels: {set(h.hierarchy_level) - set(LEVELS)}")

    parent = {k: (v if isinstance(v, str) else None) for k, v in zip(h.hierarchy_key, h.parent_hierarchy_key)}
    level = dict(zip(h.hierarchy_key, h.hierarchy_level))

    # Bridge (closure) table: every ancestor of every node, including itself at depth 0.
    bridge_rows, paths = [], {}
    for key in h.hierarchy_key:
        node, depth, seen, anc = key, 0, set(), {}
        while node is not None:
            if node in seen:
                raise ValueError(f"Cycle in hierarchy at {node}")
            if node not in parent:
                raise ValueError(f"Orphan parent key {node}")
            seen.add(node)
            bridge_rows.append((node, key, depth))
            anc[level[node]] = node
            node, depth = parent[node], depth + 1
        paths[key] = anc
    bridge = pd.DataFrame(bridge_rows, columns=["ancestor_key", "descendant_key", "depth"])
    bridge["ancestor_level"] = bridge.ancestor_key.map(level)
    bridge["descendant_level"] = bridge.descendant_key.map(level)

    for lvl in LEVELS:
        h[f"{lvl.lower()}_key"] = h.hierarchy_key.map(lambda k, lvl=lvl: paths[k].get(lvl))
    h["level_num"] = h.hierarchy_level.map(LEVELS)

    # Clean manager IDs (country-scoped where the source ID collides).
    mgr = h[h.hierarchy_level == "Manager"][["hierarchy_key", "country", "sales_manager_id_source",
                                             "sales_manager_name_source"]].copy()
    colliding = mgr.sales_manager_id_source.duplicated(keep=False)
    seq = mgr.sales_manager_id_source.str.split("-").str[-1]
    mgr["sales_manager_id"] = np.where(colliding, "MGR-" + mgr.country.map(country_code) + "-" + seq,
                                       mgr.sales_manager_id_source)
    mgr["sales_manager_name"] = np.where(colliding, "Manager " + mgr.sales_manager_id.str[4:],
                                         mgr.sales_manager_name_source)
    if not mgr.sales_manager_id.is_unique:
        raise ValueError("Cleaned manager IDs are not unique")
    h = h.merge(mgr[["hierarchy_key", "sales_manager_id", "sales_manager_name"]]
                .rename(columns={"hierarchy_key": "manager_key"}), on="manager_key", how="left")
    manager_map = mgr.rename(columns={"hierarchy_key": "manager_hierarchy_key"})[
        ["manager_hierarchy_key", "sales_manager_id_source", "country", "sales_manager_id", "sales_manager_name"]]

    lv = h.hierarchy_level
    h["node_name"] = np.select(
        [lv == "Global", lv == "Geo", lv == "Region", lv == "Country", lv == "Manager", lv == "Rep"],
        ["Global", h.geo, h.region, h.country, h.sales_manager_name, h.sales_rep_name], default=None)
    names = dict(zip(h.hierarchy_key, h.node_name))
    h["hierarchy_path"] = h.hierarchy_key.map(
        lambda k: " > ".join(names[paths[k][l]] for l in LEVELS if l in paths[k]))

    # Enrich from the pipeline: Regional VP per Geo, territory per rep / manager node.
    vp = p.groupby("geo").regional_vp.unique()
    if vp.map(len).max() > 1:
        raise ValueError("A Geo has more than one Regional VP")
    h["regional_vp"] = h.geo.map(vp.str[0])
    rep_terr = p.groupby("rep_hierarchy_key").territory.unique()
    mgr_terr = p.groupby("manager_hierarchy_key").territory.unique()
    h["territory"] = np.where(
        lv == "Rep", h.hierarchy_key.map(rep_terr.map(lambda a: ", ".join(sorted(a)))),
        np.where(lv == "Manager", h.hierarchy_key.map(mgr_terr.map(lambda a: ", ".join(sorted(a)))), None))

    reps_under = bridge[bridge.descendant_level == "Rep"].groupby("ancestor_key").size()
    h["rep_count"] = h.hierarchy_key.map(reps_under).fillna(0).astype(int)
    h["is_leaf"] = lv == "Rep"

    # The pipeline must map cleanly onto the hierarchy.
    missing_reps = set(p.rep_hierarchy_key) - set(h.hierarchy_key)
    missing_mgrs = set(p.manager_hierarchy_key) - set(h.hierarchy_key)
    if missing_reps or missing_mgrs:
        raise ValueError(f"Pipeline nodes not in hierarchy: {missing_reps | missing_mgrs}")
    rep_parent = p.drop_duplicates("rep_hierarchy_key").set_index("rep_hierarchy_key").manager_hierarchy_key
    if (rep_parent != rep_parent.index.map(parent)).any():
        raise ValueError("Pipeline rep->manager mapping disagrees with the forecast/target hierarchy")

    cols = ["hierarchy_key", "hierarchy_level", "level_num", "parent_hierarchy_key", "node_name",
            "hierarchy_path", "global_key", "geo_key", "region_key", "country_key", "manager_key", "rep_key",
            "geo", "region", "country", "regional_vp", "territory", "sales_manager_id", "sales_manager_name",
            "sales_manager_id_source", "sales_rep_id", "sales_rep_name", "rep_count", "is_leaf"]
    h = h[cols].sort_values(["level_num", "hierarchy_path"]).reset_index(drop=True)
    return h, bridge, manager_map


def build_dim_date(start, end, snapshots, as_of) -> pd.DataFrame:
    d = pd.DataFrame({"date": pd.date_range(start, end, freq="D")})
    d["date_key"] = d.date.dt.strftime("%Y%m%d").astype(int)
    d["year"] = d.date.dt.year
    d["fiscal_year"] = d.year
    d["quarter_num"] = d.date.dt.quarter
    d["fiscal_quarter"] = fiscal_quarter(d.date)
    per = d.date.dt.to_period("Q")
    d["quarter_start_date"] = per.dt.start_time
    d["quarter_end_date"] = per.dt.end_time.dt.normalize()
    d["month_num"] = d.date.dt.month
    d["month_name"] = d.date.dt.strftime("%b")
    d["year_month"] = d.date.dt.strftime("%Y-%m")
    d["day_of_week"] = d.date.dt.day_name()
    d["week_start_date"] = d.date - pd.to_timedelta(d.date.dt.day_of_week, unit="D")
    d["day_of_quarter"] = (d.date - d.quarter_start_date).dt.days + 1
    d["days_to_quarter_end"] = (d.quarter_end_date - d.date).dt.days
    d["is_snapshot_date"] = d.date.isin(snapshots)
    d["is_after_data_as_of"] = d.date > as_of
    return d


def build_dim_snapshot(snapshots) -> pd.DataFrame:
    s = pd.DataFrame({"snapshot_date": sorted(snapshots)})
    s["snapshot_seq"] = np.arange(1, len(s) + 1)
    s["prev_snapshot_date"] = s.snapshot_date.shift()
    s["fiscal_quarter"] = fiscal_quarter(s.snapshot_date)
    s["quarter_end_date"] = s.snapshot_date.dt.to_period("Q").dt.end_time.dt.normalize()
    s["seq_in_quarter"] = s.groupby("fiscal_quarter").cumcount() + 1
    s["snapshots_in_quarter"] = s.groupby("fiscal_quarter").snapshot_date.transform("size")
    s["is_first_in_quarter"] = s.seq_in_quarter == 1
    s["is_last_in_quarter"] = s.seq_in_quarter == s.snapshots_in_quarter
    s["is_latest"] = s.snapshot_seq == s.snapshot_seq.max()
    s["days_to_quarter_end"] = (s.quarter_end_date - s.snapshot_date).dt.days
    deltas = s.snapshot_date.diff().dropna().dt.days
    if not (deltas == 14).all() or not (s.snapshot_date.dt.day_of_week == 0).all():
        raise ValueError("Snapshots are not fortnightly Mondays")
    return s


def build_dim_fiscal_quarter(dim_date, as_of, first_snapshot, target_q, forecast_q, snaps) -> pd.DataFrame:
    q = (dim_date.groupby("fiscal_quarter")
         .agg(fiscal_year=("fiscal_year", "first"), quarter_num=("quarter_num", "first"),
              quarter_start_date=("quarter_start_date", "first"), quarter_end_date=("quarter_end_date", "first"))
         .reset_index())
    q["quarter_index"] = q.fiscal_year * 4 + q.quarter_num - 1
    q["is_in_snapshot_window"] = q.quarter_end_date >= first_snapshot
    # A deal that closes on day d first appears in the first snapshot on or after d, so a
    # quarter's bookings are complete once a snapshot exists on or after its last day.
    q["is_bookings_complete"] = q.is_in_snapshot_window & (q.quarter_end_date <= as_of)
    q["quarter_status"] = np.select(
        [~q.is_in_snapshot_window, q.is_bookings_complete, q.quarter_start_date <= as_of],
        ["Pre-Snapshot", "Complete", "In Progress (Provisional)"], default="Future")
    q["has_target"] = q.fiscal_quarter.isin(target_q)
    q["has_forecast"] = q.fiscal_quarter.isin(forecast_q)
    q["snapshot_count"] = q.fiscal_quarter.map(snaps.groupby("fiscal_quarter").size()).fillna(0).astype(int)
    return q.sort_values("quarter_index").reset_index(drop=True)


def build_dim_stage(p: pd.DataFrame) -> pd.DataFrame:
    s = pd.DataFrame(STAGES, columns=["stage_name", "stage_order", "stage_group"])
    unknown = set(p.stage_name) - set(s.stage_name)
    if unknown:
        raise ValueError(f"Unknown stages: {unknown}")
    prob = p.groupby("stage_name").probability.unique()
    if prob.map(len).max() > 1:
        raise ValueError("A stage has more than one probability")
    s["default_probability"] = s.stage_name.map(prob.str[0]).astype("Int64")
    s["is_closed"] = s.stage_order >= 8
    s["is_won"] = s.stage_name == "Closed Won"
    return s


def build_dim_currency(p: pd.DataFrame) -> pd.DataFrame:
    c = p.groupby("currency").agg(rate_to_usd=("exchange_rate_to_usd", "unique"),
                                  countries=("country", lambda x: ", ".join(sorted(x.unique()))))
    if c.rate_to_usd.map(len).max() > 1:
        raise ValueError("Exchange rates vary over time; dim_currency must become date-keyed")
    c["rate_to_usd"] = c.rate_to_usd.str[0]
    return c.reset_index()


def build_dim_account(p: pd.DataFrame) -> pd.DataFrame:
    cols = ["account_name", "industry", "customer_segment", "country", "region", "geo", "rep_hierarchy_key"]
    g = p.groupby("account_id")
    if g[cols].nunique().max().max() > 1:
        raise ValueError("Account attributes are not stable")
    a = g[cols].first().rename(columns={"rep_hierarchy_key": "owner_rep_hierarchy_key"})
    a["has_existing_customer_opportunity"] = g.customer_status.apply(lambda s: (s == "Existing Customer").any())
    a["opportunity_count"] = g.opportunity_id.nunique()
    return a.reset_index()


def build_dim_opportunity(p: pd.DataFrame, dim_snapshot: pd.DataFrame) -> pd.DataFrame:
    static = ["opportunity_name", "opportunity_type", "account_id", "product_family", "contract_term_months",
              "sales_motion", "lead_source", "sales_channel", "customer_status", "currency",
              "exchange_rate_to_usd", "created_date", "original_close_date", "rep_hierarchy_key"]
    g = p.groupby("opportunity_id")
    drift = g[static].nunique()
    if (drift > 1).any().any():
        raise ValueError(f"Static opportunity attributes change over time: {list(drift.columns[(drift > 1).any()])}")
    o = g[static].first()
    last = g.tail(1).set_index("opportunity_id")
    o["first_snapshot_date"] = g.snapshot_date.min()
    o["last_snapshot_date"] = g.snapshot_date.max()
    o["snapshot_count"] = g.size()
    o["is_opening_pipeline"] = o.first_snapshot_date == dim_snapshot.snapshot_date.min()
    o["current_status"] = np.where(last.is_won, "Won", np.where(last.is_closed, "Lost", "Open"))
    o["actual_closed_date"] = last.actual_closed_date
    o["latest_acv_usd"] = last.acv_usd
    o["latest_stage_name"] = last.stage_name
    o["created_fiscal_quarter"] = fiscal_quarter(o.created_date)
    o["original_close_fiscal_quarter"] = fiscal_quarter(o.original_close_date)
    return o.reset_index()


# --------------------------------------------------------------------------------------
# Facts
# --------------------------------------------------------------------------------------
def build_fct_pipeline_snapshot(p: pd.DataFrame, stage_order: dict) -> pd.DataFrame:
    s = p.copy()
    s["stage_order"] = s.stage_name.map(stage_order)
    s["row_status"] = np.where(s.is_won, "Won", np.where(s.is_closed, "Lost", "Open"))
    s["is_open"] = ~s.is_closed
    s["weighted_acv_usd"] = (s.acv_usd * s.probability / 100).round(2)
    s["close_fiscal_quarter"] = fiscal_quarter(s.close_date)
    s["quarters_out"] = quarter_index(s.close_date) - quarter_index(s.snapshot_date)
    s["age_days"] = (s.snapshot_date - s.created_date).dt.days
    s["days_in_stage"] = (s.snapshot_date - s.last_stage_change_date).dt.days
    s["days_since_activity"] = (s.snapshot_date - s.last_activity_date).dt.days
    cols = ["snapshot_date", "opportunity_id", "rep_hierarchy_key", "account_id", "stage_name", "stage_order",
            "forecast_category", "probability", "row_status", "is_open", "is_closed", "is_won", "currency",
            "acv_local", "acv_usd", "weighted_acv_usd", "close_date", "close_fiscal_quarter", "quarters_out",
            "actual_closed_date", "close_date_push_count", "quarter_slippage_count", "last_modified_date",
            "last_stage_change_date", "last_activity_date", "age_days", "days_in_stage", "days_since_activity",
            "next_step", "deal_notes", "loss_reason"]
    return s[cols]


def build_fct_pipeline_movement(fps: pd.DataFrame, first_snapshot) -> pd.DataFrame:
    """Change of each opportunity versus its previous snapshot (fps is sorted by opp, date)."""
    m = fps[["snapshot_date", "opportunity_id", "rep_hierarchy_key", "row_status", "is_open", "stage_order",
             "forecast_category", "acv_usd", "close_date", "close_fiscal_quarter"]].copy()
    m = m.rename(columns={"row_status": "curr_row_status", "is_open": "curr_is_open",
                          "stage_order": "curr_stage_order", "forecast_category": "curr_forecast_category",
                          "acv_usd": "curr_acv_usd", "close_date": "curr_close_date",
                          "close_fiscal_quarter": "curr_close_fiscal_quarter"})
    g = m.groupby("opportunity_id")
    for c in ["snapshot_date", "row_status", "is_open", "stage_order", "forecast_category", "acv_usd",
              "close_date", "close_fiscal_quarter"]:
        src = c if c == "snapshot_date" else f"curr_{c}"
        m[f"prev_{c}"] = g[src].shift()
    m = m.rename(columns={"prev_snapshot_date": "prev_opp_snapshot_date"})
    has_prev = m.prev_row_status.notna()
    m["prev_is_open"] = m.prev_is_open.astype("boolean")
    both_open = has_prev & m.prev_is_open.fillna(False).astype(bool) & m.curr_is_open

    m["acv_delta_usd"] = np.where(has_prev, m.curr_acv_usd - m.prev_acv_usd, np.nan)
    qi_prev = quarter_index(m.prev_close_date)
    qi_curr = quarter_index(m.curr_close_date)
    m["quarters_moved"] = np.where(both_open, qi_curr - qi_prev, np.nan)
    m["close_date_change"] = np.where(~both_open, None, np.select(
        [m.curr_close_date > m.prev_close_date, m.curr_close_date < m.prev_close_date], ["Later", "Earlier"], "Unchanged"))
    m["close_quarter_change"] = np.where(~both_open, None, np.select(
        [qi_curr > qi_prev, qi_curr < qi_prev], ["Pushed Out", "Pulled In"], "Unchanged"))
    m["stage_change"] = np.where(~has_prev, None, np.select(
        [m.curr_stage_order > m.prev_stage_order, m.curr_stage_order < m.prev_stage_order],
        ["Advanced", "Regressed"], "Unchanged"))
    m.loc[has_prev & ~m.curr_is_open, "stage_change"] = "Closed"

    m["movement_category"] = np.select(
        [~has_prev & (m.snapshot_date == first_snapshot), ~has_prev,
         m.curr_row_status == "Won", m.curr_row_status == "Lost",
         m.close_quarter_change == "Pushed Out", m.close_quarter_change == "Pulled In",
         m.acv_delta_usd > 0, m.acv_delta_usd < 0,
         m.stage_change == "Advanced", m.stage_change == "Regressed",
         m.close_date_change.isin(["Later", "Earlier"])],
        ["Opening Pipeline", "New", "Won", "Lost", "Pushed Out", "Pulled In", "ACV Increase", "ACV Decrease",
         "Stage Advanced", "Stage Regressed", "Close Date Moved (Same Quarter)"], "No Change")
    cols = ["snapshot_date", "opportunity_id", "rep_hierarchy_key", "movement_category", "prev_opp_snapshot_date",
            "prev_row_status", "curr_row_status", "prev_is_open", "curr_is_open", "prev_stage_order",
            "curr_stage_order", "stage_change", "prev_forecast_category", "curr_forecast_category",
            "prev_acv_usd", "curr_acv_usd", "acv_delta_usd", "prev_close_date", "curr_close_date",
            "prev_close_fiscal_quarter", "curr_close_fiscal_quarter", "close_date_change",
            "close_quarter_change", "quarters_moved"]
    m = m[cols]
    m["prev_stage_order"] = m.prev_stage_order.astype("Int64")
    m["quarters_moved"] = pd.array(m.quarters_moved, dtype="Int64")
    return m


def build_fct_opportunity_outcome(fps: pd.DataFrame, dim_opp: pd.DataFrame) -> pd.DataFrame:
    fps = fps.copy()
    g = fps.groupby("opportunity_id")
    fps["last_open_snapshot_date"] = g.snapshot_date.shift()
    fps["last_open_close_date"] = g.close_date.shift()
    fps["last_open_acv_usd"] = g.acv_usd.shift()
    fps["last_open_stage_name"] = g.stage_name.shift()
    fps["last_open_forecast_category"] = g.forecast_category.shift()
    c = fps[fps.is_closed].copy()
    if c.opportunity_id.duplicated().any():
        raise ValueError("An opportunity has more than one closed row")
    c = c.merge(dim_opp[["opportunity_id", "opportunity_type", "product_family", "created_date",
                         "original_close_date", "currency"]], on="opportunity_id", how="left", suffixes=("", "_dim"))
    c["outcome"] = np.where(c.is_won, "Won", "Lost")
    c["close_fiscal_quarter"] = fiscal_quarter(c.actual_closed_date)
    c["booking_acv_usd"] = np.where(c.is_won, c.acv_usd, 0.0)
    c["acv_change_at_close_usd"] = c.acv_usd - c.last_open_acv_usd
    c["cycle_days"] = (c.actual_closed_date - c.created_date).dt.days
    c["last_open_close_fiscal_quarter"] = fiscal_quarter(c.last_open_close_date)
    c["closed_in_expected_quarter"] = c.close_fiscal_quarter == c.last_open_close_fiscal_quarter
    c["quarters_slipped_vs_original"] = quarter_index(c.actual_closed_date) - quarter_index(c.original_close_date)
    c = c.rename(columns={"snapshot_date": "terminal_snapshot_date",
                          "close_date_push_count": "final_close_date_push_count"})
    cols = ["opportunity_id", "outcome", "is_won", "actual_closed_date", "close_fiscal_quarter",
            "terminal_snapshot_date", "rep_hierarchy_key", "account_id", "opportunity_type", "product_family",
            "currency", "acv_usd", "booking_acv_usd", "last_open_snapshot_date", "last_open_acv_usd",
            "acv_change_at_close_usd", "last_open_stage_name", "last_open_forecast_category",
            "last_open_close_date", "last_open_close_fiscal_quarter", "closed_in_expected_quarter",
            "created_date", "original_close_date", "cycle_days", "quarters_slipped_vs_original",
            "final_close_date_push_count", "quarter_slippage_count", "loss_reason"]
    return c[cols].sort_values(["actual_closed_date", "opportunity_id"]).reset_index(drop=True)


def build_fct_forecast(f: pd.DataFrame) -> pd.DataFrame:
    x = f.copy()
    seq = (x[["fiscal_quarter", "submission_date"]].drop_duplicates()
           .sort_values(["fiscal_quarter", "submission_date"]))
    seq["submission_seq_in_quarter"] = seq.groupby("fiscal_quarter").cumcount() + 1
    seq["submissions_in_quarter"] = seq.groupby("fiscal_quarter").submission_date.transform("size")
    x = x.merge(seq, on=["fiscal_quarter", "submission_date"], how="left")
    x["is_first_submission_for_quarter"] = x.submission_seq_in_quarter == 1
    x["is_latest_submission_for_quarter"] = x.submission_seq_in_quarter == x.submissions_in_quarter
    x["days_to_quarter_end"] = (x.quarter_end_date - x.submission_date).dt.days
    x["weeks_to_quarter_end"] = x.days_to_quarter_end // 7
    cols = ["submission_date", "fiscal_quarter", "forecast_horizon", "hierarchy_key", "hierarchy_level",
            *FORECAST_MEASURES, "submission_seq_in_quarter", "submissions_in_quarter",
            "is_first_submission_for_quarter", "is_latest_submission_for_quarter",
            "days_to_quarter_end", "weeks_to_quarter_end"]
    return x[cols].sort_values(["submission_date", "fiscal_quarter", "hierarchy_key"]).reset_index(drop=True)


def build_fct_target(t: pd.DataFrame) -> pd.DataFrame:
    cols = ["fiscal_quarter", "fiscal_year", "hierarchy_key", "hierarchy_level", "target_acv_usd",
            "target_basis_as_of_date"]
    return t[cols].sort_values(["fiscal_quarter", "hierarchy_key"]).reset_index(drop=True)


# --------------------------------------------------------------------------------------
# Pre-load checks that need the staged sources (the dropped forecast target column)
# --------------------------------------------------------------------------------------
def source_checks(f: pd.DataFrame, t: pd.DataFrame, raw: pd.DataFrame) -> list[dict]:
    out = []
    fx = f[f.target_acv_usd.notna()].merge(t[["fiscal_quarter", "hierarchy_key", "target_acv_usd"]],
                                           on=["fiscal_quarter", "hierarchy_key"], how="left", suffixes=("_f", "_t"))
    bad = int(((fx.target_acv_usd_f - fx.target_acv_usd_t).abs() > 0.01).sum() + fx.target_acv_usd_t.isna().sum())
    out.append(dict(check_id="SRC-01", category="source", severity="error",
                    description="Forecast Target_ACV_USD (dropped) equals the target file on every row",
                    actual=bad, expected=0))
    bad_q = int((fiscal_quarter(f.quarter_start_date) != f.fiscal_quarter).sum()
                + (fiscal_quarter(t.quarter_start_date) != t.fiscal_quarter).sum())
    out.append(dict(check_id="SRC-02", category="source", severity="error",
                    description="Forecast and target quarter labels match their quarter start dates",
                    actual=bad_q, expected=0))
    out.append(dict(check_id="SRC-03", category="source", severity="error",
                    description="Forecast and target files are USD only",
                    actual=int((f.currency != "USD").sum() + (t.currency != "USD").sum()), expected=0))
    out.append(dict(check_id="SRC-04", category="source", severity="warn",
                    description="Excel-derived 'Create Year' rows that were wrong (column dropped)",
                    actual=int((raw["Create Year"] != pd.to_datetime(raw["Created_Date"]).dt.year).sum())
                    if "Create Year" in raw.columns else 0,
                    expected=None))
    return out


# --------------------------------------------------------------------------------------
# Metadata
# --------------------------------------------------------------------------------------
DQ_LOG = [
    ("DQ-01", "Pipeline workbook", "Excel-derived columns Year, Qtr, Create Year, Create Qtr (Create Year = 1900 on 94% of rows)",
     "Dropped. Equivalent attributes come from dim_date / dim_fiscal_quarter.", "Resolved"),
    ("DQ-02", "Pipeline workbook", "Sheet1 is an analyst pivot, not source data. Its 'All' pivot sums ACV across snapshots.",
     "Not ingested.", "Resolved"),
    ("DQ-03", "All", "Manager IDs MGR-UNI-01/02/03 collide across United States, United Kingdom and United Arab Emirates",
     "Re-keyed per country (MGR-USA-nn / MGR-GBR-nn / MGR-UAE-nn). Source ID kept as sales_manager_id_source.", "Resolved"),
    ("DQ-04", "Pipeline", "Pipeline Region/Sub_Region mean forecast/target Geo/Region",
     "Renamed to Geo / Region / Country everywhere.", "Resolved"),
    ("DQ-05", "Forecast", "Target_ACV_USD duplicates the target file",
     "Dropped from fct_forecast_submission after a 100% equality check (SRC-01).", "Resolved"),
    ("DQ-06", "Pipeline", "Closures appear in the next snapshot; 14% of won ACV lands in a snapshot dated in the next quarter",
     "Bookings are dated by actual_closed_date in fct_opportunity_outcome.", "Resolved"),
    ("DQ-07", "Pipeline", "Terminal row overwrites Close_Date with the actual close date",
     "fct_opportunity_outcome keeps last_open_close_date for slippage-at-close analysis.", "Resolved"),
    ("DQ-08", "All", "Data ends 2026-12-14; 2026-Q4 closures from 15-31 Dec are not captured",
     "dim_fiscal_quarter.quarter_status = 'In Progress (Provisional)'; excluded from forecast accuracy.", "Open (data timing)"),
    ("DQ-09", "Pipeline", "FX rates are static per currency",
     "dim_currency holds one rate; becomes date-keyed if FX varies in future.", "Accepted"),
    ("DQ-10", "Business rule", "Renewals are part of gross bookings",
     "Counted toward bookings and target attainment (decision 2026-12-24). Type split kept for a later NB/renewal target split.", "Accepted"),
    ("DQ-11", "Pipeline", "Opportunity_Name is not unique",
     "Joins use opportunity_id only.", "Accepted"),
    ("DQ-12", "Targets", "Targets exist for 2026-2027 only",
     "Attainment and coverage-to-target are available from 2026-Q1.", "Accepted"),
]

METRICS = [
    ("Gross Bookings", "Sum of terminal ACV_USD of Closed Won opportunities, dated by actual_closed_date. Includes New Business, Expansion and Renewal. Not revenue or net ARR.",
     "vw_bookings_node_quarter.bookings_acv_usd", "Additive"),
    ("Open Pipeline", "Sum of ACV_USD of open opportunities in ONE snapshot, by close quarter.",
     "vw_open_pipeline_node.open_pipeline_acv_usd", "Semi-additive (never across snapshots)"),
    ("Weighted Pipeline", "Sum of ACV_USD x stage probability for open opportunities in one snapshot.",
     "vw_open_pipeline_node.weighted_pipeline_acv_usd", "Semi-additive (never across snapshots)"),
    ("Target", "Quarterly ACV target for a hierarchy node (2026-2027).", "fct_target.target_acv_usd",
     "Additive across nodes of ONE level"),
    ("Attainment %", "Gross bookings / target for the node and quarter. 2026-Q4 is provisional.",
     "vw_target_attainment.attainment_pct", "Ratio"),
    ("Pipeline Coverage", "Open pipeline for the quarter / (target - actuals to date), at a submission date.",
     "vw_forecast_call.pipeline_coverage_ratio", "Ratio"),
    ("Submitted Forecast", "The node's own forecast call = rollup of children's calls + this level's management adjustment.",
     "vw_forecast_call.submitted_forecast_acv_usd", "Non-additive (never sum across nodes or levels)"),
    ("Commit / Best Case", "The node's own commit and best-case calls.", "vw_forecast_call", "Non-additive"),
    ("Management Adjustment", "This level's judgement on top of the rollup of its children.",
     "vw_forecast_call.management_adjustment_acv_usd", "Non-additive"),
    ("Forecast Error %", "(Call - final bookings) / final bookings, complete quarters only.",
     "vw_forecast_accuracy", "Ratio"),
    ("Win Rate", "Won / (won + lost) by count, and won ACV / closed ACV.", "vw_bookings_node_quarter", "Ratio"),
    ("Pipeline Waterfall", "Opening + New + Moved In + Moved Out + ACV Change + Won + Lost = Closing open pipeline for a close quarter between two snapshots.",
     "vw_pipeline_waterfall_node", "Additive within one snapshot interval"),
]


# --------------------------------------------------------------------------------------
# Load
# --------------------------------------------------------------------------------------
def write_table(con, name: str, df: pd.DataFrame) -> None:
    """Create a DuckDB table; datetime columns are stored as DATE (the model has no times)."""
    con.register("_df", df)
    sel = ", ".join(
        f'CAST("{c}" AS DATE) AS "{c}"' if pd.api.types.is_datetime64_any_dtype(df[c]) else f'"{c}"'
        for c in df.columns)
    con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT {sel} FROM _df")
    con.unregister("_df")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true", help="re-read the Excel workbook (ignore the cache)")
    args = ap.parse_args()
    t0 = time.time()

    raw = read_pipeline_source(args.refresh)
    p = stage_pipeline(raw)
    f = stage_forecast()
    t = stage_targets()
    log(f"Staged: pipeline {len(p):,} | forecast {len(f):,} | targets {len(t):,}")

    snapshots = pd.DatetimeIndex(sorted(p.snapshot_date.unique()))
    as_of, first_snap = snapshots.max(), snapshots.min()

    dim_h, bridge, manager_map = build_dim_sales_hierarchy(t, f, p)
    p = p.merge(manager_map[["manager_hierarchy_key", "sales_manager_id", "sales_manager_name"]],
                on="manager_hierarchy_key", how="left")
    dim_snap = build_dim_snapshot(snapshots)
    start = min(p.created_date.min(), first_snap).to_period("Y").start_time
    end = max(p.close_date.max(), t.quarter_end_date.max(), f.quarter_end_date.max()).to_period("Y").end_time.normalize()
    dim_dt = build_dim_date(start, end, snapshots, as_of)
    dim_q = build_dim_fiscal_quarter(dim_dt, as_of, first_snap, set(t.fiscal_quarter), set(f.fiscal_quarter), dim_snap)
    dim_stage = build_dim_stage(p)
    dim_cur = build_dim_currency(p)
    dim_acc = build_dim_account(p)
    dim_opp = build_dim_opportunity(p, dim_snap)

    fps = build_fct_pipeline_snapshot(p, dict(zip(dim_stage.stage_name, dim_stage.stage_order)))
    mov = build_fct_pipeline_movement(fps, first_snap)
    outc = build_fct_opportunity_outcome(fps, dim_opp)
    fcs = build_fct_forecast(f)
    tgt = build_fct_target(t)
    log("Dimensions and facts built")

    pre = source_checks(f, t, raw)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        try:
            DB_PATH.unlink()
        except PermissionError:
            log(f"ERROR: {DB_PATH} is open in another program; close it and re-run.")
            return 2
    con = duckdb.connect(str(DB_PATH))
    tables = {
        "dim_date": dim_dt, "dim_fiscal_quarter": dim_q, "dim_snapshot": dim_snap,
        "dim_sales_hierarchy": dim_h, "bridge_hierarchy": bridge, "dim_opportunity": dim_opp,
        "dim_account": dim_acc, "dim_stage": dim_stage, "dim_currency": dim_cur,
        "fct_pipeline_snapshot": fps, "fct_pipeline_movement": mov, "fct_opportunity_outcome": outc,
        "fct_forecast_submission": fcs, "fct_target": tgt,
    }
    for name, df in tables.items():
        write_table(con, name, df)

    write_table(con, "meta_data_quality_log", pd.DataFrame(
        DQ_LOG, columns=["issue_id", "dataset", "issue", "treatment", "status"]))
    write_table(con, "meta_metric_catalog", pd.DataFrame(
        METRICS, columns=["metric", "definition", "source", "additivity"]))
    sources = [SRC_PIPELINE, SRC_FORECAST, SRC_TARGETS]
    write_table(con, "meta_build_info", pd.DataFrame([{
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "data_as_of_date": as_of.date().isoformat(),
        "first_snapshot_date": first_snap.date().isoformat(),
        "sources": json.dumps({s.name: {"bytes": s.stat().st_size,
                                        "modified": datetime.fromtimestamp(s.stat().st_mtime).isoformat(timespec="seconds")}
                               for s in sources}),
        "row_counts": json.dumps({k: len(v) for k, v in tables.items()}),
    }]))

    con.execute(SQL_VIEWS.read_text(encoding="utf-8"))
    log("Tables and semantic views created")

    results = validate_model.run(con, pre)
    write_table(con, "meta_validation_results", results)

    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    for old in PARQUET_DIR.glob("*.parquet"):
        old.unlink()
    for name in [*tables, "meta_data_quality_log", "meta_metric_catalog", "meta_validation_results"]:
        con.execute(f"COPY {name} TO '{(PARQUET_DIR / f'{name}.parquet').as_posix()}' (FORMAT PARQUET)")
    con.close()

    failed_err = results[(~results.passed) & (results.severity == "error")]
    failed_warn = results[(~results.passed) & (results.severity == "warn")]
    log(f"Validation: {int(results.passed.sum())}/{len(results)} passed, "
        f"{len(failed_err)} error(s), {len(failed_warn)} warning(s)")
    for _, r in pd.concat([failed_err, failed_warn]).iterrows():
        log(f"  FAIL [{r.severity}] {r.check_id} {r.description}: actual={r.actual} expected={r.expected}")
    log(f"Done in {time.time() - t0:.0f} s -> {DB_PATH}")
    return 1 if len(failed_err) else 0


if __name__ == "__main__":
    sys.exit(main())

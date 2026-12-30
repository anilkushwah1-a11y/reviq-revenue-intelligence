"""
Data access for the RevIQ quarter view.

All figures come from model/output/reviq.duckdb (built by model/build_model.py).
Everything is computed "as of" one forecast submission date, which is also a
pipeline snapshot date, so the view can be replayed for any submission in the quarter.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

DB_PATH = Path(__file__).resolve().parents[1] / "model" / "output" / "reviq.duckdb"

# Display order of the Geo rows (Global is appended last).
GEO_ORDER = ["EMEA", "Americas", "APAC"]


# Forecast call used as "the forecast": key -> (column in the view rows, display label).
CALLS = {
    "commit": ("commit_call", "Commit"),
    "submitted": ("submitted_call", "Most likely"),
    "best_case": ("best_case_call", "Best case"),
}
DEFAULT_CALL = "commit"


@dataclass(frozen=True)
class QuarterView:
    fiscal_year: int
    fiscal_quarter: str          # e.g. "2026-Q4"
    as_of: pd.Timestamp          # submission / snapshot date
    call: str                    # key of CALLS used for forecast, projection and judgement
    prior_quarters: list[str]    # quarters of the fiscal year before fiscal_quarter
    quarter_status: str
    rows: pd.DataFrame           # one row per Geo + Global (by="geo") or per Region + its Geo (by="region")
    judgement: float             # Global call minus the sum of the Geo calls (for the chosen call); by="geo" only
    weights: dict = field(default_factory=dict)   # forecast category -> conversion rate used for Weighted
    by: str = "geo"
    geo_judgement: dict = field(default_factory=dict)   # by="region": Geo call minus the sum of its Region calls

    @property
    def call_label(self) -> str:
        return CALLS[self.call][1]


def connect() -> duckdb.DuckDBPyConnection:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"{DB_PATH} not found. Run: python model/build_model.py")
    return duckdb.connect(str(DB_PATH), read_only=True)


def submission_dates(con, fiscal_quarter: str, horizon: str = "Current Quarter") -> list[pd.Timestamp]:
    """Submission dates for the quarter at the given horizon, oldest first."""
    rows = con.execute(
        """SELECT DISTINCT submission_date FROM fct_forecast_submission
           WHERE fiscal_quarter = ? AND forecast_horizon = ? ORDER BY 1""",
        [fiscal_quarter, horizon]).fetchall()
    return [pd.Timestamp(r[0]) for r in rows]


def data_as_of(con) -> str:
    return con.execute("SELECT data_as_of_date FROM meta_build_info").fetchone()[0]


VIEW_SQL = """
WITH
q AS (
    SELECT fiscal_year, quarter_start_date, quarter_end_date, quarter_index, quarter_status
    FROM dim_fiscal_quarter WHERE fiscal_quarter = $fq
),
nodes AS (
    SELECT hierarchy_key, node_name, hierarchy_level, level_num, geo, region
    FROM dim_sales_hierarchy WHERE hierarchy_level IN (SELECT UNNEST($levels))
),
-- Bookings by node and quarter, using only deals visible at the as-of snapshot.
bookings AS (
    SELECT b.ancestor_key AS hierarchy_key, o.close_fiscal_quarter AS fiscal_quarter,
           SUM(o.booking_acv_usd) AS bookings
    FROM fct_opportunity_outcome o
    JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    WHERE o.is_won AND o.terminal_snapshot_date <= $as_of
    GROUP BY ALL
),
-- Prior-year same quarter, closures up to the same day of quarter (for linearity).
py_qtd AS (
    SELECT b.ancestor_key AS hierarchy_key, SUM(o.booking_acv_usd) AS py_qtd_bookings
    FROM fct_opportunity_outcome o
    JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    JOIN dim_fiscal_quarter pq ON pq.fiscal_quarter = o.close_fiscal_quarter
    CROSS JOIN q
    WHERE o.is_won AND pq.quarter_index = q.quarter_index - 4
      AND o.actual_closed_date <= pq.quarter_start_date + CAST(DATE_DIFF('day', q.quarter_start_date, $as_of) AS INTEGER)
    GROUP BY ALL
),
py_final AS (
    SELECT bk.hierarchy_key, bk.bookings AS py_quarter_bookings
    FROM bookings bk JOIN dim_fiscal_quarter pq ON pq.fiscal_quarter = bk.fiscal_quarter
    CROSS JOIN q WHERE pq.quarter_index = q.quarter_index - 4
),
py_fy AS (   -- prior fiscal year, full-year bookings
    SELECT bk.hierarchy_key, SUM(bk.bookings) AS py_fy_bookings
    FROM bookings bk JOIN dim_fiscal_quarter fq ON fq.fiscal_quarter = bk.fiscal_quarter
    CROSS JOIN q WHERE fq.fiscal_year = q.fiscal_year - 1
    GROUP BY ALL
),
fy_target AS (
    SELECT hierarchy_key, SUM(target_acv_usd) AS fy_target
    FROM fct_target CROSS JOIN q WHERE fct_target.fiscal_year = q.fiscal_year GROUP BY ALL
),
prior_actuals AS (   -- bookings in quarters of the fiscal year before the selected one
    SELECT bk.hierarchy_key, SUM(bk.bookings) AS prior_bookings
    FROM bookings bk JOIN dim_fiscal_quarter fq ON fq.fiscal_quarter = bk.fiscal_quarter
    CROSS JOIN q
    WHERE fq.fiscal_year = q.fiscal_year AND fq.quarter_index < q.quarter_index
    GROUP BY ALL
),
fc AS (
    SELECT hierarchy_key, submitted_forecast_acv_usd AS submitted_call, commit_forecast_acv_usd AS commit_call,
           best_case_forecast_acv_usd AS best_case_call, actuals_to_date_acv_usd AS actuals_qtd,
           management_adjustment_acv_usd AS mgmt_adjustment
    FROM fct_forecast_submission
    WHERE fiscal_quarter = $fq AND submission_date = $as_of
),
qt AS (SELECT hierarchy_key, target_acv_usd AS q_target FROM fct_target WHERE fiscal_quarter = $fq),
pipe AS (
    SELECT hierarchy_key, open_pipeline_acv_usd AS pipe_total, weighted_pipeline_acv_usd AS pipe_weighted,
           commit_category_acv_usd AS pipe_commit, best_case_category_acv_usd AS pipe_best_case,
           pipeline_category_acv_usd AS pipe_pipeline, open_count AS pipe_count
    FROM vw_open_pipeline_node
    WHERE snapshot_date = $as_of AND close_fiscal_quarter = $fq
)
SELECT
    n.hierarchy_key, n.node_name, n.hierarchy_level, n.geo, n.region,
    COALESCE(pa.prior_bookings, 0)                         AS prior_bookings,
    ft.fy_target,
    pf.py_fy_bookings,
    qt.q_target, fc.submitted_call, fc.commit_call, fc.best_case_call, fc.mgmt_adjustment,
    fc.actuals_qtd,
    py.py_quarter_bookings,
    COALESCE(pq.py_qtd_bookings, 0)                        AS py_qtd_bookings,
    COALESCE(p.pipe_total, 0) AS pipe_total, COALESCE(p.pipe_weighted, 0) AS pipe_weighted,
    COALESCE(p.pipe_commit, 0) AS pipe_commit, COALESCE(p.pipe_best_case, 0) AS pipe_best_case,
    COALESCE(p.pipe_pipeline, 0) AS pipe_pipeline, COALESCE(p.pipe_count, 0) AS pipe_count
FROM nodes n
LEFT JOIN prior_actuals pa USING (hierarchy_key)
LEFT JOIN fy_target ft     USING (hierarchy_key)
LEFT JOIN py_fy pf         USING (hierarchy_key)
LEFT JOIN fc               USING (hierarchy_key)
LEFT JOIN qt               USING (hierarchy_key)
LEFT JOIN py_final py      USING (hierarchy_key)
LEFT JOIN py_qtd pq        USING (hierarchy_key)
LEFT JOIN pipe p           USING (hierarchy_key)
"""

QUARTER_SQL = """
SELECT b.ancestor_key AS hierarchy_key, t.fiscal_quarter,
       COALESCE(SUM(o.booking_acv_usd), 0) AS bookings, MAX(t.target_acv_usd) AS target
FROM fct_target t
JOIN bridge_hierarchy b ON b.ancestor_key = t.hierarchy_key
LEFT JOIN fct_opportunity_outcome o
       ON o.rep_hierarchy_key = b.descendant_key AND o.close_fiscal_quarter = t.fiscal_quarter
      AND o.is_won AND o.terminal_snapshot_date <= $as_of
WHERE t.fiscal_quarter IN (SELECT UNNEST($quarters))
GROUP BY ALL
"""


def load_quarter_view(con, fiscal_quarter: str, as_of: pd.Timestamp, call: str = DEFAULT_CALL,
                      by: str = "geo") -> QuarterView:
    """by="geo": WW and Geo rows. by="region": each Geo's Regions followed by the Geo itself."""
    if by not in ("geo", "region"):
        raise ValueError(f"by must be 'geo' or 'region', not {by!r}")
    if call not in CALLS:
        raise ValueError(f"Unknown forecast call {call!r}; expected one of {list(CALLS)}")
    meta = con.execute(
        "SELECT fiscal_year, quarter_num, quarter_status FROM dim_fiscal_quarter WHERE fiscal_quarter = ?",
        [fiscal_quarter]).fetchone()
    if meta is None:
        raise ValueError(f"Unknown quarter {fiscal_quarter}")
    fy, qnum, status = meta
    prior = [f"{fy}-Q{i}" for i in range(1, qnum)]
    levels = ["Global", "Geo"] if by == "geo" else ["Geo", "Region"]
    params = {"fq": fiscal_quarter, "as_of": as_of.date(), "levels": levels}

    rows = con.execute(VIEW_SQL, params).df()
    if prior:
        qa = con.execute(QUARTER_SQL, {"as_of": as_of.date(), "quarters": prior}).df()
        for qtr in prior:
            part = qa[qa.fiscal_quarter == qtr].set_index("hierarchy_key")
            rows[f"{qtr}_bookings"] = rows.hierarchy_key.map(part.bookings)
            rows[f"{qtr}_target"] = rows.hierarchy_key.map(part.target)

    # Derived measures, all driven by the chosen forecast call
    rows["forecast"] = rows[CALLS[call][0]]
    rows["projected_finish"] = rows.prior_bookings + rows.forecast
    rows["fy_attainment"] = rows.projected_finish / rows.fy_target
    rows["fy_gap"] = rows.projected_finish - rows.fy_target
    rows["fy_vs_py"] = rows.projected_finish / rows.py_fy_bookings.where(rows.py_fy_bookings > 0) - 1
    rows["fcst_vs_target"] = rows.forecast / rows.q_target
    rows["gap_to_target"] = rows.forecast - rows.q_target
    rows["fcst_yoy"] = rows.forecast / rows.py_quarter_bookings - 1
    rows["linearity_yoy"] = rows.actuals_qtd / rows.py_qtd_bookings.where(rows.py_qtd_bookings > 0) - 1
    weights = _apply_category_weights(con, rows)

    if by == "region":
        geo_rank = {g: i for i, g in enumerate(GEO_ORDER)}
        rows = (rows.assign(_g=rows.geo.map(geo_rank).fillna(50), _l=(rows.hierarchy_level == "Geo").astype(int))
                    .sort_values(["_g", "_l", "region"]).drop(columns=["_g", "_l"]).reset_index(drop=True))
        reg = rows[rows.hierarchy_level == "Region"].groupby("geo").forecast.sum()
        geo_j = {g: float(f - reg.get(g, 0.0)) for g, f in
                 rows.loc[rows.hierarchy_level == "Geo", ["geo", "forecast"]].itertuples(index=False)}
        return QuarterView(fy, fiscal_quarter, as_of, call, prior, status, rows, float("nan"), weights,
                           "region", geo_j)
    rows = _sort_rows(rows)
    return QuarterView(fy, fiscal_quarter, as_of, call, prior, status, rows, _judgement(rows), weights)


def _sort_rows(rows: pd.DataFrame) -> pd.DataFrame:
    order = {g: i for i, g in enumerate(GEO_ORDER)}
    rows = rows.assign(_s=[99 if lvl == "Global" else order.get(n, 50)
                           for lvl, n in zip(rows.hierarchy_level, rows.node_name)])
    return rows.sort_values("_s").drop(columns="_s").reset_index(drop=True)


def _judgement(rows: pd.DataFrame) -> float:
    geo = rows[rows.hierarchy_level == "Geo"]
    glob = rows[rows.hierarchy_level == "Global"].iloc[0]
    return float(glob.forecast - geo.forecast.sum())


# ----------------------------------------------------------------------------- pipeline conversion
# Open-pipeline forecast categories, in display order: (category in the data, display label, sales term).
CONV_CATEGORIES = [
    ("Commit", "Commit", "Commit"),
    ("Best Case", "Best case", "Best case"),
    ("Pipeline", "Pipeline", "Pipeline"),
]


@dataclass(frozen=True)
class ConversionView:
    node_key: str
    node_name: str
    table: pd.DataFrame          # one row per quarter (oldest first) + a "Last N quarters" total row


_CONV_CTE = """
WITH
qs AS (   -- last N quarters with complete bookings
    SELECT fiscal_quarter, quarter_start_date, quarter_index
    FROM dim_fiscal_quarter
    WHERE is_bookings_complete AND quarter_start_date >= (SELECT MIN(snapshot_date) FROM dim_snapshot)
    ORDER BY quarter_index DESC LIMIT $n
),
ss AS (   -- start of quarter = last snapshot on or before the quarter's first day
    SELECT q.fiscal_quarter, q.quarter_index, MAX(s.snapshot_date) AS start_snapshot
    FROM qs q JOIN dim_snapshot s ON s.snapshot_date <= q.quarter_start_date
    GROUP BY ALL
),
reps AS (
    SELECT descendant_key AS rep_key FROM bridge_hierarchy
    WHERE ancestor_key = $node AND descendant_level = 'Rep'
)
"""

CONV_COHORT_SQL = _CONV_CTE + """,
co AS (   -- open deals with a close date in the quarter, as they stood at the start snapshot
    SELECT ss.fiscal_quarter, ss.quarter_index, ss.start_snapshot, p.opportunity_id, p.forecast_category,
           p.acv_usd AS start_acv
    FROM ss
    JOIN fct_pipeline_snapshot p
      ON p.snapshot_date = ss.start_snapshot AND p.is_open AND p.close_fiscal_quarter = ss.fiscal_quarter
    JOIN reps ON reps.rep_key = p.rep_hierarchy_key
),
oc AS (
    SELECT co.*,
           CASE WHEN o.close_fiscal_quarter = co.fiscal_quarter AND o.is_won THEN 'Won'
                WHEN o.close_fiscal_quarter = co.fiscal_quarter THEN 'Lost'
                ELSE 'Slipped' END AS outcome,
           o.booking_acv_usd
    FROM co LEFT JOIN fct_opportunity_outcome o USING (opportunity_id)
)
SELECT fiscal_quarter, quarter_index, start_snapshot, forecast_category, outcome,
       COUNT(*) AS deals, SUM(start_acv) AS start_acv,
       COALESCE(SUM(booking_acv_usd) FILTER (WHERE outcome = 'Won'), 0) AS booked_acv
FROM oc GROUP BY ALL
"""

CONV_BOOKINGS_SQL = _CONV_CTE + """
SELECT o.close_fiscal_quarter AS fiscal_quarter, SUM(o.booking_acv_usd) AS bookings, COUNT(*) AS won_deals
FROM fct_opportunity_outcome o
JOIN reps ON reps.rep_key = o.rep_hierarchy_key
WHERE o.is_won AND o.close_fiscal_quarter IN (SELECT fiscal_quarter FROM qs)
GROUP BY 1
"""


def conversion_nodes(con) -> list[tuple[str, str]]:
    """(hierarchy_key, label) for WW and each Geo."""
    rows = con.execute(
        """SELECT hierarchy_key, node_name, hierarchy_level FROM dim_sales_hierarchy
           WHERE hierarchy_level IN ('Global', 'Geo')""").fetchall()
    order = {g: i for i, g in enumerate(GEO_ORDER)}
    rows.sort(key=lambda r: -1 if r[2] == "Global" else order.get(r[1], 50))
    return [(k, "WW (Global)" if lvl == "Global" else n) for k, n, lvl in rows]


def _summarise(co: pd.DataFrame, bookings: float, won_deals: int) -> dict:
    """Conversion metrics for one cohort (one quarter, or several quarters pooled)."""
    def s(mask, col="start_acv"):
        return float(co.loc[mask, col].sum())

    all_rows = pd.Series(True, index=co.index)
    won = co.outcome == "Won"
    start_total = s(all_rows)
    r = {
        "start_total": start_total,
        "start_deals": int(co.deals.sum()),
        "bookings": bookings,
        "won_deals": won_deals,
        "cohort_won_start": s(won),
        "cohort_won_booked": s(won, "booked_acv"),
        "cohort_won_deals": int(co.loc[won, "deals"].sum()),
    }
    r["other_bookings"] = bookings - r["cohort_won_booked"]
    r["total_conversion"] = bookings / start_total if start_total else float("nan")
    r["cohort_conversion"] = r["cohort_won_start"] / start_total if start_total else float("nan")
    for outcome in ["Won", "Lost", "Slipped"]:
        r[f"{outcome.lower()}_pct"] = s(co.outcome == outcome) / start_total if start_total else float("nan")
    for cat, _, _ in CONV_CATEGORIES:
        k = cat.lower().replace(" ", "_")
        in_cat = co.forecast_category == cat
        r[f"start_{k}"] = s(in_cat)
        r[f"deals_{k}"] = int(co.loc[in_cat, "deals"].sum())
        r[f"won_deals_{k}"] = int(co.loc[in_cat & won, "deals"].sum())
        r[f"conv_{k}"] = s(in_cat & won) / r[f"start_{k}"] if r[f"start_{k}"] else float("nan")
    return r


WEIGHT_QUARTERS = 4   # complete quarters used for the category conversion rates behind Weighted pipeline


def category_weights(con, n_quarters: int = WEIGHT_QUARTERS) -> dict[str, float]:
    """WW conversion rate of each open forecast category (share of start-of-quarter ACV won in the quarter),
    pooled over the last n complete quarters. Used to weight open pipeline instead of stage probabilities."""
    ww = con.execute("SELECT hierarchy_key FROM dim_sales_hierarchy WHERE hierarchy_level = 'Global'").fetchone()[0]
    tot = load_conversion(con, ww, n_quarters).table.query("is_total").iloc[0]
    return {cat: float(tot[f"conv_{cat.lower().replace(' ', '_')}"]) for cat, _, _ in CONV_CATEGORIES}


def _apply_category_weights(con, rows: pd.DataFrame) -> dict[str, float]:
    """Replace stage-probability weighting with category conversion; keep the stage version for reference."""
    w = category_weights(con)
    rows["pipe_weighted_stage"] = rows.pipe_weighted
    rows["pipe_weighted"] = (rows.pipe_commit * w["Commit"] + rows.pipe_best_case * w["Best Case"]
                             + rows.pipe_pipeline * w["Pipeline"])
    return w


def load_conversion(con, node_key: str, n_quarters: int = 4) -> ConversionView:
    params = {"node": node_key, "n": n_quarters}
    co = con.execute(CONV_COHORT_SQL, params).df()
    bk = con.execute(CONV_BOOKINGS_SQL, params).df().set_index("fiscal_quarter")
    name = con.execute("SELECT node_name, hierarchy_level FROM dim_sales_hierarchy WHERE hierarchy_key = ?",
                       [node_key]).fetchone()
    label = "WW (Global)" if name[1] == "Global" else name[0]

    rows = []
    for (fq, start), part in co.groupby(["fiscal_quarter", "start_snapshot"], sort=False):
        b = float(bk.bookings.get(fq, 0.0))
        w = int(bk.won_deals.get(fq, 0))
        rows.append({"quarter": fq, "start_snapshot": pd.Timestamp(start), "is_total": False, **_summarise(part, b, w)})
    rows.sort(key=lambda r: r["quarter"])
    total = {"quarter": f"Last {len(rows)} quarters", "start_snapshot": pd.NaT, "is_total": True,
             **_summarise(co, float(bk.bookings.sum()), int(bk.won_deals.sum()))}
    return ConversionView(node_key, label, pd.DataFrame(rows + [total]))


# ----------------------------------------------------------------------------- next quarter
@dataclass(frozen=True)
class NextQuarterView:
    """Forecast and pipeline view of a quarter that has not started (no bookings yet)."""
    fiscal_year: int
    fiscal_quarter: str          # e.g. "2027-Q1"
    as_of: pd.Timestamp          # submission / snapshot date (in the previous quarter)
    call: str
    quarter_status: str
    py_quarter: str              # same quarter last year, e.g. "2026-Q1"
    py_pipe_date: pd.Timestamp   # snapshot 52 weeks before as_of, for pipeline YoY
    rows: pd.DataFrame
    judgement: float
    weights: dict = field(default_factory=dict)
    by: str = "geo"
    geo_judgement: dict = field(default_factory=dict)   # by="region": Geo call minus the sum of its Region calls
    conv_quarters: list = field(default_factory=list)   # quarters behind each node's historical conversion
    build_share: float = float("nan")                   # share of start-of-quarter pipeline normally present now

    @property
    def call_label(self) -> str:
        return CALLS[self.call][1]


NEXT_SQL = """
WITH
nodes AS (
    SELECT hierarchy_key, node_name, hierarchy_level, geo, region
    FROM dim_sales_hierarchy WHERE hierarchy_level IN (SELECT UNNEST($levels))
),
fc AS (
    SELECT hierarchy_key, submitted_forecast_acv_usd AS submitted_call, commit_forecast_acv_usd AS commit_call,
           best_case_forecast_acv_usd AS best_case_call, model_forecast_acv_usd AS model_call,
           management_adjustment_acv_usd AS mgmt_adjustment
    FROM fct_forecast_submission
    WHERE fiscal_quarter = $fq AND submission_date = $as_of
),
qt AS (SELECT hierarchy_key, target_acv_usd AS q_target FROM fct_target WHERE fiscal_quarter = $fq),
py AS (   -- final bookings of the same quarter last year
    SELECT b.ancestor_key AS hierarchy_key, SUM(o.booking_acv_usd) AS py_quarter_bookings
    FROM fct_opportunity_outcome o
    JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    WHERE o.is_won AND o.close_fiscal_quarter = $py_q AND o.terminal_snapshot_date <= $as_of
    GROUP BY ALL
),
pipe AS (
    SELECT hierarchy_key, open_pipeline_acv_usd AS pipe_total, weighted_pipeline_acv_usd AS pipe_weighted,
           commit_category_acv_usd AS pipe_commit, best_case_category_acv_usd AS pipe_best_case,
           pipeline_category_acv_usd AS pipe_pipeline, open_count AS pipe_count
    FROM vw_open_pipeline_node
    WHERE snapshot_date = $as_of AND close_fiscal_quarter = $fq
),
py_pipe AS (   -- same point last year: pipeline for last year's quarter, 52 weeks earlier
    SELECT hierarchy_key, open_pipeline_acv_usd AS py_pipe_total
    FROM vw_open_pipeline_node
    WHERE snapshot_date = $py_date AND close_fiscal_quarter = $py_q
)
SELECT n.hierarchy_key, n.node_name, n.hierarchy_level, n.geo, n.region,
       fc.submitted_call, fc.commit_call, fc.best_case_call, fc.model_call, fc.mgmt_adjustment,
       qt.q_target, py.py_quarter_bookings,
       COALESCE(p.pipe_total, 0) AS pipe_total, COALESCE(p.pipe_weighted, 0) AS pipe_weighted,
       COALESCE(p.pipe_commit, 0) AS pipe_commit, COALESCE(p.pipe_best_case, 0) AS pipe_best_case,
       COALESCE(p.pipe_pipeline, 0) AS pipe_pipeline, COALESCE(p.pipe_count, 0) AS pipe_count,
       pp.py_pipe_total
FROM nodes n
LEFT JOIN fc      USING (hierarchy_key)
LEFT JOIN qt      USING (hierarchy_key)
LEFT JOIN py      USING (hierarchy_key)
LEFT JOIN pipe p  USING (hierarchy_key)
LEFT JOIN py_pipe pp USING (hierarchy_key)
"""


def load_next_quarter_view(con, fiscal_quarter: str, as_of: pd.Timestamp,
                           call: str = DEFAULT_CALL, by: str = "geo") -> NextQuarterView:
    """by="geo": WW and Geo rows. by="region": each Geo's Regions followed by the Geo itself.
    Adds each node's pipeline requirement from its own historical overall conversion (as on the Pipeline cover page):
    required = target (or the chosen call) / average conversion of the last complete quarters."""
    if by not in ("geo", "region"):
        raise ValueError(f"by must be 'geo' or 'region', not {by!r}")
    if call not in CALLS:
        raise ValueError(f"Unknown forecast call {call!r}; expected one of {list(CALLS)}")
    meta = con.execute(
        "SELECT fiscal_year, quarter_num, quarter_status FROM dim_fiscal_quarter WHERE fiscal_quarter = ?",
        [fiscal_quarter]).fetchone()
    if meta is None:
        raise ValueError(f"Unknown quarter {fiscal_quarter}")
    fy, qnum, status = meta
    py_q = f"{fy - 1}-Q{qnum}"
    py_date = as_of - pd.Timedelta(days=364)   # 26 fortnightly snapshots earlier: always a snapshot date
    levels = ["Global", "Geo"] if by == "geo" else ["Geo", "Region"]
    rows = con.execute(NEXT_SQL, {"fq": fiscal_quarter, "as_of": as_of.date(), "py_q": py_q,
                                  "py_date": py_date.date(), "levels": levels}).df()

    rows["forecast"] = rows[CALLS[call][0]]
    rows["fcst_vs_target"] = rows.forecast / rows.q_target
    rows["gap_to_target"] = rows.forecast - rows.q_target
    rows["fcst_yoy"] = rows.forecast / rows.py_quarter_bookings - 1
    rows["coverage"] = rows.pipe_total / rows.q_target
    rows["pipe_yoy"] = rows.pipe_total / rows.py_pipe_total.where(rows.py_pipe_total > 0) - 1
    weights = _apply_category_weights(con, rows)

    # Each call against target, and the pipeline each node needs at its own historical conversion.
    rows["commit_vs_target"] = rows.commit_call / rows.q_target
    rows["ml_vs_target"] = rows.submitted_call / rows.q_target
    rows["weighted_vs_target"] = rows.pipe_weighted / rows.q_target
    rows["weighted_vs_call"] = rows.pipe_weighted / rows.forecast
    cover = load_cover(con)
    rows["avg_conv"] = rows.hierarchy_key.map(cover.conversion.set_index("hierarchy_key").avg_conv)
    rows["req_target"] = rows.q_target / rows.avg_conv
    rows["pipe_vs_req"] = rows.pipe_total / rows.req_target
    rows["short_target"] = (rows.req_target - rows.pipe_total).clip(lower=0)
    rows["req_call"] = rows.forecast / rows.avg_conv
    rows["pipe_vs_req_call"] = rows.pipe_total / rows.req_call
    rows["short_call"] = (rows.req_call - rows.pipe_total).clip(lower=0)
    rows["supported"] = rows.pipe_total * rows.avg_conv      # bookings today's pipeline supports historically
    # The build benchmark is for today's day of the quarter, so it only applies to the latest submission.
    share = float(cover.benchmark.get(1, float("nan"))) if abs((as_of - cover.as_of).days) <= 7 else float("nan")
    extra = dict(conv_quarters=list(cover.conv_quarters), build_share=share)

    if by == "region":
        geo_rank = {g: i for i, g in enumerate(GEO_ORDER)}
        rows = (rows.assign(_g=rows.geo.map(geo_rank).fillna(50), _l=(rows.hierarchy_level == "Geo").astype(int))
                    .sort_values(["_g", "_l", "region"]).drop(columns=["_g", "_l"]).reset_index(drop=True))
        reg = rows[rows.hierarchy_level == "Region"].groupby("geo").forecast.sum()
        geo_j = {g: float(f - reg.get(g, 0.0)) for g, f in
                 rows.loc[rows.hierarchy_level == "Geo", ["geo", "forecast"]].itertuples(index=False)}
        return NextQuarterView(fy, fiscal_quarter, as_of, call, status, py_q, py_date, rows, float("nan"), weights,
                               "region", geo_j, **extra)
    rows = _sort_rows(rows)
    return NextQuarterView(fy, fiscal_quarter, as_of, call, status, py_q, py_date, rows, _judgement(rows), weights,
                           **extra)


# ----------------------------------------------------------------------------- pipeline creation
# Created pipeline = a deal's ACV at its first snapshot, counted in the month the deal was created, for deals whose
# close date at that point was within CREATION_HORIZON_DAYS of creation. The opening pipeline (1 Jan 2024) is excluded.
CREATION_HORIZON_DAYS = 365
CREATION_LEVELS = ("Global", "Geo", "Region")

CREATION_SQL = """
WITH cr AS (
    SELECT DATE_TRUNC('month', d.created_date) AS month, d.created_date, d.rep_hierarchy_key, p.acv_usd AS acv
    FROM dim_opportunity d
    JOIN fct_pipeline_snapshot p ON p.opportunity_id = d.opportunity_id AND p.snapshot_date = d.first_snapshot_date
    WHERE NOT d.is_opening_pipeline AND d.created_date >= DATE '2024-01-01'
      AND d.created_date <= $as_of
      AND DATE_DIFF('day', d.created_date, p.close_date) <= $horizon
      AND ($renewals OR d.opportunity_type <> 'Renewal')
)
SELECT b.ancestor_key AS hierarchy_key, cr.month, SUM(cr.acv) AS acv, COUNT(*) AS deals,
       SUM(cr.acv) FILTER (WHERE DAY(cr.created_date) <= DAY($as_of)) AS acv_by_day
FROM cr
JOIN bridge_hierarchy b ON b.descendant_key = cr.rep_hierarchy_key
WHERE b.ancestor_level IN ('Global', 'Geo', 'Region')
GROUP BY ALL
"""

# FY target / prior-year projected finish (actuals of completed quarters + the node's own call for the last quarter).
PROJECTION_SQL = """
WITH act AS (
    SELECT b.ancestor_key AS hierarchy_key, SUM(o.booking_acv_usd) AS actuals
    FROM fct_opportunity_outcome o JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    WHERE o.is_won AND o.close_fiscal_quarter IN (SELECT UNNEST($done)) AND o.terminal_snapshot_date <= $as_of
    GROUP BY 1
),
fc AS (
    SELECT hierarchy_key, {call_col} AS q_call FROM fct_forecast_submission
    WHERE fiscal_quarter = $cq AND forecast_horizon = 'Current Quarter' AND submission_date = $as_of
),
tg AS (SELECT hierarchy_key, SUM(target_acv_usd) AS next_target FROM fct_target WHERE fiscal_year = $next_fy GROUP BY 1)
SELECT h.hierarchy_key, h.hierarchy_level, h.node_name, h.geo, h.region,
       COALESCE(act.actuals, 0) AS actuals, fc.q_call, COALESCE(act.actuals, 0) + fc.q_call AS projected,
       tg.next_target
FROM dim_sales_hierarchy h
LEFT JOIN act USING (hierarchy_key) LEFT JOIN fc USING (hierarchy_key) LEFT JOIN tg USING (hierarchy_key)
WHERE h.hierarchy_level IN ('Global', 'Geo', 'Region')
"""

_CALL_COLUMNS = {"commit": "commit_forecast_acv_usd", "submitted": "submitted_forecast_acv_usd",
                 "best_case": "best_case_forecast_acv_usd"}


@dataclass(frozen=True)
class CreationView:
    as_of: pd.Timestamp
    base_year: int                  # year whose created pipeline is grown (target_year - 1)
    target_year: int
    call: str
    include_renewals: bool
    partial_month: pd.Timestamp     # month of as_of, only observed to as_of
    partial_share: float            # share of that month normally created by as_of's day (prior years, WW)
    monthly: pd.DataFrame           # hierarchy_key, month, acv, deals, is_estimate (partial month completed)
    nodes: pd.DataFrame             # one row per Global/Geo/Region node with base, growth, targets and actuals
    runrate_months: list[pd.Timestamp]
    growth_as_of: pd.Timestamp      # submission whose Q4 call set the growth (same point in the base year)
    is_current: bool                # target_year is the coming year (no actuals yet)


def _as_of_quarter(con):
    as_of = pd.Timestamp(con.execute(
        "SELECT MAX(submission_date) FROM fct_forecast_submission WHERE forecast_horizon = 'Current Quarter'"
    ).fetchone()[0])
    fy, qnum = con.execute("SELECT fiscal_year, quarter_num FROM dim_fiscal_quarter "
                           "WHERE ? BETWEEN quarter_start_date AND quarter_end_date", [as_of.date()]).fetchone()
    return as_of, fy, qnum


def creation_years(con) -> list[int]:
    """Target years the creation page can show: the coming year first, then the current (back-derived) year."""
    _, fy, _ = _as_of_quarter(con)
    return [fy + 1, fy]


def load_creation(con, call: str = DEFAULT_CALL, include_renewals: bool = True,
                  target_year: int | None = None) -> CreationView:
    """Creation targets for target_year = created pipeline of the year before x that node's bookings growth
    (target_year bookings target / base-year projected finish at the same point of its Q4). target_year defaults to
    the coming year; the current year gives the target it would have had, set the same way a year earlier."""
    as_of, fy, qnum = _as_of_quarter(con)
    ty = fy + 1 if target_year is None else int(target_year)
    by = ty - 1
    if by == fy:
        g_as_of, g_q = as_of, qnum
    else:   # same point of the base year's quarter: the submission nearest the as-of day that many years earlier
        same_day = as_of - pd.DateOffset(years=fy - by)
        subs = submission_dates(con, f"{by}-Q{qnum}")
        if not subs:
            raise ValueError(f"No {by}-Q{qnum} submissions")
        g_as_of, g_q = min(subs, key=lambda d: abs(d - same_day)), qnum
    cq = f"{by}-Q{g_q}"
    done = [f"{by}-Q{i}" for i in range(1, g_q)]

    m = con.execute(CREATION_SQL, {"as_of": as_of.date(), "horizon": CREATION_HORIZON_DAYS,
                                   "renewals": include_renewals}).df()
    m["month"] = pd.to_datetime(m.month)
    m["deals"] = m.deals.astype(float)
    lv =con.execute("SELECT hierarchy_key, hierarchy_level, node_name, geo, region FROM dim_sales_hierarchy "
                     "WHERE hierarchy_level IN ('Global','Geo','Region')").df()

    # Complete the partial month with the WW share of that calendar month created by the same day in prior years.
    partial = as_of.to_period("M").to_timestamp()
    ww_key = lv.loc[lv.hierarchy_level == "Global", "hierarchy_key"].iloc[0]
    hist = m[(m.hierarchy_key == ww_key) & (m.month.dt.month == partial.month) & (m.month < partial)]
    share = hist.acv_by_day.sum() / hist.acv.sum() if hist.acv.sum() else 1.0
    m["is_estimate"] = m.month == partial
    m.loc[m.is_estimate, "acv"] = m.loc[m.is_estimate, "acv"] / share
    m.loc[m.is_estimate, "deals"] = m.loc[m.is_estimate, "deals"] / share
    m = m.drop(columns="acv_by_day")

    pr = con.execute(PROJECTION_SQL.format(call_col=_CALL_COLUMNS[call]),
                     {"done": done, "as_of": g_as_of.date(), "cq": cq, "next_fy": ty}).df()
    pr["growth"] = pr.next_target / pr.projected - 1

    yr = m.assign(y=m.month.dt.year)
    base = yr[yr.y == by].groupby("hierarchy_key").agg(base_acv=("acv", "sum"), base_deals=("deals", "sum"))
    prev = yr[yr.y == by - 1].groupby("hierarchy_key").acv.sum().rename("prev_acv")
    actual = yr[yr.y == ty].groupby("hierarchy_key").acv.sum().rename("actual_acv")
    rr_months = [partial - pd.DateOffset(months=i) for i in (3, 2, 1)]
    rr = m[m.month.isin(rr_months)].groupby("hierarchy_key").acv.sum().div(3).rename("runrate")

    n = (lv.merge(pr[["hierarchy_key", "projected", "next_target", "growth"]], on="hierarchy_key", how="left")
           .merge(base, on="hierarchy_key", how="left").merge(prev, on="hierarchy_key", how="left")
           .merge(actual, on="hierarchy_key", how="left").merge(rr, on="hierarchy_key", how="left"))
    # Targets are set at Region level (own growth) and rolled up, so Geo and WW equal the sum of their Regions.
    reg = n.hierarchy_level == "Region"
    n.loc[reg, "target_acv"] = n.loc[reg, "base_acv"] * (1 + n.loc[reg, "growth"])
    geo_t = n[reg].groupby("geo").target_acv.sum()
    is_geo = n.hierarchy_level == "Geo"
    n.loc[is_geo, "target_acv"] = n.loc[is_geo, "geo"].map(geo_t)
    n.loc[n.hierarchy_level == "Global", "target_acv"] = n.loc[reg, "target_acv"].sum()
    n["applied_growth"] = n.target_acv / n.base_acv - 1
    n["monthly_target"] = n.target_acv / 12
    n["quarterly_target"] = n.target_acv / 4
    n["avg_deal"] = n.base_acv / n.base_deals
    n["deals_per_month"] = n.monthly_target / n.avg_deal
    n["runrate_vs_target"] = n.runrate / n.monthly_target
    months_in = int(yr[yr.y == ty].month.nunique())          # months of target_year captured (partial completed)
    n["months_actual"] = months_in
    n["ytd_target"] = n.monthly_target * months_in
    n["actual_vs_target"] = n.actual_acv / n.ytd_target if months_in else float("nan")
    order = {"Global": 2, "Geo": 0, "Region": 1}
    geo_rank = {g: i for i, g in enumerate(GEO_ORDER)}
    n["_s1"] = n.geo.map(geo_rank).fillna(9)
    n["_s2"] = n.hierarchy_level.map(order)
    n = n.sort_values(["_s1", "_s2", "region"]).drop(columns=["_s1", "_s2"]).reset_index(drop=True)
    return CreationView(as_of, by, ty, call, include_renewals, partial, float(share), m, n, rr_months,
                        g_as_of, ty > fy)


# ----------------------------------------------------------------------------- rolling three-quarter pipeline trend
# At each month's last snapshot, the window is the quarter containing that snapshot plus the next two (k = 0, 1, 2).
# Pipeline = closed won to date in those quarters + open pipeline closing in them. Closed lost is excluded.
TREND_SQL = """
WITH snaps AS (   -- every snapshot; the month view uses each month's last one, YoY uses the one 364 days earlier
    SELECT snapshot_date AS snap, DATE_TRUNC('month', snapshot_date) AS month FROM dim_snapshot
),
win AS (
    SELECT s.month, s.snap, f.fiscal_quarter, f.quarter_index - q0.quarter_index AS k
    FROM snaps s
    JOIN dim_fiscal_quarter q0 ON s.snap BETWEEN q0.quarter_start_date AND q0.quarter_end_date
    JOIN dim_fiscal_quarter f ON f.quarter_index BETWEEN q0.quarter_index AND q0.quarter_index + 2
),
op AS (
    SELECT w.snap, w.k, v.hierarchy_key, v.commit_category_acv_usd AS commit_acv,
           v.best_case_category_acv_usd AS best_case_acv, v.pipeline_category_acv_usd AS pipeline_acv,
           v.open_count
    FROM win w JOIN vw_open_pipeline_node v ON v.snapshot_date = w.snap AND v.close_fiscal_quarter = w.fiscal_quarter
    WHERE v.hierarchy_level IN ('Global', 'Geo', 'Region')
),
won AS (
    SELECT w.snap, w.k, b.ancestor_key AS hierarchy_key, SUM(o.booking_acv_usd) AS won_acv, COUNT(*) AS won_count
    FROM win w
    JOIN fct_opportunity_outcome o ON o.is_won AND o.close_fiscal_quarter = w.fiscal_quarter
                                   AND o.actual_closed_date <= w.snap
    JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    WHERE b.ancestor_level IN ('Global', 'Geo', 'Region')
    GROUP BY ALL
),
tg AS (
    SELECT w.snap, w.k, t.hierarchy_key, t.target_acv_usd AS target
    FROM win w JOIN fct_target t ON t.fiscal_quarter = w.fiscal_quarter
),
keys AS (SELECT snap, k, hierarchy_key FROM op UNION SELECT snap, k, hierarchy_key FROM won)
SELECT w.month, keys.snap, keys.k, w.fiscal_quarter, keys.hierarchy_key,
       COALESCE(won.won_acv, 0) AS won_acv, COALESCE(won.won_count, 0) AS won_count,
       COALESCE(op.commit_acv, 0) AS commit_acv, COALESCE(op.best_case_acv, 0) AS best_case_acv,
       COALESCE(op.pipeline_acv, 0) AS pipeline_acv, COALESCE(op.open_count, 0) AS open_count, tg.target
FROM keys
JOIN win w ON w.snap = keys.snap AND w.k = keys.k
LEFT JOIN op  ON op.snap = keys.snap AND op.k = keys.k AND op.hierarchy_key = keys.hierarchy_key
LEFT JOIN won ON won.snap = keys.snap AND won.k = keys.k AND won.hierarchy_key = keys.hierarchy_key
LEFT JOIN tg  ON tg.snap = keys.snap AND tg.k = keys.k AND tg.hierarchy_key = keys.hierarchy_key
"""


@dataclass(frozen=True)
class TrendView:
    latest: pd.Timestamp            # latest snapshot (its month may be partial)
    detail: pd.DataFrame            # month-end snapshot x k x node: won/commit/best_case/pipeline, target
    monthly: pd.DataFrame           # month x node totals with target, coverage, MoM and YoY (vs snapshot - 364 days)
    nodes: pd.DataFrame             # hierarchy_key, hierarchy_level, label
    py_detail: pd.DataFrame = field(default_factory=pd.DataFrame)   # x k x node at each month's snapshot - 364 days


def load_pipeline_trend(con) -> TrendView:
    d = con.execute(TREND_SQL).df()
    d["month"] = pd.to_datetime(d.month)
    d["snap"] = pd.to_datetime(d.snap)
    d["open_acv"] = d.commit_acv + d.best_case_acv + d.pipeline_acv
    d["total_acv"] = d.won_acv + d.open_acv
    agg = dict(won_acv=("won_acv", "sum"), commit_acv=("commit_acv", "sum"), best_case_acv=("best_case_acv", "sum"),
               pipeline_acv=("pipeline_acv", "sum"), open_acv=("open_acv", "sum"), total_acv=("total_acv", "sum"),
               target=("target", lambda s: s.sum() if s.notna().all() and len(s) == 3 else float("nan")),
               window_from=("fiscal_quarter", "min"), window_to=("fiscal_quarter", "max"))
    by_snap = d.groupby(["hierarchy_key", "snap"], as_index=False).agg(month=("month", "first"), **agg)
    month_end = by_snap.groupby("month").snap.transform("max") == by_snap.snap
    g = by_snap[month_end].sort_values(["hierarchy_key", "month"]).reset_index(drop=True)
    g["coverage"] = g.total_acv / g.target
    g["mom"] = g.groupby("hierarchy_key").total_acv.pct_change()
    # Year on year against the snapshot 52 weeks earlier (snapshots are fortnightly), so both sit on the same day.
    g["py_snap"] = g.snap - pd.Timedelta(days=364)
    py = by_snap.set_index(["hierarchy_key", "snap"])
    g["py_total"] = [py.total_acv.get((h, s), float("nan")) for h, s in zip(g.hierarchy_key, g.py_snap)]
    g["py_open"] = [py.open_acv.get((h, s), float("nan")) for h, s in zip(g.hierarchy_key, g.py_snap)]
    g["py_pipeline"] = [py.pipeline_acv.get((h, s), float("nan")) for h, s in zip(g.hierarchy_key, g.py_snap)]
    g["yoy"] = g.total_acv / g.py_total - 1
    ends = set(g.snap)
    detail = d[d.snap.isin(ends)].reset_index(drop=True)
    py_detail = d[d.snap.isin(set(g.py_snap))].reset_index(drop=True)
    return TrendView(pd.Timestamp(d.snap.max()), detail, g, _nodes(con), py_detail)


# ----------------------------------------------------------------------------- rep productivity
# FY performance per rep (prior-quarter bookings + the rep's own call for the current quarter), what drives it, and
# whether next year's pipeline (vs the rep's own position a year earlier) points to improvement.
REP_BANDS = [(0.0, 0.80, "Below 80%"), (0.80, 1.00, "80–100%"), (1.00, 99.0, "100%+")]
OUTLOOKS = ["Weak pipeline", "Moderate pipeline", "Strong pipeline"]   # terciles of last year's same-point cover

REP_SQL = """
WITH reps AS (
    SELECT hierarchy_key, sales_rep_name AS rep, geo, region, country, sales_manager_name AS manager
    FROM dim_sales_hierarchy WHERE hierarchy_level = 'Rep'
),
tgt AS (
    SELECT hierarchy_key, SUM(target_acv_usd) FILTER (WHERE fiscal_year = $fy) AS fy_target,
           SUM(target_acv_usd) FILTER (WHERE fiscal_year = $fy + 1) AS next_target,
           SUM(target_acv_usd) FILTER (WHERE fiscal_quarter = $nq) AS nq_target
    FROM fct_target WHERE hierarchy_level = 'Rep' GROUP BY 1
),
closed AS (   -- deals closed in the fiscal year up to the as-of date
    SELECT o.rep_hierarchy_key AS hierarchy_key,
           SUM(o.booking_acv_usd) FILTER (WHERE o.is_won AND o.close_fiscal_quarter IN (SELECT UNNEST($done)))
               AS prior_bookings,
           SUM(o.booking_acv_usd) FILTER (WHERE o.is_won) AS fy_bookings_td,
           COUNT(*) FILTER (WHERE o.is_won) AS won_deals,
           COUNT(*) FILTER (WHERE NOT o.is_won) AS lost_deals,
           SUM(o.acv_usd) FILTER (WHERE o.is_won) AS won_acv,
           SUM(o.acv_usd) FILTER (WHERE NOT o.is_won) AS lost_acv,
           MEDIAN(o.cycle_days) FILTER (WHERE o.is_won) AS cycle_days
    FROM fct_opportunity_outcome o
    JOIN dim_fiscal_quarter q ON q.fiscal_quarter = o.close_fiscal_quarter
    WHERE q.fiscal_year = $fy AND o.terminal_snapshot_date <= $as_of
    GROUP BY 1
),
fc AS (
    SELECT hierarchy_key, {call_col} AS q_call FROM fct_forecast_submission
    WHERE fiscal_quarter = $cq AND forecast_horizon = 'Current Quarter' AND submission_date = $as_of
),
created AS (  -- pipeline created in the fiscal year (first-snapshot ACV, close within the horizon)
    SELECT d.rep_hierarchy_key AS hierarchy_key, SUM(p.acv_usd) AS created_acv
    FROM dim_opportunity d
    JOIN fct_pipeline_snapshot p ON p.opportunity_id = d.opportunity_id AND p.snapshot_date = d.first_snapshot_date
    WHERE NOT d.is_opening_pipeline AND YEAR(d.created_date) = $fy AND d.created_date <= $as_of
      AND DATE_DIFF('day', d.created_date, p.close_date) <= $horizon
    GROUP BY 1
),
nxt AS (      -- open pipeline for next year's quarters, now
    SELECT p.rep_hierarchy_key AS hierarchy_key, SUM(p.acv_usd) AS next_pipe,
           SUM(p.acv_usd) FILTER (WHERE p.close_fiscal_quarter = $nq) AS nq_pipe,
           SUM(p.acv_usd) FILTER (WHERE p.forecast_category = 'Pipeline') AS next_pipe_early
    FROM fct_pipeline_snapshot p JOIN dim_fiscal_quarter q ON q.fiscal_quarter = p.close_fiscal_quarter
    WHERE p.snapshot_date = $as_of AND p.is_open AND q.fiscal_year = $fy + 1
    GROUP BY 1
),
cur_py AS (   -- open pipeline for this year's quarters, at the same point a year earlier
    SELECT p.rep_hierarchy_key AS hierarchy_key, SUM(p.acv_usd) AS py_pipe
    FROM fct_pipeline_snapshot p JOIN dim_fiscal_quarter q ON q.fiscal_quarter = p.close_fiscal_quarter
    WHERE p.snapshot_date = $py_snap AND p.is_open AND q.fiscal_year = $fy
    GROUP BY 1
),
seg AS (      -- each rep's main customer segment, by number of accounts owned
    SELECT owner_rep_hierarchy_key AS hierarchy_key, customer_segment AS segment,
           ROW_NUMBER() OVER (PARTITION BY owner_rep_hierarchy_key ORDER BY COUNT(*) DESC, customer_segment) AS rn,
           COUNT(*) OVER (PARTITION BY owner_rep_hierarchy_key) AS n_segments
    FROM dim_account GROUP BY owner_rep_hierarchy_key, customer_segment
)
SELECT r.*, s.segment, t.fy_target, t.next_target, t.nq_target,
       COALESCE(c.prior_bookings, 0) AS prior_bookings, COALESCE(c.fy_bookings_td, 0) AS fy_bookings_td,
       COALESCE(c.won_deals, 0) AS won_deals, COALESCE(c.lost_deals, 0) AS lost_deals,
       COALESCE(c.won_acv, 0) AS won_acv, COALESCE(c.lost_acv, 0) AS lost_acv, c.cycle_days,
       COALESCE(fc.q_call, 0) AS q_call, COALESCE(cr.created_acv, 0) AS created_acv,
       COALESCE(n.next_pipe, 0) AS next_pipe, COALESCE(n.nq_pipe, 0) AS nq_pipe,
       COALESCE(n.next_pipe_early, 0) AS next_pipe_early, COALESCE(py.py_pipe, 0) AS py_pipe
FROM reps r
LEFT JOIN tgt t USING (hierarchy_key)
LEFT JOIN closed c USING (hierarchy_key)
LEFT JOIN fc USING (hierarchy_key)
LEFT JOIN created cr USING (hierarchy_key)
LEFT JOIN nxt n USING (hierarchy_key)
LEFT JOIN cur_py py USING (hierarchy_key)
LEFT JOIN seg s ON s.hierarchy_key = r.hierarchy_key AND s.rn = 1
"""


@dataclass(frozen=True)
class RepView:
    as_of: pd.Timestamp
    py_snap: pd.Timestamp           # same point last year (52 weeks earlier)
    fiscal_year: int
    current_quarter: str
    next_quarter: str
    call: str
    reps: pd.DataFrame
    predictive_r: float             # correlation: last year's same-point cover vs this year's attainment (reps)
    band_lift: pd.DataFrame         # attainment by tercile of last year's same-point cover (= outlook class)
    thresholds: tuple = (float("nan"), float("nan"))   # cover cut-offs between the outlook classes

    @property
    def call_label(self) -> str:
        return CALLS[self.call][1]


def rep_band(att: float) -> str:
    for lo, hi, name in REP_BANDS:
        if lo <= att < hi:
            return name
    return REP_BANDS[0][2]


def load_rep_productivity(con, call: str = DEFAULT_CALL) -> RepView:
    as_of, fy, qnum = _as_of_quarter(con)
    cq = f"{fy}-Q{qnum}"
    nq = f"{fy + 1}-Q1"
    py_snap = as_of - pd.Timedelta(days=364)
    r = con.execute(REP_SQL.format(call_col=_CALL_COLUMNS[call]), {
        "fy": fy, "nq": nq, "cq": cq, "done": [f"{fy}-Q{i}" for i in range(1, qnum)], "as_of": as_of.date(),
        "py_snap": py_snap.date(), "horizon": CREATION_HORIZON_DAYS}).df()
    r["projected"] = r.prior_bookings + r.q_call
    r["attainment"] = r.projected / r.fy_target
    r["band"] = r.attainment.map(rep_band)
    r["win_rate"] = r.won_acv / (r.won_acv + r.lost_acv).where(lambda s: s > 0)
    r["win_rate_count"] = r.won_deals / (r.won_deals + r.lost_deals).where(lambda s: s > 0)
    r["avg_deal"] = r.won_acv / r.won_deals.where(r.won_deals > 0)
    r["created_vs_target"] = r.created_acv / r.fy_target
    # Next year's pipeline cover now vs this year's cover at the same point last year
    r["next_cover"] = r.next_pipe / r.next_target
    r["py_cover"] = r.py_pipe / r.fy_target
    r["cover_change"] = r.next_cover / r.py_cover.where(r.py_cover > 0) - 1
    r["early_share"] = r.next_pipe_early / r.next_pipe.where(r.next_pipe > 0)
    conv = load_cover(con).conversion.set_index("hierarchy_key").avg_conv
    region_key = "Region|" + r.geo + "|" + r.region
    r["region_conv"] = region_key.map(conv)
    r["nq_needed"] = r.nq_target / r.region_conv
    r["nq_vs_needed"] = r.nq_pipe / r.nq_needed
    # Does last year's same-point cover predict this year's attainment? (validates the forward signal)
    rr = float(r[["py_cover", "attainment"]].corr().iloc[0, 1])
    terc = pd.qcut(r.py_cover, 3, labels=OUTLOOKS)
    lift = (r.assign(outlook=terc).groupby("outlook", observed=True)
              .agg(reps=("rep", "count"), cover_from=("py_cover", "min"), cover_to=("py_cover", "max"),
                   median_attainment=("attainment", "median"),
                   share_100=("attainment", lambda s: (s >= 1).mean())).reset_index())
    # FY outlook: next year's cover classed with last year's thresholds, so each class carries last year's outcome.
    t1, t2 = float(lift.cover_to.iloc[0]), float(lift.cover_to.iloc[1])
    r["outlook"] = pd.cut(r.next_cover, [-1, t1, t2, float("inf")], labels=OUTLOOKS).astype(str)
    return RepView(as_of, py_snap, fy, cq, nq, call, r, rr, lift, (t1, t2))


# ----------------------------------------------------------------------------- pipeline cover
# Pipeline a future quarter needs on its first day = its target / average conversion of the last N complete quarters
# (conversion = bookings in the quarter / pipeline open with a close date in the quarter at its start snapshot).
COVER_CHECKPOINT = 0.50   # share of required pipeline the quarter after next should hold by the end of this quarter


@dataclass(frozen=True)
class CoverView:
    as_of: pd.Timestamp
    current_quarter: str
    conv_quarters: list[str]
    future_quarters: list[str]          # CQ+1 .. CQ+3
    conversion: pd.DataFrame            # one row per node: conv_<quarter>, avg_conv, pooled_conv, cover_needed
    cover: pd.DataFrame                 # one row per node x future quarter
    benchmark: dict[int, float]         # k -> historical share of start pipeline present at this point
    checkpoint_hist: float              # historical share of start pipeline held one quarter before


def _nodes(con) -> pd.DataFrame:
    n = con.execute("SELECT hierarchy_key, hierarchy_level, geo, region FROM dim_sales_hierarchy "
                    "WHERE hierarchy_level IN ('Global','Geo','Region')").df()
    n["label"] = [("WW" if lv == "Global" else g if lv == "Geo" else f"{g} · {r}")
                  for lv, g, r in zip(n.hierarchy_level, n.geo, n.region)]
    rank = {g: i for i, g in enumerate(GEO_ORDER)}
    n["_s"] = [(rank.get(g, 9), {"Geo": 0, "Region": 1, "Global": 2}[lv], r or "")
               for g, lv, r in zip(n.geo, n.hierarchy_level, n.region)]
    return n.sort_values("_s").drop(columns="_s").reset_index(drop=True)


def load_cover(con, n_quarters: int = 4) -> CoverView:
    as_of = pd.Timestamp(data_as_of(con))
    fq = con.execute("SELECT fiscal_quarter, quarter_index, quarter_start_date, is_bookings_complete "
                     "FROM dim_fiscal_quarter ORDER BY quarter_index").df()
    fq["quarter_start_date"] = pd.to_datetime(fq.quarter_start_date)
    cur = fq[(fq.quarter_start_date <= as_of)].iloc[-1]
    by_idx = dict(zip(fq.quarter_index, fq.fiscal_quarter))
    start_of = dict(zip(fq.fiscal_quarter, fq.quarter_start_date))
    idx_of = dict(zip(fq.fiscal_quarter, fq.quarter_index))
    conv_q = list(fq[fq.is_bookings_complete].fiscal_quarter)[-n_quarters:]
    fut_q = [by_idx[cur.quarter_index + k] for k in (1, 2, 3)]
    snaps = pd.to_datetime(con.execute("SELECT snapshot_date FROM dim_snapshot ORDER BY 1").df().snapshot_date)

    def start_snap(q):
        s = snaps[snaps <= start_of[q]]
        return s.iloc[-1] if len(s) else None

    def nearest(d):
        return snaps.iloc[(snaps - d).abs().argmin()]

    pipe = con.execute("SELECT hierarchy_key, snapshot_date, close_fiscal_quarter AS q, open_pipeline_acv_usd AS acv "
                       "FROM vw_open_pipeline_node WHERE hierarchy_level IN ('Global','Geo','Region')").df()
    pipe["snapshot_date"] = pd.to_datetime(pipe.snapshot_date)
    P = pipe.set_index(["hierarchy_key", "snapshot_date", "q"]).acv
    bk = con.execute("""
        SELECT b.ancestor_key AS hierarchy_key, o.close_fiscal_quarter AS q, SUM(o.booking_acv_usd) AS b
        FROM fct_opportunity_outcome o JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
        WHERE o.is_won AND o.terminal_snapshot_date <= ? GROUP BY ALL""", [as_of.date()]).df()
    B = bk.set_index(["hierarchy_key", "q"]).b
    tg = con.execute("SELECT hierarchy_key, fiscal_quarter AS q, target_acv_usd AS t FROM fct_target").df()
    T = tg.set_index(["hierarchy_key", "q"]).t
    nodes = _nodes(con)

    def p(key, snap, q):
        return float(P.get((key, snap, q), 0.0))

    # --- conversion by node and quarter
    conv = nodes.copy()
    for q in conv_q:
        s = start_snap(q)
        conv[f"start_{q}"] = [p(k, s, q) for k in conv.hierarchy_key]
        conv[f"book_{q}"] = [float(B.get((k, q), 0.0)) for k in conv.hierarchy_key]
        conv[f"conv_{q}"] = conv[f"book_{q}"] / conv[f"start_{q}"].where(conv[f"start_{q}"] > 0)
    conv["avg_conv"] = conv[[f"conv_{q}" for q in conv_q]].mean(axis=1)
    conv["pooled_conv"] = (conv[[f"book_{q}" for q in conv_q]].sum(axis=1)
                           / conv[[f"start_{q}" for q in conv_q]].sum(axis=1))
    conv["cover_needed"] = 1 / conv.avg_conv

    # --- historical benchmark (WW): share of a quarter's start pipeline present k quarters out, at today's day
    ww = nodes.loc[nodes.hierarchy_level == "Global", "hierarchy_key"].iloc[0]
    day = (as_of - start_of[cur.fiscal_quarter]).days
    known = [q for q in fq.fiscal_quarter if start_snap(q) is not None and start_of[q] <= as_of][-n_quarters:]
    bench = {}
    for k in (1, 2, 3):
        num = den = 0.0
        for q in known:
            mq = by_idx[idx_of[q] - k]
            d = start_of[mq] + pd.Timedelta(days=day)
            if d < snaps.iloc[0]:
                continue
            num += p(ww, nearest(d), q)
            den += p(ww, start_snap(q), q)
        bench[k] = num / den if den else float("nan")
    # held one quarter before (at the start snapshot of the previous quarter)
    num = sum(p(ww, start_snap(by_idx[idx_of[q] - 1]), q) for q in known)
    den = sum(p(ww, start_snap(q), q) for q in known)
    checkpoint_hist = num / den if den else float("nan")

    # --- cover for each future quarter
    rows = []
    for k, q in enumerate(fut_q, start=1):
        for _, n in conv.iterrows():
            key = n.hierarchy_key
            t = float(T.get((key, q), float("nan")))
            req = t / n.avg_conv
            now = p(key, as_of, q)
            rows.append(dict(hierarchy_key=key, label=n.label, hierarchy_level=n.hierarchy_level, quarter=q, k=k,
                             target=t, avg_conv=n.avg_conv, required=req, now=now, cover_now=now / t,
                             pct_required=now / req, bench_share=bench[k], bench_now=req * bench[k],
                             vs_bench=now / (req * bench[k]), to_add=max(req - now, 0.0)))
    cv = pd.DataFrame(rows)
    # When the additions must land: CQ+1 by its start (end of the current quarter); CQ+2 during CQ+1;
    # CQ+3: up to the checkpoint during CQ+1, the rest during CQ+2.
    cv["add_cq"] = cv.to_add.where(cv.k == 1, 0.0)
    cv["add_cq1"] = cv.to_add.where(cv.k == 2, 0.0)
    cp = (COVER_CHECKPOINT * cv.required - cv.now).clip(lower=0)
    cv.loc[cv.k == 3, "add_cq1"] = cp[cv.k == 3]
    cv["add_cq2"] = (cv.to_add - cp).where(cv.k == 3, 0.0).clip(lower=0)
    cv["checkpoint"] = (COVER_CHECKPOINT * cv.required).where(cv.k == 3)
    return CoverView(as_of, cur.fiscal_quarter, conv_q, fut_q, conv, cv, bench, checkpoint_hist)

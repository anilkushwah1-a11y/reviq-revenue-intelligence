"""
Temporary review page: FY2027 quarterly ACV targets by sales hierarchy level, with growth against the
FY2026 projected finish (Q1-Q3 2026 actuals + the node's own Q4 2026 forecast call at the latest submission).
Delete this file (app/pages/1_FY27_targets.py) when the review is done; the main dashboard is unaffected.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data  # noqa: E402

st.set_page_config(page_title="RevIQ · FY2027 targets", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()

CURRENT_Q = "2026-Q4"
LEVELS = ["Geo", "Region", "Country", "Manager", "Rep"]
CONTEXT = {"Geo": [], "Region": ["geo"], "Country": ["geo", "region"],
           "Manager": ["geo", "region", "country"], "Rep": ["geo", "region", "country", "manager"]}
QS = ["Q1", "Q2", "Q3", "Q4"]

SQL = """
WITH tg AS (
    SELECT hierarchy_key, RIGHT(fiscal_quarter, 2) q, target_acv_usd FROM fct_target WHERE fiscal_year = 2027
),
act AS (   -- FY2026 Q1-Q3 bookings, deals visible at the as-of snapshot
    SELECT b.ancestor_key hierarchy_key, SUM(o.booking_acv_usd) fy26_q1_q3
    FROM fct_opportunity_outcome o JOIN bridge_hierarchy b ON b.descendant_key = o.rep_hierarchy_key
    WHERE o.is_won AND o.close_fiscal_quarter IN ('2026-Q1', '2026-Q2', '2026-Q3')
      AND o.terminal_snapshot_date <= $as_of
    GROUP BY 1
),
fc AS (    -- each node's own Q4 2026 call (calls are not additive up the hierarchy)
    SELECT hierarchy_key, {call_col} q4_fcst
    FROM fct_forecast_submission
    WHERE fiscal_quarter = $cq AND forecast_horizon = 'Current Quarter' AND submission_date = $as_of
)
SELECT h.hierarchy_key, h.hierarchy_level, COALESCE(h.geo, '') geo, COALESCE(h.region, '') region,
       COALESCE(h.country, '') country, COALESCE(m.node_name, '') manager, h.node_name,
       tg.q, tg.target_acv_usd, COALESCE(act.fy26_q1_q3, 0) fy26_q1_q3, fc.q4_fcst
FROM tg
JOIN dim_sales_hierarchy h USING (hierarchy_key)
LEFT JOIN dim_sales_hierarchy m ON m.hierarchy_key = h.manager_key AND h.hierarchy_level = 'Rep'
LEFT JOIN act USING (hierarchy_key)
LEFT JOIN fc USING (hierarchy_key)
"""


@st.cache_data(show_spinner=False)
def load(call: str, version: tuple) -> tuple[pd.DataFrame, str]:
    col = {"commit": "commit_forecast_acv_usd", "submitted": "submitted_forecast_acv_usd",
           "best_case": "best_case_forecast_acv_usd"}[call]
    with data.connect() as con:
        as_of = data.submission_dates(con, CURRENT_Q)[-1].date()
        df = con.execute(SQL.format(call_col=col), {"as_of": as_of, "cq": CURRENT_Q}).df()
    keys = ["hierarchy_key", "hierarchy_level", "geo", "region", "country", "manager", "node_name",
            "fy26_q1_q3", "q4_fcst"]
    t = df.pivot_table(index=keys, columns="q", values="target_acv_usd", aggfunc="sum").reset_index()
    t["FY27"] = t[QS].sum(axis=1)
    t["FY26"] = t.fy26_q1_q3 + t.q4_fcst
    return t, as_of.strftime("%d %b %Y")


try:
    version = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

st.title("FY2027 targets")

call = st.radio("FY2026 Q4 forecast call", list(data.CALLS), index=list(data.CALLS).index("commit"),
                format_func=lambda k: data.CALLS[k][1], horizontal=True,
                help="The Q4 2026 call used in the FY2026 projected finish. Commit matches the Q4 tab's default.")
t, as_of = load(call, version)
call_label = data.CALLS[call][1]

st.caption(f"Temporary page for reviewing FY2027 quarterly ACV targets (bookings, renewals included). Growth is "
           f"measured against the **FY2026 projected finish**: Q1–Q3 2026 actuals plus the Q4 2026 "
           f"{call_label.lower()} call submitted on {as_of}.")

ww = t[t.hierarchy_level == "Global"].iloc[0]
k = st.columns(6)
k[0].metric("FY2027 target", f"${ww.FY27 / 1e6:,.2f}M", border=True,
            delta=f"{(ww.FY27 / ww.FY26 - 1) * 100:+.1f}% vs FY2026 projected", delta_color="off")
k[1].metric("FY2026 projected finish", f"${ww.FY26 / 1e6:,.2f}M", border=True,
            delta=f"Q1–Q3 ${ww.fy26_q1_q3 / 1e6:,.2f}M + Q4 ${ww.q4_fcst / 1e6:,.2f}M", delta_color="off")
for i, q in enumerate(QS, start=2):
    k[i].metric(f"{q} target", f"${ww[q] / 1e6:,.2f}M", border=True,
                delta=f"{ww[q] / ww.FY27 * 100:.1f}% of FY", delta_color="off")

c1, c2, _ = st.columns([2, 2, 6])
level = c1.selectbox("Level", LEVELS, index=1)
geos = ["All"] + sorted(t[t.hierarchy_level == "Geo"].geo)
geo = c2.selectbox("Geo", geos)

rows = t[t.hierarchy_level == level]
if geo != "All":
    rows = rows[rows.geo == geo]
ctx = CONTEXT[level]
rows = rows.sort_values(ctx + ["node_name"])

# Total row: targets add up, but forecast calls do not - so the total row shows the parent node's own call.
parent = ww if geo == "All" else t[(t.hierarchy_level == "Geo") & (t.geo == geo)].iloc[0]
label = "WW" if geo == "All" else geo
total = {**{c: parent[c] for c in QS + ["FY27", "FY26", "fy26_q1_q3", "q4_fcst"]}, "node_name": f"{label} total"}
show = pd.concat([rows, pd.DataFrame([total])], ignore_index=True)

out = pd.DataFrame({c.capitalize(): show[c] for c in ctx})
out[level] = show.node_name
for q in QS:
    out[q] = show[q] / 1e6
out["FY2027"] = show.FY27 / 1e6
for q in QS:
    out[f"{q} %"] = show[q] / show.FY27 * 100
out["FY26 Q1–Q3 actuals"] = show.fy26_q1_q3 / 1e6
out["FY26 Q4 forecast"] = show.q4_fcst / 1e6
out["FY2026 projected"] = show.FY26 / 1e6
out["Growth"] = (show.FY27 / show.FY26 - 1) * 100

money = st.column_config.NumberColumn(format="$%.2fM")
cfg = {c: money for c in QS + ["FY2027", "FY26 Q1–Q3 actuals", "FY2026 projected"]}
cfg.update({f"{q} %": st.column_config.NumberColumn(format="%.1f%%") for q in QS})
cfg["FY26 Q4 forecast"] = st.column_config.NumberColumn(f"FY26 Q4 {call_label.lower()}", format="$%.2fM")
cfg["Growth"] = st.column_config.NumberColumn("Growth vs FY26 projected", format="%+.1f%%")

st.dataframe(out, column_config=cfg, hide_index=True, use_container_width=True,
             height=min(38 + 35 * len(out), 760))
gap = parent.q4_fcst - rows.q4_fcst.sum()
st.caption(f"{len(rows)} {level.lower()} nodes. Q % columns are each quarter's share of the node's FY2027 target. "
           f"Each row's Q4 forecast is that node's own call. The total row shows {label}'s own call, which differs "
           f"from the sum of the rows by {'−' if gap < 0 else '+'}${abs(gap) / 1e6:,.2f}M of management judgement; "
           "targets and actuals add up exactly. Click a column header to sort.")
st.download_button("Download targets", out.to_csv(index=False).encode("utf-8"),
                   file_name=f"reviq_fy27_targets_{level.lower()}_{label.lower()}.csv", mime="text/csv")

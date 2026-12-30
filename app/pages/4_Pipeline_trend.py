"""
Rolling three-quarter pipeline trend, monthly.

At each month's last snapshot the window is the current quarter plus the next two. Pipeline = closed won to date in
those quarters + open pipeline closing in them (Commit, Best case, Pipeline). Closed lost is excluded.
"""
from __future__ import annotations

import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data  # noqa: E402

st.set_page_config(page_title="RevIQ · Pipeline trend", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()

INK, MUTED, GRID, TARGET = "#191919", "#666666", "#ececec", "#e0621e"
FONT = "Segoe UI, Helvetica, Arial, sans-serif"
# One blue ramp, darkest = most certain. Lightest step stays above 2:1 against white.
CAT = [("won_acv", "Closed won", "#0e3d7e"), ("commit_acv", "Commit", "#2370cd"),
       ("best_case_acv", "Best case", "#519ced"), ("pipeline_acv", "Pipeline", "#84b9f3")]
QTR = [(0, "Current quarter", "#0e3d7e"), (1, "Next quarter", "#2370cd"), (2, "Quarter after next", "#84b9f3")]


@st.cache_data(show_spinner=False)
def load(version: tuple) -> data.TrendView:
    with data.connect() as con:
        return data.load_pipeline_trend(con)


def m(v) -> str:
    return "–" if pd.isna(v) else f"${v / 1e6:,.1f}M"


def p(v, signed=True) -> str:
    return "–" if pd.isna(v) else (f"{v * 100:+.0f}%" if signed else f"{v * 100:.0f}%")


try:
    version = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

t = load(version)
st.title("Pipeline trend · rolling three quarters")
c1, c2, _ = st.columns([3, 3, 4], vertical_alignment="bottom")
labels = dict(zip(t.nodes.label, t.nodes.hierarchy_key))
node_label = c1.selectbox("Geo / Region", list(labels), index=list(labels).index("WW"))
split = c2.radio("Split bars by", ["Forecast category", "Quarter in window"], horizontal=True)
key = labels[node_label]

mon = t.monthly[t.monthly.hierarchy_key == key].sort_values("month").reset_index(drop=True)
det = t.detail[t.detail.hierarchy_key == key]
months = list(mon.month)
lo, hi = st.select_slider("Months shown", options=months, value=(months[0], months[-1]),
                          format_func=lambda d: f"{d:%b %Y}")
view = mon[(mon.month >= lo) & (mon.month <= hi)].copy()
last = mon.iloc[-1]
partial = last.snap.day < 25
st.caption(
    f"Each bar is the pipeline at the month's last snapshot for the current quarter plus the next two: closed won to "
    f"date in those quarters, plus open pipeline closing in them. Closed lost is excluded. "
    f"{last.month:%B %Y} uses the latest snapshot ({last.snap:%d %b %Y})"
    + (", so it is part-month." if partial else "."))

# ---------------------------------------------------------------- KPIs
q_ago = mon[mon.month == last.month - pd.DateOffset(months=3)]
k = st.columns(5)
k[0].metric("Rolling 3-quarter pipeline", m(last.total_acv), border=True,
            delta=f"{last.window_from.replace('-', ' ')} – {last.window_to.replace('-', ' ')}", delta_color="off",
            help="Closed won to date + open pipeline, current quarter and next two")
k[1].metric("vs same point last year", p(last.yoy), border=True,
            delta=f"{m(last.py_total)} on {last.py_snap:%d %b %Y}", delta_color="off",
            help="Against the snapshot 52 weeks earlier, so both are on the same day of the quarter")
k[2].metric("vs three months ago", p(last.total_acv / q_ago.total_acv.iloc[0] - 1) if len(q_ago) else "–",
            border=True, delta=(f"{m(q_ago.total_acv.iloc[0])} in {q_ago.month.iloc[0]:%b %Y}" if len(q_ago) else None),
            delta_color="off", help="Note: the window moves on a quarter at each quarter start")
k[3].metric("Closed won in window", m(last.won_acv), border=True,
            delta=f"{p(last.won_acv / last.total_acv, signed=False)} of the total", delta_color="off")
k[4].metric("vs 3-quarter target", f"{last.coverage:.2f}x" if pd.notna(last.coverage) else "–", border=True,
            delta=f"Target {m(last.target)}", delta_color="off",
            help="(Closed won + open pipeline) ÷ the sum of the three quarters' targets. Targets exist from 2026.")

# ---------------------------------------------------------------- key observations (computed)
obs = []
if pd.notna(last.py_total):
    obs.append(f"**{m(last.total_acv)}** in the rolling window, **{p(last.yoy)}** on the same point last year "
               f"({m(last.py_total)} on {last.py_snap:%d %b %Y}).")
    mix_now = last.pipeline_acv / last.open_acv if last.open_acv else float("nan")
    mix_py = last.py_pipeline / last.py_open if last.py_open else float("nan")
    d_mix = mix_now - mix_py
    if pd.notna(d_mix) and abs(d_mix) >= 0.02:
        obs.append(f"Early-stage **Pipeline** category is {p(mix_now, False)} of open pipeline, "
                   f"{'up' if d_mix > 0 else 'down'} {abs(d_mix) * 100:.0f} points on last year: "
                   + ("more of the total still has to progress." if d_mix > 0 else "the mix has matured."))
    # contribution of each quarter in the window vs last year
    cur = det[det.snap == last.snap].set_index("k").total_acv
    pyd = t.py_detail
    prv = pyd[(pyd.hierarchy_key == key) & (pyd.snap == last.py_snap)].set_index("k").total_acv
    parts = [f"{name.lower()} {p(cur.get(kk, 0) / prv.get(kk, float('nan')) - 1)}"
             for kk, name, _ in QTR if prv.get(kk, 0)]
    if parts:
        obs.append("Year on year by quarter in the window: " + ", ".join(parts) + ".")
peak = mon.loc[mon.total_acv.idxmax()]
obs.append(f"Peak: {m(peak.total_acv)} in {peak.month:%b %Y}. The window moves on a quarter in Jan, Apr, Jul and Oct: "
           f"the finished quarter and its closed won drop out and a new, thinly built quarter enters, so compare "
           f"each month with the same point last year rather than with the month before.")
st.info("\n".join(f"- {o}" for o in obs), icon="📈")

# ---------------------------------------------------------------- chart
view["mlabel"] = view.month.dt.strftime("%b %Y")
if split == "Forecast category":
    parts_def = CAT
    long = pd.concat([view.assign(part=name, value=view[col], order=i) for i, (col, name, _) in enumerate(CAT)])
else:
    parts_def = [(kk, name, c) for kk, name, c in QTR]
    dd = det[(det.month >= lo) & (det.month <= hi)].copy()
    dd["mlabel"] = dd.month.dt.strftime("%b %Y")
    long = pd.concat([dd[dd.k == kk].assign(part=name, value=dd[dd.k == kk].total_acv, order=i)
                      for i, (kk, name, _) in enumerate(QTR)])
    long = long.merge(view[["month", "total_acv"]].rename(columns={"total_acv": "month_total"}), on="month")
long["value_m"] = long.value / 1e6
if "month_total" not in long:
    long["month_total"] = long.month.map(view.set_index("month").total_acv)
long["total_m"] = long.month_total / 1e6
domain = [name for _, name, _ in parts_def]
colors = [c for _, _, c in parts_def]
n = len(view)
bar_w = 26 if n <= 12 else 16 if n <= 24 else 11
y_max = view.total_acv.max() / 1e6 * 1.12
axis = dict(labelColor=MUTED, labelFontSize=12, titleColor=MUTED, domain=False, ticks=False)
x = alt.X("month:T", title=None, scale=alt.Scale(padding=bar_w),
          axis=alt.Axis(format="%b %y", grid=False, tickCount={"interval": "month", "step": 1 if n <= 15 else 3},
                        **axis))
y = alt.Y("value_m:Q", stack="zero", title=None, scale=alt.Scale(domain=[0, y_max], nice=False),
          axis=alt.Axis(format="$,.0f", labelExpr="datum.label + 'M'", gridColor=GRID, tickCount=5, **axis))
bars = alt.Chart(long).mark_bar(size=bar_w, stroke="white", strokeWidth=1).encode(
    x=x, y=y,
    color=alt.Color("part:N", scale=alt.Scale(domain=domain, range=colors), sort=domain,
                    legend=alt.Legend(title=None, orient="top", direction="horizontal", labelColor=INK,
                                      labelFontSize=12, symbolType="square")),
    order=alt.Order("order:Q", sort="ascending"),
    tooltip=[alt.Tooltip("mlabel:N", title="Month"), alt.Tooltip("part:N", title="Part"),
             alt.Tooltip("value_m:Q", title="Part ($M)", format="$,.1f"),
             alt.Tooltip("total_m:Q", title="Month total ($M)", format="$,.1f")])
layers = [bars]
if n <= 18:
    tops = view.assign(total_m=view.total_acv / 1e6)
    layers.append(alt.Chart(tops).mark_text(dy=-8, fontSize=11, color=MUTED).encode(
        x="month:T", y=alt.Y("total_m:Q", scale=alt.Scale(domain=[0, y_max], nice=False)),
        text=alt.Text("total_m:Q", format="$,.0f")))
title = alt.TitleParams(
    f"Rolling three-quarter pipeline, incl. closed won · {node_label}",
    subtitle="Month-end snapshot: closed won to date + open pipeline for the current and next two quarters. "
             "Closed lost excluded.",
    anchor="start", fontSize=16, color=INK, subtitleColor=MUTED, subtitleFontSize=12, offset=10)
chart = (alt.layer(*layers).properties(height=380, title=title,
                                       padding={"left": 5, "top": 5, "right": 20, "bottom": 5})
         .configure(font=FONT, view={"stroke": None}))
st.altair_chart(chart, use_container_width=True)

# ---------------------------------------------------------------- YoY chart
yy = view[view.yoy.notna()].copy()
if len(yy):
    yy["sign"] = yy.yoy.ge(0).map({True: "Up on last year", False: "Down on last year"})
    yy["mlabel"] = yy.month.dt.strftime("%b %Y")
    yb = alt.Chart(yy).mark_bar(size=bar_w, cornerRadiusTopLeft=3, cornerRadiusTopRight=3,
                                cornerRadiusBottomLeft=3, cornerRadiusBottomRight=3).encode(
        x=alt.X("month:T", title=None, scale=alt.Scale(padding=bar_w),
                axis=alt.Axis(format="%b %y", grid=False,
                              tickCount={"interval": "month", "step": 1 if len(yy) <= 15 else 3}, **axis)),
        y=alt.Y("yoy:Q", title=None, axis=alt.Axis(format="+.0%", gridColor=GRID, tickCount=5, **axis)),
        color=alt.Color("sign:N", scale=alt.Scale(domain=["Up on last year", "Down on last year"],
                                                  range=["#2370cd", TARGET]),
                        legend=alt.Legend(title=None, orient="top", direction="horizontal", labelColor=INK,
                                          labelFontSize=12, symbolType="square")),
        tooltip=[alt.Tooltip("mlabel:N", title="Month"), alt.Tooltip("yoy:Q", title="YoY", format="+.1%"),
                 alt.Tooltip("total_acv:Q", title="This year", format="$,.0f"),
                 alt.Tooltip("py_total:Q", title="Same month last year", format="$,.0f")])
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color=MUTED, strokeWidth=1).encode(y="y:Q")
    ytitle = alt.TitleParams("Year-on-year change in the rolling window",
                             subtitle="Each month-end snapshot against the snapshot 52 weeks earlier",
                             anchor="start", fontSize=15, color=INK, subtitleColor=MUTED, subtitleFontSize=12,
                             offset=8)
    st.altair_chart(alt.layer(yb, zero).properties(height=200, title=ytitle,
                                                  padding={"left": 5, "top": 5, "right": 190, "bottom": 5})
                    .configure(font=FONT, view={"stroke": None}), use_container_width=True)

# ---------------------------------------------------------------- table
st.subheader(f"Monthly detail · {node_label}")
tab = pd.DataFrame({
    "Month": view.month.dt.strftime("%b %Y"),
    "Snapshot": view.snap.dt.strftime("%d %b %Y"),
    "Window": view.window_from.str.replace("-", " ") + " – " + view.window_to.str.replace("-", " "),
    "Closed won": view.won_acv / 1e6, "Commit": view.commit_acv / 1e6, "Best case": view.best_case_acv / 1e6,
    "Pipeline": view.pipeline_acv / 1e6, "Total": view.total_acv / 1e6,
    "3-quarter target": view.target / 1e6, "vs target": view.coverage,
    "MoM": view.mom * 100, "YoY": view.yoy * 100,
}).iloc[::-1]
money = st.column_config.NumberColumn(format="$%.1fM")
st.dataframe(tab, hide_index=True, use_container_width=True, height=min(38 + 35 * len(tab), 600), column_config={
    **{c: money for c in ["Closed won", "Commit", "Best case", "Pipeline", "Total", "3-quarter target"]},
    "vs target": st.column_config.NumberColumn(format="%.2fx"),
    "MoM": st.column_config.NumberColumn(format="%+.0f%%"),
    "YoY": st.column_config.NumberColumn(format="%+.0f%%"),
})
st.download_button("Download pipeline trend", tab.to_csv(index=False).encode("utf-8"),
                   file_name=f"reviq_pipeline_trend_{node_label.replace(' · ', '_').replace(' ', '_').lower()}.csv",
                   mime="text/csv")

with st.expander("How to read the pipeline trend"):
    st.markdown("""
- **Window:** at each month's last snapshot, the quarter that snapshot falls in plus the next two quarters.
- **Closed won** = bookings already won with a close date in the window, up to the snapshot. **Closed lost is
  excluded**, so a lost deal leaves the total when it is lost. Open pipeline is split by the deal's forecast category.
- **Quarter starts move the window.** In January, April, July and October the finished quarter (with its closed won)
  leaves and a new, early-stage quarter enters, so the total usually steps down. Compare with the same point last
  year (YoY), not with the month before. **YoY** uses the snapshot exactly 52 weeks earlier, so both sit on the same
  day of the quarter (month-end snapshots fall on different dates each year).
- **vs 3-quarter target** = total ÷ the sum of the three quarters' targets. It mixes won deals (worth 100%) with open
  pipeline that converts at about 38% for a whole quarter, so it is a trend indicator, not a coverage test; use the
  Pipeline cover page for that. Targets exist from 2026.
- 2024 includes the opening pipeline (deals already open on 1 Jan 2024), so early 2024 can look high.
- Bookings are closed-won ACV including renewals.
""")

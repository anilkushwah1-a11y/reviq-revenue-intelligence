"""
Pipeline creation: history and FY2027 monthly creation targets, by Geo and Region.

Created pipeline = a deal's ACV at its first snapshot, in the month the deal was created, for deals with a close date
within 365 days of creation. FY2027 target = FY2026 created pipeline x the node's growth (FY2027 bookings target vs the
FY2026 projected finish), set at Region level and rolled up. One flat monthly target = annual target / 12.
The year selector also shows FY2026 with the target the same method would have set at the same point of 2025,
against what was actually created.
"""
from __future__ import annotations

import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data  # noqa: E402

st.set_page_config(page_title="RevIQ · Pipeline creation", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()

# Created = series blue, estimate = its lighter step; the target is the orange slot so it stands apart from the bars.
INK, MUTED, GRID = "#191919", "#666666", "#ececec"
BAR, BAR_EST, TARGET = "#257de0", "#84b9f3", "#e0621e"


@st.cache_data(show_spinner=False)
def load(call: str, renewals: bool, year: int, version: tuple) -> data.CreationView:
    with data.connect() as con:
        return data.load_creation(con, call, renewals, year)


@st.cache_data(show_spinner=False)
def years(version: tuple) -> list[int]:
    with data.connect() as con:
        return data.creation_years(con)


def m(v) -> str:
    return "–" if pd.isna(v) else f"${v / 1e6:,.2f}M"


def status(ratio) -> str:
    if pd.isna(ratio):
        return "–"
    icon = "✓" if ratio >= 1.0 else "!" if ratio > 0.90 else "✕"
    return f"{icon} {ratio * 100:.0f}%"


def label(r) -> str:
    return "WW" if r.hierarchy_level == "Global" else r.geo if r.hierarchy_level == "Geo" else f"{r.geo} · {r.region}"


try:
    version = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

st.title("Pipeline creation")
yrs = years(version)
c0, c1, c2, c3 = st.columns([3, 3, 2, 4], vertical_alignment="bottom")
year = c0.radio("Target year", yrs, horizontal=True,
                format_func=lambda y: f"FY{y}" if y == yrs[0] else f"FY{y} (back-derived)",
                help=f"FY{yrs[0]}: the target to work to. FY{yrs[1]}: the target the same method would have set a "
                     f"year earlier, tracked against what was actually created.")
renewals = c2.toggle("Include renewals", value=True,
                     help="Renewal opportunities are usually created on a schedule rather than prospected. "
                          "Turn off to set targets for New Business and Expansion only.")
call = c3.radio(f"Growth basis: FY{year - 1} Q4 call", list(data.CALLS), index=list(data.CALLS).index("commit"),
                format_func=lambda k: data.CALLS[k][1], horizontal=True,
                help=f"Growth = FY{year} bookings target ÷ FY{year - 1} projected finish (Q1–Q3 actuals + this Q4 "
                     f"call) − 1.")
v = load(call, renewals, year, version)
nodes = v.nodes.assign(label=v.nodes.apply(label, axis=1))
choices = list(nodes.label)
node_label = c1.selectbox("Geo / Region", choices, index=choices.index("WW"))
node = nodes[nodes.label == node_label].iloc[0]

by, ty = v.base_year, v.target_year
rr_span = f"{v.runrate_months[0]:%b}–{v.runrate_months[-1]:%b %Y}"
st.caption(f"Pipeline created each month: ACV of new deals when first seen, with a close date within 365 days of "
           f"creation{'' if renewals else ', excluding renewals'}. FY{ty} target = FY{by} created pipeline × the "
           f"growth in the FY{ty} bookings target over the FY{by} projected finish"
           f"{f' (Q4 {by} call at {v.growth_as_of:%d %b %Y}, the same point a year earlier)' if not v.is_current else ''}"
           f". {v.partial_month:%B %Y} is observed to {v.as_of:%d %b} and completed with the share of that month "
           f"normally created by then ({v.partial_share * 100:.0f}%).")

# ---------------------------------------------------------------- KPIs
k = st.columns(5)
k[0].metric(f"FY{ty} monthly target", m(node.monthly_target), border=True,
            delta=f"≈{node.deals_per_month:,.0f} deals a month", delta_color="off",
            help=f"FY{ty} creation target ÷ 12, the same every month. Deals at the FY{by} average size "
                 f"(${node.avg_deal / 1e3:,.0f}K).")
k[1].metric(f"FY{ty} creation target", m(node.target_acv), border=True,
            delta=f"{m(node.quarterly_target)} a quarter", delta_color="off")
k[2].metric(f"FY{by} created", m(node.base_acv), border=True,
            delta=f"{(node.base_acv / node.prev_acv - 1) * 100:+.1f}% vs FY{by - 1}", delta_color="off",
            help=f"Includes the estimated rest of {v.partial_month:%B}.")
k[3].metric("Growth applied", f"{node.applied_growth * 100:+.1f}%", border=True,
            help="Regions: their own bookings growth. Geo and WW: the sum of their Regions' targets ÷ FY created.")
if v.is_current:
    k[4].metric(f"Run rate ({rr_span})", m(node.runrate), border=True,
                delta=f"{status(node.runrate_vs_target)} of monthly target", delta_color="off",
                help="Average pipeline created per month over the last three complete months.")
else:
    k[4].metric(f"FY{ty} created", m(node.actual_acv), border=True,
                delta=f"{status(node.actual_vs_target)} of target", delta_color="off",
                help=f"Actual pipeline created in FY{ty} ({node.months_actual} months, "
                     f"{v.partial_month:%B} estimated) ÷ the target for those months.")

# ---------------------------------------------------------------- chart
mon = v.monthly[v.monthly.hierarchy_key == node.hierarchy_key].sort_values("month").copy()
mon["observed"] = mon.acv.where(~mon.is_estimate, mon.acv * v.partial_share)
mon["estimated"] = (mon.acv - mon.observed)
all_months = list(mon.month)
show_year = by if v.is_current else ty          # the coming year has no actuals yet: default to its base year
default = [mm for mm in all_months if mm.year == show_year] or all_months
lo, hi = st.select_slider("Months shown", options=all_months, value=(default[0], default[-1]),
                          format_func=lambda d: f"{d:%b %Y}", key=f"months_{ty}",
                          help="Drag either end to change the months in the chart.")
view = mon[(mon.month >= lo) & (mon.month <= hi)]
est_label = f"Estimated rest of {v.partial_month:%b}"
long = pd.concat([
    view.assign(part="Created", value=view.observed),
    view[view.is_estimate].assign(part=est_label, value=view.estimated),
])
long["value_m"] = long.value / 1e6
long["total_m"] = long.acv / 1e6
long["mlabel"] = long.month.dt.strftime("%b %Y")
long["vs_target"] = long.acv / node.monthly_target
tgt_m = node.monthly_target / 1e6
avg_by = mon[mon.month.dt.year == by].acv.mean() / 1e6
n_shown = len(view)
bar_w = 30 if n_shown <= 12 else 20 if n_shown <= 18 else 11
axis_font = dict(labelColor=MUTED, labelFontSize=12, titleColor=MUTED, titleFontSize=12, domain=False, ticks=False)
x = alt.X("month:T", title=None, scale=alt.Scale(padding=bar_w),
          axis=alt.Axis(format="%b %y", grid=False, labelPadding=6,
                        tickCount={"interval": "month", "step": 1 if n_shown <= 18 else 3}, **axis_font))
y_max = max(long.groupby("month").value_m.sum().max(), tgt_m) * 1.15
y = alt.Y("value_m:Q", stack=True, title=None, scale=alt.Scale(domain=[0, y_max], nice=False),
          axis=alt.Axis(format="$,.0f", gridColor=GRID, tickCount=5, labelExpr="datum.label + 'M'", **axis_font))
base = alt.Chart(long)
bars = base.mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4, size=bar_w, stroke="white",
                     strokeWidth=1).encode(
    x=x, y=y,
    color=alt.Color("part:N", scale=alt.Scale(domain=["Created", est_label], range=[BAR, BAR_EST]),
                    legend=alt.Legend(title=None, orient="top", direction="horizontal", labelColor=INK,
                                      labelFontSize=12, symbolType="square", offset=4)),
    order=alt.Order("part:N"),
    tooltip=[alt.Tooltip("mlabel:N", title="Month"), alt.Tooltip("total_m:Q", title="Created ($M)", format="$,.2f"),
             alt.Tooltip("vs_target:Q", title="vs monthly target", format=".0%"),
             alt.Tooltip("part:N", title="Part"), alt.Tooltip("value_m:Q", title="Part ($M)", format="$,.2f")])
layers = [bars]
if n_shown <= 18:   # month values inside the foot of each bar, clear of the target line; only when there is room
    tops = long.groupby(["month", "mlabel"], as_index=False).agg(total_m=("total_m", "first"))
    tops = tops[tops.total_m >= y_max * 0.08].assign(y0=0)
    layers.append(alt.Chart(tops).mark_text(baseline="bottom", dy=-7, fontSize=11 if n_shown <= 12 else 10,
                                            fontWeight="bold",
                                            color="white").encode(
        x="month:T", y=alt.Y("y0:Q", scale=alt.Scale(domain=[0, y_max], nice=False)),
        text=alt.Text("total_m:Q", format="$.1f")))
rules = pd.DataFrame({"y": [tgt_m, avg_by], "kind": ["target", "avg"],
                      "name": [f"FY{ty} target {m(node.monthly_target)}/mo", f"FY{by} avg {m(avg_by * 1e6)}"]})
# The target line is the point of the chart: thick, high-contrast, drawn over the bars and named at its right end.
layers.append(alt.Chart(rules[rules.kind == "avg"]).mark_rule(strokeWidth=1.5, strokeDash=[2, 3], color=MUTED)
              .encode(y="y:Q", tooltip=[alt.Tooltip("name:N", title="Line")]))
layers.append(alt.Chart(rules[rules.kind == "target"]).mark_rule(strokeWidth=3, color=TARGET)
              .encode(y="y:Q", tooltip=[alt.Tooltip("name:N", title="Line")]))
far = (long.month.max() + pd.Timedelta(days=14))
lab = rules.assign(month=far, dy=[-9, 10] if tgt_m >= avg_by else [10, -9])
for kind, color, weight in (("target", INK, "bold"), ("avg", MUTED, "normal")):
    r = lab[lab.kind == kind]
    layers.append(alt.Chart(r).mark_text(align="left", dx=6, dy=float(r.dy.iloc[0]), fontSize=13 if kind == "target"
                                         else 12, fontWeight=weight, color=color)
                  .encode(x="month:T", y="y:Q", text="name:N"))
title = alt.TitleParams(
    f"Pipeline created per month vs FY{ty} target · {node_label}",
    subtitle=(f"Flat target of {m(node.monthly_target)} a month (FY{ty} target ÷ 12). "
              f"Bars: ACV created, close date within 365 days."),
    anchor="start", fontSize=16, color=INK, subtitleColor=MUTED, subtitleFontSize=12, offset=10)
FONT = "Segoe UI, Helvetica, Arial, sans-serif"
chart = (alt.layer(*layers).properties(height=360, title=title, padding={"left": 5, "top": 5, "right": 190,
                                                                          "bottom": 5})
         .configure(font=FONT, view={"stroke": None}))
st.altair_chart(chart, use_container_width=True)

# ---------------------------------------------------------------- cumulative: year to date vs target
yr_rows = mon[mon.month.dt.year == show_year].sort_values("month")
if len(yr_rows):
    months12 = pd.date_range(f"{show_year}-01-01", periods=12, freq="MS")
    cum = pd.DataFrame({"month": months12, "target": [(i + 1) * tgt_m for i in range(12)]})
    cum["actual"] = cum.month.map(yr_rows.set_index("month").acv.cumsum() / 1e6)
    cum = cum.dropna(subset=["actual"])
    cum["pct"] = cum.actual / cum.target
    cum["mlabel"] = cum.month.dt.strftime("%b %Y")
    cum["is_est"] = cum.month == v.partial_month
    last = cum.iloc[-1]
    pct = last.pct
    pace = show_year != ty      # the coming year: FY{by} actual pace measured against the FY{ty} target
    lo_y = min(0.80, cum.pct.min() - 0.03)
    hi_y = max(1.10, cum.pct.max() + 0.03)
    pscale = alt.Scale(domain=[lo_y, hi_y], nice=False)
    cx = alt.X("month:T", title=None, scale=alt.Scale(padding=18),
               axis=alt.Axis(format="%b", grid=False, tickCount={"interval": "month", "step": 1}, **axis_font))
    cy = alt.Y("pct:Q", title=None, scale=pscale,
               axis=alt.Axis(format=".0%", gridColor=GRID, values=[x / 100 for x in range(70, 131, 10)],
                             **axis_font))
    band = alt.Chart(pd.DataFrame({"a": [0.9], "b": [1.0]})).mark_rect(color="#f5f5f5").encode(
        y=alt.Y("a:Q", scale=pscale), y2="b:Q")
    hundred = alt.Chart(pd.DataFrame({"y": [1.0]})).mark_rule(strokeWidth=3, color=TARGET).encode(
        y=alt.Y("y:Q", scale=pscale))
    hundred_lab = alt.Chart(pd.DataFrame({"y": [1.0], "month": [cum.month.max() + pd.Timedelta(days=14)]})) \
        .mark_text(align="left", dx=6, dy=-9, fontSize=13, fontWeight="bold", color=INK) \
        .encode(x="month:T", y=alt.Y("y:Q", scale=pscale), text=alt.value(f"Target (100% = {m(tgt_m * 1e6)}/mo)"))
    line = alt.Chart(cum).mark_line(strokeWidth=3, color=BAR).encode(x=cx, y=cy)
    pts = alt.Chart(cum).mark_point(size=90, filled=True, opacity=1, stroke="white", strokeWidth=2).encode(
        x="month:T", y=alt.Y("pct:Q", scale=pscale),
        color=alt.condition("datum.is_est", alt.value(BAR_EST), alt.value(BAR)),
        tooltip=[alt.Tooltip("mlabel:N", title="Month"), alt.Tooltip("actual:Q", title="Created YTD ($M)",
                                                                       format="$,.1f"),
                 alt.Tooltip("target:Q", title="Target YTD ($M)", format="$,.1f"),
                 alt.Tooltip("pct:Q", title="YTD vs target", format=".0%")])
    # Labels sit on the side of the point away from the 100% line, so they never touch it.
    labs = [alt.Chart(cum[sel]).mark_text(dy=dy, fontSize=12, color=MUTED).encode(
                x="month:T", y=alt.Y("pct:Q", scale=pscale), text=alt.Text("pct:Q", format=".0%"))
            for sel, dy in ((cum.pct >= 1, -14), (cum.pct < 1, 16)) if sel.any()]
    gap = last.target - last.actual
    verdict = ("on target" if pct >= 1 else f"{m(gap * 1e6)} behind")
    who = f"FY{show_year} pace vs FY{ty} target" if pace else "Year to date"
    ctitle = alt.TitleParams(
        f"{who}: {pct * 100:.0f}% ({verdict})",
        subtitle=(f"Cumulative FY{show_year} created ÷ cumulative FY{ty} monthly target, to {last.month:%b %Y}"
                  + (f" ({v.partial_month:%b} estimated, lighter point)" if last.is_est else "")
                  + (f". FY{ty} has no months yet, so this compares the FY{by} pace with the new target." if pace
                     else "")
                  + ". Shaded band: 90–100%."),
        anchor="start", fontSize=16, color=INK, subtitleColor=MUTED, subtitleFontSize=12, offset=10)
    cchart = (alt.layer(band, hundred, line, pts, *labs, hundred_lab)
              .properties(height=260, title=ctitle, padding={"left": 5, "top": 5, "right": 190, "bottom": 5})
              .configure(font=FONT, view={"stroke": None}))
    st.altair_chart(cchart, use_container_width=True)

# ---------------------------------------------------------------- FY target tracker for the selected node
st.subheader(f"FY{ty} monthly tracker · {node_label}")
months = pd.date_range(f"{ty}-01-01", periods=12, freq="MS")
prev = mon.set_index("month").acv
act = prev.reindex(months)
same = prev.reindex(months - pd.DateOffset(years=1)).to_numpy()
tr = pd.DataFrame({"Month": months.strftime("%b %Y"), "Target": node.monthly_target / 1e6,
                   f"FY{by} same month": same / 1e6})
tr["Uplift needed"] = (node.monthly_target / same - 1) * 100
tr["Actual"] = act.to_numpy() / 1e6
tr["Cumulative target"] = tr.Target.cumsum()
tr["Cumulative actual"] = tr.Actual.cumsum()
tr["YTD vs target"] = [status(a / t) if pd.notna(a) else "–"
                       for a, t in zip(tr["Cumulative actual"], tr["Cumulative target"])]
money = st.column_config.NumberColumn(format="$%.2fM")
st.dataframe(tr, hide_index=True, use_container_width=True, height=38 + 35 * 12, column_config={
    "Target": money, f"FY{by} same month": money, "Actual": money, "Cumulative target": money,
    "Cumulative actual": money,
    "Uplift needed": st.column_config.NumberColumn("Uplift vs same month", format="%+.0f%%"),
})
st.caption(f"Actual fills in as FY{ty} months are captured; YTD compares cumulative actual with cumulative target, "
           "so a short month has to be made up later. ✓ 100% or above · ! above 90% · ✕ 90% or below.")

# ---------------------------------------------------------------- all nodes
st.subheader(f"FY{ty} creation targets by Geo and Region")
t = nodes.copy()
out = pd.DataFrame({
    "Geo / Region": t.label,
    f"FY{by - 1} created": t.prev_acv / 1e6,
    f"FY{by} created": t.base_acv / 1e6,
    "FY YoY": (t.base_acv / t.prev_acv - 1) * 100,
    "Bookings growth": t.growth * 100,
    "Growth applied": t.applied_growth * 100,
    f"FY{ty} target": t.target_acv / 1e6,
    "Per quarter": t.quarterly_target / 1e6,
    "Per month": t.monthly_target / 1e6,
    "Deals / month": t.deals_per_month,
})
if v.is_current:
    out[f"Run rate {rr_span}"] = t.runrate / 1e6
    out["Run rate vs monthly"] = t.runrate_vs_target.map(status)
    last_money = f"Run rate {rr_span}"
else:
    out[f"FY{ty} created"] = t.actual_acv / 1e6
    out["Created vs target"] = t.actual_vs_target.map(status)
    last_money = f"FY{ty} created"
pc = st.column_config.NumberColumn(format="%+.1f%%")
cfg = {c: money for c in [f"FY{by - 1} created", f"FY{by} created", f"FY{ty} target", "Per quarter", "Per month",
                          last_money]}
cfg.update({"FY YoY": pc, "Growth applied": pc,
            "Bookings growth": st.column_config.NumberColumn(
                "Bookings growth", format="%+.1f%%",
                help=f"FY{ty} bookings target ÷ FY{by} projected finish − 1, using each node's own Q4 call"),
            "Deals / month": st.column_config.NumberColumn(format="%.0f")})
st.dataframe(out, hide_index=True, use_container_width=True, height=38 + 35 * len(out), column_config=cfg)
st.caption("Targets are set for each Region from its own bookings growth; Geo and WW targets are the sum of their "
           "Regions, so they add up. Bookings growth for Geo and WW uses their own Q4 call, which includes management "
           "judgement, so it can differ slightly from Growth applied.")
st.download_button("Download creation targets", out.to_csv(index=False).encode("utf-8"),
                   file_name=f"reviq_fy{ty % 100}_creation_targets.csv", mime="text/csv")

with st.expander("How to read pipeline creation"):
    st.markdown(f"""
- **Created pipeline** is counted once per deal, in the month it was created, at the ACV it had when it first
  appeared in a snapshot. Only deals with a close date within 365 days of creation count (95% of created ACV);
  longer-dated deals are not pipeline for the coming year. Deals already open on 1 Jan 2024 are excluded.
- **One flat monthly target.** Creation has no repeating quarterly pattern (FY2025 quarters 23/26/26/25%,
  FY2026 24/29/24/23%), so the annual target is spread evenly. December has been about 25% below average every
  year; tracking year to date lets the other months make up for it.
- **Check against conversion:** pipeline created Jan 2024 – Jun 2025 (nearly all resolved) eventually booked about
  38% of its created ACV, so the WW target is consistent with the FY{ty} bookings target.
- **Back-weighted bookings targets.** FY{ty} quarterly bookings targets rise 22/24/25/29%; flat creation produces
  roughly flat bookings, so Q4 {ty} is the quarter to watch.
""")

"""
Rep productivity: FY performance by rep (prior-quarter actuals + each rep's own call for the current quarter), what
separates high and low performers, and whether next year's pipeline points to improvement.

The forward signal is validated on last year: each rep's pipeline cover at the same point a year earlier against how
that rep finished. Next year's cover is classed with last year's thresholds.
"""
from __future__ import annotations

import html
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data  # noqa: E402

st.set_page_config(page_title="RevIQ · Rep productivity", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()

INK, MUTED, GRID = "#191919", "#666666", "#ececec"
FONT = "Segoe UI, Helvetica, Arial, sans-serif"
BANDS = [b[2] for b in data.REP_BANDS]                       # Below 80%, 80–100%, 100%+
BAND_COLOR = {"Below 80%": "#dc3c3d", "80–100%": "#f2a600", "100%+": "#0aac23"}
BAND_ICON = {"Below 80%": "✕", "80–100%": "!", "100%+": "✓"}
OUT_ICON = {"Weak pipeline": "✕", "Moderate pipeline": "!", "Strong pipeline": "✓"}


@st.cache_data(show_spinner=False)
def load(call: str, version: tuple) -> data.RepView:
    with data.connect() as con:
        return data.load_rep_productivity(con, call)


@st.cache_data(show_spinner=False)
def nodes(version: tuple) -> pd.DataFrame:
    with data.connect() as con:
        return data._nodes(con)


def m(v, d=2) -> str:
    return "–" if pd.isna(v) else (f"${v / 1e6:,.{d}f}M" if abs(v) >= 1e6 else f"${v / 1e3:,.0f}K")


def p(v) -> str:
    return "–" if pd.isna(v) else f"{v * 100:.0f}%"


try:
    version = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

st.title("Rep productivity")
c1, c2, _ = st.columns([3, 4, 3], vertical_alignment="bottom")
nd = nodes(version)
node_label = c1.selectbox("Geo / Region", list(nd.label), index=list(nd.label).index("WW"))
call = c2.radio("Q4 call used in the projected finish", list(data.CALLS), index=list(data.CALLS).index("commit"),
                format_func=lambda k: data.CALLS[k][1], horizontal=True,
                help="Each rep's projected finish = Q1–Q3 bookings + the rep's own Q4 call")
v = load(call, version)
node = nd[nd.label == node_label].iloc[0]
r = v.reps
if node.hierarchy_level == "Geo":
    r = r[r.geo == node.geo]
elif node.hierarchy_level == "Region":
    r = r[(r.geo == node.geo) & (r.region == node.region)]
r = r.copy()
fy, ny = v.fiscal_year, v.fiscal_year + 1
st.caption(f"FY{fy} projected finish per rep = Q1–Q3 {fy} bookings + the rep's own Q4 {v.call_label.lower()} call "
           f"({v.as_of:%d %b %Y}), against the rep's FY{fy} quota. FY{ny} outlook = open pipeline closing in FY{ny} "
           f"÷ FY{ny} quota, compared with the same measure for FY{fy} on {v.py_snap:%d %b %Y}.")

# ---------------------------------------------------------------- KPIs
n = len(r)
hit = (r.attainment >= 1).sum()
low = r[r.band == "Below 80%"]
top20 = r.projected.nlargest(max(1, round(n * 0.2))).sum() / r.projected.sum() if r.projected.sum() else float("nan")
k = st.columns(5)
k[0].metric("Reps", f"{n}", border=True, delta=f"FY{fy} quota {m(r.fy_target.sum(), 1)}", delta_color="off")
k[1].metric(f"Projected at 100%+", f"{hit} ({p(hit / n)})", border=True,
            delta=f"Median attainment {p(r.attainment.median())}", delta_color="off")
k[2].metric("Below 80%", f"{len(low)} ({p(len(low) / n)})", border=True,
            delta=f"{m(low.fy_target.sum(), 1)} of quota", delta_color="off")
k[3].metric("Top 20% of reps deliver", p(top20), border=True, delta="of projected bookings", delta_color="off")
improving = low.outlook.isin(["Strong pipeline", "Moderate pipeline"]).sum()
k[4].metric(f"Low performers better placed for FY{ny}", f"{improving} of {len(low)}", border=True,
            delta=f"Moderate or strong FY{ny} pipeline", delta_color="off")

# ---------------------------------------------------------------- key observations (computed)
by = r.groupby("band")
med = by.median(numeric_only=True)
obs = []
if {"Below 80%", "100%+"} <= set(med.index):
    lo, hi = med.loc["Below 80%"], med.loc["100%+"]
    obs.append(f"**Win rate and deal size separate the bands most.** Reps at 100%+ win "
               f"**{p(hi.win_rate)}** of the ACV they close out vs **{p(lo.win_rate)}** for reps below 80%, with deals "
               f"{hi.avg_deal / lo.avg_deal:.1f}× larger ({m(hi.avg_deal)} vs {m(lo.avg_deal)}). They also created "
               f"more pipeline ({hi.created_vs_target:.1f}× quota vs {lo.created_vs_target:.1f}×).")
lift = v.band_lift
obs.append(f"**Pipeline cover is a reliable early signal.** A year ago, reps in the weakest third of FY{fy} pipeline "
           f"cover (below {v.thresholds[0]:.2f}×) went on to a median **{p(lift.median_attainment.iloc[0])}** of quota, "
           f"and only {p(lift.share_100.iloc[0])} hit it; the strongest third (above {v.thresholds[1]:.2f}×) reached "
           f"**{p(lift.median_attainment.iloc[2])}** (correlation {v.predictive_r:.2f}, all 150 reps).")
if len(low):
    weak_low = (low.outlook == "Weak pipeline").sum()
    obs.append(f"**Most low performers look better placed for FY{ny}:** {improving} of {len(low)} reps below 80% have "
               f"moderate or strong FY{ny} pipeline (median cover {low.next_cover.median():.2f}× vs "
               f"{low.py_cover.median():.2f}× a year ago). **{weak_low}** still have weak pipeline: these need a "
               f"pipeline-generation plan, not just deal coaching.")
top = r[r.band == "100%+"]
if len(top):
    weak_top = (top.outlook == "Weak pipeline").sum()
    obs.append(f"**Hidden risk in the top group:** {weak_top} of {len(top)} reps at 100%+ carry weak FY{ny} pipeline "
               f"(median cover {top.next_cover.median():.2f}× vs {top.py_cover.median():.2f}× a year ago). Last year "
               f"only {p(lift.share_100.iloc[0])} of reps with weak cover at this point hit quota.")
st.info("\n".join(f"- {o}" for o in obs), icon="🔎")

# ---------------------------------------------------------------- FY performance distribution
st.subheader(f"FY{fy} projected attainment by rep")
axis = dict(labelColor=MUTED, labelFontSize=12, titleColor=MUTED, titleFontSize=12, domain=False, ticks=False)
legend = alt.Legend(title=None, orient="top", direction="horizontal", labelColor=INK, labelFontSize=12,
                    symbolType="square", labelExpr="{'Below 80%':'✕ Below 80%','80–100%':'! 80–100%',"
                                                   "'100%+':'✓ 100%+'}[datum.label]")
hist = r.assign(b0=(r.attainment.clip(upper=2.0999) * 10).floordiv(1) / 10)
hist = hist.groupby(["b0", "band"], as_index=False).agg(reps=("rep", "count"), names=("rep", lambda s: ", ".join(
    sorted(s)[:8]) + (" …" if len(s) > 8 else "")))
hist["bin_label"] = [f"{b * 100:.0f}–{b * 100 + 10:.0f}%" if b < 2.0 else "200%+" for b in hist.b0]
hist["b1"] = hist.b0 + 0.1
hist["order"] = hist.band.map({b: i for i, b in enumerate(BANDS)})
# Ranged x (b0..b1) needs an explicit y range too: stack the bands by hand.
hist = hist.sort_values(["b0", "order"])
hist["y1"] = hist.groupby("b0").reps.cumsum()
hist["y0"] = hist.y1 - hist.reps
hchart = alt.Chart(hist).mark_rect(cornerRadius=2, stroke="white", strokeWidth=2).encode(
    x=alt.X("b0:Q", title="FY projected attainment", scale=alt.Scale(domain=[0, 2.1], nice=False),
            axis=alt.Axis(format=".0%", values=[x / 10 for x in range(0, 22, 2)], grid=False, **axis)),
    x2="b1:Q",
    y=alt.Y("y0:Q", title="Reps", scale=alt.Scale(domain=[0, float(hist.y1.max()) * 1.12], nice=False),
            axis=alt.Axis(gridColor=GRID, tickMinStep=1, **axis)),
    y2="y1:Q",
    color=alt.Color("band:N", scale=alt.Scale(domain=BANDS, range=[BAND_COLOR[b] for b in BANDS]), legend=legend),
    tooltip=[alt.Tooltip("bin_label:N", title="Attainment"), alt.Tooltip("band:N", title="Band"),
             alt.Tooltip("reps:Q", title="Reps"), alt.Tooltip("names:N", title="Reps (first 8)")])
rule = alt.Chart(pd.DataFrame({"x": [1.0]})).mark_rule(color=INK, strokeWidth=2, strokeDash=[5, 3]).encode(
    x=alt.X("x:Q", scale=alt.Scale(domain=[0, 2.1], nice=False)))
rlab = alt.Chart(pd.DataFrame({"x": [1.0], "t": ["Quota"]})).mark_text(align="left", dx=5, dy=8, fontSize=12,
                                                                      fontWeight="bold", color=INK).encode(
    x=alt.X("x:Q", scale=alt.Scale(domain=[0, 2.1], nice=False)), y=alt.value(0), text="t:N")
st.altair_chart((hchart + rule + rlab).properties(height=280).configure(font=FONT, view={"stroke": None}),
                use_container_width=True)

# ---------------------------------------------------------------- what separates the bands
st.subheader("What separates high and low performers")
rows = []
for b in BANDS:
    g = r[r.band == b]
    if not len(g):
        continue
    rows.append({"Band": f"{BAND_ICON[b]} {b}", "Reps": len(g), "Avg quota": g.fy_target.mean() / 1e6,
                 "Median attainment": g.attainment.median(), "Win rate (ACV)": g.win_rate.median(),
                 "Win rate (deals)": g.win_rate_count.median(), "Avg deal size": g.avg_deal.median() / 1e3,
                 "Deals won": g.won_deals.median(), "Sales cycle (days)": g.cycle_days.median(),
                 f"FY{fy} pipeline created ÷ quota": g.created_vs_target.median(),
                 f"Cover a year ago": g.py_cover.median(), f"FY{ny} cover now": g.next_cover.median()})
drv = pd.DataFrame(rows)
pc = st.column_config.NumberColumn(format="percent")
st.dataframe(drv, hide_index=True, use_container_width=True, column_config={
    "Avg quota": st.column_config.NumberColumn(format="$%.2fM"),
    "Median attainment": pc, "Win rate (ACV)": pc, "Win rate (deals)": pc,
    "Avg deal size": st.column_config.NumberColumn(format="$%.0fK"),
    "Deals won": st.column_config.NumberColumn(format="%.0f"),
    "Sales cycle (days)": st.column_config.NumberColumn(format="%.0f"),
    f"FY{fy} pipeline created ÷ quota": st.column_config.NumberColumn(format="%.1fx"),
    "Cover a year ago": st.column_config.NumberColumn(format="%.2fx",
                                                      help=f"FY{fy} pipeline ÷ FY{fy} quota on {v.py_snap:%d %b %Y}"),
    f"FY{ny} cover now": st.column_config.NumberColumn(format="%.2fx", help=f"FY{ny} pipeline ÷ FY{ny} quota now"),
})
st.caption("Medians per band. Win rate (ACV) = won ACV ÷ (won + lost ACV) for deals closed in the year; win rate "
           "(deals) uses counts. Sales cycle = median days from creation to close for won deals.")

# ---------------------------------------------------------------- FY27 outlook
st.subheader(f"FY{ny} outlook: does the pipeline point to improvement?")
e1, e2 = st.columns([2, 3])
with e1:
    st.markdown(f"**Last year's evidence.** Reps grouped by their FY{fy} pipeline cover on {v.py_snap:%d %b %Y}, "
                f"and how they finished FY{fy}:")
    ev = lift.assign(Cover=[f"below {v.thresholds[0]:.2f}x", f"{v.thresholds[0]:.2f}–{v.thresholds[1]:.2f}x",
                            f"above {v.thresholds[1]:.2f}x"])
    ev = pd.DataFrame({"Pipeline a year ago": [f"{OUT_ICON[o]} {o}" for o in ev.outlook], "Cover": ev.Cover,
                       "Reps": ev.reps, "Median FY attainment": ev.median_attainment, "Hit quota": ev.share_100})
    st.dataframe(ev, hide_index=True, use_container_width=True,
                 column_config={"Median FY attainment": pc, "Hit quota": pc})
    st.caption(f"Correlation between cover a year ago and FY{fy} attainment: {v.predictive_r:.2f} (150 reps). "
               f"FY{ny} cover below uses the same thresholds.")
with e2:
    xt = pd.crosstab(r.band, r.outlook).reindex(index=BANDS, columns=data.OUTLOOKS, fill_value=0)
    xt.index = [f"{BAND_ICON[b]} {b}" for b in xt.index]
    xt.columns = [f"{OUT_ICON[c]} {c}" for c in xt.columns]
    st.markdown(f"**FY{fy} result × FY{ny} pipeline** (number of reps)")
    st.dataframe(xt, use_container_width=True)
    st.caption(f"Read across: of the reps in each FY{fy} band, how many have weak, moderate or strong FY{ny} "
               f"pipeline today.")

# scatter: FY attainment vs next-year cover, with the outlook zones from last year's thresholds
sc = r.assign(att_c=r.attainment.clip(upper=2.5), cov_c=r.next_cover.clip(upper=4.0),
              att_txt=r.attainment.map(p), cov_txt=r.next_cover.map(lambda x: f"{x:.2f}x"),
              py_txt=r.py_cover.map(lambda x: f"{x:.2f}x"))
t1, t2 = v.thresholds
# Neutral tints (not the band colours): the zones are next year's outlook, the dots this year's result.
zones = pd.DataFrame({"y0": [0, t1, t2], "y1": [t1, t2, 4.0], "zone": data.OUTLOOKS,
                      "fill": ["#ececec", "#f6f6f6", "#ffffff"]})
zrect = alt.Chart(zones).mark_rect(opacity=1).encode(
    y=alt.Y("y0:Q", scale=alt.Scale(domain=[0, 4.0], nice=False)), y2="y1:Q",
    color=alt.Color("fill:N", scale=None, legend=None))
# Zone names sit outside the plot, to the right of each zone.
zlab = alt.Chart(zones.assign(ym=(zones.y0 + zones.y1) / 2, xm=2.5, txt=[f"{z}" for z in zones.zone])) \
    .mark_text(align="left", dx=12, fontSize=12, fontWeight="bold", color=MUTED).encode(
        x=alt.X("xm:Q", scale=alt.Scale(domain=[0, 2.5], nice=False)),
        y=alt.Y("ym:Q", scale=alt.Scale(domain=[0, 4.0], nice=False)), text="txt:N")
zline = alt.Chart(pd.DataFrame({"y": [t1, t2]})).mark_rule(color="#bdbdbd", strokeWidth=1).encode(
    y=alt.Y("y:Q", scale=alt.Scale(domain=[0, 4.0], nice=False)))
pts = alt.Chart(sc).mark_circle(size=80, opacity=0.9, stroke="white", strokeWidth=1.5).encode(
    x=alt.X("att_c:Q", title=f"FY{fy} projected attainment", scale=alt.Scale(domain=[0, 2.5], nice=False),
            axis=alt.Axis(format=".0%", values=[0, .5, .8, 1, 1.5, 2, 2.5], gridColor=GRID, **axis)),
    y=alt.Y("cov_c:Q", title=f"FY{ny} pipeline ÷ FY{ny} quota", scale=alt.Scale(domain=[0, 4.0], nice=False),
            axis=alt.Axis(format=".1f", labelExpr="datum.label + 'x'", gridColor=GRID, **axis)),
    color=alt.Color("band:N", scale=alt.Scale(domain=BANDS, range=[BAND_COLOR[b] for b in BANDS]), legend=legend),
    tooltip=[alt.Tooltip("rep:N", title="Rep"), alt.Tooltip("region:N", title="Region"),
             alt.Tooltip("manager:N", title="Manager"), alt.Tooltip("att_txt:N", title=f"FY{fy} attainment"),
             alt.Tooltip("cov_txt:N", title=f"FY{ny} cover"), alt.Tooltip("py_txt:N", title="Cover a year ago"),
             alt.Tooltip("outlook:N", title="Outlook")])
quota = alt.Chart(pd.DataFrame({"x": [1.0]})).mark_rule(color=INK, strokeDash=[5, 3], strokeWidth=1.5).encode(x="x:Q")
stitle = alt.TitleParams(
    f"FY{fy} result vs FY{ny} pipeline, by rep · {node_label}",
    subtitle=f"Shaded zones use last year's thresholds: weak below {t1:.2f}x, strong above {t2:.2f}x. "
             f"Values above 250% / 4x are drawn at the edge.",
    anchor="start", fontSize=16, color=INK, subtitleColor=MUTED, subtitleFontSize=12, offset=10)
st.altair_chart(alt.layer(zrect, zline, quota, pts, zlab).properties(
                    height=420, title=stitle, padding={"left": 5, "top": 5, "right": 150, "bottom": 5})
                .configure(font=FONT, view={"stroke": None}), use_container_width=True)

# ---------------------------------------------------------------- rep list
st.subheader("Rep detail")
show = st.radio("Show", ["Below 80% in FY" + str(fy), f"100%+ with weak FY{ny} pipeline", "All reps"],
                horizontal=True)
if show.startswith("Below"):
    lst = r[r.band == "Below 80%"]
elif show.startswith("100%"):
    lst = r[(r.band == "100%+") & (r.outlook == "Weak pipeline")]
else:
    lst = r
lst = lst.sort_values("attainment")
out = pd.DataFrame({
    "Rep": lst.rep, "Region": lst.region, "Manager": lst.manager, "Segment": lst.segment,
    f"FY{fy} quota": lst.fy_target / 1e6, "Projected finish": lst.projected / 1e6, "Attainment": lst.attainment,
    "Win rate (ACV)": lst.win_rate, "Avg deal": lst.avg_deal / 1e3,
    "Cover a year ago": lst.py_cover, f"FY{ny} cover now": lst.next_cover, "Change": lst.cover_change,
    f"Q1 {ny} pipeline vs needed": lst.nq_vs_needed,
    f"FY{ny} outlook": [f"{OUT_ICON[o]} {o}" for o in lst.outlook],
})
mm = st.column_config.NumberColumn(format="$%.2fM")
st.dataframe(out, hide_index=True, use_container_width=True, height=min(38 + 35 * len(out), 560), column_config={
    f"FY{fy} quota": mm, "Projected finish": mm, "Attainment": pc, "Win rate (ACV)": pc,
    "Avg deal": st.column_config.NumberColumn(format="$%.0fK"),
    "Cover a year ago": st.column_config.NumberColumn(format="%.2fx"),
    f"FY{ny} cover now": st.column_config.NumberColumn(format="%.2fx"),
    "Change": st.column_config.NumberColumn(format="percent"),
    f"Q1 {ny} pipeline vs needed": st.column_config.NumberColumn(
        format="percent", help="Q1 pipeline ÷ (Q1 quota ÷ the rep's Region historical conversion)"),
})
st.download_button("Download rep detail", out.to_csv(index=False).encode("utf-8"),
                   file_name=f"reviq_rep_productivity_{v.call}.csv", mime="text/csv")

with st.expander("How to read rep productivity"):
    st.markdown(f"""
- **Projected finish** = the rep's Q1–Q3 {fy} bookings + the rep's own Q4 call (selector above; Commit by default,
  as on the Q4 tab). Rep calls are not adjusted for management judgement, so reps add up to slightly more than the
  WW call.
- **Bands:** ✕ below 80%, ! 80–100%, ✓ 100% or more of FY{fy} quota.
- **Cover** = open pipeline with a close date in the year ÷ that year's quota. *Cover a year ago* is FY{fy}
  pipeline on {v.py_snap:%d %b %Y}; *FY{ny} cover now* is FY{ny} pipeline today: the same point in the year, so
  they compare directly.
- **Outlook** classes FY{ny} cover with last year's thresholds (the thirds of FY{fy} cover a year ago), so each
  class carries last year's outcome: weak-pipeline reps finished at a median {p(lift.median_attainment.iloc[0])},
  strong ones at {p(lift.median_attainment.iloc[2])}. It is an early signal, not a forecast: pipeline is still
  being created for FY{ny}, and win rate and deal size matter as much as volume.
- **Q1 {ny} pipeline vs needed** = Q1 pipeline ÷ (Q1 quota ÷ the Region's historical conversion), as on the
  Pipeline cover page.
- No hire dates are available, so new-rep ramp is not modelled.
""")

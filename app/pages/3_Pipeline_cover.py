"""
Pipeline cover: average conversion of the last four complete quarters, applied to the next three quarters' targets to
show the pipeline each needs on its first day, what exists today, and how much more must be created - and when.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data  # noqa: E402

st.set_page_config(page_title="RevIQ · Pipeline cover", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()


@st.cache_data(show_spinner=False)
def load(version: tuple) -> data.CoverView:
    with data.connect() as con:
        return data.load_cover(con)


def ql(q: str) -> str:            # "2027-Q1" -> "Q1 2027"
    y, n = q.split("-")
    return f"{n} {y}"


def status(r) -> str:
    if pd.isna(r):
        return "–"
    return f"{'✓' if r >= 1 else '!' if r > 0.9 else '✕'} {r * 100:.0f}%"


try:
    version = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

v = load(version)
q1, q2, q3 = v.future_quarters
cq = v.current_quarter
money = st.column_config.NumberColumn(format="$%.2fM")
pctc = st.column_config.NumberColumn(format="%.1f%%")
times = st.column_config.NumberColumn(format="%.2fx")

st.title("Pipeline cover")
st.caption(f"Pipeline as of {v.as_of:%d %b %Y}. Each quarter needs its target ÷ average conversion in pipeline on its "
           f"first day. Conversion = bookings in a quarter ÷ pipeline open with a close date in that quarter at its "
           f"start, averaged over {ql(v.conv_quarters[0])} – {ql(v.conv_quarters[-1])}.")

# ---------------------------------------------------------------- 1. conversion
st.subheader("Average conversion · last four quarters")
c = v.conversion
t1 = pd.DataFrame({"Geo / Region": c.label})
for q in v.conv_quarters:
    t1[ql(q)] = c[f"conv_{q}"] * 100
t1["4-quarter average"] = c.avg_conv * 100
t1["Cover needed"] = c.cover_needed
cfg1 = {ql(q): pctc for q in v.conv_quarters}
cfg1["4-quarter average"] = pctc
cfg1["Cover needed"] = st.column_config.NumberColumn(
    format="%.2fx", help="Pipeline needed at the start of a quarter, as a multiple of its target (1 ÷ conversion)")
st.dataframe(t1, hide_index=True, use_container_width=True, height=38 + 35 * len(t1), column_config=cfg1)
st.caption("The 4-quarter average is the simple average of the four quarterly rates; the cover tables below use it.")

# ---------------------------------------------------------------- 2. required vs today, selected node
st.subheader("Pipeline required")
labels = list(c.label)
node = st.selectbox("Geo / Region", labels, index=labels.index("WW"), width=280)
cv = v.cover[v.cover.label == node].sort_values("k")
t2 = pd.DataFrame({
    "Quarter": [f"{ql(q)} (CQ+{k})" for q, k in zip(cv.quarter, cv.k)],
    "Target": cv.target / 1e6,
    "Avg conversion": cv.avg_conv * 100,
    "Required at quarter start": cv.required / 1e6,
    "Pipeline today": cv.now / 1e6,
    "Cover today": cv.cover_now,
    "% of required": cv.pct_required * 100,
    "Normal at this point": cv.bench_share * 100,
    "vs normal": cv.vs_bench.map(status),
    "Still to add": cv.to_add / 1e6,
})
st.dataframe(t2, hide_index=True, use_container_width=True, column_config={
    "Target": money, "Avg conversion": pctc, "Required at quarter start": money, "Pipeline today": money,
    "Cover today": st.column_config.NumberColumn(format="%.2fx", help="Pipeline today ÷ target"),
    "% of required": pctc,
    "Normal at this point": st.column_config.NumberColumn(
        format="%.0f%%", help="Share of its start-of-quarter pipeline a quarter this far out has usually had by "
                             "this day (WW, last four quarters)"),
    "vs normal": st.column_config.TextColumn(help="Pipeline today ÷ (required × normal share)"),
    "Still to add": money,
})

# ---------------------------------------------------------------- 3. when it must be created, selected node
st.subheader(f"When the pipeline has to be created · {node}")
t3 = pd.DataFrame({
    "Close quarter": [ql(q) for q in cv.quarter],
    "Pipeline today": cv.now / 1e6,
    f"Add by end of {ql(cq)}": cv.add_cq / 1e6,
    f"Add during {ql(q1)}": cv.add_cq1 / 1e6,
    f"Add during {ql(q2)}": cv.add_cq2 / 1e6,
    "Required at quarter start": cv.required / 1e6,
})
tot = t3.drop(columns="Close quarter").sum()
t3 = pd.concat([t3, pd.DataFrame([{"Close quarter": "Total", **tot.to_dict()}])], ignore_index=True)
st.dataframe(t3, hide_index=True, use_container_width=True,
             column_config={col: money for col in t3.columns if col != "Close quarter"})
q3row = cv[cv.k == 3].iloc[0]
st.caption(f"{ql(q1)} must be covered when it starts, so its gap has to close by the end of {ql(cq)}. {ql(q2)}'s gap "
           f"has to be created during {ql(q1)}. {ql(q3)} should reach {data.COVER_CHECKPOINT:.0%} of its required "
           f"pipeline (${q3row.checkpoint / 1e6:,.2f}M) by the end of {ql(q1)} - historically the "
           f"quarter after next has held {v.checkpoint_hist:.0%} by then - and the rest during {ql(q2)}. "
           "Amounts are net additions: deals lost or pushed out in the meantime have to be replaced as well, but "
           "historically deals pulled in from later quarters have roughly offset them.")

# ---------------------------------------------------------------- 4. all nodes: creation needed in Q1
st.subheader(f"Pipeline to create in {ql(q1)} · all Geos and Regions")
a = v.cover.pivot_table(index=["label"], columns="k", values=["now", "required", "to_add", "add_cq1", "vs_bench"],
                        aggfunc="first", sort=False)
t4 = pd.DataFrame({"Geo / Region": a.index})
t4[f"{ql(q2)} required"] = a[("required", 2)].to_numpy() / 1e6
t4[f"{ql(q2)} today"] = a[("now", 2)].to_numpy() / 1e6
t4[f"{ql(q2)} vs normal"] = [status(x) for x in a[("vs_bench", 2)]]
t4[f"{ql(q2)} to add"] = a[("add_cq1", 2)].to_numpy() / 1e6
t4[f"{ql(q3)} at {data.COVER_CHECKPOINT:.0%}"] = data.COVER_CHECKPOINT * a[("required", 3)].to_numpy() / 1e6
t4[f"{ql(q3)} today"] = a[("now", 3)].to_numpy() / 1e6
t4[f"{ql(q3)} vs normal"] = [status(x) for x in a[("vs_bench", 3)]]
t4[f"{ql(q3)} to add"] = a[("add_cq1", 3)].to_numpy() / 1e6
t4[f"Total to create in {ql(q1)}"] = t4[f"{ql(q2)} to add"] + t4[f"{ql(q3)} to add"]
t4[f"Per month in {ql(q1)}"] = t4[f"Total to create in {ql(q1)}"] / 3
st.dataframe(t4, hide_index=True, use_container_width=True, height=38 + 35 * len(t4),
             column_config={col: money for col in t4.columns if col != "Geo / Region" and "normal" not in col})
st.caption(f"Pipeline with close dates in {ql(q2)} and {ql(q3)} that needs to be created during {ql(q1)}, on top of "
           f"replacing anything lost. {ql(q1)} itself is covered today wherever its Still to add is zero. "
           "vs normal: ✓ ahead of the usual build at this point · ! within 10% · ✕ more than 10% behind.")
st.download_button("Download pipeline to create", t4.to_csv(index=False).encode("utf-8"),
                   file_name=f"reviq_pipeline_cover_{q1.lower()}.csv", mime="text/csv")

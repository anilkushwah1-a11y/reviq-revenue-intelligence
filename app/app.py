"""
RevIQ - revenue performance views: FY2026 Q4 (current quarter) and FY2027 Q1 (next quarter).

    python -m streamlit run app/app.py

Reads model/output/reviq.duckdb (rebuild with: python model/build_model.py).
"""
from __future__ import annotations

import html
import math
import sys
import textwrap
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data  # noqa: E402

QUARTER = "2026-Q4"

st.set_page_config(page_title="RevIQ · Revenue performance", layout="wide")
from banner import sample_data_banner  # noqa: E402
sample_data_banner()


# ----------------------------------------------------------------------------- formatting
def _nan(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def money(v, signed: bool = False) -> str:
    if _nan(v):
        return "–"
    sign = "−" if v < 0 else ("+" if signed and v > 0 else "")
    return f"{sign}${abs(v) / 1e6:,.2f}M"


def pct(v, signed: bool = False, digits: int = 1) -> str:
    if _nan(v):
        return "–"
    sign = "−" if v < 0 else ("+" if signed and v > 0 else "")
    return f"{sign}{abs(v) * 100:.{digits}f}%"


def usd(v) -> str:
    return "–" if _nan(v) else f"{'−' if v < 0 else ''}${abs(v):,.0f}"


STATUS = [  # (css class, icon, meaning) - status colours always paired with an icon and a label
    ("good", "✓", "100% or above"),
    ("warn", "!", "Above 90% and below 100%"),
    ("bad", "✕", "90% or below"),
]


def pill(ratio) -> str:
    if _nan(ratio):
        return "–"
    cls, icon, meaning = STATUS[0] if ratio >= 1.0 else STATUS[1] if ratio > 0.90 else STATUS[2]
    return f'<span class="pill {cls}" title="{meaning} of target"><i aria-hidden="true">{icon}</i>{pct(ratio)}</span>'


def cell(text: str, title: str = "", cls: str = "") -> str:
    t = f' title="{html.escape(title)}"' if title else ""
    c = f' class="{cls}"' if cls else ""
    return f"<td{c}{t}>{text}</td>"


# ----------------------------------------------------------------------------- table
CSS = """
<style>
.rq-wrap{overflow-x:auto;border:1px solid #d5dee6;border-radius:10px;background:#fff}
.rq{border-collapse:separate;border-spacing:0;width:100%;font-size:14px;color:#1b2733;font-variant-numeric:tabular-nums}
.rq th,.rq td{padding:10px 12px;text-align:right;white-space:nowrap;border-bottom:1px solid #e3e9ee}
.rq th:first-child,.rq td:first-child{text-align:left;position:sticky;left:0;z-index:1;background:inherit}
.rq thead tr.g th{background:#24496b;color:#fff;font-weight:600;text-align:center;font-size:13px}
.rq thead tr.g th.act{background:#0d6b5c}
.rq thead tr.c th{background:#17324d;color:#fff;font-weight:600;font-size:13px;line-height:1.25;vertical-align:bottom}
.rq tbody tr{background:#fff}
.rq tbody td:first-child{font-weight:700}
.rq td.sep,.rq th.sep{border-left:1px solid #d5dee6}
.rq td.q{line-height:1.5}
.rq td.b{font-weight:700}
.rq tr.jdg{background:#e8f0f7}
.rq tr.jdg td{font-weight:700;color:#17324d}
.rq tr.ww{background:#0d6b5c}
.rq tr.ww td{color:#fff;font-weight:700;border-bottom:0}
.pill{display:inline-block;padding:2px 8px;border-radius:6px;font-weight:600;font-size:13px}
.pill i{font-style:normal;margin-right:4px;font-size:11px}
.pill.good{background:#dcf5df;color:#006c10}
.pill.warn{background:#fff0c9;color:#6a4700}
.pill.bad{background:#fde1e1;color:#a3191a}
.rq tr.ww .pill{box-shadow:0 0 0 1px rgba(255,255,255,.6)}
.rq tr.geo{background:#d9ece8}
.rq tr.geo td{font-weight:700;color:#0b4f44;border-bottom:2px solid #0d6b5c}
.rq-legend{display:flex;flex-wrap:wrap;gap:14px;font-size:13px;color:#5b6b78;margin:2px 0 10px}
.rq-legend .pill{margin-right:4px}
</style>
"""


def weight_note(v, r) -> str:
    w = v.weights
    parts = " + ".join(f"{lbl} {usd(r[col])} × {w[cat] * 100:.1f}%" for cat, lbl, col in
                       [("Commit", "Commit", "pipe_commit"), ("Best Case", "Best case", "pipe_best_case"),
                        ("Pipeline", "Pipeline", "pipe_pipeline")])
    return (f"{usd(r.pipe_weighted)} = {parts}. Rates: share of each category's start-of-quarter pipeline won in the "
            f"quarter, WW, last {data.WEIGHT_QUARTERS} complete quarters. Stage-probability weighting would give "
            f"{usd(r.pipe_weighted_stage)}.")


def build_table(v: data.QuarterView, show_pipeline: bool) -> str:
    fy, qn = v.fiscal_year, v.fiscal_quarter[-1]
    qs = [q[-2:] for q in v.prior_quarters]

    head_g = ['<th rowspan="1"></th>']
    head_c = ["<th>Region</th>"]
    if qs:
        head_g.append(f'<th class="act sep" colspan="{len(qs)}">FY{fy} actuals<br>% of target</th>')
        head_c += [f'<th class="{"sep" if i == 0 else ""}">{q}</th>' for i, q in enumerate(qs)]
    head_g.append(f'<th class="sep" colspan="5">FY{fy} projected performance</th>')
    head_c += ['<th class="sep">Projected<br>finish</th>', "<th>FY target</th>", "<th>FY<br>attainment</th>", "<th>FY gap</th>",
               "<th>Linearity<br>vs PY</th>"]
    head_g.append(f'<th class="sep" colspan="7">FY{fy} Q{qn} forecast and actuals</th>')
    head_c += [f'<th class="sep">Forecast<br>({v.call_label.lower()})</th>', "<th>Target</th>", "<th>Fcst vs<br>target</th>", "<th>Gap to<br>target</th>",
               "<th>Fcst YoY<br>growth</th>", "<th>Actuals<br>QTD</th>", "<th>Linearity<br>YoY</th>"]
    if show_pipeline:
        head_g.append(f'<th class="sep" colspan="2">Q{qn} open pipeline</th>')
        head_g.append('<th colspan="3">Open by forecast category</th>')
        head_c += ['<th class="sep">Total<br>pipeline</th>', "<th>Weighted<br>(conversion)</th>", "<th>Commit</th>", "<th>Best case</th>",
                   "<th>Pipeline</th>"]

    def judgement_row(amount: float, note: str) -> str:
        cells = [cell("Judgement")]
        if qs:
            cells.append(cell("", cls="sep"))
            cells += [cell("") for _ in qs[1:]]
        cells += [cell("", cls="sep")] + [cell("") for _ in range(4)]
        cells.append(cell(money(amount, signed=True), f"{usd(amount)} ({note})", "sep"))
        cells += [cell("") for _ in range(6)]
        if show_pipeline:
            cells += [cell("", cls="sep")] + [cell("") for _ in range(4)]
        return f'<tr class="jdg">{"".join(cells)}</tr>'

    by_region = v.by == "region"
    call = v.call_label.lower()
    body = []
    for _, r in v.rows.iterrows():
        is_global = r.hierarchy_level == "Global"
        is_geo_total = by_region and r.hierarchy_level == "Geo"
        if is_global:  # Judgement row sits just above the Global row
            body.append(judgement_row(v.judgement, f"Global {call} call minus the sum of Geo {call} calls"))
        elif is_geo_total:  # in the Region view, each Geo's judgement sits above its Geo row
            body.append(judgement_row(v.geo_judgement.get(r.geo, float("nan")),
                                      f"{r.geo} {call} call minus the sum of its Region {call} calls"))

        if is_global:
            name = "WW (Global)"
        elif is_geo_total:
            name = f"{html.escape(r.geo)} total"
        else:
            name = html.escape(r.region if by_region else r.node_name)
        cells = [cell(name)]
        for i, q in enumerate(v.prior_quarters):
            b, t = r[f"{q}_bookings"], r[f"{q}_target"]
            cells.append(cell(f"{money(b)}<br>{pill(b / t if t else float('nan'))}",
                              f"{q}: bookings {usd(b)} · target {usd(t)}", "q sep" if i == 0 else "q"))
        cells += [
            cell(money(r.projected_finish),
                 f"{usd(r.prior_bookings)} booked in Q1–Q3 + {usd(r.forecast)} Q4 {v.call_label.lower()} forecast", "b sep"),
            cell(money(r.fy_target), usd(r.fy_target)),
            cell(pill(r.fy_attainment)),
            cell(money(r.fy_gap, signed=True), usd(r.fy_gap)),
            cell(pct(r.fy_vs_py, signed=True),
                 f"Projected finish {usd(r.projected_finish)} (incl. Q4 {v.call_label.lower()}) vs "
                 f"FY{fy - 1} bookings {usd(r.py_fy_bookings)}"),
            cell(money(r.forecast), f"Commit {usd(r.commit_call)} · most likely {usd(r.submitted_call)} · "
                                    f"best case {usd(r.best_case_call)}", "sep"),
            cell(money(r.q_target), usd(r.q_target)),
            cell(pill(r.fcst_vs_target)),
            cell(money(r.gap_to_target, signed=True), usd(r.gap_to_target)),
            cell(pct(r.fcst_yoy, signed=True), f"Q4 last year final bookings {usd(r.py_quarter_bookings)}"),
            cell(money(r.actuals_qtd), usd(r.actuals_qtd)),
            cell(pct(r.linearity_yoy, signed=True), f"Same point last year {usd(r.py_qtd_bookings)}"),
        ]
        if show_pipeline:
            cells += [
                cell(money(r.pipe_total), f"{usd(r.pipe_total)} across {int(r.pipe_count)} open deals", "b sep"),
                cell(money(r.pipe_weighted), weight_note(v, r)),
                cell(money(r.pipe_commit), usd(r.pipe_commit)),
                cell(money(r.pipe_best_case), usd(r.pipe_best_case)),
                cell(money(r.pipe_pipeline), usd(r.pipe_pipeline)),
            ]
        body.append(f'<tr class="{"ww" if is_global else "geo" if is_geo_total else ""}">{"".join(cells)}</tr>')

    return (f'{CSS}<div class="rq-wrap"><table class="rq"><thead><tr class="g">{"".join(head_g)}</tr>'
            f'<tr class="c">{"".join(head_c)}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')


def legend() -> str:
    items = "".join(
        f'<span><span class="pill {c}"><i aria-hidden="true">{icon}</i></span>{m}</span>'
        for c, icon, m in STATUS)
    return f'{CSS}<div class="rq-legend"><span>Target attainment</span>{items}</div>'


def export_frame(v: data.QuarterView) -> pd.DataFrame:
    r = v.rows.copy()
    keep = ["region"] + [c for q in v.prior_quarters for c in (f"{q}_bookings", f"{q}_target")] + [
        "projected_finish", "fy_target", "fy_attainment", "fy_gap", "py_fy_bookings", "fy_vs_py", "forecast", "q_target", "fcst_vs_target",
        "gap_to_target", "fcst_yoy", "actuals_qtd", "linearity_yoy", "pipe_total", "pipe_weighted", "pipe_weighted_stage", "pipe_commit",
        "pipe_best_case", "pipe_pipeline", "pipe_count"]
    if v.by == "region":
        r["region"] = r.region.where(r.hierarchy_level == "Region", r.geo + " total")
        parts = []
        for geo, grp in r.groupby("geo", sort=False):
            parts += [grp[grp.hierarchy_level == "Region"][keep],
                      pd.DataFrame([{"region": f"{geo} judgement", "forecast": v.geo_judgement.get(geo)}]),
                      grp[grp.hierarchy_level == "Geo"][keep]]
            parts[-3:] = [p.assign(geo=geo) for p in parts[-3:]]
        out = pd.concat(parts, ignore_index=True)
        out.insert(0, "geo", out.pop("geo"))
    else:
        r["region"] = r.node_name.where(r.hierarchy_level != "Global", "WW (Global)")
        out = r[keep]
        jdg = pd.DataFrame([{"region": "Judgement", "forecast": v.judgement}])
        out = pd.concat([out.iloc[:-1], jdg, out.iloc[-1:]], ignore_index=True)
    out.insert(1, "as_of", v.as_of.date().isoformat())
    out.insert(2, "forecast_call", v.call_label)
    return out


# ----------------------------------------------------------------------------- next quarter
def coverage(v) -> str:
    return "–" if _nan(v) else f"{v:.1f}x"


def _next_columns(v: data.NextQuarterView):
    """(group, header, render(row) -> cell html) for the next-quarter table; a group's first column gets a divider."""
    fy, qn = v.fiscal_year, v.fiscal_quarter[-1]
    py_label = v.py_quarter.replace("-", " ")
    call = v.call_label.lower()
    conv_span = f"{v.conv_quarters[0].replace('-', ' ')} – {v.conv_quarters[-1].replace('-', ' ')}" \
        if v.conv_quarters else "last four quarters"
    g_fc, g_calls = f"FY{fy} Q{qn} forecast", "Calls vs target"
    g_pipe, g_req = f"Q{qn} open pipeline", "Pipeline needed at historical conversion"
    g_cat = "Open by forecast category"
    return [
        (g_fc, f"Forecast<br>({call})", lambda r: cell(
            money(r.forecast), f"Commit {usd(r.commit_call)} · most likely {usd(r.submitted_call)} · "
                               f"best case {usd(r.best_case_call)} · model {usd(r.model_call)}", "b")),
        (g_fc, "Target", lambda r: cell(money(r.q_target), usd(r.q_target))),
        (g_fc, "Fcst vs<br>target", lambda r: cell(pill(r.fcst_vs_target))),
        (g_fc, "Gap to<br>target", lambda r: cell(money(r.gap_to_target, signed=True), usd(r.gap_to_target))),
        (g_fc, "Fcst YoY<br>growth", lambda r: cell(pct(r.fcst_yoy, signed=True),
                                                    f"{py_label} final bookings {usd(r.py_quarter_bookings)}")),
        (g_calls, "Commit<br>vs target", lambda r: cell(pill(r.commit_vs_target),
                                                        f"Commit call {usd(r.commit_call)} ÷ target {usd(r.q_target)}")),
        (g_calls, "Most likely<br>vs target", lambda r: cell(
            pill(r.ml_vs_target), f"Most likely call {usd(r.submitted_call)} ÷ target {usd(r.q_target)}")),
        (g_pipe, "Total<br>pipeline", lambda r: cell(money(r.pipe_total),
                                                    f"{usd(r.pipe_total)} across {int(r.pipe_count)} open deals", "b")),
        (g_pipe, "Weighted<br>(conversion)", lambda r: cell(money(r.pipe_weighted), weight_note(v, r))),
        (g_pipe, "Weighted<br>vs target", lambda r: cell(
            pill(r.weighted_vs_target), f"What today's deals are worth at historical category win rates "
                                        f"({usd(r.pipe_weighted)}) ÷ target. {pct(r.weighted_vs_call)} of the "
                                        f"{call} call.")),
        (g_pipe, "Coverage", lambda r: cell(coverage(r.coverage), f"Total open pipeline ÷ Q{qn} target")),
        (g_pipe, "Pipeline<br>YoY", lambda r: cell(pct(r.pipe_yoy, signed=True),
                                                  f"{py_label} pipeline on {v.py_pipe_date:%d %b %Y}: "
                                                  f"{usd(r.py_pipe_total)}")),
        (g_req, "Hist.<br>conversion", lambda r: cell(
            pct(r.avg_conv), f"Bookings ÷ pipeline at the start of the quarter, average of {conv_span}. "
                             f"Needs {1 / r.avg_conv:.1f}x cover.")),
        (g_req, "Needed for<br>target", lambda r: cell(money(r.req_target),
                                                      f"Target {usd(r.q_target)} ÷ {pct(r.avg_conv)}")),
        (g_req, "Pipeline vs<br>needed", lambda r: cell(
            pill(r.pipe_vs_req), f"Open pipeline {usd(r.pipe_total)} ÷ {usd(r.req_target)} needed for target. "
                                 f"At historical conversion it supports about {usd(r.supported)} of bookings.")),
        (g_req, "Short for<br>target", lambda r: cell(money(r.short_target) if r.short_target > 0 else "–",
                                                     f"Pipeline to add to cover the target: {usd(r.short_target)}")),
        (g_req, f"Needed for<br>{call} call", lambda r: cell(money(r.req_call),
                                                            f"{v.call_label} call {usd(r.forecast)} ÷ {pct(r.avg_conv)}")),
        (g_req, f"Short for<br>{call} call", lambda r: cell(
            money(r.short_call) if r.short_call > 0 else "–",
            f"Pipeline to add to back the {call} call: {usd(r.short_call)} "
            f"(today's pipeline is {pct(r.pipe_vs_req_call)} of what the call needs)", "b")),
        (g_cat, "Commit", lambda r: cell(money(r.pipe_commit), usd(r.pipe_commit))),
        (g_cat, "Best case", lambda r: cell(money(r.pipe_best_case), usd(r.pipe_best_case))),
        (g_cat, "Pipeline", lambda r: cell(money(r.pipe_pipeline), usd(r.pipe_pipeline))),
    ]


def build_next_table(v: data.NextQuarterView) -> str:
    cols = _next_columns(v)
    first = {i for i, c in enumerate(cols) if i == 0 or cols[i - 1][0] != c[0]}
    head_g, head_c = ["<th></th>"], ["<th>Region</th>"]
    for i in sorted(first):
        span = next((j for j in sorted(first) if j > i), len(cols)) - i
        cls = ' class="sep act"' if cols[i][0].startswith("Pipeline needed") else ' class="sep"'
        head_g.append(f'<th{cls} colspan="{span}">{cols[i][0]}</th>')
    head_c += [f'<th{" class=\"sep\"" if i in first else ""}>{h}</th>' for i, (_, h, _) in enumerate(cols)]

    def with_sep(html_cell: str, i: int) -> str:
        if i not in first:
            return html_cell
        if ' class="' in html_cell[:30]:
            return html_cell.replace(' class="', ' class="sep ', 1)
        return html_cell.replace("<td", '<td class="sep"', 1)

    def judgement_row(amount: float, note: str) -> str:
        cells = [cell("Judgement")]
        for i in range(len(cols)):
            c = cell(money(amount, signed=True), f"{usd(amount)} ({note})") if i == 0 else cell("")
            cells.append(with_sep(c, i))
        return f'<tr class="jdg">{"".join(cells)}</tr>'

    by_region = v.by == "region"
    call = v.call_label.lower()
    body = []
    for _, r in v.rows.iterrows():
        is_global = r.hierarchy_level == "Global"
        is_geo_total = by_region and r.hierarchy_level == "Geo"
        if is_global:
            body.append(judgement_row(v.judgement, f"Global {call} call minus the sum of Geo {call} calls"))
        elif is_geo_total:
            body.append(judgement_row(v.geo_judgement.get(r.geo, float("nan")),
                                      f"{r.geo} {call} call minus the sum of its Region {call} calls"))
        name = ("WW (Global)" if is_global else f"{html.escape(r.geo)} total" if is_geo_total
                else html.escape(r.region if by_region else r.node_name))
        cells = [cell(name)] + [with_sep(fn(r), i) for i, (_, _, fn) in enumerate(cols)]
        body.append(f'<tr class="{"ww" if is_global else "geo" if is_geo_total else ""}">{"".join(cells)}</tr>')
    return (f'{CSS}<div class="rq-wrap"><table class="rq"><thead><tr class="g">{"".join(head_g)}</tr>'
            f'<tr class="c">{"".join(head_c)}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')


CALLOUT_CSS = """
<style>
.rq-call{border:1px solid #f0d48a;border-left:6px solid #c98a00;background:#fffaf0;border-radius:10px;
  padding:14px 18px 6px;margin:6px 0 14px;color:#1b2733;font-size:14.5px;line-height:1.5}
.rq-call h4{margin:0 0 8px;font-size:16px;color:#1b2733}
.rq-call h4 i{font-style:normal;display:inline-block;width:20px;height:20px;line-height:20px;text-align:center;
  border-radius:50%;background:#c98a00;color:#fff;font-size:13px;margin-right:8px}
.rq-call ol{margin:0 0 8px 0;padding-left:20px}
.rq-call li{margin:0 0 7px}
.rq-call b{color:#0b2a45}
.rq-call .neg{color:#a3191a;font-weight:700}
.rq-call .note{color:#5b6b78;font-size:13px;margin:4px 0 8px}
</style>
"""


def _names(df: pd.DataFrame, col: str, fmt) -> str:
    items = [f"{html.escape(r.region)} {fmt(r[col])}" for _, r in df.iterrows()]
    return ", ".join(items[:-1]) + (" and " if len(items) > 1 else "") + items[-1] if items else ""


def next_callout(nv: data.NextQuarterView, nr: data.NextQuarterView) -> str:
    """Key observations for the next quarter, computed from the WW (nv) and Region (nr) views."""
    g = nv.rows[nv.rows.hierarchy_level == "Global"].iloc[0]
    reg = nr.rows[nr.rows.hierarchy_level == "Region"]
    call, Call = nv.call_label.lower(), nv.call_label
    items = []

    # 1. The call against what the pipeline supports
    beyond = g.forecast - g.supported
    if beyond > 0:
        items.append(
            f"<b>The {call} call is ahead of the pipeline.</b> WW calls {money(g.forecast)} "
            f"({pct(g.fcst_vs_target)} of the {money(g.q_target)} target). At the historical conversion rate of "
            f"{pct(g.avg_conv)}, today's {money(g.pipe_total)} of pipeline supports only about "
            f"<b>{money(g.supported)}</b>: <span class='neg'>{money(beyond)} below the call</span>. The deals already "
            f"in the pipeline, at historical win rates by forecast category, are worth {money(g.pipe_weighted)} "
            f"(<b>{pct(g.weighted_vs_target)} of target</b>), so {money(g.forecast - g.pipe_weighted)} of the call "
            f"depends on deals that do not exist yet or on beating historical win rates.")
    else:
        items.append(f"<b>The {call} call is within what the pipeline supports</b>: {money(g.forecast)} called against "
                     f"about {money(g.supported)} supported at the historical conversion rate of {pct(g.avg_conv)}.")

    # 2. Regions short of pipeline even for target
    short_t = reg[reg.pipe_vs_req < 1].sort_values("short_target", ascending=False)
    if len(short_t):
        items.append(
            f"<b>{len(short_t)} of {len(reg)} Regions do not have enough pipeline even for target</b> at their own "
            f"historical conversion: {_names(short_t, 'pipe_vs_req', lambda x: f'({pct(x)} of needed)')}. Together "
            f"they are <span class='neg'>{money(short_t.short_target.sum())} short</span> before any stretch to "
            f"the {call} call.")
    below = reg[reg.forecast < reg.q_target]
    if len(below) and nv.call != "commit":   # with Commit selected, the Commit line below says the same
        items.append(f"<b>Called below target:</b> {_names(below, 'fcst_vs_target', lambda x: f'({pct(x)})')}.")

    # 3. Pipeline to create to back the call
    need = reg[reg.short_call > 0].sort_values("short_call", ascending=False)
    if len(need):
        top = need.head(4)
        items.append(
            f"<b>To back the {call} call, Q1 needs {money(g.short_call)} more pipeline WW</b> "
            f"({pct(g.pipe_vs_req_call)} of the {money(g.req_call)} needed today), or "
            f"<b>{money(need.short_call.sum())}</b> adding up the Regions that are short, because a surplus in one "
            f"Region does not cover another. Largest gaps: "
            f"{_names(top, 'short_call', lambda x: money(x))}.")

    # 4. Commit
    weak_commit = reg[reg.commit_vs_target < 0.75].sort_values("commit_vs_target")
    items.append(
        f"<b>Commit covers only {pct(g.commit_vs_target)} of target</b> ({money(g.commit_call)})"
        + (f"; lowest: {_names(weak_commit.head(4), 'commit_vs_target', lambda x: f'({pct(x)})')}." if len(weak_commit)
           else "."))

    note = ""
    if not _nan(nv.build_share) and nv.build_share < 1 and beyond > 0:
        growth = g.pipe_total * (1 / nv.build_share - 1)
        note = (f"<div class='note'>Historically, a quarter's pipeline grows about {pct(1 / nv.build_share - 1)} "
                f"between this point and its first day: about {money(growth)} for WW, which closes only part of the "
                f"{money(g.short_call)} gap. The rest has to be created early in Q1 and closed in the same quarter. "
                f"Historical conversion: {nv.conv_quarters[0].replace('-', ' ')} – "
                f"{nv.conv_quarters[-1].replace('-', ' ')}, each node's own rate.</div>")
    title = (f"Key observations: Q1 pipeline is not where the {call} call needs it" if beyond > 0
             else "Key observations")
    lis = "".join(f"<li>{i}</li>" for i in items)
    return f'{CALLOUT_CSS}<div class="rq-call"><h4><i aria-hidden="true">!</i>{title}</h4><ol>{lis}</ol>{note}</div>'


NEXT_EXPORT = ["forecast", "commit_call", "submitted_call", "best_case_call", "model_call", "q_target",
               "fcst_vs_target", "gap_to_target", "commit_vs_target", "ml_vs_target", "py_quarter_bookings", "fcst_yoy",
               "pipe_total", "pipe_weighted", "pipe_weighted_stage", "weighted_vs_target", "coverage", "py_pipe_total",
               "pipe_yoy", "avg_conv", "req_target", "pipe_vs_req", "short_target", "req_call", "pipe_vs_req_call",
               "short_call", "supported", "pipe_commit", "pipe_best_case", "pipe_pipeline", "pipe_count"]


def export_next(v: data.NextQuarterView) -> pd.DataFrame:
    r = v.rows.copy()
    keep = ["region"] + NEXT_EXPORT
    if v.by == "region":
        r["region"] = r.region.where(r.hierarchy_level == "Region", r.geo + " total")
        parts = []
        for geo, grp in r.groupby("geo", sort=False):
            parts += [grp[grp.hierarchy_level == "Region"][keep].assign(geo=geo),
                      pd.DataFrame([{"region": f"{geo} judgement", "forecast": v.geo_judgement.get(geo), "geo": geo}]),
                      grp[grp.hierarchy_level == "Geo"][keep].assign(geo=geo)]
        out = pd.concat(parts, ignore_index=True)
        out.insert(0, "geo", out.pop("geo"))
    else:
        r["region"] = r.node_name.where(r.hierarchy_level != "Global", "WW (Global)")
        out = r[keep]
        jdg = pd.DataFrame([{"region": "Judgement", "forecast": v.judgement}])
        out = pd.concat([out.iloc[:-1], jdg, out.iloc[-1:]], ignore_index=True)
    out.insert(1, "as_of", v.as_of.date().isoformat())
    out.insert(2, "forecast_call", v.call_label)
    return out


# ----------------------------------------------------------------------------- pipeline conversion
def build_conversion_table(cv: data.ConversionView) -> str:
    cats = data.CONV_CATEGORIES
    head_g = ["<th></th>",
              '<th class="sep" colspan="4">Pipeline entering the quarter</th>',
              '<th class="sep" colspan="3">Closed won in the quarter</th>',
              '<th class="sep act" colspan="5">Conversion of entering pipeline</th>',
              '<th class="sep" colspan="3">Where the entering pipeline went</th>']
    cat_heads = [f"<th>{lbl}<br><span style='font-weight:400'>{term.lower()}</span></th>" if lbl != term
                 else f"<th>{lbl}</th>" for _, lbl, term in cats]
    head_c = (["<th>Quarter</th>", '<th class="sep">Total</th>'] + cat_heads +
              ['<th class="sep">Bookings</th>', "<th>From entering<br>pipeline</th>", "<th>From new &amp;<br>pulled-in</th>",
               '<th class="sep">Total<br>conversion</th>', "<th>Entering<br>pipeline won</th>"] + cat_heads +
              ['<th class="sep">Won</th>', "<th>Lost</th>", "<th>Slipped</th>"])
    body = []
    for _, r in cv.table.iterrows():
        qlabel = html.escape(r.quarter.replace("-", " "))
        qtitle = "" if r.is_total else f"Start-of-quarter snapshot: {r.start_snapshot:%d %b %Y}"
        cells = [cell(qlabel, qtitle),
                 cell(money(r.start_total), f"{usd(r.start_total)} across {r.start_deals} open deals", "b sep")]
        for cat, lbl, _ in cats:
            k = cat.lower().replace(" ", "_")
            cells.append(cell(money(r[f"start_{k}"]), f"{usd(r[f'start_{k}'])} across {r[f'deals_{k}']} deals"))
        cells += [
            cell(money(r.bookings), f"{usd(r.bookings)} from {r.won_deals} won deals", "b sep"),
            cell(money(r.cohort_won_booked),
                 f"{r.cohort_won_deals} deals that were in the entering pipeline, at their booked ACV"),
            cell(money(r.other_bookings), "Deals created during the quarter, or pulled in from a later close date"),
            cell(pct(r.total_conversion), "Bookings ÷ pipeline entering the quarter", "b sep"),
            cell(pct(r.cohort_conversion), "Entering-pipeline ACV that closed won in the quarter"),
        ]
        for cat, lbl, _ in cats:
            k = cat.lower().replace(" ", "_")
            n_deals, n_won = r[f"deals_{k}"], r[f"won_deals_{k}"]
            by_count = f"{n_won / n_deals * 100:.1f}%" if n_deals else "–"
            cells.append(cell(pct(r[f"conv_{k}"]), f"By ACV. By deal count: {n_won} of {n_deals} won ({by_count})"))
        cells += [
            cell(pct(r.won_pct), "Share of entering-pipeline ACV won in the quarter", "sep"),
            cell(pct(r.lost_pct), "Share lost in the quarter"),
            cell(pct(r.slipped_pct), "Share still open at quarter end or closed in a later quarter"),
        ]
        body.append(f'<tr class="{"ww" if r.is_total else ""}">{"".join(cells)}</tr>')
    return (f'{CSS}<div class="rq-wrap"><table class="rq"><thead><tr class="g">{"".join(head_g)}</tr>'
            f'<tr class="c">{"".join(head_c)}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')


# ----------------------------------------------------------------------------- data
@st.cache_data(show_spinner=False)
def load_conversion(node_key: str, version: tuple) -> data.ConversionView:
    with data.connect() as con:
        return data.load_conversion(con, node_key, 4)


@st.cache_data(show_spinner=False)
def conversion_nodes(version: tuple) -> list[tuple[str, str]]:
    with data.connect() as con:
        return data.conversion_nodes(con)


@st.cache_data(show_spinner=False)
def load(quarter: str, as_of: str, call: str, version: tuple, by: str = "geo") -> data.QuarterView:
    with data.connect() as con:   # version busts the cache
        return data.load_quarter_view(con, quarter, pd.Timestamp(as_of), call, by)


@st.cache_data(show_spinner=False)
def load_next(quarter: str, as_of: str, call: str, version: tuple, by: str = "geo") -> data.NextQuarterView:
    with data.connect() as con:
        return data.load_next_quarter_view(con, quarter, pd.Timestamp(as_of), call, by)


@st.cache_data(show_spinner=False)
def options(quarter: str, version: tuple) -> tuple[list[str], str]:
    with data.connect() as con:
        return [d.date().isoformat() for d in data.submission_dates(con, quarter)], data.data_as_of(con)


# ----------------------------------------------------------------------------- page
NEXT_QUARTER = "2027-Q1"

try:
    # Cache version: changes when the model is rebuilt OR when the data-access code changes,
    # so a cached result is never served with an out-of-date set of columns.
    mtime = (data.DB_PATH.stat().st_mtime, Path(data.__file__).stat().st_mtime)
    dates, data_as_of = options(QUARTER, mtime)
except FileNotFoundError as e:
    st.error(str(e))
    st.stop()

st.title("Revenue performance")
c1, _ = st.columns([2, 8], vertical_alignment="bottom")
as_of = c1.selectbox("Forecast as of", dates, index=len(dates) - 1,
                     format_func=lambda d: pd.Timestamp(d).strftime("%d %b %Y"), key="as_of")

# Default call per tab. Historically (complete quarters, WW): next-quarter commit ran ~40% under final bookings,
# most likely ~2% under; so the next-quarter view defaults to Most likely. Q4 keeps Commit (user decision).
Q4_DEFAULT_CALL = "commit"
Q1_DEFAULT_CALL = "submitted"


def call_picker(key: str, default: str) -> str:
    return st.radio("Forecast call", list(data.CALLS), index=list(data.CALLS).index(default),
                    format_func=lambda k: data.CALLS[k][1], horizontal=True, key=key,
                    help="Which sales call drives this tab's forecast, gaps and judgement.")


tab_q4, tab_q1, tab_conv = st.tabs(["FY2026 Q4 · current quarter", "FY2027 Q1 · next quarter",
                                    "Pipeline conversion"])

# ============================================================================ Pipeline conversion tab
with tab_conv:
    nodes = conversion_nodes(mtime)
    node_key = st.selectbox("Region", [k for k, _ in nodes], format_func=dict(nodes).get, key="conv_node",
                            width=240)
    cv = load_conversion(node_key, mtime)
    tot = cv.table[cv.table.is_total].iloc[0]
    quarters = cv.table[~cv.table.is_total]
    span = f"{quarters.quarter.iloc[0].replace('-', ' ')} – {quarters.quarter.iloc[-1].replace('-', ' ')}"
    st.caption(f"How much of the pipeline entering each quarter turned into closed-won bookings. {cv.node_name}, "
               f"last four complete quarters ({span}). FY2026 Q4 is excluded until it closes.")
    k = st.columns(4)
    k[0].metric("Total conversion", pct(tot.total_conversion), border=True,
                help="Bookings ÷ pipeline entering the quarter, pooled over the four quarters")
    for i, (cat, lbl, term) in enumerate(data.CONV_CATEGORIES, start=1):
        key_ = cat.lower().replace(" ", "_")
        title = f"{lbl} conversion" if lbl == term else f"{lbl} ({term.lower()}) conversion"
        k[i].metric(title, pct(tot[f"conv_{key_}"]), border=True,
                    help=f"Share of {lbl} pipeline ACV entering the quarter that closed won in the quarter")
    st.html(build_conversion_table(cv))
    share_new = tot.other_bookings / tot.bookings if tot.bookings else float("nan")
    st.caption(f"Total conversion is higher than entering-pipeline conversion because {pct(share_new)} of bookings "
               "came from deals created during the quarter or pulled in from a later close date. Hover over any "
               "value for deal counts.")
    out = cv.table.drop(columns=["is_total"]).assign(region=cv.node_name)
    st.download_button("Download pipeline conversion", out.to_csv(index=False).encode("utf-8"),
                       file_name=f"reviq_pipeline_conversion_{cv.node_name.split()[0].lower()}.csv",
                       mime="text/csv", key="dl_conv")
    with st.expander("How to read pipeline conversion"):
        st.markdown("""
- **Pipeline entering the quarter** is the ACV of open deals with a close date in the quarter, in the **last
  snapshot on or before the quarter's first day** (hover over a quarter for the date). Using a snapshot inside the
  quarter would miss deals that closed in its first days.
- **Total conversion** = all closed-won bookings in the quarter ÷ pipeline entering the quarter. It includes deals
  that were not in the entering pipeline, so it can overstate how well that pipeline converted.
- **Entering pipeline won** follows the entering deals themselves: the share of their ACV that closed won in the
  quarter. Won + Lost + Slipped = 100% of the entering pipeline.
- **Commit / Best case / Pipeline conversion** is the same measure for each forecast category, as set on the deal
  at the start of the quarter: the ACV of those deals that closed won in the quarter ÷ their ACV entering the
  quarter. The rest was lost or slipped. Commit is mostly
  Negotiation and Contracting; Best case mostly Solution Evaluation and Proposal; Pipeline is Prospecting to
  Discovery.
- Conversion uses each deal's ACV at the start of the quarter, so a deal whose value grew before closing never
  pushes the rate above 100%. *From entering pipeline* in the bookings group shows the booked ACV.
- **Slipped** deals were still open at quarter end, or closed in a later quarter.
- Bookings are closed-won ACV including renewals, dated by actual close date.
""")

# ============================================================================ FY2027 Q1 tab
with tab_q1:
    call_q1 = call_picker("call_q1", Q1_DEFAULT_CALL)
    nv = load_next(NEXT_QUARTER, as_of, call_q1, mtime)
    ng = nv.rows[nv.rows.hierarchy_level == "Global"].iloc[0]
    st.caption(f"Forecast and pipeline only: Q1 starts on 1 Jan 2027, so there are no bookings yet. "
               f"{nv.call_label} call from the next-quarter forecast submitted on {nv.as_of:%d %b %Y}.")
    nr = load_next(NEXT_QUARTER, as_of, call_q1, mtime, "region")
    k = st.columns(6)
    k[0].metric("Q1 target", money(ng.q_target), border=True)
    k[1].metric(f"Q1 forecast ({nv.call_label.lower()})", money(ng.forecast), border=True,
                delta=f"{pct(ng.fcst_vs_target)} of target", delta_color="off",
                help=f"Global (CRO) {nv.call_label.lower()} call for FY2027 Q1")
    k[2].metric("Commit vs target", pct(ng.commit_vs_target), border=True,
                delta=f"Commit call {money(ng.commit_call)}", delta_color="off")
    k[3].metric("Weighted vs target", pct(ng.weighted_vs_target), border=True,
                delta=f"Existing deals worth {money(ng.pipe_weighted)}", delta_color="off",
                help="Open Q1 pipeline valued at historical win rates by forecast category")
    k[4].metric("Pipeline vs needed for target", pct(ng.pipe_vs_req), border=True,
                delta=f"{money(ng.pipe_total)} of {money(ng.req_target)} needed", delta_color="off",
                help=f"Target ÷ historical conversion ({pct(ng.avg_conv)}) = pipeline needed")
    k[5].metric(f"Pipeline to add for the {nv.call_label.lower()} call", money(ng.short_call), border=True,
                delta=f"{money(nr.rows[nr.rows.hierarchy_level == 'Region'].short_call.sum())} adding up Regions",
                delta_color="off",
                help=f"{nv.call_label} call ÷ historical conversion − open pipeline. Adding up Regions is larger "
                     f"because one Region's surplus cannot cover another's gap.")
    st.html(next_callout(nv, nr))
    if nv.call == "commit":
        st.info(f"Next-quarter commit calls are conservative: the WW commit is {money(ng.commit_call)} against a most "
                f"likely call of {money(ng.submitted_call)}. In completed quarters, the WW next-quarter commit came in "
                f"about 40% below final bookings, and most likely about 2% below.", icon="ℹ️")
    st.html(legend())
    st.caption(f"Judgement = Global {nv.call_label.lower()} forecast minus the three Geo VP "
               f"{nv.call_label.lower()} forecasts. Hover over any amount for exact USD.")
    st.html(build_next_table(nv))
    st.caption("A positive gap is above target. A negative gap is below target. Geo forecasts are the Regional VP "
               "calls; Global is the CRO call.")
    st.download_button("Download FY2027 Q1", export_next(nv).to_csv(index=False).encode("utf-8"),
                       file_name=f"reviq_fy2027_q1_{nv.call}_{nv.as_of:%Y%m%d}.csv", mime="text/csv", key="dl_q1")

    st.subheader("FY2027 Q1 by Region")
    st.caption(f"Same measures for each Region, grouped by Geo. Region forecasts are each Region's own "
               f"{nr.call_label.lower()} call; Judgement = Geo call minus the sum of its Region calls. Pipeline needed "
               f"uses each Region's own historical conversion, so a surplus in one Region does not cover another.")
    st.html(build_next_table(nr))
    st.download_button("Download FY2027 Q1 by Region", export_next(nr).to_csv(index=False).encode("utf-8"),
                       file_name=f"reviq_fy2027_q1_regions_{nr.call}_{nr.as_of:%Y%m%d}.csv", mime="text/csv",
                       key="dl_q1_regions")
    with st.expander("How to read FY2027 Q1"):
        st.markdown(f"""
- **Forecast** is each row's own next-quarter call (Regional VP for a Geo, CRO for WW), as submitted on the
  selected date. This tab's **Forecast call** selector picks Commit, Most likely (default) or Best case. Most likely
  is the default here because next-quarter commit calls have historically come in about 40% below final bookings
  (WW, completed quarters), against about 2% for most likely. Hover to see all three
  and the model forecast.
- **Fcst YoY growth** compares the forecast with final {nv.py_quarter.replace('-', ' ')} bookings.
- **Total pipeline** is ACV of open deals with a Q1 2027 close date in the selected snapshot. **Weighted** applies
  each forecast category's conversion rate (see below). Pipeline keeps building as new deals are created during the quarter.
- **Weighted** = Commit × {nv.weights['Commit']:.1%} + Best case × {nv.weights['Best Case']:.1%} + Pipeline ×
  {nv.weights['Pipeline']:.1%}: the share of each category's start-of-quarter pipeline that closed won in the
  quarter (WW, last {data.WEIGHT_QUARTERS} complete quarters). It replaces stage probabilities, which overstated
  late-stage deals (Contracting is 90% by stage but about 52% won). Hover for the stage-based figure.
- **Coverage** = total open pipeline ÷ Q1 target. With no bookings yet, the whole target is still to be won.
- **Calls vs target** shows each row's Commit and Most likely calls against target, whichever call drives the table.
- **Pipeline needed at historical conversion** uses each row's own overall conversion (bookings ÷ pipeline at the
  start of the quarter, average of the last four complete quarters; the same rate as the Pipeline cover page).
  *Needed for target* = target ÷ conversion; *Pipeline vs needed* = open pipeline ÷ that; *Short for target* is the
  gap. *Needed for … call* and *Short for … call* do the same for the selected call: the pipeline to add if the
  call is to be backed by pipeline at historical conversion rates. Overall conversion already allows for deals
  created during the quarter. **Weighted** answers a different question: what the deals already in the pipeline
  are worth.
- In the **Region** table, shortfalls are per Region: a surplus in one Region does not cover another's gap, so the
  Regions' shortfalls add up to more than the WW shortfall.
- **Pipeline YoY** compares the open pipeline with the {nv.py_quarter.replace('-', ' ')} pipeline at the same
  point last year (snapshot of {nv.py_pipe_date:%d %b %Y}).
- Commit, Best case and Pipeline are the opportunities' forecast categories, set on each deal.
- Colour bands: ✓ at or above 100% of target, ! above 90% and below 100%, ✕ 90% or below.
""")

# ============================================================================ FY2026 Q4 tab
with tab_q4:
    call_q4 = call_picker("call_q4", Q4_DEFAULT_CALL)
    v = load(QUARTER, as_of, call_q4, mtime)
    glob = v.rows[v.rows.hierarchy_level == "Global"].iloc[0]
    status_note = ("Q4 is provisional: data ends " + pd.Timestamp(data_as_of).strftime("%d %b %Y") + "."
                   if v.quarter_status.startswith("In Progress") else "")
    st.caption(f"ACV gross bookings in USD, including renewals. {v.call_label} call from the forecast submission of "
               f"{v.as_of:%d %b %Y}. {status_note}")
    show_pipe = st.toggle("Show Q4 open pipeline", value=True, key="show_pipe")

    k = st.columns(4)
    k[0].metric("Projected finish", money(glob.projected_finish), border=True,
                help=f"Q1–Q3 bookings plus the Global Q4 {v.call_label.lower()} call")
    k[1].metric("FY target", money(glob.fy_target), border=True)
    k[2].metric("FY attainment", pct(glob.fy_attainment, digits=2), border=True)
    k[3].metric("FY gap", money(glob.fy_gap, signed=True), border=True,
                help="Projected finish minus FY target. Positive means above target.")

    st.caption("Q1–Q3 show closed-won bookings and attainment. Hover over a quarter value for its target.")
    st.html(legend())
    st.caption(f"Judgement = Global {v.call_label.lower()} forecast minus the three Geo VP {v.call_label.lower()} "
               "forecasts. Hover over the amount for exact USD.")

    st.html(build_table(v, show_pipe))
    st.caption("A positive gap is above target. A negative gap is below target. Geo forecasts are the Regional VP "
               "calls; Global is the CRO call.")

    st.download_button("Download FY2026 Q4", export_frame(v).to_csv(index=False).encode("utf-8"),
                       file_name=f"reviq_fy2026_q4_{v.call}_{v.as_of:%Y%m%d}.csv", mime="text/csv")

    # ---------------------------------------------------------------- the same view, by Region within each Geo
    st.subheader("Projected finish by Region")
    vr = load(QUARTER, as_of, call_q4, mtime, "region")
    st.caption(f"Same measures for each Region, grouped by Geo. Region forecasts are each Region's own "
               f"{vr.call_label.lower()} call; the Geo total row is the Geo VP's call, and Judgement = Geo call minus "
               f"the sum of its Region calls, so Regions + Judgement = Geo total.")
    st.html(build_table(vr, show_pipe))
    st.download_button("Download FY2026 Q4 by Region", export_frame(vr).to_csv(index=False).encode("utf-8"),
                       file_name=f"reviq_fy2026_q4_regions_{vr.call}_{vr.as_of:%Y%m%d}.csv", mime="text/csv",
                       key="dl_q4_regions")

    with st.expander("How to read FY2026 Q4"):
        st.markdown(textwrap.dedent(f"""
    - **Bookings** are closed-won ACV (gross bookings, including renewals), dated by the actual close date. Only deals
      visible in the selected snapshot are counted. This is not revenue or net ARR.
    - **Q1–Q3 %** is bookings divided by that quarter's target.
    - **Forecast call** (this tab's selector; default **Commit**): every submission has three calls per manager.
      *Commit* is the high-confidence call, *Most likely* is the main submitted call, *Best case* is the upside.
      Commit ≤ most likely ≤ best case on every row. The chosen call drives Forecast, Projected finish, FY attainment,
      FY gap, Fcst vs target, Gap to target, Fcst YoY growth and Judgement.
    - **Projected finish** = Q1–Q3 bookings + the chosen Q4 call. **FY attainment** and **FY gap** compare it with the
      sum of the four 2026 quarterly targets. **Linearity vs PY** compares the projected finish (so it includes the
      chosen Q4 call) with FY2025 full-year bookings.
    - **Forecast** is each row's own call: the Regional VP call for a Geo, the CRO call for WW. Calls are never
      added up across rows, so the three Geos plus the **Judgement** row equal WW.
    - **Fcst YoY growth** compares the Q4 forecast with final Q4 2025 bookings.
    - **Actuals QTD** is Q4 bookings to the snapshot date. **Linearity YoY** compares it with Q4 2025 bookings at the same
      day of the quarter.
    - **Open pipeline** is ACV of open deals with a Q4 close date in the selected snapshot. **Weighted** applies each
      forecast category's conversion rate (see below). Commit, Best case and Pipeline are the opportunities' forecast categories.
    - **Weighted** = Commit × {v.weights['Commit']:.1%} + Best case × {v.weights['Best Case']:.1%} + Pipeline ×
      {v.weights['Pipeline']:.1%}: the share of each category's start-of-quarter pipeline that closed won in the
      quarter (WW, last {data.WEIGHT_QUARTERS} complete quarters). The rates are measured from the start of a quarter;
      late in Q4 the remaining open deals have less time to close, so treat Q4 Weighted as an upper guide.
      Hover for the stage-probability figure.
    - Colour bands: ✓ at or above 100% of target, ! above 90% and below 100%, ✕ 90% or below.
    - Data as of {pd.Timestamp(data_as_of):%d %b %Y}. Quarter status: {v.quarter_status}.
    """))

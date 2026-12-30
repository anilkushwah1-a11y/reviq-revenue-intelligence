# RevIQ: revenue intelligence for B2B SaaS

> **Sample data only.** Every number in this app is synthetic. No real company, customer, employee or financial
> data is used.

RevIQ is a working sales-operations dashboard. It covers the questions a revenue leader asks each week:
- Will we hit the quarter?
- Is next quarter's pipeline good enough?
- Are we creating enough pipeline?
- Which reps need help?

It was designed and built with an AI coding assistant (Claude Code), starting from raw CRM-style exports:
1. data audit;
2. dimensional model;
3. metrics;
4. dashboard.

## Pages

| Page | What it answers |
|---|---|
| **Revenue performance** (FY2026 Q4) | Projected finish against target by Geo and by Region. Covers the Commit, Most likely and Best case calls, the manager judgement layered on top of rep calls, and the open pipeline by forecast category. |
| **Revenue performance** (FY2027 Q1) | Next quarter by Geo and Region. Shows each call against target, conversion-weighted pipeline, pipeline against what historical conversion requires, and how much more pipeline must be created to support the call. |
| **FY27 targets** | Quarterly targets by hierarchy level, with growth against the FY2026 projected finish. |
| **Pipeline creation** | Monthly pipeline created against targets derived from conversion and win rates, with a run rate and year-to-date attainment. FY2026 is shown back-derived for comparison. |
| **Pipeline cover** | Pipeline each of the next three quarters needs on its first day (target ÷ historical conversion), what exists today, and the gap. |
| **Pipeline trend** | Rolling three-quarter pipeline, month by month, including closed won and excluding lost. Split by forecast category or by quarter, with a same-point-last-year comparison. |
| **Rep productivity** | FY2026 attainment by rep (actuals plus each rep's own call), what separates high and low performers (win rate, deal size, pipeline created), and whether FY2027 pipeline points to improvement. |

## How it is built

- **Data:** about 78 fortnightly pipeline snapshots (2024–2026), forecast submissions at every hierarchy level and
  ACV targets. All three are synthetic.
- **Model:** a DuckDB star schema (`model/build_model.py`), with validation checks (`model/validate_model.py`).
  - **Dimensions:** sales hierarchy, opportunity, account, fiscal quarter and snapshot.
  - **Facts:** pipeline snapshot, pipeline movement, opportunity outcome, forecast submission and target.
  - **More detail:** `model/MODEL.md` and `DATA_AUDIT.md`.
- **App:** Streamlit plus Altair (`app/`). All metric logic lives in `app/data.py`.

### Key conventions

- **Forecast calls are not additive.** A manager's call can differ from the sum of their reps' calls, so the gap is
  shown as *judgement*.
- **Weighted pipeline** uses historical conversion by forecast category (Commit, Best case, Pipeline).
- **Pipeline vs required** uses each team's own overall conversion: the average of its last four complete quarters.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app/app.py
```

The app reads only `model/output/reviq.duckdb`, so the raw source files are not needed to run it.

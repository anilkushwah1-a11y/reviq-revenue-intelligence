# RevIQ Data Model

The star schema behind the Revenue Intelligence Platform. It is built from the three source datasets audited in [DATA_AUDIT.md](../DATA_AUDIT.md). The source files are read-only inputs and are never modified.

## Build

```powershell
python model/build_model.py            # ~10 s with the read cache, ~45 s on a fresh Excel read
python model/build_model.py --refresh  # force a re-read of Pipeline Snapshots.xlsx
python model/validate_model.py         # re-run the checks against the built database
```

Requirements: Python 3.11+ with `pandas`, `numpy`, `openpyxl`, `duckdb`, `pyarrow`.

| Output | Purpose |
|---|---|
| `model/output/reviq.duckdb` | Tables, semantic views and metadata. This is the single query source for dashboards and the AI layer. |
| `model/output/parquet/*.parquet` | The same tables, one file each, for BI tools (Power BI, Tableau, etc.) |
| `model/output/_cache/` | Raw read of the Excel sheet, reused while the workbook is unchanged. Safe to delete. |

Every build drops and recreates the database, then runs `validate_model.py`. Error-severity failures make the build exit with code 1. Results are stored in `meta_validation_results`.

## Decisions applied (approved 24 Dec 2026)

| Topic | Decision |
|---|---|
| Pipeline source | Read the `SaaS_Pipeline_Fortnightly_Snaps` sheet of `Pipeline Snapshots.xlsx` directly. Ignore `Sheet1` (pivot). |
| Excel-derived columns | `Year`, `Qtr`, `Create Year`, `Create Qtr` are dropped. Calendar attributes come from `dim_date` / `dim_fiscal_quarter`. |
| Manager ID collision | `MGR-UNI-01/02/03` are re-keyed per country: `MGR-USA-nn`, `MGR-GBR-nn`, `MGR-UAE-nn` (demo data clean-up). The source ID is kept as `sales_manager_id_source`. Other manager IDs are unchanged. |
| Renewals | Counted in gross bookings and target attainment. Bookings are also split by type (New Business / Expansion / Renewal), ready for a later target split. |
| 2026-Q4 | Reported as **provisional** (data to 14 Dec 2026). Excluded from forecast-accuracy views. |
| Hierarchy naming | **Geo / Region / Country** everywhere. Pipeline `Region`→`geo`, `Sub_Region`→`region`. |
| Forecast reporting | Each node shows **its own call**. Calls are never summed across nodes. |

## Schema

```
                      dim_date ── dim_fiscal_quarter ── dim_snapshot
                                        │
 dim_stage ─┐                           │
 dim_currency ─┤                        │
 dim_account ──┼── fct_pipeline_snapshot (opp × snapshot)
 dim_opportunity ┤   fct_pipeline_movement (opp × snapshot, vs previous)
                 └── fct_opportunity_outcome (closed opp = bookings)
                                        │ rep_hierarchy_key
 dim_sales_hierarchy (202 nodes) ── bridge_hierarchy (ancestor → descendant)
          │ hierarchy_key
          ├── fct_forecast_submission (submission × quarter × node)
          └── fct_target (quarter × node)
```

### Dimensions

| Table | Grain / key | Rows | Notes |
|---|---|---|---|
| `dim_date` | `date` (+ `date_key` yyyymmdd) | 2,557 | 2022–2028. Fiscal year = calendar year. Has `is_snapshot_date` and `days_to_quarter_end`. |
| `dim_fiscal_quarter` | `fiscal_quarter` ('2026-Q4') | 28 | `quarter_status`: Pre-Snapshot / Complete / In Progress (Provisional) / Future. Also `is_bookings_complete`, `has_target`, `has_forecast`. |
| `dim_snapshot` | `snapshot_date` | 78 | Sequence number, previous snapshot, position in quarter, `is_latest` |
| `dim_sales_hierarchy` | `hierarchy_key` | 202 | Parent-child with flattened ancestor keys (`geo_key` … `rep_key`), `hierarchy_path`, cleaned manager ID and name, Regional VP, territory, rep count |
| `bridge_hierarchy` | (`ancestor_key`, `descendant_key`) | 1,118 | Closure table that includes self (depth 0). **Use it for every rollup.** |
| `dim_opportunity` | `opportunity_id` | 20,334 | Static attributes (verified constant over life) plus lifecycle summary (first and last snapshot, current status, opening-pipeline flag) |
| `dim_account` | `account_id` | 2,354 | Industry, segment, geography, owner rep |
| `dim_stage` | `stage_name` | 9 | Order 1–7 open, then 8 Won and 9 Lost. Has group (Early/Mid/Late) and probability. |
| `dim_currency` | `currency` | 10 | Static rate to USD |

### Facts

| Table | Grain | Rows | Additivity |
|---|---|---|---|
| `fct_pipeline_snapshot` | opportunity × snapshot | 189,674 | **Semi-additive.** Sum ACV within one `snapshot_date` only. |
| `fct_pipeline_movement` | opportunity × snapshot, compared with its previous snapshot | 189,674 | ACV deltas are additive within one snapshot interval |
| `fct_opportunity_outcome` | closed opportunity | 18,140 | **Additive.** `booking_acv_usd` is gross bookings, dated by `actual_closed_date`. |
| `fct_forecast_submission` | submission × forecast quarter × node | 31,512 | Actuals, open pipeline, model and expected-future-pipeline measures are additive within one level. **Submitted, commit, best case, rollup and adjustment are non-additive.** |
| `fct_target` | fiscal quarter × node | 1,616 | Additive across nodes of one level |

`fct_pipeline_movement.movement_category` gives each row one primary category, applied in this priority order:

| Priority | Category |
|---|---|
| 1 | Opening Pipeline |
| 2 | New |
| 3 | Won |
| 4 | Lost |
| 5 | Pushed Out |
| 6 | Pulled In |
| 7 | ACV Increase |
| 8 | ACV Decrease |
| 9 | Stage Advanced |
| 10 | Stage Regressed |
| 11 | Close Date Moved (Same Quarter) |
| 12 | No Change |

The flags `stage_change`, `close_date_change` and `close_quarter_change` are independent of this category.

### Semantic views (`model/sql/semantic_views.sql`)

| View | Use |
|---|---|
| `vw_bookings_rep_quarter` / `vw_bookings_node_quarter` | Gross bookings by node and quarter, split by type. Also win rate by count and by ACV. |
| `vw_target_attainment` / `vw_target_attainment_annual` | Target vs bookings, attainment and remaining-to-target, with a provisional flag (2026+) |
| `vw_open_pipeline_rep` / `vw_open_pipeline_node` | Open and weighted pipeline by snapshot, node and close quarter, with forecast-category split |
| `vw_pipeline_detail` | Opportunity-level rows enriched with all dimensions, for drill-down and the AI layer |
| `vw_pipeline_waterfall` / `_node` | Opening → New, Moved In/Out, ACV Change, Won, Lost → Closing, per snapshot interval |
| `vw_forecast_call` | Each node's own call, with target, coverage ratio and final bookings for complete quarters |
| `vw_forecast_accuracy` / `_summary` | Error, bias and commit hit-rate by level, horizon and weeks-to-quarter-end |

### Metadata

| Table | Contents |
|---|---|
| `meta_build_info` | Build time, data as-of date, source file fingerprints, row counts |
| `meta_validation_results` | Every check with severity and pass/fail status |
| `meta_data_quality_log` | Issues found in the audit and how the model treats each one |
| `meta_metric_catalog` | Governed metric definitions and their additivity |

## Query rules (for dashboards and the AI layer)

1. **Pipeline:** always filter to one `snapshot_date`. Use `is_latest_snapshot` for "current".
2. **Bookings:** come only from `fct_opportunity_outcome` or the bookings views, by `close_fiscal_quarter`. Never date them by snapshot.
3. **Forecast calls:** pick one `hierarchy_key` (or one level) and one `submission_date`.
4. **Targets:** join on (`fiscal_quarter`, `hierarchy_key`) only. Never sum a target through a forecast or snapshot join.
5. **Rollups:** join facts at rep level to `bridge_hierarchy` on `descendant_key`, then group by `ancestor_key`.
6. **Join keys:** use `opportunity_id`, never `opportunity_name`. Use the cleaned `sales_manager_id` or the manager `hierarchy_key`, never `sales_manager_id_source`.

## Validation coverage (73 checks)

| Group | What is checked |
|---|---|
| Keys | Primary keys are unique and not null for all 14 tables. All 20 foreign keys resolve. |
| Lifecycle | One outcome per closed opportunity. No gaps in an opportunity's snapshots. The closed row is the opportunity's last. The close date falls in the terminal window. No open opportunity disappears. |
| Reconciliation | Bookings equal won pipeline rows. Bridge rollups equal totals at every level. Targets roll up exactly. Additive forecast measures roll up. The layered call identity holds (parent rollup = Σ children's submitted). Rep actuals and open pipeline match the pipeline. |
| Waterfall | Opening + movements = closing. Closing = open pipeline. Opening = the previous snapshot's closing. |
| Source and baseline | The dropped forecast target column equals the target file. Row counts and quarterly bookings match the audit and the workbook pivot (warn level). |

# Revenue Intelligence Platform — Data Audit

**Scope:** Profiling, integrity audit and modelling recommendation for the three synthetic commercial datasets
**Audit date:** 24 Dec 2026
**Status:** Findings for review. No source data was changed and nothing has been built yet.

---

## 0. Executive summary

The three datasets hang together well. Key integrity checks pass with **zero exceptions**:

- **Pipeline keys:** no duplicate (snapshot, opportunity) keys and no gaps in any opportunity's lifecycle.
- **Terminal snapshots:** each closed opportunity appears exactly once, in the snapshot that follows its close date.
- **FX conversion:** USD and local ACV agree to within half a cent.
- **Forecast vs pipeline:** at rep level, the forecast's *Actuals to Date* and *Open Pipeline* reconcile to the pipeline snapshots **to the cent**, for all 23,400 rep rows.
- **Targets:** they roll up cleanly through all six hierarchy levels and match the target column embedded in the forecast file (11,514 of 11,514 rows).

The material issues are about **how the data is interpreted and modelled**, not about the source records:

| # | Severity | Finding |
|---|---|---|
| 1 | 🔴 High | The pipeline file is an **Excel workbook (`Pipeline Snapshots.xlsx`)**, not a compressed CSV. It contains an analyst pivot sheet plus 4 Excel-derived columns. **`Create Year` is wrong on 94% of rows** (shows 1900). |
| 2 | 🔴 High | **Snapshot double-counting risk is large.** Summing ACV across all snapshots gives **$14.38B** against **$379.0M** of actual closed-won bookings (37.9×). The workbook's own pivot (Sheet1, right-hand side) makes this mistake. |
| 3 | 🔴 High | **The forecast call measures do not add up the hierarchy.** At each level, *Submitted, Commit, Best Case, Rollup* and *Adjustment* are that manager's own call. A parent ≠ the sum of its children (99%+ of parent rows differ). |
| 4 | 🟠 Medium | **Sales Manager ID collision.** `MGR-UNI-01/02/03` each refer to 2–3 different teams in the **US, UK and UAE** ("UNI" = first 3 letters of "United …"). Using Sales_Manager_ID alone as a key merges unrelated teams. |
| 5 | 🟠 Medium | **The same names mean different levels.** Pipeline `Region` = forecast/target `Geo`. Pipeline `Sub_Region` = forecast/target `Region`. |
| 6 | 🟠 Medium | **Bookings arrive one snapshot late.** 1,080 won deals ($53.1M, 14% of bookings) close in one quarter but first appear in a snapshot dated in the next quarter. Bookings must be dated by `Actual_Closed_Date`, not by snapshot date. |
| 7 | 🟠 Medium | **2026-Q4 is incomplete.** The last snapshot is 14 Dec 2026, so deals that close 15–31 Dec are not yet captured. 2026-Q4 bookings ($28.8M against a $37.7M target) and FY2026 totals are provisional. |
| 8 | 🟡 Low | **Close-date fields have specific rules** (Section 7.4). Push count goes up only when an open deal's close date moves later. Pull-ins do not reduce it, and closing a deal overwrites Close_Date with the actual close date. |
| 9 | 🟡 Low | 3,632 backward stage moves across 3,012 opportunities *(corrected from 2,551 / 2,211; see Section 7.5)*. This is plausible, but it affects stage-velocity and conversion metrics. |
| 10 | ⚪ Info | FX rates are **static** (one rate per currency for the whole period). Fiscal year = calendar year. Opportunity_Name is not unique. The model forecast cannot be reproduced from the pipeline, so treat it as an output of an external model. |

---

## 1. Source inventory

| Dataset | Physical file | Format | Rows | Cols | Notes |
|---|---|---|---|---|---|
| Pipeline snapshots | `Pipeline Snapshots.xlsx`, sheet `SaaS_Pipeline_Fortnightly_Snaps` | Excel (95 MB) | 189,674 | 48 (44 source + 4 derived) | Not compressed, so nothing to extract. Read in place, read-only. |
| (pivot) | same workbook, sheet `Sheet1` | Excel pivot | 10×14 | — | Analyst artefact, not source data. Exclude from ingestion. |
| Forecast submissions | `SaaS_Forecast_Submissions.csv` | CSV (9.0 MB) | 31,512 | 26 | |
| ACV targets | `SaaS_ACV_Targets_2026_2027.csv` | CSV (0.3 MB) | 1,616 | 17 | |

> The brief expected `SaaS_Pipeline_Fortnightly_Snapshots` as a (possibly compressed) CSV. The folder holds it as an `.xlsx` workbook. The sheet name is truncated by Excel's 31-character limit. **Recommendation:** the ingestion layer should read only the snapshot sheet, drop the four derived columns, and land the result as an immutable CSV/Parquet extract. The source workbook stays untouched.

---

## 2. Table structures

### 2.1 Pipeline snapshots (`SaaS_Pipeline_Fortnightly_Snaps`)

| Group | Field | Type | Nulls | Distinct | Notes |
|---|---|---|---|---|---|
| **Key** | Pipeline_Snapshot_Date | date | 0 | 78 | Monday, every 14 days |
| | Opportunity_ID | string | 0 | 20,334 | `OPP-nnnnnn` |
| Opportunity | Opportunity_Name | string | 0 | 12,800 | **Not unique.** Built as Account – Product – Type, so it repeats. |
| | Opportunity_Type | string | 0 | 3 | New Business / Expansion / Renewal |
| | Product_Family | string | 0 | 4 | |
| | Contract_Term_Months | int | 0 | 5 | 12/24/36/48/60 |
| | Sales_Motion, Lead_Source, Sales_Channel | string | 0 | 3 / 5 / 2 | |
| Account | Account_ID, Account_Name | string | 0 | 2,354 | 1:1 |
| | Industry, Customer_Segment, Customer_Status | string | 0 | 9 / 4 / 2 | |
| Geography | Region, Sub_Region, Country, Territory | string | 0 | 3 / 8 / 13 / 27 | ⚠ Region here = Geo in the forecast and target files |
| Sales org | Sales_Rep_ID/Name | string | 0 | 150 | |
| | Sales_Manager_ID/Name | string | 0 | 23 | ⚠ IDs collide across countries (Section 6.2) |
| | Regional_VP | string | 0 | 3 | One per Region (Geo) |
| Value | Currency | string | 0 | 10 | |
| | Exchange_Rate | float | 0 | 10 | Local → USD multiplier, static |
| | ACV_Local, ACV_USD | float | 0 | — | ACV_USD is in $1,300–$1,344,000 |
| Dates | Created_Date, Close_Date, Original_Close_Date | date | 0 | | |
| | Actual_Closed_Date | date | 171,534 | | Populated only on closed rows (by design) |
| | Last_Modified / Last_Stage_Change / Last_Activity_Date | date | 0 | | |
| Status | Stage_Name | string | 0 | 9 | 7 open + Closed Won + Closed Lost |
| | Probability | int | 0 | 9 | Exactly one probability per stage |
| | Forecast_Category | string | 0 | 5 | Pipeline / Best Case / Commit / Closed / Omitted |
| | Is_Closed, Is_Won | bool | 0 | 2 | |
| Slippage | Close_Date_Push_Count, Quarter_Slippage_Count | int | 0 | 11 / 7 | Running totals over the deal's life |
| Narrative | Next_Step | string | 18,140 | 7 | Null only on closed rows (by design) |
| | Deal_Notes | string | 0 | 49 | Free-text from a template. Useful as AI context. |
| | Loss_Reason | string | 178,831 | 6 | Populated on all Closed Lost rows and only those |
| **Derived (Excel)** | Year, Qtr | int / string | 0 | | = Close_Date year and quarter. Correct, but redundant. |
| | Create Year, Create Qtr | int / string | 0 | | **Create Year = 1900 on 171,533 rows (wrong).** Create Qtr is correct. |

### 2.2 Forecast submissions

| Group | Field | Type | Notes |
|---|---|---|---|
| **Key** | Forecast_Submission_Date | date | 78 values, **exactly the snapshot dates** |
| | Forecast_Quarter | `YYYY-Qn` | 13 quarters, 2024-Q1 to 2027-Q1 |
| | Hierarchy_Key | string | 202 nodes |
| Context | Forecast_Horizon | string | Current Quarter / Next Quarter |
| | Quarter_Start_Date, Quarter_End_Date | date | Calendar quarters |
| Hierarchy | Hierarchy_Level, Parent_Hierarchy_Key | string | Parent is null only for Global |
| | Geo, Region, Country, Sales_Manager_ID/Name, Sales_Rep_ID/Name | string | Null above the node's own level (by design; null counts match the level structure exactly) |
| Measures (USD) | Actuals_To_Date, Open_Pipeline, Model_Forecast, Rollup_Forecast, Management_Adjustment, Submitted_Forecast, Commit_Forecast, Best_Case_Forecast, Expected_Future_Pipeline_Bookings | float | No nulls. Management_Adjustment can be negative. |
| | Target_ACV_USD | float | Null for 2024–2025 quarters (19,998 rows). Populated for 2026-Q1 to 2027-Q1. |
| | Currency | string | USD only |

### 2.3 ACV targets

| Field | Notes |
|---|---|
| Fiscal_Year, Fiscal_Quarter, Quarter_Start/End_Date | FY = calendar year. 2026-Q1 to 2027-Q4. |
| Hierarchy_Level, Hierarchy_Key, Parent_Hierarchy_Key, Geo … Sales_Rep_Name | Same 202 nodes and the same parent links as the forecast file |
| Target_ACV_USD | All > 0 |
| Target_Basis_As_Of_Date | FY2026 → 29 Dec 2025. FY2027 → 14 Dec 2026 (= the last snapshot). |

---

## 3. Granularity, primary keys and record counts

| Table | Grain | Primary key | Verified | Rows |
|---|---|---|---|---|
| Pipeline | 1 opportunity × 1 snapshot | (Pipeline_Snapshot_Date, Opportunity_ID) | ✅ 0 duplicate keys, 0 duplicate rows | 189,674 |
| Forecast | 1 hierarchy node × 1 submission × 1 forecast quarter | (Forecast_Submission_Date, Forecast_Quarter, Hierarchy_Key) | ✅ 0 duplicates. Exactly 404 rows per submission (202 nodes × 2 horizons) | 31,512 = 78 × 404 |
| Targets | 1 hierarchy node × 1 fiscal quarter | (Fiscal_Quarter, Hierarchy_Key) | ✅ 0 duplicates. 202 rows per quarter | 1,616 = 8 × 202 |

**Entity counts:**
- **Opportunities and accounts:** 20,334 opportunities, of which 3,165 are in the opening pipeline and 17,169 were created later. 2,354 accounts.
- **Sales organisation:** 150 reps, 23 manager IDs (**27 real manager teams**), 27 territories.
- **Geography:** 13 countries, 8 sub-regions, 3 regions/geos.

**Hierarchy nodes:** Rep 150 · Manager 27 · Country 13 · Region 8 · Geo 3 · Global 1 = **202**.

---

## 4. Snapshot date coverage

| Check | Result |
|---|---|
| First / last snapshot | 2024-01-01 / **2026-12-14** |
| Count | 78 |
| Day of week | Monday on all 78 ✅ |
| Interval | 14 days on all 77 intervals, no gaps ✅ |
| Rows per snapshot | 1,972 – 3,518 (mean 2,432) |
| Opening snapshot (2024-01-01) | 3,165 open opportunities, **$180.3M** ACV. Created between Aug 2022 and Dec 2023. 0 closed rows. ✅ |
| Final snapshot | 2,194 open opportunities, **$193.3M** ACV |

**Coverage gap:** 2026-Q4 runs to 31 Dec 2026, but the last snapshot is 14 Dec. The next scheduled snapshot (28 Dec 2026) would capture closures from 15–28 Dec. Closures on 29–31 Dec would arrive in an 11 Jan 2027 snapshot.

## 5. Fiscal year and quarter coverage

- **Fiscal calendar:** fiscal year = calendar year (Q1 = Jan–Mar) in both the forecast and target files. Quarter start and end dates are consistent on every row ✅.
- **Pipeline close dates:** run from 2024 to **2028-06-10**. 52 open rows have a close date in 2028.
- **Bookings:** FY2024 $138.2M · FY2025 $110.9M · FY2026 $129.9M *(provisional)*.
- **Forecast quarters:** 2024-Q1 → 2027-Q1.
  - Each quarter gets 6–7 current-quarter and 6–7 next-quarter submissions. The count varies because the 14-day cadence does not line up with quarter boundaries.
  - 2024-Q1 has no next-quarter submissions, because forecasts start on 2024-01-01.
  - 2027-Q1 has only next-quarter submissions.
- **Targets:** 2026-Q1 → 2027-Q4 only. **There are no targets for 2024–2025.**
  - Attainment and coverage-to-target can be reported only for 2026 onward.
  - Earlier periods can be compared only against forecast calls or prior-year bookings.

| Quarter | Global target | Closed-won ACV | Attainment |
|---|---|---|---|
| 2026-Q1 | $28.60M | $31.27M | 109% |
| 2026-Q2 | $31.20M | $35.66M | 114% |
| 2026-Q3 | $32.50M | $34.20M | 105% |
| 2026-Q4 | $37.70M | $28.79M *(to 14 Dec)* | 76% (provisional) |
| FY2027 | $156.0M | — | — |

---

## 6. Sales hierarchy consistency

### 6.1 Within the pipeline (all checks pass at row level)

| Relationship | Result |
|---|---|
| Rep → Name, Manager, Territory, Country | 1:1, and never changes across snapshots (no reassignments in the data) ✅ |
| Territory → Country, Manager | 1:1 ✅ |
| Country → Sub_Region → Region → Regional_VP | Strict tree ✅ |
| Account → Name, Country, Industry, Segment, owning Rep | 1:1, stable over time ✅ |
| Opportunity attributes (type, account, rep, currency, term, product, created and original close date, etc.) | Never change over an opportunity's life ✅ |
| Opportunity_Type ↔ Customer_Status | New Business → Prospect. Expansion/Renewal → Existing Customer. No exceptions ✅ |

### 6.2 ⚠ Manager ID collision

| Manager_ID | Countries (teams) | Reps |
|---|---|---|
| MGR-UNI-01 | United States – Team 01, United Kingdom – Team 01, United Arab Emirates – Team 01 | 7 + 7 + 5 |
| MGR-UNI-02 | United States – Team 02, United Kingdom – Team 02 | 7 + 7 |
| MGR-UNI-03 | United States – Team 03, United Kingdom – Team 03 | 7 + 3 |

Other manager IDs use a 3-letter country code (IND, JPN, FRA, GER, …). The "UNI" prefix comes from the first three letters of "**Uni**ted States / Kingdom / Arab Emirates". These are almost certainly **different managers who share an ID and a name ("Manager UNI-01")**. The forecast and target files already treat them as separate nodes. For example, `Manager|EMEA|Northern Europe|United Kingdom|MGR-UNI-01` and `Manager|Americas|North America|United States|MGR-UNI-01` are different nodes. That is why there are 27 manager nodes for 23 IDs.

**Impact:** Grouping by `Sales_Manager_ID` alone merges one US, one UK and one UAE team. It also creates managers that sit under two Geos, which breaks the Geo rollup.

**Fix:** Build a surrogate manager key as Country + Manager_ID. In practice, use the forecast's `Manager|…` Hierarchy_Key, which can be derived from the rep's attributes.

### 6.3 ⚠ Level-name mismatch

| Concept | Pipeline column | Forecast / Target column | Values |
|---|---|---|---|
| Level 1 | `Region` | `Geo` | Americas, EMEA, APAC |
| Level 2 | `Sub_Region` | `Region` | North America, DACH, Northern Europe, … |
| Level 3 | `Country` | `Country` | 13 countries |

The values match 100% once the columns are mapped. The semantic layer should use **one** naming convention. Recommended: Geo / Region / Country.

### 6.4 Cross-file hierarchy agreement

- **Rep → Manager node:** the forecast parent key matches the pipeline rep–manager mapping on 100% of rows ✅.
- **Geography:** Geo, Region and Country match the pipeline 100% ✅.
- **Targets vs forecast:** the target file has the identical 202 nodes and identical parent links ✅.
- **Orphans:** no parent key without a matching node ✅.

---

## 7. Opportunity lifecycle consistency

### 7.1 Presence rules (all pass)

| Rule (from brief) | Result |
|---|---|
| Open opportunities appear in every snapshot while open | ✅ All 20,334 opportunities appear in an unbroken run of snapshots. None drop out while still open. |
| Closed opportunities appear once, in their terminal snapshot | ✅ 18,140 opportunities have exactly one closed row, and it is always their last row. None reopen. |
| Terminal snapshot is the first snapshot on or after the close date | ✅ All 18,140 have prev snapshot < Actual_Closed_Date ≤ snapshot |
| Opportunity first appears in the first snapshot after its Created_Date | ✅ 0 late entries. 0 rows with created date after the snapshot. |
| Still open at the end | 2,194, all present in the final snapshot ✅ |

Outcomes: **7,297 won ($379.0M)**, 10,843 lost, 2,194 open.
- **Win rate:** 40.2% by count, 38.1% by ACV.
- **Snapshots per opportunity:** median 8, max 65.

### 7.2 Status field consistency (all pass)

- **Stage, probability and flags:**
  - Each stage maps to exactly one probability: 10/20/30/50/65/80/90 for the open stages, 100 for Won, 0 for Lost.
  - Is_Closed and Is_Won always agree with the stage.
  - There are no won-but-not-closed rows.
- **Closed-row fields:**
  - Actual_Closed_Date is populated if and only if the row is closed.
  - Loss_Reason is populated if and only if the deal is Closed Lost.
  - Next_Step is null if and only if the row is closed.
- **Forecast category:**
  - Closed Won → Closed, Closed Lost → Omitted.
  - Prospecting, Qualification and Discovery → Pipeline. Solution Evaluation → Best Case.
  - In late stages the category reflects rep judgement:
    - Proposal: 17,578 Best Case, 201 Commit.
    - Negotiation: 13,412 Commit, 886 Best Case.
    - Contracting: 24,526 Commit, 4,714 Best Case.
  - This is plausible, but it means **forecast category ≠ stage**. Model them as separate attributes.

### 7.3 Date sanity (all pass)

- **Creation and close order:** Created ≤ Original_Close_Date, Created ≤ Close_Date, and Created ≤ snapshot.
- **Open close dates:** no open row has a Close_Date in the past at its snapshot, so stale close dates have already been rolled forward.
- **Last-touch dates:** Last_Modified, Last_Activity and Last_Stage_Change are never after the snapshot date. Last_Stage_Change is never before Created.

### 7.4 Close-date and slippage rules (understand before building metrics)

| Behaviour | Evidence |
|---|---|
| `Close_Date_Push_Count` goes up by exactly 1 each time an **open** deal's close date moves later | 13,516 push-outs, all +1. It never decreases. |
| Pull-ins (earlier close date) **do not** change the count | 2,098 pull-ins on open rows, count unchanged |
| On the terminal row, **Close_Date is overwritten with Actual_Closed_Date** with no push recorded | 6,674 terminal rows where the close date changed. Close_Date = Actual_Closed_Date on 100% of closed rows. |
| The opening pipeline carries push history from before 2024 | 1,225 opening opportunities already have push count > 0 |
| `Close_Date = Original_Close_Date` but push count > 0 | 54 rows (pushed out, then pulled back) |
| `Quarter_Slippage_Count` ≠ net quarter shift from the original close date | Differs on 3.1% of rows. It is a running count of quarter push-outs, not a net shift, so pull-ins do not reduce it. 2,103 rows are net pulled in. |

**Implication:** "Slipped at close" must use the **last open snapshot's** Close_Date, not the terminal row's.

### 7.5 Value and stage movement

- ACV changes during the life of **7,996 opportunities**. On 1,309 of them it changes in the terminal (closed) row itself. **Bookings = terminal-row ACV.**
- **3,632 backward stage moves** across 3,012 opportunities. Stage-velocity and conversion metrics must handle regressions explicitly: count either the first entry into a stage or every entry.
  - *Correction:* the first version of this audit reported 2,551 / 2,211. That script left the Contracting stage out of the stage order. The corrected figure comes from `fct_pipeline_movement.stage_change`.

---

## 8. ACV and currency conversion

| Check | Result |
|---|---|
| ACV_USD = ACV_Local × Exchange_Rate | ✅ Max error $0.005. 0 rows off by more than $1. |
| Rounding | 95.2% of ACV_USD values are whole hundreds. **USD is the master value, and ACV_Local is calculated back from it (USD ÷ rate).** |
| Exchange rates | **One fixed rate per currency for the whole 3 years**: EUR 1.104, GBP 1.274, AUD 0.681, CAD 0.755, SGD 0.758, BRL 0.206, AED 0.2723, JPY 0.00709, INR 0.012, USD 1.0 |
| Currency ↔ country | 1:1, except EUR, which covers France, Germany, Italy and Spain ✅ |
| ACV ≤ 0 | None ✅ |
| Forecast and target currency | USD only ✅ |

**Implications:**
- Report all commercial measures in **ACV_USD**. No FX-impact or constant-currency analysis is possible or needed.
- If time-varying FX is added later, keep a `dim_currency_rate` keyed by date.

**Business-meaning guardrail:** Closed-won ACV is **gross bookings**: New Business $210.5M, Expansion $99.1M, Renewal $69.5M.
- It is not revenue, ARR or net new ARR.
- No churn or contraction data exists, so **net ARR change cannot be derived**.
- Renewals are included in gross bookings. Whether they count toward target is an open question (Section 13).

---

## 9. Forecast submission consistency

| Check | Result |
|---|---|
| Submission dates = snapshot dates | ✅ All 78 match |
| Current quarter = quarter containing the submission date. Next = the following quarter. | ✅ 100% |
| Next-quarter Actuals_To_Date = 0 | ✅ |
| Actuals_To_Date never decreases within a quarter for a node | ✅ |
| `Submitted = Rollup + Management_Adjustment` | ✅ 0 exceptions, at every level |
| `Commit ≤ Submitted ≤ Best Case` | ✅ 100% at every level |
| `Actuals ≤ Commit` | ✅ 100% |
| Rep level: Model_Forecast = Rollup_Forecast | ✅ 100%. Reps still apply an adjustment on 97.5% of rows. |
| **Rep Actuals_To_Date = closed-won ACV (Close_Date in the quarter, snapshot ≤ submission date)** | ✅ **Exact match, 23,400 / 23,400** |
| **Rep Open_Pipeline = open ACV in that snapshot with Close_Date in the forecast quarter** | ✅ **Exact match, 23,400 / 23,400** (both horizons) |
| Model_Forecast reproducible from actuals + probability-weighted pipeline (+ Expected_Future_Pipeline_Bookings) | ❌ Not reproducible. Treat it as an output of an external model. |

**End-of-quarter actuals understate final bookings.** The last submission of a quarter is usually 1–2 weeks before quarter end, and closures after it arrive in the next quarter's first snapshot. Example: 2024-Q1 last submission (25 Mar) shows actuals of $24.3M, but final bookings were $29.2M. **Final bookings and forecast accuracy must be calculated from the pipeline**, not from the forecast file's actuals.

---

## 10. Forecast and target hierarchy reconciliation

### 10.1 Additive vs. non-additive forecast measures

| Measure | Children sum to parent? | Meaning |
|---|---|---|
| Actuals_To_Date, Open_Pipeline, Model_Forecast, Expected_Future_Pipeline_Bookings, Target | ✅ Yes, exactly at every level | Factual or model values. **Additive.** |
| Rollup_Forecast | Parent Rollup = **Σ children's *Submitted*** (100%) | Rollup of the level below |
| Management_Adjustment | ❌ No | That level's own judgement. Parent ÷ Σ children's submitted is 0.94–1.07. |
| Submitted, Commit, Best_Case | ❌ No (≈99% of parent rows differ) | **That level's own call.** Non-additive. |

The forecast is a **layered call**: each level's Rollup = Σ child Submitted, and each level's Submitted = Rollup + its own adjustment. **Use the call at the level being reported.** Never sum calls up the hierarchy or across levels: Global Submitted ≠ Σ Rep Submitted. Commit is typically 60–100% of Submitted, and Best Case 100–150%.

### 10.2 Targets

- ✅ Targets roll up exactly through all levels (0 mismatches).
- ✅ The forecast file's `Target_ACV_USD` equals the target file on all 11,514 overlapping rows. It is a **copy** with no extra information. Use the target file as the single source and do not join both.
- Targets exist at all 202 nodes, so attainment can be shown at any level.

---

## 11. Join duplication and double-counting risks

| # | Risk | How it happens | Size | Guardrail |
|---|---|---|---|---|
| R1 | Summing ACV across snapshots | Pipeline is a periodic snapshot. Open deals repeat about 9× on average. | $14.38B vs $379M bookings (37.9×). Sheet1's "(All)" pivot does this. | Make pipeline ACV **semi-additive**: sum within one snapshot only. Default every visual to one snapshot (latest or selected). |
| R2 | Counting bookings by snapshot date | Closures land in the next snapshot | $53.1M (14%) lands in the wrong quarter | Date bookings by `Actual_Closed_Date`. Use a separate bookings fact (1 row per closed opportunity). |
| R3 | Summing forecast rows across levels | 6 levels in one table | Up to 6× (each level repeats the total) | Always filter to one `Hierarchy_Level`, or relate the forecast to the hierarchy dimension by node key so a slicer picks the level |
| R4 | Summing calls up the hierarchy | Calls are non-additive | ±6% at each level | Show the reported node's own call. Show Σ children only as "rollup", if at all. |
| R5 | Summing across submissions | 6–7 submissions per quarter per node, × 2 horizons | 6–14× | Choose one submission (latest, as-of, or week-N). Measures use LASTNONBLANK or as-of logic. |
| R6 | Joining targets to the forecast | 1 target row ↔ up to 14 forecast rows | 14× target | Join targets to (quarter, node) only. Never sum a target through the forecast table. |
| R7 | Using both the forecast `Target_ACV_USD` and the target file | The same value in two places | 2× | Drop the forecast target column in the model |
| R8 | Joining pipeline to forecast at row level | Pipeline is opportunity grain, forecast is node grain | Fan-out | Aggregate the pipeline to (snapshot, rep node, close quarter) before comparing |
| R9 | Using Manager_ID as a key | ID collision (Section 6.2) | 3 IDs merge 7 teams across 3 Geos | Use the country-scoped manager node key |
| R10 | Joining on Opportunity_Name | Not unique | 12,800 names for 20,334 IDs | Join on Opportunity_ID only |
| R11 | Joining forecast to pipeline on Region | Naming mismatch | Wrong level matched | Map pipeline Region→Geo and Sub_Region→Region |

---

## 12. Recommended data model

A dimensional (star) model with conformed date and hierarchy dimensions, built in three layers. **Source files stay read-only.**

### 12.1 Layers

1. **Raw / staging:** an untouched extract of each source.
   - `stg_pipeline_snapshot` is read from the `.xlsx` snapshot sheet only, without the 4 Excel-derived columns.
   - `stg_forecast_submission` and `stg_target` come from the CSVs.
   - Types are cast, pipeline Region/Sub_Region are renamed to Geo/Region, and a `Rep|…` node key is added.
2. **Core model:** the dimensions and facts below.
3. **Semantic / metrics layer:** governed measure definitions (Section 12.4), used by both dashboards and the AI layer.

### 12.2 Dimensions

| Dimension | Grain / key | Notes |
|---|---|---|
| `dim_date` | Calendar date | Fiscal year/quarter = calendar. Flags: is_snapshot_date, snapshot_seq, is_last_snapshot_in_quarter, days_to_quarter_end. |
| `dim_sales_hierarchy` | `Hierarchy_Key` (202 nodes) | Parent-child plus flattened path columns (Global, Geo, Region, Country, Manager node, Rep) and level. Built from the target/forecast files, which already contain all nodes. Also holds Regional_VP (per Geo) and Territory (per manager node). Designed as SCD2-ready, although there are no changes today. |
| `dim_opportunity` | Opportunity_ID | Static attributes: name, type, product, term, motion, lead source, channel, created date, original close date, currency, account_id, rep node key |
| `dim_account` | Account_ID | Name, industry, segment, customer status, country |
| `dim_stage` | Stage_Name | Order (1–7, Won, Lost), default probability, open/closed/won flags |
| `dim_currency` | Currency | Static rate (date-keyed if FX later varies) |
| `dim_forecast_horizon` | Current / Next | |

### 12.3 Facts

| Fact | Grain | Rows | Measure type | Notes |
|---|---|---|---|---|
| `fct_pipeline_snapshot` | Opportunity × snapshot | 189,674 | **Semi-additive** (across opportunities within a snapshot) | Stage, category, probability, ACV_USD, weighted ACV, close date, close-quarter key, push and slippage counts, days in stage, age. |
| `fct_opportunity_outcome` (bookings) | Opportunity, terminal row | 18,140 | **Additive** | Won/lost, Actual_Closed_Date (the date key), terminal ACV_USD, loss reason, cycle time, close date at last open snapshot, slip flag. Source of truth for **gross bookings**. |
| `fct_pipeline_movement` | Opportunity × snapshot interval | derived | Additive per interval | Built by comparing consecutive snapshots. Categories: new, pushed out, pulled in, ACV up/down, stage advanced/regressed, won, lost. Feeds pipeline waterfall and slippage analytics. |
| `fct_forecast_submission` | Submission × forecast quarter × node | 31,512 | Additive: actuals, open pipe, model, expected future pipeline bookings. **Non-additive:** submitted, commit, best case, rollup, adjustment. | Drop Target_ACV_USD. Relate to the hierarchy dimension by node key. |
| `fct_target` | Fiscal quarter × node | 1,616 | Additive within one level | 2026–2027 only |

**Conformed join keys:**
- `date_key`: snapshot date = submission date, actual closed date, quarter start.
- `fiscal_quarter_key`: `YYYY-Qn`.
- `hierarchy_key`: the pipeline maps to `Rep|REP-xxx` and rolls up through the hierarchy dimension.

### 12.4 Core governed measures (definitions to lock before building)

- **Gross Bookings (Closed-Won ACV):** Σ terminal ACV_USD for won opportunities, by Actual_Closed_Date.
- **Open Pipeline @ snapshot:** Σ ACV_USD of open rows in the selected snapshot, filtered by close quarter.
- **Weighted Pipeline:** Σ ACV_USD × Probability.
- **Pipeline Coverage:** Open pipeline for the quarter ÷ (Target − Bookings to date).
- **Forecast accuracy and bias:** Submitted (or Commit / Best Case) at submission N ÷ final bookings for the quarter from `fct_opportunity_outcome`, by node level, horizon and weeks-to-quarter-end.
- **Attainment:** Bookings ÷ Target (2026+ only). Flag 2026-Q4 as provisional until the next snapshot.
- **Win rate:** by count and by ACV, using closed opportunities only.
- **Slippage rate:** share of open ACV whose quarter moved out between snapshots.
- **Cycle time.**

---

## 13. Open questions for approval

1. **Pipeline source format:** Can the ingestion layer read the `.xlsx` snapshot sheet directly and land an internal CSV/Parquet extract? The source file would stay unchanged. Or will a CSV export of `SaaS_Pipeline_Fortnightly_Snapshots` be supplied?
2. **Derived Excel columns and Sheet1:** OK to ignore `Year`, `Qtr`, `Create Year` and `Create Qtr`, and the pivot sheet? The model will recalculate them from the date dimension.
3. **Manager ID collision:** Confirm that MGR-UNI-01/02/03 are different people in the US, UK and UAE. If so, show them as e.g. "Manager UNI-01 (UK)".
4. **Renewals:** Should Renewal ACV count toward bookings attainment against target? It is included in gross bookings today, and 2026 bookings ≈ 2026 targets suggests targets include it.
5. **2026-Q4 / FY2026:** Report as provisional through 14 Dec, or wait for a 28 Dec 2026 snapshot?
6. **Hierarchy naming:** Adopt Geo / Region / Country (the forecast/target convention) platform-wide?
7. **Forecast reporting level:** Show each node's own call (recommended), with the Σ-children rollup and the management adjustment as a separate "manager judgement" line?

---

### Decisions (24 Dec 2026)

| # | Decision |
|---|---|
| 1 | Read the Excel workbook directly. |
| 2 | Ignore the derived Excel columns and the Sheet1 pivot. |
| 3 | Demo data, so clean it: re-key the colliding manager IDs per country (MGR-USA / MGR-GBR / MGR-UAE). |
| 4 | Count renewals in bookings and attainment for now. A New Business / Renewal target split may follow. |
| 5 | Report 2026-Q4 as provisional. |
| 6 | Use Geo / Region / Country naming. |
| 7 | Each node shows its own forecast call. |

The model is implemented in [model/](model/MODEL.md).

## Appendix A — Audit method

- All files were read in place, read-only. The workbook was loaded with `openpyxl` (read-only mode) into an in-memory cache. Analysis used pandas.
- Every number above comes from a full-population check, not a sample.
- Tolerance for "equal" monetary checks: ≤ $1, except FX, which was checked to ≤ $0.01.
- The audit scripts are in the session scratchpad and are not part of the project.

## Appendix B — Sheet1 pivot (in workbook) reconciliation

- **Left pivot** (Forecast_Category = Closed, by Close_Date Year × Qtr): total $379,025,800.11.
  - This **equals** the closed-won bookings calculated in this audit, quarter by quarter ✅.
- **Right pivot** (Forecast_Category = All): total $14,375,746,206.87.
  - This is the **sum across all 78 snapshots**, an example of risk R1. It also includes the open close-date years 2027–2028 and a "(blank)" column.

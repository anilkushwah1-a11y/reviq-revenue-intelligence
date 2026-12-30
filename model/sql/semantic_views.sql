-- =====================================================================================
-- RevIQ semantic layer: governed views over the star schema (DuckDB).
--
-- Rules encoded here (see model/MODEL.md):
--   * Pipeline ACV is semi-additive: sum within ONE snapshot only.
--   * Bookings are dated by actual_closed_date (fct_opportunity_outcome), never by snapshot.
--   * Forecast calls (submitted / commit / best case / rollup / adjustment) are a node's
--     own call: never summed across nodes or levels.
--   * Hierarchy rollups use bridge_hierarchy (ancestor_key -> descendant_key).
--   * Renewals count toward bookings and attainment (decision 2026-12-24).
-- =====================================================================================

-- ---------------------------------------------------------------- Bookings ----------
CREATE OR REPLACE VIEW vw_bookings_rep_quarter AS
SELECT
    o.rep_hierarchy_key                                    AS hierarchy_key,
    o.close_fiscal_quarter                                 AS fiscal_quarter,
    o.opportunity_type,
    SUM(o.booking_acv_usd)                                 AS bookings_acv_usd,
    COUNT(*) FILTER (WHERE o.is_won)                       AS won_count,
    COUNT(*) FILTER (WHERE NOT o.is_won)                   AS lost_count,
    SUM(o.acv_usd)                                         AS closed_acv_usd
FROM fct_opportunity_outcome o
GROUP BY ALL;

CREATE OR REPLACE VIEW vw_bookings_node_quarter AS
SELECT
    h.hierarchy_key,
    h.hierarchy_level,
    h.level_num,
    h.node_name,
    r.fiscal_quarter,
    q.fiscal_year,
    q.quarter_status,
    q.is_bookings_complete,
    SUM(r.bookings_acv_usd)                                                          AS bookings_acv_usd,
    COALESCE(SUM(r.bookings_acv_usd) FILTER (WHERE r.opportunity_type = 'New Business'), 0) AS new_business_bookings_acv_usd,
    COALESCE(SUM(r.bookings_acv_usd) FILTER (WHERE r.opportunity_type = 'Expansion'), 0)    AS expansion_bookings_acv_usd,
    COALESCE(SUM(r.bookings_acv_usd) FILTER (WHERE r.opportunity_type = 'Renewal'), 0)      AS renewal_bookings_acv_usd,
    SUM(r.won_count)                                                                 AS won_count,
    SUM(r.lost_count)                                                                AS lost_count,
    SUM(r.closed_acv_usd)                                                            AS closed_acv_usd,
    SUM(r.won_count)::DOUBLE / NULLIF(SUM(r.won_count) + SUM(r.lost_count), 0)       AS win_rate_count,
    SUM(r.bookings_acv_usd) / NULLIF(SUM(r.closed_acv_usd), 0)                       AS win_rate_acv
FROM vw_bookings_rep_quarter r
JOIN bridge_hierarchy    b ON b.descendant_key = r.hierarchy_key
JOIN dim_sales_hierarchy h ON h.hierarchy_key  = b.ancestor_key
JOIN dim_fiscal_quarter  q ON q.fiscal_quarter = r.fiscal_quarter
GROUP BY ALL;

-- ---------------------------------------------------------------- Targets -----------
CREATE OR REPLACE VIEW vw_target_attainment AS
SELECT
    t.fiscal_quarter,
    t.fiscal_year,
    t.hierarchy_key,
    h.hierarchy_level,
    h.level_num,
    h.node_name,
    h.parent_hierarchy_key,
    h.geo, h.region, h.country, h.sales_manager_name, h.sales_rep_name,
    t.target_acv_usd,
    COALESCE(b.bookings_acv_usd, 0)                                    AS bookings_acv_usd,
    COALESCE(b.new_business_bookings_acv_usd, 0)                       AS new_business_bookings_acv_usd,
    COALESCE(b.expansion_bookings_acv_usd, 0)                          AS expansion_bookings_acv_usd,
    COALESCE(b.renewal_bookings_acv_usd, 0)                            AS renewal_bookings_acv_usd,
    COALESCE(b.bookings_acv_usd, 0) / NULLIF(t.target_acv_usd, 0)      AS attainment_pct,
    t.target_acv_usd - COALESCE(b.bookings_acv_usd, 0)                 AS remaining_to_target_acv_usd,
    q.quarter_status,
    q.is_bookings_complete,
    NOT q.is_bookings_complete AND q.quarter_status <> 'Future'        AS is_provisional
FROM fct_target t
JOIN dim_sales_hierarchy h USING (hierarchy_key)
JOIN dim_fiscal_quarter  q ON q.fiscal_quarter = t.fiscal_quarter
LEFT JOIN vw_bookings_node_quarter b
       ON b.hierarchy_key = t.hierarchy_key AND b.fiscal_quarter = t.fiscal_quarter;

CREATE OR REPLACE VIEW vw_target_attainment_annual AS
SELECT
    fiscal_year,
    hierarchy_key,
    hierarchy_level,
    level_num,
    node_name,
    SUM(target_acv_usd)                                AS target_acv_usd,
    SUM(bookings_acv_usd)                              AS bookings_acv_usd,
    SUM(bookings_acv_usd) / NULLIF(SUM(target_acv_usd), 0) AS attainment_pct,
    -- Year-to-date view: only quarters that have started
    SUM(target_acv_usd) FILTER (WHERE quarter_status <> 'Future') AS ytd_target_acv_usd,
    SUM(bookings_acv_usd) / NULLIF(SUM(target_acv_usd) FILTER (WHERE quarter_status <> 'Future'), 0) AS ytd_attainment_pct,
    BOOL_OR(is_provisional)                            AS is_provisional
FROM vw_target_attainment
GROUP BY ALL;

-- ---------------------------------------------------------------- Pipeline ----------
CREATE OR REPLACE VIEW vw_open_pipeline_rep AS
SELECT
    s.snapshot_date,
    s.rep_hierarchy_key                                                     AS hierarchy_key,
    s.close_fiscal_quarter,
    COUNT(*)                                                                AS open_count,
    SUM(s.acv_usd)                                                          AS open_pipeline_acv_usd,
    SUM(s.weighted_acv_usd)                                                 AS weighted_pipeline_acv_usd,
    COALESCE(SUM(s.acv_usd) FILTER (WHERE s.forecast_category = 'Commit'), 0)    AS commit_category_acv_usd,
    COALESCE(SUM(s.acv_usd) FILTER (WHERE s.forecast_category = 'Best Case'), 0) AS best_case_category_acv_usd,
    COALESCE(SUM(s.acv_usd) FILTER (WHERE s.forecast_category = 'Pipeline'), 0)  AS pipeline_category_acv_usd
FROM fct_pipeline_snapshot s
WHERE s.is_open
GROUP BY ALL;

-- Semi-additive: always filter to one snapshot_date before summing.
CREATE OR REPLACE VIEW vw_open_pipeline_node AS
SELECT
    r.snapshot_date,
    ds.is_latest                       AS is_latest_snapshot,
    h.hierarchy_key,
    h.hierarchy_level,
    h.level_num,
    h.node_name,
    r.close_fiscal_quarter,
    SUM(r.open_count)                  AS open_count,
    SUM(r.open_pipeline_acv_usd)       AS open_pipeline_acv_usd,
    SUM(r.weighted_pipeline_acv_usd)   AS weighted_pipeline_acv_usd,
    SUM(r.commit_category_acv_usd)     AS commit_category_acv_usd,
    SUM(r.best_case_category_acv_usd)  AS best_case_category_acv_usd,
    SUM(r.pipeline_category_acv_usd)   AS pipeline_category_acv_usd
FROM vw_open_pipeline_rep r
JOIN bridge_hierarchy    b ON b.descendant_key = r.hierarchy_key
JOIN dim_sales_hierarchy h ON h.hierarchy_key  = b.ancestor_key
JOIN dim_snapshot       ds ON ds.snapshot_date = r.snapshot_date
GROUP BY ALL;

-- Opportunity-level detail for drill-down and the AI layer (any snapshot).
CREATE OR REPLACE VIEW vw_pipeline_detail AS
SELECT
    s.*,
    ds.is_latest                       AS is_latest_snapshot,
    o.opportunity_name, o.opportunity_type, o.product_family, o.contract_term_months,
    o.sales_motion, o.lead_source, o.sales_channel, o.customer_status,
    o.created_date, o.original_close_date, o.is_opening_pipeline,
    a.account_name, a.industry, a.customer_segment,
    h.sales_rep_name, h.sales_manager_name, h.country, h.region, h.geo, h.regional_vp, h.territory
FROM fct_pipeline_snapshot s
JOIN dim_snapshot        ds ON ds.snapshot_date = s.snapshot_date
JOIN dim_opportunity      o ON o.opportunity_id = s.opportunity_id
JOIN dim_account          a ON a.account_id     = s.account_id
JOIN dim_sales_hierarchy  h ON h.hierarchy_key  = s.rep_hierarchy_key;

-- Pipeline waterfall per rep, close quarter and snapshot interval.
-- Opening + New + Moved In + Moved Out + ACV Change + Won + Lost = Closing.
CREATE OR REPLACE VIEW vw_pipeline_waterfall AS
WITH m AS (
    SELECT mv.*
    FROM fct_pipeline_movement mv
    JOIN dim_snapshot ds ON ds.snapshot_date = mv.snapshot_date
    WHERE ds.snapshot_seq > 1
),
legs AS (
    SELECT snapshot_date, rep_hierarchy_key, prev_close_fiscal_quarter AS close_fiscal_quarter,
           1 AS component_order, 'Opening' AS component, prev_acv_usd AS acv_usd
    FROM m WHERE prev_is_open
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, curr_close_fiscal_quarter, 2, 'New', curr_acv_usd
    FROM m WHERE prev_row_status IS NULL AND curr_is_open
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, curr_close_fiscal_quarter, 3, 'Moved In', curr_acv_usd
    FROM m WHERE prev_is_open AND curr_is_open AND prev_close_fiscal_quarter <> curr_close_fiscal_quarter
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, prev_close_fiscal_quarter, 4, 'Moved Out', -prev_acv_usd
    FROM m WHERE prev_is_open AND curr_is_open AND prev_close_fiscal_quarter <> curr_close_fiscal_quarter
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, curr_close_fiscal_quarter, 5, 'ACV Change', curr_acv_usd - prev_acv_usd
    FROM m WHERE prev_is_open AND curr_is_open AND prev_close_fiscal_quarter = curr_close_fiscal_quarter
                 AND curr_acv_usd <> prev_acv_usd
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, prev_close_fiscal_quarter, 6, 'Won', -prev_acv_usd
    FROM m WHERE prev_is_open AND curr_row_status = 'Won'
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, prev_close_fiscal_quarter, 7, 'Lost', -prev_acv_usd
    FROM m WHERE prev_is_open AND curr_row_status = 'Lost'
    UNION ALL
    SELECT snapshot_date, rep_hierarchy_key, curr_close_fiscal_quarter, 8, 'Closing', curr_acv_usd
    FROM m WHERE curr_is_open
)
SELECT
    l.snapshot_date,
    ds.prev_snapshot_date,
    l.rep_hierarchy_key AS hierarchy_key,
    l.close_fiscal_quarter,
    l.component_order,
    l.component,
    SUM(l.acv_usd)      AS acv_usd,
    COUNT(*)            AS opportunity_count
FROM legs l
JOIN dim_snapshot ds ON ds.snapshot_date = l.snapshot_date
GROUP BY ALL;

CREATE OR REPLACE VIEW vw_pipeline_waterfall_node AS
SELECT
    w.snapshot_date,
    w.prev_snapshot_date,
    h.hierarchy_key,
    h.hierarchy_level,
    h.node_name,
    w.close_fiscal_quarter,
    w.component_order,
    w.component,
    SUM(w.acv_usd)           AS acv_usd,
    SUM(w.opportunity_count) AS opportunity_count
FROM vw_pipeline_waterfall w
JOIN bridge_hierarchy    b ON b.descendant_key = w.hierarchy_key
JOIN dim_sales_hierarchy h ON h.hierarchy_key  = b.ancestor_key
GROUP BY ALL;

-- ---------------------------------------------------------------- Forecast ----------
-- One row per node's own call. Do not sum call measures across rows of different nodes.
CREATE OR REPLACE VIEW vw_forecast_call AS
SELECT
    f.submission_date,
    f.fiscal_quarter,
    f.forecast_horizon,
    f.submission_seq_in_quarter,
    f.submissions_in_quarter,
    f.is_first_submission_for_quarter,
    f.is_latest_submission_for_quarter,
    f.days_to_quarter_end,
    f.weeks_to_quarter_end,
    f.hierarchy_key,
    h.hierarchy_level,
    h.level_num,
    h.node_name,
    h.parent_hierarchy_key,
    h.geo, h.region, h.country, h.sales_manager_name, h.sales_rep_name,
    f.actuals_to_date_acv_usd,
    f.open_pipeline_acv_usd,
    f.model_forecast_acv_usd,
    f.rollup_forecast_acv_usd,
    f.management_adjustment_acv_usd,
    f.submitted_forecast_acv_usd,
    f.commit_forecast_acv_usd,
    f.best_case_forecast_acv_usd,
    f.expected_future_pipeline_bookings_acv_usd,
    t.target_acv_usd,
    t.target_acv_usd - f.actuals_to_date_acv_usd                          AS remaining_to_target_acv_usd,
    CASE WHEN t.target_acv_usd - f.actuals_to_date_acv_usd > 0
         THEN f.open_pipeline_acv_usd / (t.target_acv_usd - f.actuals_to_date_acv_usd) END
                                                                          AS pipeline_coverage_ratio,
    f.submitted_forecast_acv_usd / NULLIF(t.target_acv_usd, 0)            AS submitted_to_target_pct,
    q.quarter_status,
    q.is_bookings_complete,
    CASE WHEN q.is_bookings_complete THEN COALESCE(b.bookings_acv_usd, 0) END AS final_bookings_acv_usd
FROM fct_forecast_submission f
JOIN dim_sales_hierarchy h ON h.hierarchy_key  = f.hierarchy_key
JOIN dim_fiscal_quarter  q ON q.fiscal_quarter = f.fiscal_quarter
LEFT JOIN fct_target t
       ON t.fiscal_quarter = f.fiscal_quarter AND t.hierarchy_key = f.hierarchy_key
LEFT JOIN vw_bookings_node_quarter b
       ON b.fiscal_quarter = f.fiscal_quarter AND b.hierarchy_key = f.hierarchy_key;

-- Accuracy versus final bookings: complete quarters only.
CREATE OR REPLACE VIEW vw_forecast_accuracy AS
SELECT
    c.*,
    c.submitted_forecast_acv_usd - c.final_bookings_acv_usd                                   AS submitted_error_acv_usd,
    (c.submitted_forecast_acv_usd - c.final_bookings_acv_usd) / NULLIF(c.final_bookings_acv_usd, 0) AS submitted_error_pct,
    (c.model_forecast_acv_usd     - c.final_bookings_acv_usd) / NULLIF(c.final_bookings_acv_usd, 0) AS model_error_pct,
    (c.commit_forecast_acv_usd    - c.final_bookings_acv_usd) / NULLIF(c.final_bookings_acv_usd, 0) AS commit_error_pct,
    (c.best_case_forecast_acv_usd - c.final_bookings_acv_usd) / NULLIF(c.final_bookings_acv_usd, 0) AS best_case_error_pct,
    c.final_bookings_acv_usd >= c.commit_forecast_acv_usd                                     AS commit_achieved,
    c.final_bookings_acv_usd BETWEEN c.commit_forecast_acv_usd AND c.best_case_forecast_acv_usd AS final_within_commit_best_case
FROM vw_forecast_call c
WHERE c.is_bookings_complete;

CREATE OR REPLACE VIEW vw_forecast_accuracy_summary AS
SELECT
    hierarchy_level,
    level_num,
    forecast_horizon,
    weeks_to_quarter_end,
    COUNT(*)                                                                         AS call_count,
    AVG(ABS(submitted_error_pct))                                                    AS submitted_mape,
    SUM(submitted_forecast_acv_usd - final_bookings_acv_usd) / NULLIF(SUM(final_bookings_acv_usd), 0) AS submitted_bias_pct,
    AVG(ABS(model_error_pct))                                                        AS model_mape,
    SUM(model_forecast_acv_usd - final_bookings_acv_usd) / NULLIF(SUM(final_bookings_acv_usd), 0)     AS model_bias_pct,
    AVG(ABS(commit_error_pct))                                                       AS commit_mape,
    AVG(commit_achieved::INT)                                                        AS commit_hit_rate,
    AVG(final_within_commit_best_case::INT)                                          AS within_range_rate
FROM vw_forecast_accuracy
GROUP BY ALL;

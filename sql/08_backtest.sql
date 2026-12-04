-- =============================================================================
-- 08_backtest.sql   (backtest run only: python run_pipeline.py --backtest)
-- Would the stress test and scorecard (sql/06-07, unchanged) have warned before
-- the 2023-24 failures, and can they tell the failures from the regional banks
-- that came under the same pressure and survived?
--
--   fct_backtest_timeline       backtest bank x quarter, 2021Q4-2024Q4: ratings, drivers, flags
--   fct_backtest_summary        one row per backtest bank: rating when it mattered, first warning
--   fct_backtest_cross_section  every bank at 2022Q4, the last filing before the March 2023 runs
--
-- Definitions
--   red flag    a watchlist flag that calls for action: EW1 (composite downgraded
--               into 3+), EW3 (a component rated 4-5) or EW5 (SVB pattern).
--               EW2 (trend) and EW4 (relative) are context, not a warning.
--   eval date   failed banks: the last filing before failure. Survivors: 2022Q4,
--               the same information date as SVB and Signature.
--   lead time   months from the quarter-end of the first red flag (2022 onward)
--               to the failure date. Call Reports are filed about 30 days after
--               quarter-end, so the usable lead time is about one month shorter.
-- =============================================================================

CREATE OR REPLACE TABLE fct_backtest_timeline AS
WITH flags AS (
    SELECT cert, report_date,
           string_agg(DISTINCT flag_id, ',' ORDER BY flag_id) AS flags,
           bool_or(flag_id IN ('EW1', 'EW3', 'EW5'))        AS red_flag,
           bool_or(flag_id = 'EW5')                         AS svb_pattern
    FROM fct_camels_watchlist
    GROUP BY ALL
),
rate AS (
    SELECT cert, report_date, cet1_ratio_economic_start, cet1_ratio_post_economic
    FROM fct_stress_test WHERE scenario_id = 'RATE_200'
)
SELECT
    b.cert, b.short_name, b.bank_name, b.backtest_role, b.failure_date,
    r.report_date, r.quarter_label,
    CASE WHEN b.failure_date IS NOT NULL THEN date_diff('month', r.report_date, b.failure_date) END
                                            AS months_to_failure,
    r.composite_rating, r.composite_score, r.composite_peer_percentile,
    r.c_rating, r.a_rating, r.e_rating, r.l_rating, r.s_rating,
    m.total_assets_mm,
    m.cet1_ratio_pct, m.tier1_leverage_pct,
    m.uninsured_deposit_pct, m.liquid_assets_pct, m.loan_to_deposit_pct, m.roa_pct,
    p.unrealized_loss_pct_cet1,
    rate.cet1_ratio_economic_start          AS economic_cet1_pct,
    rate.cet1_ratio_post_economic           AS econ_cet1_after_200bp,
    coalesce(f.flags, '')                   AS flags,
    coalesce(f.red_flag, FALSE)             AS red_flag,
    coalesce(f.svb_pattern, FALSE)          AS svb_pattern
FROM fct_camels_rating r
JOIN ref_bank b USING (cert)
JOIN fct_bank_metrics m USING (cert, report_date)
LEFT JOIN fct_securities_position p USING (cert, report_date)
LEFT JOIN rate USING (cert, report_date)
LEFT JOIN flags f USING (cert, report_date)
WHERE b.backtest_role IS NOT NULL
  AND r.report_date BETWEEN DATE '2021-12-31' AND DATE '2024-12-31';


CREATE OR REPLACE TABLE fct_backtest_summary AS
WITH eval AS (
    SELECT cert,
           CASE WHEN any_value(backtest_role) = 'failed'
                THEN max(report_date) FILTER (WHERE report_date < failure_date)
                ELSE DATE '2022-12-31' END AS eval_date
    FROM fct_backtest_timeline GROUP BY cert
),
first_flags AS (
    SELECT cert,
           min(report_date) FILTER (WHERE red_flag)    AS first_red_flag_date,
           min(report_date) FILTER (WHERE svb_pattern) AS first_svb_pattern_date
    FROM fct_backtest_timeline t
    WHERE report_date >= DATE '2022-03-31'
      AND (failure_date IS NULL OR report_date < failure_date)
    GROUP BY cert
),
window_stats AS (
    -- 2022Q1-2023Q4 (or up to failure): how often each bank was red-flagged
    SELECT cert,
           count(*)                                AS quarters_observed,
           count(*) FILTER (WHERE red_flag)        AS red_flag_quarters,
           max(composite_rating)                   AS worst_composite_rating,
           max(s_rating)                           AS worst_s_rating
    FROM fct_backtest_timeline
    WHERE report_date BETWEEN DATE '2022-03-31' AND DATE '2023-12-31'
      AND (failure_date IS NULL OR report_date < failure_date)
    GROUP BY cert
)
SELECT
    t.short_name, t.bank_name, t.backtest_role, t.failure_date,
    t.quarter_label                   AS eval_quarter,
    t.months_to_failure               AS eval_months_to_failure,
    round(t.total_assets_mm / 1e3, 1) AS total_assets_bn,
    t.composite_rating, t.composite_score, t.composite_peer_percentile,
    t.c_rating, t.a_rating, t.e_rating, t.l_rating, t.s_rating,
    round(t.cet1_ratio_pct, 1)            AS cet1_pct,
    round(t.unrealized_loss_pct_cet1, 0)  AS unrealized_loss_pct_cet1,
    round(t.economic_cet1_pct, 1)         AS economic_cet1_pct,
    round(t.econ_cet1_after_200bp, 1)     AS econ_cet1_after_200bp,
    round(t.uninsured_deposit_pct, 0)     AS uninsured_deposit_pct,
    t.flags                               AS flags_at_eval,
    q1.quarter_label                      AS first_red_flag_quarter,
    CASE WHEN t.failure_date IS NOT NULL
         THEN date_diff('month', ff.first_red_flag_date, t.failure_date) END AS red_flag_lead_months,
    q2.quarter_label                      AS first_svb_pattern_quarter,
    w.red_flag_quarters, w.quarters_observed, w.worst_composite_rating, w.worst_s_rating
FROM eval e
JOIN fct_backtest_timeline t ON t.cert = e.cert AND t.report_date = e.eval_date
LEFT JOIN first_flags ff ON ff.cert = e.cert
LEFT JOIN window_stats w ON w.cert = e.cert
LEFT JOIN ref_quarter q1 ON q1.report_date = ff.first_red_flag_date
LEFT JOIN ref_quarter q2 ON q2.report_date = ff.first_svb_pattern_date;


CREATE OR REPLACE TABLE fct_backtest_cross_section AS
WITH x AS (
    SELECT r.cert, r.short_name,
           CASE WHEN b.backtest_role IS NULL THEN 'top-20' ELSE b.backtest_role END AS bank_group,
           r.composite_rating, r.composite_score, r.s_rating, r.l_rating,
           p.unrealized_loss_pct_cet1, st.cet1_ratio_post_economic AS econ_cet1_after_200bp,
           m.uninsured_deposit_pct,
           EXISTS (SELECT 1 FROM fct_camels_watchlist w
                   WHERE w.cert = r.cert AND w.report_date = r.report_date AND w.flag_id = 'EW5') AS svb_pattern
    FROM fct_camels_rating r
    JOIN ref_bank b USING (cert)
    JOIN fct_bank_metrics m USING (cert, report_date)
    LEFT JOIN fct_securities_position p USING (cert, report_date)
    LEFT JOIN fct_stress_test st ON st.cert = r.cert AND st.report_date = r.report_date
                                AND st.scenario_id = 'RATE_200'
    WHERE r.report_date = DATE '2022-12-31'
)
SELECT x.*,
       rank() OVER (ORDER BY composite_score DESC)                         AS rank_composite,   -- 1 = weakest
       rank() OVER (ORDER BY econ_cet1_after_200bp ASC NULLS LAST)          AS rank_econ_cet1,   -- 1 = least capital left
       rank() OVER (ORDER BY uninsured_deposit_pct DESC NULLS LAST)         AS rank_uninsured,   -- 1 = most uninsured
       count(*) OVER ()                                                     AS banks
FROM x;

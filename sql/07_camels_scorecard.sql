-- =============================================================================
-- 07_camels_scorecard.sql
-- CAMELS-style credit scorecard: a 1-5 rating per component and a composite,
-- for every bank and quarter, plus rating migration and an early-warning list.
--
--   ref_camels_component   components, weights, and why M / S are (not yet) scored
--   ref_camels_metric      metric -> component, direction, smoothing, 1-5 band cut-offs
--   fct_camels_metric_score  bank x quarter x metric: value scored, 1-5 score
--   fct_camels_component     bank x quarter x component: score, rating, peer percentile
--   fct_camels_rating        bank x quarter: C/A/E/L ratings, composite, migration
--   fct_camels_watchlist     early-warning flags, one row per bank x quarter x flag
--
-- Scale follows CAMELS: 1 = strong ... 5 = critical (lower is better).
--
-- Design choices
--   * ABSOLUTE bands, not peer percentiles, drive the rating. A percentile always
--     puts somebody in the bottom decile, even when every bank is healthy, and
--     would rate a bank "fine" in a quarter when the whole sector deteriorates.
--     The peer percentile is kept beside each rating as relative context.
--   * Band cut-offs are analyst judgment anchored to regulatory lines where one
--     exists (CET1 6.5% / Tier 1 leverage 5% / total capital 10% = PCA "well
--     capitalized" -> below it scores 5). They live in ref_camels_metric so they
--     can be reviewed and changed in one place.
--   * Flow metrics (ROA, efficiency, NCO rate) are scored on a trailing 4-quarter
--     average, so one-off quarters (a securities gain, a merger quarter) do not
--     swing the rating on their own.
--   * Composite = weighted average of component scores, rounded, with a
--     weakest-link rule: the composite can be at most one notch better than the
--     worst of C, A and L. A bank with a critical liquidity profile is not
--     "strong" because its capital is high. Earnings is left out of the rule:
--     an earnings hit is absorbed by capital, and one-offs (Truist's non-cash
--     goodwill impairment in 2023Q4) would otherwise drive the composite to 4
--     with CET1 untouched. A weak E still shows up in the watchlist (EW3).
--     S is left out for a similar reason: unrealized securities losses become
--     real only if the bank has to sell, which is a liquidity question. The
--     combination is flagged on its own (EW5).
-- =============================================================================

CREATE OR REPLACE TABLE ref_camels_component AS
SELECT * FROM (VALUES
 -- code  name                         weight  in_composite  weakest_link  status
 ('C',   'Capital adequacy',            0.25,  TRUE,  TRUE,  'Scored'),
 ('A',   'Asset quality',               0.25,  TRUE,  TRUE,  'Scored'),
 ('M',   'Management',                  0.00,  FALSE, FALSE, 'Not rated: needs examiner judgment (governance, risk management, internal controls) that public filings do not show'),
 ('E',   'Earnings',                    0.15,  TRUE,  FALSE, 'Scored'),
 ('L',   'Liquidity',                   0.20,  TRUE,  TRUE,  'Scored'),
 ('S',   'Sensitivity to market risk',  0.15,  TRUE,  FALSE, 'Scored from the securities book and the +200bp rate shock (sql/06)')
) t(component, component_name, weight, in_composite, weakest_link, status);


CREATE OR REPLACE TABLE ref_camels_metric AS
SELECT * FROM (VALUES
 -- metric_code              comp  dir  wt  smoothing   1 if better than / 2 / 3 / 4, else 5   rationale
 ('cet1_ratio_pct',          'C',   1,  1, 'point',    13.0, 11.0,  9.0,  6.5, '<6.5% = below PCA well-capitalized'),
 ('tier1_leverage_pct',      'C',   1,  1, 'point',     9.0,  7.5,  6.0,  5.0, '<5% = below PCA well-capitalized'),
 ('total_rbc_ratio_pct',     'C',   1,  1, 'point',    15.0, 13.0, 11.5, 10.0, '<10% = below PCA well-capitalized'),
 ('noncurrent_loans_pct',    'A',  -1,  1, 'point',     0.5,  1.0,  2.0,  4.0, 'Problem loans already on the books'),
 ('past_due_30_89_pct',      'A',  -1,  1, 'point',     0.5,  1.0,  2.0,  3.0, 'Early-stage delinquency: leads noncurrent loans'),
 ('nco_rate_pct',            'A',  -1,  1, '4q_avg',    0.3,  0.75, 1.5,  3.0, 'Realized losses, trailing 4Q'),
 ('acl_coverage_pct',        'A',   1,  1, 'point',   200.0,130.0, 90.0, 60.0, 'Reserves vs. problem loans: <100% means not fully covered'),
 ('roa_pct',                 'E',   1,  2, '4q_avg',    1.2,  0.9,  0.6,  0.2, 'The earnings outcome: capacity to rebuild capital, trailing 4Q (industry ROA ~1.1%)'),
 ('efficiency_ratio_pct',    'E',  -1,  1, '4q_avg',   55.0, 65.0, 75.0, 90.0, 'Cost cushion, trailing 4Q. Half the weight of ROA: fee / custody models run 65-75% by design'),
 ('liquid_assets_pct',       'L',   1,  1, 'point',    35.0, 25.0, 18.0, 12.0, 'Cash, fed funds / reverse repo and securities on hand'),
 ('uninsured_deposit_pct',   'L',  -1,  1, 'point',    30.0, 45.0, 60.0, 75.0, 'Run-prone funding (the 2023 lesson). Custody banks score high by business model'),
 ('loan_to_deposit_pct',     'L',  -1,  1, 'point',    70.0, 85.0, 95.0,110.0, 'Reliance on non-deposit funding to carry the loan book'),
 ('unrealized_loss_pct_cet1','S',  -1,  1, 'point',    10.0, 25.0, 40.0, 60.0, 'AFS + HTM losses already in the book, as a share of CET1 (gains count as zero loss)'),
 ('econ_cet1_after_200bp',   'S',   1,  1, 'point',    10.5,  9.0,  7.5,  6.5, 'CET1 left after +200bp with all securities marked; <6.5% = below well-capitalized')
) t(metric_code, component, direction, weight, smoothing, band_1, band_2, band_3, band_4, rationale);


-- -----------------------------------------------------------------------------
-- 1. Metric scores
-- Inputs: fct_metrics_long (sql/03) plus fct_sensitivity_metrics (sql/06).
-- ROWS window = last 4 quarters; check XP02 guarantees no quarter is missing.
-- In the first quarters of the window fewer than 4 points exist: n_quarters_used
-- records how many went into the average.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_camels_metric_score AS
WITH sm AS (
    SELECT l.cert, l.report_date, l.quarter_label, l.merger_quarter, l.metric_code, l.metric_name,
           l.value,
           avg(l.value)   OVER w4 AS avg_4q,
           count(l.value) OVER w4 AS n_4q
    FROM (SELECT cert, report_date, quarter_label, merger_quarter, metric_code, metric_name, value
          FROM fct_metrics_long
          UNION ALL
          SELECT cert, report_date, quarter_label, merger_quarter, metric_code, metric_name, value
          FROM fct_sensitivity_metrics) l
    WHERE l.metric_code IN (SELECT metric_code FROM ref_camels_metric)
    WINDOW w4 AS (PARTITION BY l.cert, l.metric_code ORDER BY l.report_date
                  ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)
),
v AS (
    SELECT sm.*, r.component, r.direction, r.weight, r.smoothing,
           r.band_1, r.band_2, r.band_3, r.band_4,
           CASE WHEN r.smoothing = '4q_avg' THEN sm.avg_4q ELSE sm.value END AS scored_value,
           CASE WHEN r.smoothing = '4q_avg' THEN sm.n_4q   ELSE 1          END AS n_quarters_used
    FROM sm JOIN ref_camels_metric r USING (metric_code)
)
SELECT
    cert, report_date, quarter_label, merger_quarter, component, metric_code, metric_name,
    weight, smoothing, value, scored_value, n_quarters_used,
    band_1, band_2, band_3, band_4,
    -- direction flips the comparison so one CASE serves "higher is better" and "lower is better"
    CASE
        WHEN scored_value IS NULL                          THEN NULL
        WHEN direction * scored_value >= direction * band_1 THEN 1
        WHEN direction * scored_value >= direction * band_2 THEN 2
        WHEN direction * scored_value >= direction * band_3 THEN 3
        WHEN direction * scored_value >= direction * band_4 THEN 4
        ELSE 5
    END AS score
FROM v;


-- -----------------------------------------------------------------------------
-- 2. Component scores: weighted average of the component's metric scores
-- (ref_camels_metric.weight; 1 unless stated).
-- A metric with no value (e.g. reserve coverage when a bank has no noncurrent
-- loans) drops out and the others carry the component.
-- Peer percentile: share of the other banks that quarter with a worse score
-- (100 = better than all; ties share the lower value, as in sql/05).
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_camels_component AS
WITH c AS (
    SELECT cert, report_date, quarter_label, component,
           -- rounded so that equal scores tie exactly (float sums depend on row order)
           round(sum(score * weight) / sum(weight) FILTER (WHERE score IS NOT NULL), 4) AS component_score,
           count(score) AS n_metrics_scored,
           -- worst-scored metric; ties go to the higher weight, then metric code
           first(metric_name ORDER BY score DESC NULLS LAST, weight DESC, metric_code) AS weakest_metric
    FROM fct_camels_metric_score
    GROUP BY ALL
)
SELECT c.*,
       cast(floor(component_score + 0.5) AS INTEGER) AS component_rating,   -- round half up
       round(100 * percent_rank() OVER (PARTITION BY report_date, component
                                        ORDER BY component_score DESC), 1) AS peer_percentile
FROM c;


-- -----------------------------------------------------------------------------
-- 3. Composite rating and migration
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_camels_rating AS
WITH wide AS (
    SELECT cert, report_date, quarter_label,
           max(component_score)  FILTER (WHERE component = 'C') AS c_score,
           max(component_score)  FILTER (WHERE component = 'A') AS a_score,
           max(component_score)  FILTER (WHERE component = 'E') AS e_score,
           max(component_score)  FILTER (WHERE component = 'L') AS l_score,
           max(component_score)  FILTER (WHERE component = 'S') AS s_score,
           max(component_rating) FILTER (WHERE component = 'C') AS c_rating,
           max(component_rating) FILTER (WHERE component = 'A') AS a_rating,
           max(component_rating) FILTER (WHERE component = 'E') AS e_rating,
           max(component_rating) FILTER (WHERE component = 'L') AS l_rating,
           max(component_rating) FILTER (WHERE component = 'S') AS s_rating
    FROM fct_camels_component
    GROUP BY ALL
),
comp AS (
    SELECT f.cert, f.report_date,
           -- DECIMAL keeps the weighted sum exact, so equal composites tie regardless of row order
           round(sum(f.component_score::DECIMAL(10, 4) * r.weight::DECIMAL(4, 2))
                 / sum(r.weight::DECIMAL(4, 2)), 4)::DOUBLE AS composite_score,
           max(f.component_rating) FILTER (WHERE r.weakest_link) AS worst_component_rating,
           -- worst-scored component; ties go to the higher weight (C, A before E, L)
           first(f.component ORDER BY f.component_score DESC, r.weight DESC, f.component) AS weakest_component
    FROM fct_camels_component f
    JOIN ref_camels_component r USING (component)
    WHERE r.in_composite AND f.component_score IS NOT NULL
    GROUP BY ALL
),
rated AS (
    SELECT w.*, comp.composite_score, comp.worst_component_rating, comp.weakest_component,
           cast(floor(comp.composite_score + 0.5) AS INTEGER) AS average_rating,
           greatest(cast(floor(comp.composite_score + 0.5) AS INTEGER),
                    comp.worst_component_rating - 1)          AS composite_rating
    FROM wide w JOIN comp USING (cert, report_date)
),
mig AS (
    SELECT r.*,
           lag(composite_rating, 1) OVER wb AS prior_q_rating,
           lag(composite_rating, 4) OVER wb AS prior_y_rating,
           lag(composite_score, 4)  OVER wb AS prior_y_score
    FROM rated r
    WINDOW wb AS (PARTITION BY cert ORDER BY report_date)
)
SELECT
    m.cert, b.short_name, b.bank_name, b.peer_group, b.is_focus_bank,
    m.report_date, m.quarter_label,
    m.c_rating, m.a_rating, m.e_rating, m.l_rating, m.s_rating,
    round(m.c_score, 2) AS c_score, round(m.a_score, 2) AS a_score,
    round(m.e_score, 2) AS e_score, round(m.l_score, 2) AS l_score, round(m.s_score, 2) AS s_score,
    round(m.composite_score, 2) AS composite_score,
    m.average_rating,
    m.composite_rating,
    m.composite_rating > m.average_rating AS weakest_link_applied,
    m.weakest_component,
    round(100 * percent_rank() OVER (PARTITION BY m.report_date ORDER BY m.composite_score DESC), 1)
                                                          AS composite_peer_percentile,
    m.prior_q_rating,
    m.prior_y_rating,
    CASE WHEN m.prior_q_rating IS NULL                 THEN NULL
         WHEN m.composite_rating > m.prior_q_rating   THEN 'Downgrade'
         WHEN m.composite_rating < m.prior_q_rating   THEN 'Upgrade'
         ELSE 'Stable' END                                AS migration_qoq,
    round(m.composite_score - m.prior_y_score, 2)         AS score_change_4q    -- + = deterioration
FROM mig m
JOIN ref_bank b USING (cert);


-- -----------------------------------------------------------------------------
-- 4. Early-warning watchlist
--   EW1  composite downgraded into 3 or worse. As in CAMELS, 1 and 2 are both
--        "satisfactory": a 1 <-> 2 move is a score drifting across 1.5, not a warning
--   EW2  composite score deteriorated by >= 0.5 over 4 quarters (trend, before a downgrade shows)
--   EW3  a component rated 4 or 5 (flagged every quarter until it recovers)
--   EW4  a component rated 3+ that is also in the bottom decile of peers for 2
--        quarters running (bottom decile alone always flags 2 of 20 banks).
--        Flagged once, in the quarter the condition is first met: many relative
--        weaknesses are structural (card lenders' loss rates) and repeating them
--        every quarter would bury new signals.
--   EW5  "SVB pattern": sensitivity rated 4+ (large unrealized losses / thin
--        capital after a rate shock) while uninsured deposits score 4+ (> 60%).
--        Losses that would be realized in a forced sale, at a bank whose
--        depositors have reason to run.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_camels_watchlist AS
WITH comp0 AS (
    SELECT f.*, r.component_name,
           lag(peer_percentile) OVER wc AS prior_peer_percentile,
           coalesce(peer_percentile < 10 AND lag(peer_percentile) OVER wc < 10
                    AND component_rating >= 3, FALSE) AS ew4_condition
    FROM fct_camels_component f JOIN ref_camels_component r USING (component)
    WINDOW wc AS (PARTITION BY cert, component ORDER BY report_date)
),
comp AS (
    SELECT *, ew4_condition AND NOT coalesce(lag(ew4_condition) OVER (PARTITION BY cert, component
                                                                     ORDER BY report_date), FALSE) AS ew4_onset
    FROM comp0
),
flags AS (
    SELECT cert, report_date, quarter_label, 'EW1' AS flag_id, 'Composite downgrade' AS flag_name,
           NULL AS component,
           'Composite rating ' || prior_q_rating || ' -> ' || composite_rating
             || ' (weakest component: ' || weakest_component || ')' AS detail
    FROM fct_camels_rating WHERE migration_qoq = 'Downgrade' AND composite_rating >= 3
    UNION ALL
    SELECT cert, report_date, quarter_label, 'EW2', 'Deteriorating trend', NULL,
           'Composite score ' || printf('%+.2f', score_change_4q) || ' over 4 quarters (now '
             || printf('%.2f', composite_score) || ', rating ' || composite_rating || ')'
    FROM fct_camels_rating WHERE score_change_4q >= 0.5
    UNION ALL
    SELECT cert, report_date, quarter_label, 'EW3', 'Weak component', component,
           component_name || ' rated ' || component_rating || ' (weakest metric: ' || weakest_metric || ')'
    FROM comp WHERE component_rating >= 4
    UNION ALL
    SELECT cert, report_date, quarter_label, 'EW4', 'Bottom decile vs. peers', component,
           component_name || ' at peer percentile ' || peer_percentile || ' (prior quarter '
             || prior_peer_percentile || ')'
    FROM comp WHERE ew4_onset
    UNION ALL
    SELECT s.cert, s.report_date, s.quarter_label, 'EW5', 'Rate-loss + run-risk (SVB pattern)', 'S',
           'Unrealized losses ' || printf('%.0f', ul.value) || '% of CET1, economic CET1 after +200bp '
             || printf('%.1f', ec.value) || '%, uninsured deposits ' || printf('%.0f', u.value) || '%'
    FROM fct_camels_component s
    JOIN fct_camels_metric_score u  ON u.cert = s.cert AND u.report_date = s.report_date
                                   AND u.metric_code = 'uninsured_deposit_pct'
    JOIN fct_camels_metric_score ul ON ul.cert = s.cert AND ul.report_date = s.report_date
                                   AND ul.metric_code = 'unrealized_loss_pct_cet1'
    JOIN fct_camels_metric_score ec ON ec.cert = s.cert AND ec.report_date = s.report_date
                                   AND ec.metric_code = 'econ_cet1_after_200bp'
    WHERE s.component = 'S' AND s.component_rating >= 4 AND u.score >= 4
)
SELECT f.cert, b.short_name, b.peer_group, f.report_date, f.quarter_label,
       f.flag_id, f.flag_name, f.component, f.detail
FROM flags f JOIN ref_bank b USING (cert);

-- =============================================================================
-- 06_stress_test.sql
-- Two stresses on every bank and quarter, and what they do to capital:
--   * Interest-rate shock: parallel +100 / +200 / +300bp on the debt securities book
--   * CRE losses: moderate and severe loss rates by property type
--   * Combined: +200bp and severe CRE together
--
--   ref_stress_parameter        tax rate, calibration window
--   ref_stress_duration         assumed duration per maturity bucket (RC-B Memorandum 2)
--   ref_stress_scenario         scenario definitions
--   ref_stress_cre_loss         loss rates per CRE type and severity
--   fct_duration_calibration    2022 back-test: duration implied by actual losses vs. modeled
--   fct_securities_position     bank x quarter: unrealized losses, modeled duration
--   fct_cre_concentration       bank x quarter: CRE / total capital (interagency guidance tests)
--   fct_stress_test             bank x quarter x scenario: losses, post-stress capital ratios
--   fct_sensitivity_metrics     bank x quarter: inputs to the CAMELS "S" component (sql/07)
--
-- Two capital views
--   Regulatory: what the rules let through to CET1. An AFS loss counts only where
--     AOCI is in CET1 (ref_bank.aoci_in_cet1: Category I-II); HTM losses never count.
--   Economic: every unrealized loss counts, the ones already in the book and the
--     ones the shock adds. This is the question SVB raised in 2023: what is the
--     capital worth if the bank has to sell its securities?
--
-- Simplifications (all conservative or neutral, listed so they can be challenged)
--   * Losses hit CET1 at once, after tax (21%). No offset from the quarter's
--     earnings; fct_stress_test.ppnr_quarters shows how many quarters of
--     pre-provision earnings the loss equals.
--   * RWA and the leverage denominator are held constant.
--   * Rate shock applies only to the securities book. Loans, deposits and hedges
--     are not modeled: the Call Report has no repricing data for them, so net
--     interest income sensitivity is out of scope.
--   * CRE loss rates are applied to the outstanding balance as a one-time loss,
--     without netting the existing allowance (which covers the whole loan book).
-- =============================================================================

CREATE OR REPLACE TABLE ref_stress_parameter AS
SELECT
    0.21              AS tax_rate,               -- federal statutory; state taxes and DTA limits ignored
    DATE '2021-12-31' AS calib_start,            -- rates near the floor
    DATE '2022-12-31' AS calib_end,              -- after the 2022 hiking cycle
    2.73              AS calib_rate_change_pp,   -- 5-year Treasury yield 1.26% (2021-12-31) -> 3.99% (2022-12-30), FRED DGS5
    0.20              AS calib_max_htm_growth;   -- exclude banks whose HTM grew > 20% of debt
                                                 -- securities: AFS->HTM transfers reset amortized
                                                 -- cost, so their observed loss is understated


-- Duration per maturity bucket. Debt securities are reported by remaining maturity
-- (fixed rate) or next repricing date (floating). Mortgage buckets are shortened
-- for prepayment. These are starting points; fct_duration_calibration scales them
-- to what the 2022 rate move actually did.
CREATE OR REPLACE TABLE ref_stress_duration AS
SELECT * FROM (VALUES
 ('SCNM3LES', 'Non-mortgage debt',   '3 months or less',  0.1),
 ('SCNM3T12', 'Non-mortgage debt',   '3-12 months',       0.5),
 ('SCNM1T3',  'Non-mortgage debt',   '1-3 years',         1.9),
 ('SCNM3T5',  'Non-mortgage debt',   '3-5 years',         3.7),
 ('SCNM5T15', 'Non-mortgage debt',   '5-15 years',        7.5),
 ('SCNMOV15', 'Non-mortgage debt',   'over 15 years',    13.0),
 ('SCPT3LES', 'MBS pass-through',    '3 months or less',  0.1),
 ('SCPT3T12', 'MBS pass-through',    '3-12 months',       0.5),
 ('SCPT1T3',  'MBS pass-through',    '1-3 years',         1.8),
 ('SCPT3T5',  'MBS pass-through',    '3-5 years',         3.3),
 ('SCPT5T15', 'MBS pass-through',    '5-15 years',        4.5),
 ('SCPTOV15', 'MBS pass-through',    'over 15 years',     6.0),
 ('SCO3YLES', 'Other MBS (CMO)',     '3 years or less',   1.5),
 ('SCOOV3Y',  'Other MBS (CMO)',     'over 3 years',      4.5)
) t(field_code, asset_class, bucket, duration_years);


CREATE OR REPLACE TABLE ref_stress_scenario AS
SELECT * FROM (VALUES
 -- id          name                          rate shock (bp)  CRE loss set
 ('RATE_100',  'Rates +100bp',                100,             NULL),
 ('RATE_200',  'Rates +200bp',                200,             NULL),
 ('RATE_300',  'Rates +300bp',                300,             NULL),
 ('CRE_MOD',   'CRE losses - moderate',         0,             'MOD'),
 ('CRE_SEV',   'CRE losses - severe',           0,             'SEV'),
 ('COMBINED',  'Rates +200bp + severe CRE',   200,             'SEV')
) t(scenario_id, scenario_name, rate_shock_bp, cre_loss_set);


-- Lifetime loss rates on the outstanding balance. Investor CRE carries the office
-- exposure and gets the highest rate after construction; owner-occupied loans are
-- repaid from the occupant's business and lose least. The severe set is in the
-- range of supervisory severely-adverse CRE loss rates (high single digits overall).
CREATE OR REPLACE TABLE ref_stress_cre_loss AS
SELECT * FROM (VALUES
 ('MOD', 'LNRECONS', 'Construction & land development',   0.05),
 ('MOD', 'LNREMULT', 'Multifamily',                       0.02),
 ('MOD', 'LNRENROT', 'Nonfarm nonresidential - investor', 0.04),
 ('MOD', 'LNRENROW', 'Nonfarm nonresidential - owner-occupied', 0.015),
 ('SEV', 'LNRECONS', 'Construction & land development',   0.15),
 ('SEV', 'LNREMULT', 'Multifamily',                       0.06),
 ('SEV', 'LNRENROT', 'Nonfarm nonresidential - investor', 0.12),
 ('SEV', 'LNRENROW', 'Nonfarm nonresidential - owner-occupied', 0.04)
) t(loss_set, field_code, loan_type, loss_rate);


-- -----------------------------------------------------------------------------
-- 1. Securities position: unrealized gains/losses and modeled duration
--    Unrealized = fair value - amortized cost (negative = loss), $ thousands
--      AFS: SCAF (fair value) - SCAA (amortized cost)
--      HTM: SCHF (fair value) - SCHA (amortized cost)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_securities_position_raw AS
WITH buckets AS (
    SELECT cert, report_date, field_code, value
    FROM (UNPIVOT (SELECT cert, report_date, SCNM3LES, SCNM3T12, SCNM1T3, SCNM3T5, SCNM5T15, SCNMOV15,
                          SCPT3LES, SCPT3T12, SCPT1T3, SCPT3T5, SCPT5T15, SCPTOV15, SCO3YLES, SCOOV3Y
                   FROM stg_call_report)
          ON COLUMNS(* EXCLUDE (cert, report_date)) INTO NAME field_code VALUE value)
),
dur AS (
    SELECT b.cert, b.report_date,
           sum(b.value * d.duration_years) AS duration_dollars,
           sum(b.value) FILTER (WHERE d.bucket IN ('5-15 years', 'over 15 years', 'over 3 years')) AS long_dated
    FROM buckets b JOIN ref_stress_duration d USING (field_code)
    GROUP BY ALL
)
SELECT
    s.cert, s.report_date, s.quarter_label, s.in_analysis_window,
    s.SCRDEBT  AS debt_securities,
    s.SCAF     AS afs_fair_value,
    s.SCAA     AS afs_amortized_cost,
    s.SCHA     AS htm_amortized_cost,
    s.SCHF     AS htm_fair_value,
    s.SCAF - s.SCAA AS afs_unrealized,
    s.SCHF - s.SCHA AS htm_unrealized,
    s.SCAF / nullif(s.SCAF + s.SCHA, 0) AS afs_share,
    d.duration_dollars / nullif(s.SCRDEBT, 0) AS model_duration,
    d.long_dated / nullif(s.SCRDEBT, 0)       AS long_dated_share,
    s.RBCT1C AS cet1_capital,
    s.RBCT1J AS tier1_capital,
    s.RWAJ   AS rwa,
    s.RBCT1J / nullif(s.RBC1AAJ / 100, 0) AS leverage_denominator   -- implied from the reported ratio
FROM stg_call_report s
LEFT JOIN dur d USING (cert, report_date);


-- -----------------------------------------------------------------------------
-- 2. Duration calibration (2022 back-test)
--    implied duration = loss actually taken (% of debt securities) / rate change
--    ratio            = implied / modeled; the median over clean banks scales the model
--    Only the core universe calibrates: in the backtest run, the failed banks' own
--    2022 losses must not shape the model that is then used to judge them.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_duration_calibration AS
SELECT
    a.cert, b.quarter_label AS end_quarter,
    a.model_duration                                                    AS model_duration_start,
    -((b.afs_unrealized + b.htm_unrealized) - (a.afs_unrealized + a.htm_unrealized))
        / ((a.debt_securities + b.debt_securities) / 2)                 AS observed_loss_share,
    -((b.afs_unrealized + b.htm_unrealized) - (a.afs_unrealized + a.htm_unrealized))
        / ((a.debt_securities + b.debt_securities) / 2) / (p.calib_rate_change_pp / 100)
                                                                        AS implied_duration,
    (b.htm_amortized_cost - a.htm_amortized_cost) / nullif(a.debt_securities, 0) AS htm_growth_share,
    (b.htm_amortized_cost - a.htm_amortized_cost) / nullif(a.debt_securities, 0)
        <= p.calib_max_htm_growth
        AND bk.backtest_role IS NULL                                    AS used_in_calibration
FROM fct_securities_position_raw a
JOIN fct_securities_position_raw b ON b.cert = a.cert
JOIN ref_bank bk ON bk.cert = a.cert
CROSS JOIN ref_stress_parameter p
WHERE a.report_date = p.calib_start AND b.report_date = p.calib_end;

CREATE OR REPLACE TABLE ref_duration_calibration AS
SELECT
    -- fall back to 1.0 (use the bucket durations as they are) if no bank qualifies
    coalesce(round(median(implied_duration / nullif(model_duration_start, 0))
                   FILTER (WHERE used_in_calibration), 2), 1.0) AS calibration_factor,
    count(*) FILTER (WHERE used_in_calibration)                 AS banks_used,
    count(*)                                                    AS banks_tested
FROM fct_duration_calibration;


CREATE OR REPLACE TABLE fct_securities_position AS
SELECT r.*,
       c.calibration_factor,
       r.model_duration * c.calibration_factor AS effective_duration,
       -- positive = loss, as a share of CET1
       100.0 * -(r.afs_unrealized + r.htm_unrealized) / nullif(r.cet1_capital, 0) AS unrealized_loss_pct_cet1
FROM fct_securities_position_raw r CROSS JOIN ref_duration_calibration c
WHERE r.in_analysis_window;

DROP TABLE fct_securities_position_raw;


-- -----------------------------------------------------------------------------
-- 3. CRE concentration (2006 interagency guidance on CRE concentrations)
--    Investor CRE = construction + multifamily + nonfarm nonresidential non-owner-occupied.
--    The guidance also counts CRE loans not secured by real estate, which the
--    Call Report does not break out, so the ratio here is a floor.
--    Thresholds: investor CRE >= 300% of total capital (with >= 50% growth over
--    36 months), or construction >= 100% of total capital.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_cre_concentration AS
WITH c AS (
    SELECT cert, report_date, quarter_label, in_analysis_window,
           LNRECONS AS construction, LNREMULT AS multifamily,
           LNRENROT AS nonres_investor, LNRENROW AS nonres_owner_occupied,
           coalesce(LNRECONS,0) + coalesce(LNREMULT,0) + coalesce(LNRENROT,0) AS investor_cre,
           RBCT1J + coalesce(RBCT2, 0) AS total_capital
    FROM stg_call_report
)
SELECT c.* EXCLUDE (in_analysis_window),
       100.0 * investor_cre / nullif(total_capital, 0) AS investor_cre_pct_capital,
       100.0 * construction / nullif(total_capital, 0) AS construction_pct_capital,
       100.0 * (investor_cre / nullif(lag(investor_cre, 12) OVER (PARTITION BY cert ORDER BY report_date), 0) - 1)
                                                         AS investor_cre_growth_36m_pct
FROM c
QUALIFY in_analysis_window;


-- -----------------------------------------------------------------------------
-- 4. Scenario results
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_stress_test AS
WITH ppnr AS (
    -- trailing 4-quarter average pre-provision net revenue, $ thousands
    SELECT cert, report_date,
           avg((net_interest_income_q_mm + noninterest_income_q_mm - noninterest_expense_q_mm) * 1e3)
               OVER (PARTITION BY cert ORDER BY report_date ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)
               AS ppnr_q_avg
    FROM fct_bank_metrics
),
cre AS (
    SELECT s.cert, s.report_date, l.loss_set,
           sum(v.value * l.loss_rate) AS cre_loss
    FROM (UNPIVOT (SELECT cert, report_date, LNRECONS, LNREMULT, LNRENROT, LNRENROW FROM stg_call_report)
          ON COLUMNS(* EXCLUDE (cert, report_date)) INTO NAME field_code VALUE value) v
    JOIN ref_stress_cre_loss l USING (field_code)
    JOIN stg_call_report s USING (cert, report_date)
    GROUP BY ALL
),
base AS (
    SELECT
        p.cert, p.report_date, p.quarter_label, sc.scenario_id, sc.scenario_name, sc.rate_shock_bp,
        b.aoci_in_cet1,
        p.cet1_capital, p.tier1_capital, p.rwa, p.leverage_denominator,
        p.afs_unrealized, p.htm_unrealized, p.effective_duration,
        -- pre-tax losses, $ thousands (positive = loss)
        coalesce(p.effective_duration * sc.rate_shock_bp / 1e4 * p.debt_securities, 0) AS securities_loss,
        coalesce(p.effective_duration * sc.rate_shock_bp / 1e4 * p.debt_securities * p.afs_share, 0) AS afs_loss,
        coalesce(cre.cre_loss, 0) AS cre_loss,
        pp.ppnr_q_avg,
        prm.tax_rate
    FROM fct_securities_position p
    JOIN ref_bank b USING (cert)
    CROSS JOIN ref_stress_scenario sc
    CROSS JOIN ref_stress_parameter prm
    LEFT JOIN cre ON cre.cert = p.cert AND cre.report_date = p.report_date AND cre.loss_set = sc.cre_loss_set
    LEFT JOIN ppnr pp ON pp.cert = p.cert AND pp.report_date = p.report_date
),
hit AS (
    SELECT *,
           securities_loss - afs_loss AS htm_loss,
           (1 - tax_rate) * (cre_loss + CASE WHEN aoci_in_cet1 THEN afs_loss ELSE 0 END) AS regulatory_cet1_hit,
           (1 - tax_rate) * (cre_loss + securities_loss)                                  AS economic_cet1_hit,
           -- unrealized losses already in the book but outside regulatory CET1, after tax
           (1 - tax_rate) * (htm_unrealized + CASE WHEN aoci_in_cet1 THEN 0 ELSE afs_unrealized END)
                                                                                         AS unrecognized_unrealized
    FROM base
)
SELECT
    cert, report_date, quarter_label, scenario_id, scenario_name, rate_shock_bp, aoci_in_cet1,
    securities_loss / 1e3 AS securities_loss_mm,
    afs_loss / 1e3        AS afs_loss_mm,
    htm_loss / 1e3        AS htm_loss_mm,
    cre_loss / 1e3        AS cre_loss_mm,
    (securities_loss + cre_loss) / 1e3 AS total_loss_pretax_mm,
    regulatory_cet1_hit / 1e3          AS regulatory_cet1_hit_mm,
    economic_cet1_hit / 1e3            AS economic_cet1_hit_mm,

    -- Regulatory view
    100.0 * cet1_capital / rwa                                        AS cet1_ratio_start,
    100.0 * (cet1_capital - regulatory_cet1_hit) / rwa                AS cet1_ratio_post_regulatory,
    100.0 * tier1_capital / leverage_denominator                      AS tier1_leverage_start,
    100.0 * (tier1_capital - regulatory_cet1_hit) / leverage_denominator AS tier1_leverage_post_regulatory,

    -- Economic view: start from CET1 with existing unrealized losses recognized
    100.0 * (cet1_capital + unrecognized_unrealized) / rwa                      AS cet1_ratio_economic_start,
    100.0 * (cet1_capital + unrecognized_unrealized - economic_cet1_hit) / rwa  AS cet1_ratio_post_economic,
    100.0 * economic_cet1_hit / rwa                                             AS shock_cet1_drop_pp,

    -- below the PCA well-capitalized line after the stress (CET1 6.5%, Tier 1 leverage 5%)
    100.0 * (cet1_capital - regulatory_cet1_hit) / rwa < 6.5
        OR 100.0 * (tier1_capital - regulatory_cet1_hit) / leverage_denominator < 5.0  AS breach_regulatory,
    100.0 * (cet1_capital + unrecognized_unrealized - economic_cet1_hit) / rwa < 6.5   AS breach_economic,

    -- quarters of pre-provision earnings that the pre-tax loss equals
    CASE WHEN ppnr_q_avg > 0 THEN (securities_loss + cre_loss) / ppnr_q_avg END AS ppnr_quarters
FROM hit;


-- -----------------------------------------------------------------------------
-- 5. Inputs to the CAMELS "S" component (scored in sql/07), long format to match
--    fct_metrics_long.
-- -----------------------------------------------------------------------------
CREATE OR REPLACE TABLE fct_sensitivity_metrics AS
SELECT m.cert, m.report_date, m.quarter_label, m.merger_quarter,
       'unrealized_loss_pct_cet1' AS metric_code,
       'Unrealized securities losses / CET1' AS metric_name,
       p.unrealized_loss_pct_cet1 AS value
FROM fct_bank_metrics m JOIN fct_securities_position p USING (cert, report_date)
UNION ALL
-- Scored on the level left after the shock, not the drop: a securities-heavy bank
-- with low risk weights shows a large drop in ratio points but may still have
-- plenty of capital (Schwab 2026Q2: 30.1% -> 10.4%).
SELECT m.cert, m.report_date, m.quarter_label, m.merger_quarter,
       'econ_cet1_after_200bp',
       'Economic CET1 ratio after +200bp',
       t.cet1_ratio_post_economic
FROM fct_bank_metrics m JOIN fct_stress_test t USING (cert, report_date)
WHERE t.scenario_id = 'RATE_200';

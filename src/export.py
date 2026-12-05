"""
Step 5 - Export Tableau-ready CSVs and a run summary.

output/tableau/
  banks.csv                  bank dimension (short name, peer group, HQ)
  bank_quarter_metrics.csv   one row per bank x quarter, all metrics   -> Overview page
  peer_benchmark.csv         bank x quarter x metric, percentile/rank  -> Overview / peer charts
  focus_scorecard.csv        JPM vs peers, latest quarter               -> Overview KPI tiles
  variance_analysis.csv      bank x quarter x line x QoQ/YoY, commentary -> Variance page
  exception_report.csv       failed / warning checks with triage status -> Exceptions page
  recon_rule_summary.csv     pass/fail counts per rule                  -> Exceptions page
  stress_test.csv            bank x quarter x scenario: losses, capital -> Stress page
  stress_exposures.csv       bank x quarter: unrealized losses, uninsured deposits, EW5, duration, CRE
  camels_ratings.csv         bank x quarter: C/A/E/L/S + composite      -> Credit page
  camels_components.csv      bank x quarter x component (long)          -> Credit page heatmap
  camels_metric_scores.csv   bank x quarter x metric: value, 1-5 score  -> Credit page drill-down
  camels_watchlist.csv       early-warning flags                        -> Credit page
  credit_memo_index.csv      latest quarter: rating, outlook, memo path (written by credit_memo.py)

output/pipeline_summary.md   numbers produced by this run (for README / resume)
"""
import json

import duckdb

from config import (DB_PATH, OUTPUT_DIR, RAW_DIR, TABLEAU_DIR,
                    VARIANCE_AMOUNT_THRESHOLD_K, VARIANCE_PCT_THRESHOLD)

EXPORTS = {
    "banks": "SELECT * FROM ref_bank ORDER BY asset_rank",
    "bank_quarter_metrics": """
        SELECT b.short_name, b.bank_name, b.peer_group, b.is_focus_bank, b.asset_rank, m.*
        FROM fct_bank_metrics m JOIN ref_bank b USING (cert)
        ORDER BY report_date, asset_rank""",
    "peer_benchmark": "SELECT * FROM fct_peer_benchmark ORDER BY report_date, metric_code, peer_rank, short_name",
    "focus_scorecard": "SELECT * FROM fct_focus_scorecard",
    "variance_analysis": """
        SELECT cert, short_name, peer_group, report_date, quarter_label, comparison, prior_date,
               section, line_code, line_name, parent_code, sort_order,
               value / 1e3       AS value_mm,
               prior_value / 1e3 AS prior_value_mm,
               change / 1e3      AS change_mm,
               pct_change, is_material, is_inorganic, structure_events,
               commentary, top_driver_name, top_driver_share
        FROM fct_variance_report
        ORDER BY report_date, short_name, comparison, sort_order""",
    "exception_report": "SELECT * FROM exception_report ORDER BY exception_id",
    "recon_rule_summary": "SELECT * FROM recon_rule_summary ORDER BY rule_id",
    "stress_test": """
        SELECT b.short_name, b.peer_group, t.*
        FROM fct_stress_test t JOIN ref_bank b USING (cert)
        ORDER BY t.report_date, t.scenario_id, b.short_name""",
    "stress_exposures": """
        SELECT b.short_name, b.peer_group, b.aoci_in_cet1, p.cert, p.report_date, p.quarter_label,
               p.debt_securities / 1e3 AS debt_securities_mm,
               p.afs_fair_value / 1e3 AS afs_fair_value_mm, p.htm_amortized_cost / 1e3 AS htm_amortized_cost_mm,
               p.afs_unrealized / 1e3 AS afs_unrealized_mm, p.htm_unrealized / 1e3 AS htm_unrealized_mm,
               p.unrealized_loss_pct_cet1, p.model_duration, p.calibration_factor, p.effective_duration,
               p.long_dated_share,
               m.uninsured_deposit_pct,
               EXISTS (SELECT 1 FROM fct_camels_watchlist w WHERE w.cert = p.cert
                         AND w.report_date = p.report_date AND w.flag_id = 'EW5') AS svb_pattern,
               c.investor_cre / 1e3 AS investor_cre_mm, c.investor_cre_pct_capital,
               c.construction_pct_capital, c.investor_cre_growth_36m_pct
        FROM fct_securities_position p
        JOIN fct_cre_concentration c USING (cert, report_date)
        JOIN fct_bank_metrics m USING (cert, report_date)
        JOIN ref_bank b USING (cert)
        ORDER BY p.report_date, b.short_name""",
    "camels_ratings": "SELECT * FROM fct_camels_rating ORDER BY report_date, composite_score, short_name",
    "camels_components": """
        SELECT b.short_name, b.peer_group, c.cert, c.report_date, c.quarter_label, c.component,
               CASE c.component WHEN 'C' THEN 'Capital' WHEN 'A' THEN 'Asset quality'
                    WHEN 'E' THEN 'Earnings' WHEN 'L' THEN 'Liquidity'
                    WHEN 'S' THEN 'Sensitivity to market risk' END AS component_name,
               c.component_rating, c.component_score, c.peer_percentile, c.weakest_metric,
               r.composite_rating, r.composite_score
        FROM fct_camels_component c
        JOIN fct_camels_rating r USING (cert, report_date)
        JOIN ref_bank b USING (cert)
        ORDER BY c.report_date, b.short_name, c.component""",
    "camels_metric_scores": """
        SELECT b.short_name, s.cert, s.report_date, s.quarter_label, s.component, s.metric_code,
               s.metric_name, s.weight, s.smoothing, s.value, s.scored_value, s.n_quarters_used,
               s.band_1, s.band_2, s.band_3, s.band_4, s.score
        FROM fct_camels_metric_score s JOIN ref_bank b USING (cert)
        ORDER BY s.report_date, b.short_name, s.component, s.metric_code""",
    "camels_watchlist": """SELECT * FROM fct_camels_watchlist
                          ORDER BY report_date, short_name, flag_id, component, detail""",
}


def export_csvs(con) -> dict:
    TABLEAU_DIR.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, sql in EXPORTS.items():
        df = con.sql(sql).df()
        df.to_csv(TABLEAU_DIR / f"{name}.csv", index=False)
        counts[name] = len(df)
    return counts


def md_table(df) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in df.itertuples(index=False):
        cells = []
        for v in row:
            if isinstance(v, float):
                cells.append(f"{v:,.2f}")
            else:
                cells.append("" if v is None else str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def write_summary(con, counts: dict) -> None:
    manifest = json.loads((RAW_DIR / "manifest.json").read_text())
    one = lambda sql: con.sql(sql).fetchall()[0][0]

    n_banks = one("SELECT count(*) FROM ref_bank")
    n_q = one("SELECT count(*) FROM ref_quarter WHERE in_analysis_window")
    q_first = one("SELECT min(quarter_label) FROM ref_quarter WHERE in_analysis_window")
    q_last = one("SELECT max(quarter_label) FROM ref_quarter WHERE in_analysis_window")
    n_records = one("SELECT count(*) FROM stg_call_report WHERE in_analysis_window")
    n_points = one("""SELECT count(*) FROM stg_call_report_long l
                      JOIN ref_quarter q USING (report_date) WHERE q.in_analysis_window""")
    n_fields = one("SELECT count(*) FROM ref_field")
    n_rules = one("SELECT count(*) FROM ref_check_rule")
    n_evals = one("SELECT count(*) FROM recon_results")
    n_exc = one("SELECT count(*) FROM exception_report")
    n_open = one("SELECT count(*) FROM exception_report WHERE resolution_status LIKE 'Open%'")
    n_lines = one("SELECT count(*) FROM ref_line_item")
    n_var = one("SELECT count(*) FROM fct_variance")
    n_mat = one("SELECT count(*) FROM fct_variance WHERE is_material")
    n_driver = one("SELECT count(*) FROM fct_variance_commentary WHERE top_driver_code IS NOT NULL")
    n_inorg = one("SELECT count(*) FROM fct_variance_commentary WHERE is_inorganic")

    by_sev = con.sql("""
        SELECT severity, status, resolution_status, count(*) AS exceptions
        FROM exception_report
        GROUP BY severity, status, resolution_status
        ORDER BY CASE severity WHEN 'CRITICAL' THEN 1 WHEN 'HIGH' THEN 2 WHEN 'MEDIUM' THEN 3 ELSE 4 END,
                 status, resolution_status""").df()
    rules = con.sql("""SELECT rule_id, rule_name, records_tested, passed, warnings, failed
                       FROM recon_rule_summary ORDER BY rule_id""").df()
    open_exc = con.sql("""
        SELECT rule_id, short_name, quarter_label, severity, detail
        FROM exception_report WHERE resolution_status LIKE 'Open%' AND rule_id <> 'RS01'
        ORDER BY report_date, rule_id, short_name, detail""").df()
    rs01 = con.sql("""
        SELECT short_name, count(*) AS quarters_flagged, min(quarter_label) AS first_q, max(quarter_label) AS last_q
        FROM exception_report WHERE rule_id = 'RS01' GROUP BY 1 ORDER BY 2 DESC, 1""").df()
    score = con.sql("""
        SELECT category, metric_name,
               round(value, 2) AS jpm, round(peer_median, 2) AS peer_median,
               peer_rank || ' / ' || peer_count AS rank, peer_percentile AS percentile, standing
        FROM fct_focus_scorecard""").df()
    calib = con.sql("SELECT * FROM ref_duration_calibration").df()
    calib_banks = con.sql("""
        SELECT b.short_name, round(c.model_duration_start, 2) AS modeled_duration,
               round(c.implied_duration, 2) AS implied_duration,
               round(c.implied_duration / c.model_duration_start, 2) AS ratio,
               round(100 * c.htm_growth_share, 0) AS htm_growth_pct_of_debt, c.used_in_calibration
        FROM fct_duration_calibration c JOIN ref_bank b USING (cert)
        ORDER BY ratio, b.short_name""").df()
    stress_latest = con.sql("""
        SELECT b.short_name,
               round(p.unrealized_loss_pct_cet1, 1) AS unrealized_loss_pct_cet1,
               round(max(t.cet1_ratio_start), 1) AS cet1,
               round(max(t.cet1_ratio_post_regulatory) FILTER (WHERE t.scenario_id = 'RATE_200'), 1) AS reg_after_200bp,
               round(max(t.cet1_ratio_economic_start), 1) AS economic_cet1,
               round(max(t.cet1_ratio_post_economic) FILTER (WHERE t.scenario_id = 'RATE_200'), 1) AS econ_after_200bp,
               round(max(t.cet1_ratio_post_regulatory) FILTER (WHERE t.scenario_id = 'CRE_SEV'), 1) AS after_severe_cre,
               round(max(t.ppnr_quarters) FILTER (WHERE t.scenario_id = 'CRE_SEV'), 1) AS cre_loss_in_ppnr_qtrs,
               round(c.investor_cre_pct_capital, 0) AS investor_cre_pct_capital
        FROM fct_stress_test t
        JOIN fct_securities_position p USING (cert, report_date)
        JOIN fct_cre_concentration c USING (cert, report_date)
        JOIN ref_bank b USING (cert)
        WHERE t.report_date = (SELECT max(report_date) FROM fct_stress_test)
        GROUP BY b.short_name, p.unrealized_loss_pct_cet1, c.investor_cre_pct_capital
        ORDER BY econ_after_200bp, b.short_name""").df()
    breaches = con.sql("""
        SELECT scenario_id, any_value(scenario_name) AS scenario,
               count(*) FILTER (WHERE breach_regulatory) AS bank_quarters_below_well_cap_regulatory,
               count(*) FILTER (WHERE breach_economic)   AS bank_quarters_below_6_5_economic,
               count(DISTINCT cert) FILTER (WHERE breach_economic) AS banks_economic
        FROM fct_stress_test GROUP BY 1 ORDER BY 1""").df()
    camels_latest = con.sql("""
        SELECT short_name, c_rating AS C, a_rating AS A, e_rating AS E, l_rating AS L, s_rating AS S,
               composite_score, composite_rating, weakest_component, composite_peer_percentile,
               migration_qoq
        FROM fct_camels_rating
        WHERE report_date = (SELECT max(report_date) FROM fct_camels_rating)
        ORDER BY composite_score, short_name""").df()
    camels_dist = con.sql("""
        SELECT composite_rating, count(*) AS bank_quarters, count(DISTINCT cert) AS banks
        FROM fct_camels_rating GROUP BY 1 ORDER BY 1""").df()
    watch_counts = con.sql("""
        SELECT flag_id, flag_name, count(*) AS flags, count(DISTINCT cert) AS banks
        FROM fct_camels_watchlist GROUP BY ALL ORDER BY flag_id""").df()
    watch_key = con.sql("""
        SELECT short_name, quarter_label, flag_id, detail
        FROM fct_camels_watchlist WHERE flag_id IN ('EW1', 'EW2', 'EW5')
        ORDER BY report_date, short_name, flag_id, detail""").df()
    focus_var = con.sql("""
        SELECT quarter_label, commentary FROM fct_variance_report
        WHERE cert = 628 AND comparison = 'QoQ' AND is_material AND parent_code IS NULL
          AND report_date = (SELECT max(report_date) FROM fct_variance_report)
        ORDER BY sort_order""").df()

    out = [
        "# Pipeline run summary",
        "",
        f"_Auto-generated by `src/export.py`. Data extracted {manifest['extracted_at_utc']} "
        f"from {manifest['api_base']}. Latest quarter: {q_last}._",
        "",
        "## Scale",
        "",
        f"- Banks: **{n_banks}** (largest U.S. insured banks by total assets at {q_last})",
        f"- Quarters analysed: **{n_q}** ({q_first} - {q_last}); 2017 also pulled as the YoY base",
        f"- Bank-quarter filings in window: **{n_records:,}**; Call Report fields per filing: **{n_fields}**",
        f"- Data points (bank x quarter x field) in window: **{n_points:,}**",
        "",
        "## Reconciliation & data integrity",
        "",
        f"- **{n_rules}** automated rules, **{n_evals:,}** rule evaluations",
        f"- **{n_exc}** exceptions (FAIL or WARN); **{n_exc - n_open}** auto-explained by a merger / "
        f"acquisition in the same quarter, **{n_open}** open for review",
        "",
        md_table(by_sev),
        "",
        "### Results by rule",
        "",
        md_table(rules),
        "",
        "### Open exceptions (excluding RS01)",
        "",
        md_table(open_exc),
        "",
        "### RS01 - insured + uninsured deposit estimates vs. domestic deposits (>10% gap)",
        "",
        md_table(rs01),
        "",
        "## Variance analysis",
        "",
        f"- {n_lines} line items x {n_banks} banks x {n_q} quarters x (QoQ, YoY) = **{n_var:,}** variances computed",
        f"- Materiality: |change| >= {VARIANCE_PCT_THRESHOLD:.0%} **and** >= "
        f"${VARIANCE_AMOUNT_THRESHOLD_K / 1e6:,.0f}B -> **{n_mat:,}** material variances",
        f"- Driver-based commentary (named components) for **{n_driver:,}**; "
        f"**{n_inorg:,}** material variances coincide with a merger/acquisition",
        "",
        "### JPM - material top-level QoQ moves, latest quarter",
        "",
        md_table(focus_var),
        "",
        f"## JPM vs. peers - {q_last}",
        "",
        md_table(score),
        "",
        "## Stress test",
        "",
        "### Duration calibration (2021Q4 -> 2022Q4, 5-year Treasury +2.73pp)",
        "",
        md_table(calib),
        "",
        md_table(calib_banks),
        "",
        f"### Results - {q_last}",
        "",
        "CET1 ratios in %. Regulatory view: AFS losses count only where AOCI is in CET1. "
        "Economic view: all unrealized securities losses count.",
        "",
        md_table(stress_latest),
        "",
        "### Bank-quarters below the line after stress, all quarters",
        "",
        md_table(breaches),
        "",
        "## CAMELS-style scorecard",
        "",
        "Ratings 1 (strong) to 5 (critical). C, A, E, L, S scored on absolute bands "
        "(`ref_camels_metric`); M not rated.",
        "",
        f"### Ratings - {q_last}",
        "",
        md_table(camels_latest),
        "",
        "### Composite rating distribution, all bank-quarters",
        "",
        md_table(camels_dist),
        "",
        "### Early-warning watchlist",
        "",
        md_table(watch_counts),
        "",
        "Downgrades into 3+ (EW1), deteriorating trends (EW2) and the SVB pattern (EW5):",
        "",
        md_table(watch_key),
        "",
        "## Tableau extracts",
        "",
        md_table(__import__("pandas").DataFrame(
            [{"file": f"output/tableau/{k}.csv", "rows": v} for k, v in counts.items()])),
        "",
    ]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "pipeline_summary.md").write_text("\n".join(out), encoding="utf-8")


def main() -> None:
    with duckdb.connect(str(DB_PATH)) as con:
        counts = export_csvs(con)
        write_summary(con, counts)
    for k, v in counts.items():
        print(f"  {k + '.csv':<28} {v:>8,} rows")
    print(f"  summary -> {OUTPUT_DIR / 'pipeline_summary.md'}")


if __name__ == "__main__":
    main()

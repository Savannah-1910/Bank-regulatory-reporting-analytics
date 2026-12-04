"""
Backtest run: score the banks that failed in 2023-24, and regional banks that
came under the same pressure and survived, with the unchanged pipeline.

    python run_pipeline.py --backtest                 # pull backtest banks + rebuild
    python run_pipeline.py --backtest --skip-extract  # rebuild from data/raw_backtest

extract()  builds data/raw_backtest from the main snapshot (top-20 records copied
           as they are, so peer context and calibration match the main run) plus
           the BACKTEST_BANKS pulled from the FDIC API for the same quarters.
export()   writes output/backtest/*.csv and output/backtest/backtest_summary.md.

Must run with PIPELINE_SCOPE=backtest (run_pipeline.py sets it).
"""
import json
import shutil
from datetime import datetime, timezone

import duckdb
import pandas as pd

from config import (BACKTEST_BANKS, DB_PATH, FIELDS, ID_FIELDS, MAIN_RAW_DIR,
                    OUTPUT_DIR, RAW_DIR, SCOPE)
from export import md_table
from extract import _get_all

SNAPSHOT_FILES = ["financials.json", "institutions.json", "universe.json", "structure_history.json"]


def _check_scope() -> None:
    if SCOPE != "backtest":
        raise RuntimeError("backtest.py needs PIPELINE_SCOPE=backtest (use run_pipeline.py --backtest)")


def extract() -> None:
    _check_scope()
    main_manifest = json.loads((MAIN_RAW_DIR / "manifest.json").read_text())
    start, end = main_manifest["extract_start"], main_manifest["latest_report_date"]
    certs = list(BACKTEST_BANKS)
    cert_filter = " OR ".join(str(c) for c in certs)

    financials = _get_all("financials", {
        "filters": f"CERT:({cert_filter}) AND REPDTE:[{start} TO {end}]",
        "fields": ",".join(ID_FIELDS + list(FIELDS)),
        "sort_by": "REPDTE", "sort_order": "ASC",
    })
    institutions = _get_all("institutions", {
        "filters": f"CERT:({cert_filter})",
        # ENDEFYMD + CHANGEC1 give the closing date and why (211 = failure)
        "fields": "CERT,NAME,CITY,STALP,NAMEHCR,BKCLASS,CHARTER,REGAGNT,ESTYMD,ACTIVE,ENDEFYMD,CHANGEC1",
    })
    history = _get_all("history", {
        "filters": (f"CERT:({cert_filter}) AND ORG_ROLE_CDE:FI AND "
                    f"CHANGECODE:(810 OR 811 OR 820) AND EFFDATE:[{start[:4]}-01-01 TO {end[:4]}-12-31]"),
        "fields": "CERT,INSTNAME,EFFDATE,CHANGECODE,CHANGECODE_DESC,OUT_INSTNAME,OUT_CERT",
        "sort_by": "EFFDATE", "sort_order": "ASC",
    })
    # Backtest banks are outside the top-20 ranking: latest filing name and size, no rank
    latest = {}
    for r in sorted(financials, key=lambda r: str(r["REPDTE"])):
        latest[int(r["CERT"])] = r
    universe = [{"NAMEFULL": latest[c]["NAMEFULL"], "ASSET": latest[c]["ASSET"], "CERT": c,
                 "ID": f"{c}_{latest[c]['REPDTE']}", "ASSET_RANK": None} for c in certs if c in latest]
    missing = set(certs) - set(latest)
    if missing:
        raise RuntimeError(f"no filings returned for backtest banks {sorted(missing)}")

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    added = {"financials.json": financials, "institutions.json": institutions,
             "universe.json": universe, "structure_history.json": history}
    for name in SNAPSHOT_FILES:
        rows = json.loads((MAIN_RAW_DIR / name).read_text()) + added[name]
        (RAW_DIR / name).write_text(json.dumps(rows, indent=None if name == "financials.json" else 1))
    shutil.copy(MAIN_RAW_DIR / "risview_properties.yaml", RAW_DIR / "risview_properties.yaml")

    manifest = {**main_manifest,
                "backtest_extracted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "backtest_banks": {str(c): BACKTEST_BANKS[c][0] for c in certs},
                "backtest_record_count": len(financials),
                "record_count": main_manifest["record_count"] + len(financials)}
    (RAW_DIR / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"Pulled {len(financials)} filings for {len(latest)} backtest banks; "
          f"top-20 records copied from {MAIN_RAW_DIR.name}/")


EXPORTS = {
    "backtest_summary": "SELECT * FROM fct_backtest_summary ORDER BY backtest_role, failure_date, short_name",
    "backtest_timeline": "SELECT * FROM fct_backtest_timeline ORDER BY backtest_role, short_name, report_date",
    "backtest_cross_section_2022q4": "SELECT * FROM fct_backtest_cross_section ORDER BY rank_composite, short_name",
}


def export() -> None:
    _check_scope()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(DB_PATH)) as con:
        for name, sql in EXPORTS.items():
            con.sql(sql).df().to_csv(OUTPUT_DIR / f"{name}.csv", index=False)
        write_summary(con)
    print(f"  backtest outputs -> {OUTPUT_DIR}")


def write_summary(con) -> None:
    q = lambda sql: con.sql(sql).df()
    calib = q("SELECT * FROM ref_duration_calibration")
    summary = q("""
        SELECT short_name, backtest_role AS role, coalesce(failure_date::VARCHAR, '') AS failure_date, eval_quarter,
               composite_rating AS comp, c_rating AS C, a_rating AS A, e_rating AS E,
               l_rating AS L, s_rating AS S, cet1_pct, unrealized_loss_pct_cet1 AS unreal_pct_cet1,
               econ_cet1_after_200bp AS econ_cet1_200bp, uninsured_deposit_pct AS uninsured_pct,
               flags_at_eval AS flags, coalesce(first_red_flag_quarter, '') AS first_red_flag,
               coalesce(red_flag_lead_months::VARCHAR, '') AS lead_months,
               coalesce(first_svb_pattern_quarter, '') AS first_ew5
        FROM fct_backtest_summary ORDER BY role, failure_date, short_name""")
    false_alarms = q("""
        SELECT short_name, backtest_role AS role, quarters_observed, red_flag_quarters,
               worst_composite_rating, worst_s_rating
        FROM fct_backtest_summary ORDER BY role, short_name""")
    timeline = q("""
        SELECT short_name, quarter_label, months_to_failure AS months_left, composite_rating AS comp,
               c_rating AS C, a_rating AS A, e_rating AS E, l_rating AS L, s_rating AS S,
               round(cet1_ratio_pct, 1) AS cet1, round(unrealized_loss_pct_cet1, 0) AS unreal_pct_cet1,
               round(econ_cet1_after_200bp, 1) AS econ_cet1_200bp,
               round(uninsured_deposit_pct, 0) AS uninsured_pct, flags
        FROM fct_backtest_timeline
        WHERE backtest_role = 'failed' AND report_date < failure_date AND report_date >= DATE '2022-03-31'
        ORDER BY failure_date, short_name, report_date""")
    xs = q("""
        SELECT rank_composite, short_name, bank_group, composite_rating AS comp, composite_score,
               s_rating AS S, l_rating AS L, round(unrealized_loss_pct_cet1, 0) AS unreal_pct_cet1,
               round(econ_cet1_after_200bp, 1) AS econ_cet1_200bp, rank_econ_cet1,
               round(uninsured_deposit_pct, 0) AS uninsured_pct, rank_uninsured, svb_pattern
        FROM fct_backtest_cross_section ORDER BY rank_composite, short_name""")
    ew5 = q("""
        SELECT r.quarter_label,
               count(*) FILTER (WHERE b.backtest_role = 'failed' AND w.cert IS NOT NULL) AS failed_flagged,
               count(*) FILTER (WHERE b.backtest_role = 'failed')                       AS failed_filing,
               count(*) FILTER (WHERE coalesce(b.backtest_role, '') <> 'failed' AND w.cert IS NOT NULL)
                                                                                         AS others_flagged,
               count(*) FILTER (WHERE coalesce(b.backtest_role, '') <> 'failed')        AS others_filing,
               coalesce(string_agg(b.short_name, ', ' ORDER BY b.short_name)
                   FILTER (WHERE coalesce(b.backtest_role, '') <> 'failed' AND w.cert IS NOT NULL), '')
                                                                                         AS others_flagged_names
        FROM fct_camels_rating r
        JOIN ref_bank b USING (cert)
        LEFT JOIN (SELECT DISTINCT cert, report_date FROM fct_camels_watchlist WHERE flag_id = 'EW5') w
               USING (cert, report_date)
        WHERE r.report_date BETWEEN DATE '2021-12-31' AND DATE '2023-12-31'
          AND (b.failure_date IS NULL OR r.report_date < b.failure_date)
        GROUP BY r.quarter_label ORDER BY r.quarter_label""")
    recon = q("""
        SELECT b.short_name, count(*) AS evaluations,
               count(*) FILTER (WHERE r.status = 'FAIL') AS fails,
               count(*) FILTER (WHERE r.status = 'WARN') AS warns,
               coalesce(string_agg(DISTINCT r.rule_id, ', ' ORDER BY r.rule_id)
                   FILTER (WHERE r.status <> 'PASS'), '') AS rules_not_passing
        FROM recon_results r JOIN ref_bank b USING (cert)
        WHERE b.backtest_role IS NOT NULL AND r.rule_id <> 'XP02'
          AND (b.failure_date IS NULL OR r.report_date < b.failure_date)
        GROUP BY b.short_name ORDER BY b.short_name""")

    out = [
        "# Backtest summary",
        "",
        "_Auto-generated by `src/backtest.py`. Same SQL as the main run (sql/06-07); "
        "duration calibrated on the top-20 banks only._",
        "",
        "## Duration calibration (top-20 only)",
        "",
        md_table(calib),
        "",
        "## Each backtest bank at its evaluation date",
        "",
        "Failed banks: last filing before failure. Survivors: 2022Q4. "
        "Red flag = EW1, EW3 or EW5. Lead time counts from the quarter-end of the first red flag.",
        "",
        md_table(summary),
        "",
        "## Red flags 2022Q1-2023Q4 (up to failure)",
        "",
        md_table(false_alarms),
        "",
        "## EW5 (SVB pattern) by quarter: failed banks caught vs. other banks flagged",
        "",
        md_table(ew5),
        "",
        "## Failed banks, quarter by quarter",
        "",
        md_table(timeline),
        "",
        "## All banks at 2022Q4 (last filing before the March 2023 runs)",
        "",
        "rank 1 = weakest composite / least economic capital left after +200bp / most uninsured deposits.",
        "",
        md_table(xs),
        "",
        "## Data checks on backtest banks' filings (excluding XP02 missing-quarter checks)",
        "",
        md_table(recon),
        "",
    ]
    (OUTPUT_DIR / "backtest_summary.md").write_text("\n".join(out), encoding="utf-8")

"""Tests for sql/06_camels_scorecard.sql, run on a small synthetic dataset.

The SQL reads only ref_bank, fct_metrics_long and fct_sensitivity_metrics, so
each test builds those tables in an in-memory DuckDB, runs the real script, and
checks the output.
"""
import sys
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import SQL_DIR  # noqa: E402
from run_sql import render  # noqa: E402

SCORECARD_SQL = render((SQL_DIR / "07_camels_scorecard.sql").read_text(encoding="utf-8"))

QUARTERS = [date(2024, 3, 31), date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31)]

# Every metric in band 1 (strong)
HEALTHY = {
    "cet1_ratio_pct": 14.0, "tier1_leverage_pct": 10.0, "total_rbc_ratio_pct": 16.0,
    "noncurrent_loans_pct": 0.3, "past_due_30_89_pct": 0.3, "nco_rate_pct": 0.1, "acl_coverage_pct": 250.0,
    "roa_pct": 1.5, "efficiency_ratio_pct": 50.0,
    "liquid_assets_pct": 40.0, "uninsured_deposit_pct": 20.0, "loan_to_deposit_pct": 60.0,
    "unrealized_loss_pct_cet1": 0.0, "econ_cet1_after_200bp": 12.0,
}
SENSITIVITY_METRICS = {"unrealized_loss_pct_cet1", "econ_cet1_after_200bp"}
# Every liquidity metric in band 5
WEAK_LIQUIDITY = {"liquid_assets_pct": 5.0, "uninsured_deposit_pct": 90.0, "loan_to_deposit_pct": 130.0}
# Every earnings metric in band 5
WEAK_EARNINGS = {"roa_pct": -1.0, "efficiency_ratio_pct": 110.0}
# Every sensitivity metric in band 5
WEAK_SENSITIVITY = {"unrealized_loss_pct_cet1": 80.0, "econ_cet1_after_200bp": 4.0}


def run(banks: dict[int, list[dict]]) -> duckdb.DuckDBPyConnection:
    """banks: cert -> one dict of metric overrides per quarter (missing quarters = healthy)."""
    rows = []
    for cert, overrides in banks.items():
        for i, q in enumerate(QUARTERS):
            vals = {**HEALTHY, **(overrides[i] if i < len(overrides) else {})}
            for code, v in vals.items():
                rows.append({"cert": cert, "report_date": q, "quarter_label": f"{q.year}Q{(q.month + 2) // 3}",
                             "merger_quarter": False, "metric_code": code, "metric_name": code, "value": v})
    df = pd.DataFrame(rows)
    metrics = df[~df.metric_code.isin(SENSITIVITY_METRICS)]
    sensitivity = df[df.metric_code.isin(SENSITIVITY_METRICS)]
    ref_bank = pd.DataFrame({"cert": list(banks), "short_name": [f"B{c}" for c in banks],
                             "bank_name": [f"Bank {c}" for c in banks], "peer_group": "Test",
                             "is_focus_bank": False})
    con = duckdb.connect()
    con.register("metrics_df", metrics)
    con.register("sens_df", sensitivity)
    con.register("bank_df", ref_bank)
    con.execute("CREATE TABLE fct_metrics_long AS SELECT * FROM metrics_df")
    con.execute("CREATE TABLE fct_sensitivity_metrics AS SELECT * FROM sens_df")
    con.execute("CREATE TABLE ref_bank AS SELECT * FROM bank_df")
    con.execute(SCORECARD_SQL)
    return con


def one(con, sql):
    return con.execute(sql).fetchall()[0][0]


@pytest.mark.parametrize("cet1, expected", [(13.0, 1), (12.99, 2), (11.0, 2), (9.0, 3), (6.5, 4), (6.49, 5)])
def test_higher_is_better_band_edges(cet1, expected):
    con = run({1: [{"cet1_ratio_pct": cet1}]})
    assert one(con, """SELECT score FROM fct_camels_metric_score
                       WHERE metric_code = 'cet1_ratio_pct' AND report_date = '2024-03-31'""") == expected


@pytest.mark.parametrize("noncurrent, expected", [(0.5, 1), (0.51, 2), (4.0, 4), (4.01, 5)])
def test_lower_is_better_band_edges(noncurrent, expected):
    con = run({1: [{"noncurrent_loans_pct": noncurrent}]})
    assert one(con, """SELECT score FROM fct_camels_metric_score
                       WHERE metric_code = 'noncurrent_loans_pct' AND report_date = '2024-03-31'""") == expected


def test_flow_metrics_use_trailing_four_quarter_average():
    # One bad quarter (ROA -0.6) among three at 1.5: the 4Q average is 0.975 -> band 2, not 5
    con = run({1: [{}, {}, {}, {"roa_pct": -0.6}]})
    scored, n, score = con.execute("""
        SELECT scored_value, n_quarters_used, score FROM fct_camels_metric_score
        WHERE metric_code = 'roa_pct' AND report_date = '2024-12-31'""").fetchall()[0]
    assert scored == pytest.approx(0.975)
    assert n == 4
    assert score == 2


def test_weakest_link_caps_composite_for_critical_liquidity():
    # Composite score .25 (C) + .25 (A) + .15 (E) + .20*5 (L) + .15 (S) = 1.8 -> average rating 2,
    # but L = 5 forces at least 4
    con = run({1: [WEAK_LIQUIDITY]})
    score, avg_rating, rating, applied = con.execute("""
        SELECT composite_score, average_rating, composite_rating, weakest_link_applied
        FROM fct_camels_rating WHERE report_date = '2024-03-31'""").fetchall()[0]
    assert score == pytest.approx(1.8)
    assert avg_rating == 2
    assert rating == 4
    assert applied


def test_weak_earnings_alone_does_not_cap_composite_but_is_flagged():
    con = run({1: [WEAK_EARNINGS]})
    assert one(con, "SELECT composite_rating FROM fct_camels_rating WHERE report_date = '2024-03-31'") == 2
    assert one(con, """SELECT count(*) FROM fct_camels_watchlist
                       WHERE flag_id = 'EW3' AND component = 'E' AND report_date = '2024-03-31'""") == 1


def test_downgrade_into_3_or_worse_is_flagged_once():
    # Healthy, then critical liquidity from Q2 onward: one EW1 (Q2), no repeat in Q3/Q4
    con = run({1: [{}, WEAK_LIQUIDITY, WEAK_LIQUIDITY, WEAK_LIQUIDITY]})
    flags = con.execute("SELECT quarter_label FROM fct_camels_watchlist WHERE flag_id = 'EW1'").fetchall()
    assert flags == [("2024Q2",)]


def test_bottom_decile_flag_fires_on_onset_only():
    # Bank 3 has an asset-quality rating of 3 every quarter and is the worst of three banks.
    # The 2-quarter condition is first met in Q2; it still holds in Q3 and Q4 but is not repeated.
    weak_a = {"noncurrent_loans_pct": 2.5, "past_due_30_89_pct": 1.5, "nco_rate_pct": 1.0, "acl_coverage_pct": 100.0}
    con = run({1: [], 2: [], 3: [weak_a] * 4})
    flags = con.execute("""SELECT cert, component, quarter_label FROM fct_camels_watchlist
                           WHERE flag_id = 'EW4'""").fetchall()
    assert flags == [(3, "A", "2024Q2")]


def test_weak_sensitivity_alone_does_not_cap_composite():
    # .25 + .25 + .15 + .20 + .15*5 = 1.6 -> 2; S is outside the weakest-link rule
    con = run({1: [WEAK_SENSITIVITY]})
    s_rating, rating = con.execute("""SELECT s_rating, composite_rating FROM fct_camels_rating
                                      WHERE report_date = '2024-03-31'""").fetchall()[0]
    assert (s_rating, rating) == (5, 2)


def test_svb_pattern_needs_both_rate_losses_and_uninsured_deposits():
    # Bank 1: weak S only. Bank 2: weak S and 70% uninsured deposits (band 4). Only bank 2 is flagged.
    con = run({1: [WEAK_SENSITIVITY], 2: [{**WEAK_SENSITIVITY, "uninsured_deposit_pct": 70.0}]})
    flags = con.execute("""SELECT cert FROM fct_camels_watchlist
                           WHERE flag_id = 'EW5' AND report_date = '2024-03-31'""").fetchall()
    assert flags == [(2,)]

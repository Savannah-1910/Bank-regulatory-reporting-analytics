"""Tests for sql/06_stress_test.sql, run on a small synthetic dataset.

Two banks with identical balance sheets, one with AOCI in CET1 and one without.
Every expected number below is worked out by hand from the inputs, $ thousands.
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

STRESS_SQL = render((SQL_DIR / "06_stress_test.sql").read_text(encoding="utf-8"))

BUCKETS = ["SCNM3LES", "SCNM3T12", "SCNM1T3", "SCNM3T5", "SCNM5T15", "SCNMOV15",
           "SCPT3LES", "SCPT3T12", "SCPT1T3", "SCPT3T5", "SCPT5T15", "SCPTOV15", "SCO3YLES", "SCOOV3Y"]
AOCI_OUT, AOCI_IN = 1, 2
TEST_DATE = "2024-06-30"


def filing(report_date, in_window, htm_fair_value, afs=0.0, htm=100_000.0):
    """$100M of debt securities, all in the 3-5 year non-mortgage bucket (duration 3.7)."""
    row = {b: 0.0 for b in BUCKETS}
    row.update({
        "report_date": report_date, "quarter_label": f"{report_date.year}Q{(report_date.month + 2) // 3}",
        "in_analysis_window": in_window,
        "SCNM3T5": afs + htm, "SCRDEBT": afs + htm,
        "SCAF": afs, "SCAA": afs, "SCHA": htm, "SCHF": htm_fair_value,
        "RBCT1C": 10_000.0, "RBCT1J": 10_000.0, "RBCT2": 2_000.0, "RWAJ": 100_000.0, "RBC1AAJ": 8.0,
        "LNRECONS": 1_000.0, "LNREMULT": 1_000.0, "LNRENROT": 1_000.0, "LNRENROW": 1_000.0,
    })
    return row


@pytest.fixture(scope="module")
def con():
    rows = []
    for cert in (AOCI_OUT, AOCI_IN):
        # Calibration window: unrealized HTM loss goes 0 -> -5,050.5 on $100M.
        # Observed loss 5.0505% / 2.73pp = implied duration 1.85 = 0.5 x modeled 3.7 -> factor 0.5
        rows.append({"cert": cert, **filing(date(2021, 12, 31), False, 100_000.0)})
        rows.append({"cert": cert, **filing(date(2022, 12, 31), False, 94_949.5)})
        # Test quarter: $40M AFS (no unrealized), $60M HTM with a $6M unrealized loss
        rows.append({"cert": cert, **filing(date(2024, 6, 30), True, 54_000.0, afs=40_000.0, htm=60_000.0)})
    stg = pd.DataFrame(rows)
    metrics = pd.DataFrame({
        "cert": [AOCI_OUT, AOCI_IN], "report_date": [date(2024, 6, 30)] * 2, "quarter_label": ["2024Q2"] * 2,
        "merger_quarter": [False] * 2,
        # PPNR = 0.3 + 0.1 - 0.2 = $0.2M = 200 ($K) per quarter
        "net_interest_income_q_mm": [0.3] * 2, "noninterest_income_q_mm": [0.1] * 2,
        "noninterest_expense_q_mm": [0.2] * 2,
    })
    banks = pd.DataFrame({"cert": [AOCI_OUT, AOCI_IN], "aoci_in_cet1": [False, True],
                          "backtest_role": pd.Series([None, None], dtype="string")})

    c = duckdb.connect()
    for name, df in {"stg_call_report": stg, "fct_bank_metrics": metrics, "ref_bank": banks}.items():
        c.register(f"{name}_df", df)
        c.execute(f"CREATE TABLE {name} AS SELECT * FROM {name}_df")
    c.execute(STRESS_SQL)
    return c


def result(con, cert, scenario, column):
    return con.execute(f"""SELECT {column} FROM fct_stress_test
                           WHERE cert = {cert} AND scenario_id = '{scenario}'
                             AND report_date = DATE '{TEST_DATE}'""").fetchall()[0][0]


def test_duration_calibrated_to_2022_losses(con):
    factor, used = con.execute("SELECT calibration_factor, banks_used FROM ref_duration_calibration").fetchall()[0]
    assert factor == pytest.approx(0.5)
    assert used == 2
    assert con.execute(f"""SELECT effective_duration FROM fct_securities_position
                           WHERE cert = 1 AND report_date = DATE '{TEST_DATE}'""").fetchall()[0][0] \
        == pytest.approx(1.85)


def test_rate_shock_loss_split_between_afs_and_htm(con):
    # 1.85 x 2% x $100M = 3,700; AFS share 40% -> 1,480 AFS, 2,220 HTM
    assert result(con, AOCI_OUT, "RATE_200", "securities_loss_mm") * 1e3 == pytest.approx(3_700)
    assert result(con, AOCI_OUT, "RATE_200", "afs_loss_mm") * 1e3 == pytest.approx(1_480)
    assert result(con, AOCI_OUT, "RATE_200", "htm_loss_mm") * 1e3 == pytest.approx(2_220)


def test_regulatory_view_counts_afs_loss_only_when_aoci_is_in_cet1(con):
    # Opt-out bank: rate shock leaves regulatory CET1 at 10%
    assert result(con, AOCI_OUT, "RATE_200", "cet1_ratio_post_regulatory") == pytest.approx(10.0)
    # AOCI bank: AFS loss after tax 0.79 x 1,480 = 1,169.2 -> (10,000 - 1,169.2) / 100,000
    assert result(con, AOCI_IN, "RATE_200", "cet1_ratio_post_regulatory") == pytest.approx(8.8308)
    # Leverage denominator implied from the 8% reported ratio = 125,000
    assert result(con, AOCI_IN, "RATE_200", "tier1_leverage_post_regulatory") == pytest.approx(7.06464)


def test_economic_view_recognizes_existing_and_shock_losses(con):
    # Existing HTM loss after tax 0.79 x 6,000 = 4,740 -> economic start 5.26%
    # Shock after tax 0.79 x 3,700 = 2,923 -> 2.337%, below 6.5%
    assert result(con, AOCI_OUT, "RATE_200", "cet1_ratio_economic_start") == pytest.approx(5.26)
    assert result(con, AOCI_OUT, "RATE_200", "cet1_ratio_post_economic") == pytest.approx(2.337)
    assert result(con, AOCI_OUT, "RATE_200", "breach_economic")
    assert not result(con, AOCI_OUT, "RATE_200", "breach_regulatory")


def test_severe_cre_losses_and_earnings_cover(con):
    # 15% + 6% + 12% + 4% of $1M each = 370; after tax 292.3 hits CET1 in both views
    assert result(con, AOCI_OUT, "CRE_SEV", "cre_loss_mm") * 1e3 == pytest.approx(370)
    assert result(con, AOCI_OUT, "CRE_SEV", "cet1_ratio_post_regulatory") == pytest.approx(9.7077)
    # 370 / 200 per quarter of pre-provision earnings
    assert result(con, AOCI_OUT, "CRE_SEV", "ppnr_quarters") == pytest.approx(1.85)


def test_combined_scenario_adds_rate_and_cre_losses(con):
    assert result(con, AOCI_OUT, "COMBINED", "total_loss_pretax_mm") * 1e3 == pytest.approx(3_700 + 370)


def test_cre_concentration_against_total_capital(con):
    inv, cons = con.execute(f"""SELECT investor_cre_pct_capital, construction_pct_capital
                                FROM fct_cre_concentration
                                WHERE cert = 1 AND report_date = DATE '{TEST_DATE}'""").fetchall()[0]
    # Investor CRE (construction + multifamily + nonres investor) 3,000 / total capital 12,000
    assert inv == pytest.approx(25.0)
    assert cons == pytest.approx(100 * 1_000 / 12_000)


def test_sensitivity_metrics_feed_the_scorecard(con):
    rows = dict(con.execute(f"""SELECT metric_code, value FROM fct_sensitivity_metrics
                                WHERE cert = 1 AND report_date = DATE '{TEST_DATE}'""").fetchall())
    assert rows["unrealized_loss_pct_cet1"] == pytest.approx(60.0)     # 6,000 / 10,000
    assert rows["econ_cet1_after_200bp"] == pytest.approx(2.337)


def test_backtest_banks_do_not_shape_the_calibration():
    # Core bank: implied/modeled = 0.5. Backtest bank: twice the loss -> 1.0.
    # Included, the median would be 0.75; excluded, the factor stays 0.5.
    rows = [
        {"cert": 1, **filing(date(2021, 12, 31), False, 100_000.0)},
        {"cert": 1, **filing(date(2022, 12, 31), False, 94_949.5)},
        {"cert": 9, **filing(date(2021, 12, 31), False, 100_000.0)},
        {"cert": 9, **filing(date(2022, 12, 31), False, 89_899.0)},
    ]
    banks = pd.DataFrame({"cert": [1, 9], "aoci_in_cet1": [False, False],
                          "backtest_role": pd.Series([None, "failed"], dtype="string")})
    metrics = pd.DataFrame(columns=["cert", "report_date", "quarter_label", "merger_quarter",
                                    "net_interest_income_q_mm", "noninterest_income_q_mm",
                                    "noninterest_expense_q_mm"]).astype(
        {"cert": "int64", "report_date": "datetime64[ns]", "quarter_label": "string", "merger_quarter": "bool",
         "net_interest_income_q_mm": "float64", "noninterest_income_q_mm": "float64",
         "noninterest_expense_q_mm": "float64"})
    c = duckdb.connect()
    for name, df in {"stg_call_report": pd.DataFrame(rows), "fct_bank_metrics": metrics, "ref_bank": banks}.items():
        c.register(f"{name}_df", df)
        c.execute(f"CREATE TABLE {name} AS SELECT * FROM {name}_df")
    c.execute(STRESS_SQL)
    used = dict(c.execute("SELECT cert, used_in_calibration FROM fct_duration_calibration").fetchall())
    assert used == {1: True, 9: False}
    assert c.execute("SELECT calibration_factor FROM ref_duration_calibration").fetchall()[0][0] \
        == pytest.approx(0.5)

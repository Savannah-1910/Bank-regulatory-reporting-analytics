"""Tests for the text builders in src/credit_memo.py (no database needed)."""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import credit_memo as cm  # noqa: E402


def test_number_formats():
    assert cm.fmt_value(15.04) == "15.0%"
    assert cm.fmt_value(0.193) == "0.19%"
    assert cm.fmt_value(None) == "n/a"
    assert cm.fmt_bn(4_091_300) == "$4,091.3B"
    assert cm.fmt_bn(278.4) == "$278M"


@pytest.mark.parametrize("filed, shown", [
    ("JPMORGAN CHASE BANK, NATIONAL ASSOCIATION", "JPMorgan Chase Bank, National Association"),
    ("THE BANK OF NEW YORK MELLON", "The Bank of New York Mellon"),
    ("FIRST-CITIZENS BANK & TRUST COMPANY", "First-Citizens Bank & Trust Company"),
    ("U.S. BANK NATIONAL ASSOCIATION", "U.S. Bank National Association"),
    ("CHARLES SCHWAB BANK, SSB", "Charles Schwab Bank, SSB"),
])
def test_display_name(filed, shown):
    assert cm.display_name(filed) == shown


def test_outlook():
    assert cm.outlook(0.0, {"EW1"})[0] == "Negative"
    assert cm.outlook(0.30, set())[0] == "Negative"
    assert cm.outlook(-0.30, set())[0] == "Positive"
    # Improving score but a red flag this quarter: not Positive
    assert cm.outlook(-0.30, {"EW5"})[0] == "Stable"
    assert cm.outlook(0.10, {"EW3"})[0] == "Stable"
    assert cm.outlook(None, set())[0] == "Stable"


def test_migration_phrase():
    assert cm.migration_phrase(2, 2, 2) == "unchanged from last quarter and a year ago"
    assert cm.migration_phrase(4, 3, 3) == "down from 3 last quarter and a year ago"
    assert cm.migration_phrase(3, 3, 2) == "unchanged from last quarter; down from 2 a year ago"
    assert cm.migration_phrase(1, 2, None) == "up from 2 last quarter"
    assert cm.migration_phrase(2, None, None) == "no prior rating in the window"


def test_relative_to_peers_respects_direction():
    # Higher is better (CET1): 12 vs median 10 -> +20%
    assert cm.relative_to_peers(12, 10, 1) == pytest.approx(0.2)
    # Lower is better (NCO rate): 0.5 vs median 0.4 -> 25% worse
    assert cm.relative_to_peers(0.5, 0.4, -1) == pytest.approx(-0.25)
    assert cm.relative_to_peers(1, 0, 1) is None


def metrics_frame(rows):
    df = pd.DataFrame(rows, columns=["metric_code", "metric_name", "smoothing", "scored_value", "score",
                                     "peer_median", "direction"])
    df["rel"] = [cm.relative_to_peers(v, m, d) for v, m, d in
                 zip(df.scored_value, df.peer_median, df.direction)]
    return df


def test_strengths_and_risks_selection():
    m = metrics_frame([
        ("cet1", "CET1 ratio", "point", 15.0, 1, 12.0, 1),              # +25% -> strength
        ("acl", "Reserve coverage", "point", 400.0, 1, 200.0, 1),       # +100% -> first strength
        ("ldr", "Loan-to-deposit ratio", "point", 60.0, 2, 70.0, -1),   # score 2, after the 1s
        ("roa", "ROA", "4q_avg", 1.5, 1, 1.6, 1),                       # scores 1 but below median: not a strength
        ("unins", "Uninsured deposit share", "point", 70.0, 4, 45.0, -1),
        ("lev", "Tier 1 leverage ratio", "point", 6.0, 5, 9.0, 1),
        ("nco", "Net charge-off rate", "4q_avg", 0.6, 3, 0.3, -1),
    ])
    s = cm.strengths(m)
    assert [line.split(" ")[0] for line in s] == ["Reserve", "CET1", "Loan-to-deposit"]
    r = cm.risks(m)
    assert [line.split(" ")[0] for line in r] == ["Tier", "Uninsured", "Net"]
    assert "(trailing 4Q)" in r[2]


def context(ratings, values=None, flags=(), events=""):
    base = {"unrealized_loss_pct_cet1": 10.0, "uninsured_deposit_pct": 40.0, "econ_cet1_after_200bp": 10.0,
            "nco_rate_pct": 0.3, "acl_coverage_pct": 200.0, "roa_pct": 1.0, "cet1_ratio_pct": 12.0,
            "tier1_leverage_pct": 8.0, "investor_cre_pct_capital": 50.0, "construction_pct_capital": 10.0}
    return {"ratings": {**dict.fromkeys("CAELS", 2), **ratings}, "values": {**base, **(values or {})},
            "flag_ids": set(flags), "recent_events": events}


def test_follow_ups_healthy_bank_only_asks_about_management():
    qs = cm.follow_ups(context({}))
    assert len(qs) == 1 and qs[0].startswith("**Management")


def test_follow_ups_svb_pattern_replaces_the_deposit_mix_question():
    qs = cm.follow_ups(context({"S": 5}, {"uninsured_deposit_pct": 94.0, "unrealized_loss_pct_cet1": 104.0},
                               flags={"EW5", "EW3"}))
    assert qs[0].startswith("**Funding under stress")
    assert qs[1].startswith("**Rate risk")
    assert not any(q.startswith("**Deposit mix") for q in qs)
    # Without EW5, a high uninsured share gets its own question
    assert any(q.startswith("**Deposit mix") for q in cm.follow_ups(context({}, {"uninsured_deposit_pct": 70.0})))


def test_follow_ups_cre_names_only_the_threshold_exceeded():
    q = [x for x in cm.follow_ups(context({}, {"investor_cre_pct_capital": 334.0})) if "CRE" in x][0]
    assert "Investor CRE is 334.0%" in q
    assert "construction" not in q


def test_follow_ups_capped_with_management_last():
    qs = cm.follow_ups(context({"S": 5, "A": 3, "E": 5, "C": 4},
                               {"investor_cre_pct_capital": 400.0}, flags={"EW5"}, events="merger"))
    assert len(qs) == cm.MAX_FOLLOW_UPS
    assert qs[0].startswith("**Funding under stress")
    assert qs[-1].startswith("**Management")


def assessment_context(ratings, weakest_link=False, percentile=50.0):
    comps = pd.DataFrame({"component": list(ratings), "component_rating": list(ratings.values()),
                          "component_score": [float(v) for v in ratings.values()],
                          "weakest_metric": ["Metric " + c for c in ratings]})
    row = pd.Series({"composite_rating": 4 if weakest_link else 2, "composite_score": 2.5,
                     "prior_q_rating": 2, "prior_y_rating": 2, "composite_peer_percentile": percentile,
                     "weakest_link_applied": weakest_link,
                     "weakest_component": comps.sort_values("component_score", kind="stable").component.iloc[-1]})
    return {"rating_row": row, "components": comps, "short_name": "TEST", "quarter": "2024Q2",
            "outlook": ("Stable", "no material change in the composite score over 4 quarters")}


def test_assessment_explains_weakest_link_and_uncapped_components():
    text = cm.assessment(assessment_context({"C": 1, "A": 1, "E": 2, "L": 5, "S": 2}, weakest_link=True))
    assert "Weakest-link rule: liquidity is rated 5, so the composite can be no better than 4." in text
    text = cm.assessment(assessment_context({"C": 1, "A": 1, "E": 4, "L": 2, "S": 5}))
    assert "Earnings (4) and sensitivity to market risk (5) are outside the weakest-link rule" in text
    assert "Weakest-link rule:" not in text


def test_assessment_peer_position_at_the_extremes():
    assert "is the weakest of the banks" in cm.assessment(assessment_context(dict.fromkeys("CAELS", 2),
                                                                             percentile=0.0))
    assert "better than 50% of the banks" in cm.assessment(assessment_context(dict.fromkeys("CAELS", 2)))

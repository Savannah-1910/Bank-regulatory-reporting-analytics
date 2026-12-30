"""Unit tests for the expense plan (run: python -m pytest tests)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from expense_plan import (bank_commentary, comp_bridge, plan_bank,  # noqa: E402
                          seasonal_step)


def history(n_years=4, q4_comp_step=0.85, other_spike_at=None):
    """Synthetic bank: flat headcount, comp per FTE drops in Q4 (incentive true-up)."""
    dates = pd.date_range("2018-03-31", periods=4 * n_years, freq="QE")
    rows = []
    for i, d in enumerate(dates):
        rate = 50.0 * (q4_comp_step if d.quarter == 4 else 1.0)
        other = 400.0 * (3 if other_spike_at == i else 1)
        rows.append({"cert": 1, "report_date": d.date(), "quarter_label": f"{d.year}Q{d.quarter}",
                     "year": d.year, "qtr": d.quarter, "is_holdout": False,
                     "fte_end": 1000.0, "comp_per_fte": rate, "PREM": 100.0, "AMORT": 10.0,
                     "OTHER": other})
    h = pd.DataFrame(rows)
    h["fte_avg"] = (h["fte_end"] + h["fte_end"].shift(1)) / 2
    h["COMP"] = h["comp_per_fte"] * h["fte_avg"].fillna(1000.0)
    h["TOTAL"] = h[["COMP", "PREM", "AMORT", "OTHER"]].sum(axis=1)
    return h


def plans(h):
    return pd.DataFrame(plan_bank(h))


def test_seasonal_step_uses_prior_years_only():
    h = history()
    target_year = 2020
    before = seasonal_step(h["comp_per_fte"], h["qtr"], h["year"], 4, target_year)
    h.loc[(h.year >= target_year) & (h.qtr == 4), "comp_per_fte"] = 999.0   # the "future"
    after = seasonal_step(h["comp_per_fte"], h["qtr"], h["year"], 4, target_year)
    assert before == after
    assert abs(before - 0.85) < 1e-9


def test_plan_learns_q4_true_up():
    p = plans(history())
    q4 = p[(p.line_code == "COMP") & (p.quarter_label == "2021Q4")].iloc[0]
    assert abs(q4.driver_plan - q4.actual) < 1e-6       # seasonal step makes the plan exact
    assert abs(q4.run_rate - q4.actual) > 1000          # repeating Q3 misses the true-up


def test_plan_never_sees_the_target_quarter():
    h = history()
    base = plans(h)
    h2 = h.copy()
    last = h2.index[-1]
    h2.loc[last, ["COMP", "PREM", "AMORT", "OTHER", "TOTAL", "comp_per_fte"]] *= 5
    moved = plans(h2)
    key = ["quarter_label", "line_code"]
    a = base[base.quarter_label == h.quarter_label.iloc[-1]].set_index(key)["driver_plan"]
    b = moved[moved.quarter_label == h.quarter_label.iloc[-1]].set_index(key)["driver_plan"]
    assert np.allclose(a, b)


def test_one_off_does_not_become_the_plan():
    h = history(other_spike_at=10)               # 2020Q3 has a 3x one-off in other expense
    p = plans(h)
    nxt = p[(p.line_code == "OTHER") & (p.quarter_label == "2020Q4")].iloc[0]
    assert nxt.driver_plan == 400.0              # median of last three quarters ignores the spike
    assert nxt.run_rate == 1200.0


def test_volume_plus_rate_equals_comp_variance():
    plan = pd.DataFrame([{
        "cert": 1, "report_date": "2026-09-30", "quarter_label": "2026Q3", "is_holdout": True,
        "is_inorganic": False, "line_code": "COMP",
        "plan_fte_avg": 1000.0, "actual_fte_avg": 1040.0,
        "plan_comp_per_fte": 50.0, "actual_comp_per_fte": 48.0,
        "driver_plan": 50_000.0, "actual": 49_920.0, "variance": -80.0,
    }])
    b = comp_bridge(plan).iloc[0]
    assert b.volume_effect == 2_000.0                # +40 FTE at plan rate
    assert b.rate_effect == -2_080.0                 # -2 per FTE on actual headcount
    assert abs(b.volume_effect + b.rate_effect - b.variance) < 1e-9


def lines(total_var, other_var, comp_var, material=True, events=None):
    plan_total = 10_000_000.0
    rows = [("TOTAL", total_var), ("COMP", comp_var), ("OTHER", other_var),
            ("PREM", 0.0), ("AMORT", total_var - comp_var - other_var)]
    return pd.DataFrame([{
        "line_code": c, "variance": v, "actual": plan_total + total_var if c == "TOTAL" else 0.0,
        "driver_plan": plan_total, "variance_pct": total_var / plan_total,
        "is_material": material, "structure_events": events} for c, v in rows])


def test_commentary_names_driver_offset_and_asks_for_10q():
    text = bank_commentary(lines(1_000_000, 1_500_000, -400_000), None)
    assert text.startswith("Expense $11.0B vs plan $10.0B, $1.0B over (10.0%).")
    assert "Mainly other expense $1.5B over; salaries & benefits $400M under." in text
    assert "10-Q" in text


def test_commentary_within_tolerance_and_merger_note():
    text = bank_commentary(lines(-20_000, -5_000, -15_000, material=False,
                                 events="merged FirstBank on 2026-06-18"), None)
    assert "$20M under (0.2%), within threshold." in text
    assert "10-Q" not in text
    assert text.endswith("Plan base predates a structure change (merged FirstBank on 2026-06-18).")

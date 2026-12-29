"""
Step 10 - Noninterest expense plan vs. actual (FP&A view of the same Call Report data).

The question an FP&A analyst answers every quarter: we planned X for expenses, we spent
Y, why? This module rebuilds that loop on public data.

  1. Plan. For each bank, plan the next quarter's noninterest expense line by line using
     only data that would have been available at the time (nothing after the base quarter):
       salaries & benefits  = planned average FTE x planned comp per FTE
                              FTE: base-quarter FTE grown at the median QoQ rate of the
                                   last four quarters
                              comp per FTE: base-quarter rate x the bank's typical
                                   seasonal step for that quarter (median over prior years)
       premises             = base-quarter run rate x typical seasonal step
       amortization, other  = median of the last three quarters ("normalized run rate"):
                              these lines carry one-offs (goodwill impairment, FDIC special
                              assessments, litigation), and one spike should not set the
                              base for the next plan
     The base rule per line was chosen on the rolling backtest (step 4), dollar-weighted;
     the holdout quarter played no part in choosing it.
     Two baselines are scored against the same actuals: last quarter repeated ("run-rate")
     and the same quarter last year ("seasonal naive").

  2. Holdout. The snapshot in data/raw stops at the base quarter. The next quarter's
     actuals are pulled separately into data/raw/expense_actuals.json and are only used
     to score the plan, so the plan cannot have seen them.

  3. Variance. Actual - plan by line, favorable (F) / unfavorable (U) from an expense
     point of view, with compensation split into volume (headcount) and rate (comp per
     FTE) effects:
         volume = (actual avg FTE - plan avg FTE) x plan comp per FTE
         rate   = (actual comp per FTE - plan comp per FTE) x actual avg FTE
     volume + rate = actual comp - plan comp exactly.

  4. Rolling backtest. The same plan is rebuilt one quarter ahead for every quarter in
     the analysis window, so plan accuracy is measured on ~600 bank-quarters rather than
     on one holdout quarter. Quarters touched by a merger or reorganization are reported
     separately: a plan built on the pre-deal base is not expected to know about the deal.

Tables (DuckDB): fct_expense_history, fct_expense_plan, fct_expense_comp_bridge,
fct_expense_accuracy, fct_expense_commentary.
Outputs: output/tableau/expense_plan_vs_actual.csv, expense_plan_accuracy.csv,
output/expense_plan/<quarter>_expense_variance_pack.md

    python src/expense_plan.py --extract   # pull the holdout quarter (network)
    python src/expense_plan.py             # build plan, variance, memo from data on disk
"""
import argparse
import json
from datetime import datetime, timezone

import duckdb
import numpy as np
import pandas as pd

from config import (DB_PATH, FPA_SEASONAL_MIN_YEARS, FPA_VARIANCE_AMOUNT_THRESHOLD_K,
                    FPA_VARIANCE_PCT_THRESHOLD, OUTPUT_DIR, RAW_DIR, TABLEAU_DIR)

HOLDOUT_FILE = RAW_DIR / "expense_actuals.json"
MEMO_DIR = OUTPUT_DIR / "expense_plan"

# Expense lines of the plan: (line code, Call Report field, display name, base rule)
#   drivers   FTE x comp per FTE (salaries only)
#   seasonal  last quarter x median seasonal step
#   median3   median of the last three quarters
# Dollar-weighted error of each candidate rule on the rolling backtest (organic quarters),
# from which these were picked:
#   premises: last 5.0%, last x seasonal 4.8%, median3 5.1%
#   amortization: last 60%, median3 41%   other: last 13.8%, last x seasonal 13.1%, median3 12.0%
LINES = [
    ("COMP",  "ESAL",     "Salaries & benefits", "drivers"),
    ("PREM",  "EPREMAGG", "Premises & equipment", "seasonal"),
    ("AMORT", "EAMINTAN", "Amortization & impairment", "median3"),
    ("OTHER", "EOTHNINT", "All other expense", "median3"),
]
LINE_NAME = {code: name for code, _, name, _ in LINES} | {"TOTAL": "Noninterest expense"}
HOLDOUT_FIELDS = ["NONIX", "NONIXQ", "NIM", "NONII", "NUMEMP"] + [f for _, f, _, _ in LINES]
METHODS = {"driver_plan": "Driver-based plan", "run_rate": "Run-rate (last quarter)",
           "seasonal_naive": "Same quarter last year"}


# ---------------------------------------------------------------------------
# 1. Holdout extract
# ---------------------------------------------------------------------------
def next_quarter_end(yyyymmdd: str) -> str:
    d = pd.Timestamp(yyyymmdd) + pd.offsets.QuarterEnd(1)
    return d.strftime("%Y%m%d")


def extract_holdout() -> None:
    """Pull the quarter after the snapshot (and the base quarter again, see below)."""
    from extract import _get_all   # network helper lives with the main extract

    manifest = json.loads((RAW_DIR / "manifest.json").read_text())
    universe = json.loads((RAW_DIR / "universe.json").read_text())
    base = manifest["latest_report_date"]
    target = next_quarter_end(base)
    certs = " OR ".join(str(b["CERT"]) for b in universe)
    # The base quarter is pulled again with the target: Q3 is de-cumulated as
    # YTD(Q3) - YTD(Q2) from one consistent pull, and comparing this Q2 with the
    # snapshot's Q2 shows whether any bank amended its filing in between.
    rows = _get_all("financials", {
        "filters": f"CERT:({certs}) AND REPDTE:({base} OR {target})",
        "fields": ",".join(["CERT", "REPDTE", *HOLDOUT_FIELDS]),
        "sort_by": "REPDTE", "sort_order": "ASC",
    })
    got = {str(r["REPDTE"]) for r in rows}
    if target not in got:
        print(f"  FDIC has not published {target} yet; no holdout written")
        return
    HOLDOUT_FILE.write_text(json.dumps({
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_report_date": base, "holdout_report_date": target,
        "fields": HOLDOUT_FIELDS, "records": rows,
    }, indent=1))
    print(f"  holdout {target}: {sum(str(r['REPDTE']) == target for r in rows)} banks -> {HOLDOUT_FILE.name}")


# ---------------------------------------------------------------------------
# 2. Expense history (snapshot quarters + holdout quarter)
# ---------------------------------------------------------------------------
def quarter_label(d) -> str:
    d = pd.Timestamp(d)
    return f"{d.year}Q{d.quarter}"


def load_history(con) -> tuple[pd.DataFrame, dict]:
    """One row per bank x quarter: quarterly expense lines, FTE, comp per FTE, revenue."""
    fields = ["NONIX", "NIM", "NONII"] + [f for _, f, _, _ in LINES]
    q = con.sql(f"""
        SELECT cert, report_date, field_code, quarter_value
        FROM stg_income_quarterly
        WHERE field_code IN ({", ".join(f"'{f}'" for f in fields)})
    """).df()
    hist = q.pivot_table(index=["cert", "report_date"], columns="field_code",
                         values="quarter_value").reset_index()
    fte = con.sql("SELECT cert, report_date, NUMEMP AS fte_end FROM stg_call_report").df()
    hist = hist.merge(fte, on=["cert", "report_date"], how="left")
    hist["is_holdout"] = False

    info = {"holdout_quarter": None, "amended_banks": [], "holdout_checks": [], "negative_lines": []}
    hold = json.loads(HOLDOUT_FILE.read_text()) if HOLDOUT_FILE.exists() else None
    snapshot_end = json.loads((RAW_DIR / "manifest.json").read_text())["latest_report_date"]
    if hold and hold["base_report_date"] != snapshot_end:
        # A re-extract moved the snapshot forward: this holdout is now inside the plan's
        # history (or out of step with it), so scoring against it would leak.
        print(f"  ignoring {HOLDOUT_FILE.name}: built for base {hold['base_report_date']}, "
              f"snapshot now ends {snapshot_end}; re-run the extract")
        hold = None
    if hold:
        info["holdout_quarter"] = quarter_label(pd.Timestamp(hold["holdout_report_date"]))
        raw = pd.DataFrame(hold["records"])
        raw["cert"] = raw["CERT"].astype(int)
        raw["report_date"] = pd.to_datetime(raw["REPDTE"].astype(str)).dt.date
        for f in HOLDOUT_FIELDS:
            raw[f] = pd.to_numeric(raw[f], errors="coerce")
        base_d = pd.Timestamp(hold["base_report_date"]).date()
        tgt_d = pd.Timestamp(hold["holdout_report_date"]).date()
        b = raw[raw.report_date == base_d].set_index("cert")
        t = raw[raw.report_date == tgt_d].set_index("cert")
        same_year = pd.Timestamp(tgt_d).year == pd.Timestamp(base_d).year
        row = pd.DataFrame(index=t.index)
        for f in fields:
            row[f] = t[f] - b[f] if same_year else t[f]
        row["fte_end"] = t["NUMEMP"]
        row["report_date"] = tgt_d
        row["is_holdout"] = True
        hist = pd.concat([hist, row.reset_index()], ignore_index=True)

        # Holdout checks: the same tests the main snapshot gets in 02_reconciliation_checks
        snap = con.sql(f"""SELECT cert, NONIX, ESAL FROM stg_call_report
                           WHERE report_date = DATE '{base_d}'""").df().set_index("cert")
        drift = (b[["NONIX", "ESAL"]] - snap[["NONIX", "ESAL"]]).abs().max(axis=1)
        info["amended_banks"] = sorted(drift[drift > 5].index.tolist())
        ident = (t["NONIX"] - t[[f for _, f, _, _ in LINES]].sum(axis=1)).abs()
        ctrl = (row["NONIX"] - t["NONIXQ"]).abs() if same_year else pd.Series(0, index=t.index)
        info["holdout_checks"] = [
            ("IS05 on holdout: NONIX = sum of expense components", int((ident <= 5).sum()), len(t)),
            ("XP01 on holdout: YTD(Q) - YTD(Q-1) = FDIC NONIXQ", int((ctrl <= 5).sum()), len(t)),
            ("Base quarter unchanged since snapshot (no amendment)",
             len(t) - len(info["amended_banks"]), len(t)),
        ]

    hist["report_date"] = pd.to_datetime(hist["report_date"]).dt.date
    hist = hist.rename(columns={f: c for c, f, _, _ in LINES})
    # Total = sum of the four lines, so plan and actual add up the same way. It equals
    # NONIX wherever IS05 passes (every bank-quarter in the snapshot and the holdout).
    hist["TOTAL"] = hist[[c for c, _, _, _ in LINES]].sum(axis=1, min_count=len(LINES))
    hist = hist.drop(columns="NONIX")
    hist = hist.sort_values(["cert", "report_date"]).reset_index(drop=True)
    hist["quarter_label"] = hist["report_date"].map(quarter_label)
    hist["year"] = pd.to_datetime(hist["report_date"]).dt.year
    hist["qtr"] = pd.to_datetime(hist["report_date"]).dt.quarter
    # A negative single-quarter line means the bank moved amounts between lines within the
    # year (YTD(q) < YTD(q-1) for that line). The total still ties; the line split does not.
    lines_ = [c for c, _, _, _ in LINES]
    neg = hist[hist["is_holdout"]].melt(id_vars="cert", value_vars=lines_).query("value < 0")
    info["negative_lines"] = list(neg[["cert", "variable"]].itertuples(index=False, name=None))
    hist["fte_avg"] = (hist["fte_end"] + hist.groupby("cert")["fte_end"].shift(1)) / 2
    hist["comp_per_fte"] = hist["COMP"] / hist["fte_avg"]          # $K per FTE per quarter
    hist["revenue"] = hist["NIM"] + hist["NONII"]
    hist["comp_ratio"] = hist["COMP"] / hist["revenue"]
    return hist, info


# ---------------------------------------------------------------------------
# 3. Plan one quarter ahead
# ---------------------------------------------------------------------------
def seasonal_step(series: pd.Series, qtr: pd.Series, year: pd.Series, target_qtr: int,
                  target_year: int) -> float:
    """Median of value(q) / value(q-1) for quarter `target_qtr` in years before `target_year`."""
    ratio = series / series.shift(1)
    mask = (qtr == target_qtr) & (year < target_year) & np.isfinite(ratio) & (ratio > 0)
    vals = ratio[mask]
    return float(vals.median()) if len(vals) >= FPA_SEASONAL_MIN_YEARS else 1.0


def plan_bank(g: pd.DataFrame) -> list[dict]:
    """One-quarter-ahead plans for one bank (g sorted by date, consecutive quarters)."""
    g = g.reset_index(drop=True)
    out = []
    for i in range(5, len(g)):           # need a base quarter, 4 quarters of FTE growth, t-4
        tgt, base = g.iloc[i], g.iloc[i - 1]
        hist = g.iloc[:i]                # only quarters up to and including the base
        if pd.isna(base["fte_end"]) or pd.isna(base["comp_per_fte"]):
            continue
        growth = (hist["fte_end"] / hist["fte_end"].shift(1) - 1).iloc[-4:].median()
        fte_end_p = base["fte_end"] * (1 + growth)
        fte_avg_p = (base["fte_end"] + fte_end_p) / 2
        s_comp = seasonal_step(hist["comp_per_fte"], hist["qtr"], hist["year"], tgt.qtr, tgt.year)
        rate_p = base["comp_per_fte"] * s_comp
        plan = {"COMP": fte_avg_p * rate_p}
        steps = {"COMP": s_comp}
        for code, _, _, rule in LINES[1:]:
            if rule == "seasonal":
                s = seasonal_step(hist[code], hist["qtr"], hist["year"], tgt.qtr, tgt.year)
                plan[code] = base[code] * s
                steps[code] = s
            else:                        # median3
                plan[code] = hist[code].iloc[-3:].median()
        plan["TOTAL"] = sum(plan[c] for c, _, _, _ in LINES)
        ly = g.iloc[i - 4]
        for code in [c for c, _, _, _ in LINES] + ["TOTAL"]:
            out.append({
                "cert": tgt.cert, "report_date": tgt.report_date, "quarter_label": tgt.quarter_label,
                "base_quarter": base.quarter_label, "is_holdout": bool(tgt.is_holdout),
                "line_code": code, "line_name": LINE_NAME[code],
                "actual": tgt[code], "driver_plan": plan[code],
                "run_rate": base[code], "seasonal_naive": ly[code],
                "seasonal_step": steps.get(code),
                "plan_fte_avg": fte_avg_p if code == "COMP" else None,
                "plan_comp_per_fte": rate_p if code == "COMP" else None,
                "actual_fte_avg": tgt["fte_avg"] if code == "COMP" else None,
                "actual_comp_per_fte": tgt["comp_per_fte"] if code == "COMP" else None,
            })
    return out


def build_plans(hist: pd.DataFrame, con) -> pd.DataFrame:
    rows = []
    for _, g in hist.groupby("cert"):
        rows += plan_bank(g)
    plan = pd.DataFrame(rows)
    window = con.sql("SELECT min(report_date) FROM ref_quarter WHERE in_analysis_window").fetchall()[0][0]
    plan = plan[plan["report_date"] >= window].copy()

    # Structure events in the target quarter or the base quarter make the comparison inorganic
    ev = con.sql("SELECT cert, quarter_end, change_code, event_label FROM ref_structure_event").df()
    ev["quarter_end"] = pd.to_datetime(ev["quarter_end"]).dt.date
    plan["base_date"] = (pd.to_datetime(plan["report_date"]) - pd.offsets.QuarterEnd(1)).dt.date
    def events(r):
        hits = ev[(ev.cert == r.cert) & ev.quarter_end.isin([r.report_date, r.base_date])]
        return "; ".join(dict.fromkeys(hits["event_label"])) or None
    keys = plan[["cert", "report_date", "base_date"]].drop_duplicates()
    keys["structure_events"] = keys.apply(events, axis=1)
    plan = plan.merge(keys, on=["cert", "report_date", "base_date"], how="left")
    plan["is_inorganic"] = plan["structure_events"].notna()

    plan["variance"] = plan["actual"] - plan["driver_plan"]
    plan["variance_pct"] = plan["variance"] / plan["driver_plan"].where(plan["driver_plan"] > 0)
    plan["fav_unfav"] = np.where(plan["variance"] > 0, "U", np.where(plan["variance"] < 0, "F", ""))
    plan["is_material"] = ((plan["variance_pct"].abs() >= FPA_VARIANCE_PCT_THRESHOLD)
                           & (plan["variance"].abs() >= FPA_VARIANCE_AMOUNT_THRESHOLD_K))
    return plan.drop(columns="base_date")


def comp_bridge(plan: pd.DataFrame) -> pd.DataFrame:
    """Volume / rate split of the compensation variance."""
    c = plan[plan["line_code"] == "COMP"].copy()
    c["volume_effect"] = (c["actual_fte_avg"] - c["plan_fte_avg"]) * c["plan_comp_per_fte"]
    c["rate_effect"] = (c["actual_comp_per_fte"] - c["plan_comp_per_fte"]) * c["actual_fte_avg"]
    return c[["cert", "report_date", "quarter_label", "is_holdout", "is_inorganic",
              "plan_fte_avg", "actual_fte_avg", "plan_comp_per_fte", "actual_comp_per_fte",
              "driver_plan", "actual", "variance", "volume_effect", "rate_effect"]]


def accuracy(plan: pd.DataFrame) -> pd.DataFrame:
    """Absolute % error by method, line and scope (organic / inorganic, backtest / holdout)."""
    rows = []
    p = plan[plan["actual"].notna() & (plan["actual"] > 0)]
    scopes = {
        "Rolling backtest, organic quarters": p[~p.is_holdout & ~p.is_inorganic],
        "Rolling backtest, merger / reorg quarters": p[~p.is_holdout & p.is_inorganic],
        "Holdout quarter, organic": p[p.is_holdout & ~p.is_inorganic],
        "Holdout quarter, all banks": p[p.is_holdout],
    }
    for scope, d in scopes.items():
        for code in ["TOTAL"] + [c for c, _, _, _ in LINES]:
            dl = d[d.line_code == code]
            if dl.empty:
                continue
            for m, mname in METHODS.items():
                ok = dl[dl[m].notna()]
                err = (ok["actual"] - ok[m]).abs()
                ape = err / ok["actual"]
                rows.append({"scope": scope, "line_code": code, "line_name": LINE_NAME[code],
                             "method": mname, "bank_quarters": len(ok),
                             # dollar-weighted: total $ missed / total $ spent (the FP&A view;
                             # a 10% miss at a $0.3B bank should not count like one at $25B)
                             "wape_pct": 100 * err.sum() / ok["actual"].sum(),
                             # simple average across bank-quarters (every bank counts equally)
                             "mape_pct": 100 * ape.mean(), "median_ape_pct": 100 * ape.median(),
                             "within_5pct_share": 100 * (ape <= 0.05).mean()})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 4. Commentary
# ---------------------------------------------------------------------------
def fmt_money(k: float, signed: bool = True) -> str:
    """$ thousands -> '+$1.2B' / '-$85M' (same style as variance_commentary)."""
    sign = ("+" if k >= 0 else "-") if signed else ""
    a = abs(k)
    if a >= 1e6:
        return f"{sign}${a / 1e6:,.1f}B"
    return f"{sign}${a / 1e3:,.0f}M"


def line_phrase(code: str, var: float) -> str:
    return f"{LINE_NAME[code].lower()} {fmt_money(var)} {'U' if var > 0 else 'F'}"


def bank_commentary(lines: pd.DataFrame, bridge: pd.Series | None) -> str:
    """One paragraph per bank: total vs plan, then the lines that explain it."""
    tot = lines.set_index("line_code").loc["TOTAL"]
    verdict = ("unfavorable" if tot.variance > 0 else "favorable") if tot.is_material else "within tolerance"
    text = (f"Noninterest expense {fmt_money(tot.actual, False)} vs plan {fmt_money(tot.driver_plan, False)}: "
            f"{fmt_money(tot.variance)} ({tot.variance_pct:+.1%}), {verdict}.")
    comps = lines[lines.line_code != "TOTAL"].copy()
    comps["abs"] = comps["variance"].abs()
    same = comps[comps["variance"] * tot.variance > 0].sort_values("abs", ascending=False)
    opp = comps[comps["variance"] * tot.variance < 0].sort_values("abs", ascending=False)
    if tot.variance != 0 and not same.empty:
        parts = []
        for r in same.head(2).itertuples():
            if r.abs < 0.10 * abs(tot.variance) and parts:
                break
            phrase = line_phrase(r.line_code, r.variance)
            if r.line_code == "COMP" and bridge is not None:
                phrase += (f" (headcount {fmt_money(bridge.volume_effect)}, "
                           f"comp per FTE {fmt_money(bridge.rate_effect)})")
            parts.append(phrase)
        text += " Driven by " + " and ".join(parts)
        if not opp.empty and opp.iloc[0]["abs"] >= 0.10 * abs(tot.variance):
            text += ", partly offset by " + line_phrase(opp.iloc[0].line_code, opp.iloc[0].variance)
        text += "."
        if same.iloc[0].line_code in ("OTHER", "AMORT") and tot.is_material:
            text += (" The Call Report does not break this line down further - check the bank's "
                     "10-Q for one-off items (litigation, impairment, FDIC assessments).")
    if isinstance(tot.structure_events, str):
        text += f" Note: bank {tot.structure_events} - the plan was built on the pre-event base."
    return text


# ---------------------------------------------------------------------------
# 5. Memo
# ---------------------------------------------------------------------------
def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(lines)


def write_memo(plan, bridge, acc, comm, banks, info) -> str | None:
    hq = info["holdout_quarter"]
    if hq is None:
        return None
    h = plan[plan.is_holdout]
    tot = h[h.line_code == "TOTAL"].merge(banks, on="cert")
    base_q = tot["base_quarter"].iloc[0]
    org = acc[acc.scope == "Rolling backtest, organic quarters"]
    org_tot = org[org.line_code == "TOTAL"].set_index("method")
    hold_tot = acc[(acc.scope == "Holdout quarter, organic") & (acc.line_code == "TOTAL")].set_index("method")

    def b(x):
        return f"{x / 1e6:,.2f}"
    table = tot.sort_values("actual", ascending=False).assign(**{
        "Bank": lambda d: d.short_name,
        "Plan ($B)": lambda d: d.driver_plan.map(b),
        "Actual ($B)": lambda d: d.actual.map(b),
        "Var ($M)": lambda d: (d.variance / 1e3).map(lambda v: f"{v:+,.0f}"),
        "Var %": lambda d: d.variance_pct.map(lambda v: f"{v:+.1%}"),
        "F/U": lambda d: d.fav_unfav,
        "Material": lambda d: np.where(d.is_material, "yes", ""),
        "Merger/reorg": lambda d: np.where(d.is_inorganic, "yes", ""),
    })[["Bank", "Plan ($B)", "Actual ($B)", "Var ($M)", "Var %", "F/U", "Material", "Merger/reorg"]]

    n_mat = int(tot.is_material.sum())
    agg_plan, agg_act = tot.driver_plan.sum(), tot.actual.sum()
    top = (comm[comm.is_holdout].merge(tot[["cert", "short_name", "variance", "is_material"]], on="cert")
           .assign(a=lambda d: d.variance.abs()).sort_values("a", ascending=False))
    top = top[top.is_material].head(4)

    acc_tbl = pd.DataFrame({
        "Method": list(METHODS.values()),
        "Backtest $-weighted error": [f"{org_tot.loc[m, 'wape_pct']:.1f}%" for m in METHODS.values()],
        "Backtest avg % error": [f"{org_tot.loc[m, 'mape_pct']:.1f}%" for m in METHODS.values()],
        "Backtest within ±5%": [f"{org_tot.loc[m, 'within_5pct_share']:.0f}%" for m in METHODS.values()],
        f"{hq} $-weighted error": [f"{hold_tot.loc[m, 'wape_pct']:.1f}%" for m in METHODS.values()],
    })
    line_tbl = org[org.method == METHODS["driver_plan"]][["line_name", "wape_pct"]].merge(
        org[org.method == METHODS["run_rate"]][["line_name", "wape_pct"]], on="line_name",
        suffixes=(" plan", " run-rate"))
    line_tbl = line_tbl.assign(**{"Line": line_tbl.line_name,
                                  "Plan": line_tbl["wape_pct plan"].map(lambda v: f"{v:.1f}%"),
                                  "Run-rate": line_tbl["wape_pct run-rate"].map(lambda v: f"{v:.1f}%")}
                         )[["Line", "Plan", "Run-rate"]]

    n_bt = int(org_tot.loc[METHODS["driver_plan"], "bank_quarters"])
    checks = "\n".join(f"- {name}: {ok} / {n} banks pass" for name, ok, n in info["holdout_checks"])
    if info["negative_lines"]:
        names = banks.set_index("cert")["short_name"]
        neg = ", ".join(f"{names[c]} {LINE_NAME[l].lower()}" for c, l in info["negative_lines"])
        checks += (f"\n- Negative single-quarter expense lines (amounts reclassified between lines "
                   f"within the year; total still ties): {neg}")
    if info["amended_banks"]:
        amended = ", ".join(banks.set_index("cert").loc[info["amended_banks"], "short_name"])
        checks += f"\n- Amended base-quarter filings (Q{base_q[-1]} restated after the snapshot): {amended}"

    out = [
        f"# {hq} Noninterest Expense - Plan vs. Actual",
        "",
        f"**Plan built from:** Call Report data through {base_q} only &nbsp;|&nbsp; "
        f"**Actuals:** FDIC {hq} filings, pulled separately after the plan &nbsp;|&nbsp; "
        f"**Banks:** {len(tot)} largest U.S. banks (bank-level charters, not holding companies)",
        "",
        "## Summary",
        f"- Aggregate expense {fmt_money(agg_act, False)} vs plan {fmt_money(agg_plan, False)} "
        f"({(agg_act / agg_plan - 1):+.1%}). {n_mat} of {len(tot)} banks breached the materiality "
        f"threshold (|variance| >= {FPA_VARIANCE_PCT_THRESHOLD:.0%} and >= "
        f"{fmt_money(FPA_VARIANCE_AMOUNT_THRESHOLD_K, False)}).",
        f"- Over {n_bt} organic bank-quarters of rolling one-quarter-ahead backtest, the plan misses "
        f"total expense by {org_tot.loc[METHODS['driver_plan'], 'wape_pct']:.1f}% of dollars spent, vs "
        f"{org_tot.loc[METHODS['run_rate'], 'wape_pct']:.1f}% for repeating last quarter and "
        f"{org_tot.loc[METHODS['seasonal_naive'], 'wape_pct']:.1f}% for the same quarter last year. "
        f"In {hq}: {hold_tot.loc[METHODS['driver_plan'], 'wape_pct']:.1f}% vs "
        f"{hold_tot.loc[METHODS['run_rate'], 'wape_pct']:.1f}% and "
        f"{hold_tot.loc[METHODS['seasonal_naive'], 'wape_pct']:.1f}% (organic banks). One quarter is "
        f"a small sample; the backtest is the better guide to which method to trust.",
        "",
        "## Bank by bank (U = over plan, F = under plan)",
        md_table(table),
        "",
        "## Largest variances",
    ]
    out += [f"- **{r.short_name}**: {r.commentary}" for r in top.itertuples()] \
        or ["- None above the materiality threshold."]
    out += [
        "",
        "## How good is the plan?",
        md_table(acc_tbl),
        "",
        "$-weighted error = total dollars missed / total dollars spent. Avg % error weights every "
        "bank equally, so small, volatile charters (GS, MS, SCHW bank subsidiaries) dominate it.",
        "",
        "$-weighted error by expense line (rolling backtest, organic quarters):",
        "",
        md_table(line_tbl),
        "",
        "## Method",
        "- **Salaries & benefits** = planned average FTE x planned comp per FTE. FTE grows from the base "
        "quarter at the median QoQ rate of the last four quarters; comp per FTE is the base-quarter rate "
        "times the bank's median seasonal step into that quarter in prior years (e.g. Q4 incentive "
        "true-ups, Q1 payroll taxes and stock awards).",
        "- **Premises** = base-quarter run rate x median seasonal step. **Amortization, all other "
        "expense** = median of the last three quarters, so a single one-off (goodwill impairment, FDIC "
        "special assessment, litigation charge) does not become next quarter's plan.",
        f"- The rule for each line was picked on the rolling backtest; {hq} was not used to choose it."
        "- **Compensation variance** is split into a headcount (volume) and a comp-per-FTE (rate) effect; "
        "the two add up to the total exactly.",
        "",
        "## Data checks on the holdout pull",
        checks,
        "",
        "## Limitations",
        "- Public data: this is a plan rebuilt from filings, not a bank's internal budget. Bank-level "
        "charters exclude holding-company and non-bank subsidiaries (e.g. most of GS and MS).",
        "- Call Report expense lines are coarse; \"all other expense\" mixes technology, marketing, "
        "legal and FDIC assessments, so its drivers cannot be separated here.",
        "- One-off items (goodwill impairment, special assessments, litigation) are not forecastable "
        "from run rates; they show up as variances and should be explained, not planned.",
    ]
    MEMO_DIR.mkdir(parents=True, exist_ok=True)
    path = MEMO_DIR / f"{hq}_expense_variance_pack.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path.name


# ---------------------------------------------------------------------------
def main() -> None:
    with duckdb.connect(str(DB_PATH)) as con:
        hist, info = load_history(con)
        plan = build_plans(hist, con)
        bridge = comp_bridge(plan)
        acc = accuracy(plan)
        bridge_by = bridge.set_index(["cert", "report_date"])

        comm_rows = []
        for (cert, d), g in plan.groupby(["cert", "report_date"]):
            br = bridge_by.loc[(cert, d)] if (cert, d) in bridge_by.index else None
            comm_rows.append({"cert": cert, "report_date": d, "is_holdout": bool(g.is_holdout.iloc[0]),
                              "commentary": bank_commentary(g, br)})
        comm = pd.DataFrame(comm_rows)

        for name, df in [("fct_expense_history", hist), ("fct_expense_plan", plan),
                         ("fct_expense_comp_bridge", bridge), ("fct_expense_accuracy", acc),
                         ("fct_expense_commentary", comm)]:
            con.register("df_tmp", df)
            con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM df_tmp")
            con.unregister("df_tmp")
        banks = con.sql("SELECT cert, short_name, peer_group FROM ref_bank").df()

    TABLEAU_DIR.mkdir(parents=True, exist_ok=True)
    (plan.merge(banks, on="cert")
         .merge(bridge[["cert", "report_date", "volume_effect", "rate_effect"]].assign(line_code="COMP"),
                on=["cert", "report_date", "line_code"], how="left")
         .assign(**{c: lambda d, c=c: d[c] / 1e3 for c in
                    ["actual", "driver_plan", "run_rate", "seasonal_naive", "variance",
                     "volume_effect", "rate_effect"]})
         .rename(columns={"actual": "actual_mm", "driver_plan": "plan_mm", "run_rate": "run_rate_mm",
                          "seasonal_naive": "seasonal_naive_mm", "variance": "variance_mm",
                          "volume_effect": "volume_effect_mm", "rate_effect": "rate_effect_mm"})
         .to_csv(TABLEAU_DIR / "expense_plan_vs_actual.csv", index=False))
    acc.to_csv(TABLEAU_DIR / "expense_plan_accuracy.csv", index=False)

    memo = write_memo(plan, bridge, acc, comm, banks, info)
    n_bt = int(((~plan.is_holdout) & (plan.line_code == "TOTAL")).sum())
    print(f"  planned {n_bt:,} bank-quarters in the rolling backtest"
          + (f"; holdout {info['holdout_quarter']} scored, memo -> output/expense_plan/{memo}"
             if memo else "; no holdout file (run with --extract)"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--extract", action="store_true", help="pull the holdout quarter from FDIC")
    if parser.parse_args().extract:
        extract_holdout()
    else:
        main()

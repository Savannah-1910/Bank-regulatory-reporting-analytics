"""
Step 9 - One-page credit memo per bank, written from the pipeline's own tables.

    main run       output/credit_memos/<BANK>_<quarter>.md   every bank, latest quarter
    backtest run   output/backtest/credit_memos/...          backtest banks at their
                                                             evaluation date (failed:
                                                             last filing before failure;
                                                             survivors: 2022Q4)

Same rule as the variance commentary: every sentence states what the data shows.
Where the data runs out, the memo asks a question for management instead of
guessing. The memo gives a rating and an outlook; it is not a credit decision
(no limits, no amounts) and says so.

Sections
  header        bank, size, quarter, source
  assessment    rating, migration, strongest / weakest component, outlook
  CAMELS table  rating, score and peer percentile per component
  strengths / risks   metrics vs. band and peer median
  stress test   capital after each scenario, regulatory and economic view
  watchlist     flags this quarter
  recent moves  material top-level QoQ variances (main run only)
  data checks   open reconciliation exceptions this quarter
  follow-ups    questions the data cannot answer
"""
from pathlib import Path

import duckdb
import pandas as pd

from config import DB_PATH, OUTPUT_DIR, ROOT, SCOPE, TABLEAU_DIR

MEMO_DIR = OUTPUT_DIR / "credit_memos"

RATING_WORDS = {1: "strong", 2: "satisfactory", 3: "less than satisfactory",
                4: "deficient", 5: "critically deficient"}
COMPONENT_NAMES = {"C": "Capital", "A": "Asset quality", "E": "Earnings",
                   "L": "Liquidity", "S": "Sensitivity to market risk"}
OUTLOOK_CHANGE = 0.25     # composite score move over 4 quarters that sets the outlook
MAX_STRENGTHS, MAX_RISKS, MAX_FOLLOW_UPS = 3, 4, 5
STRESS_ROWS = ["RATE_100", "RATE_200", "RATE_300", "CRE_SEV", "COMBINED"]


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def fmt_value(v, unit: str = "%") -> str:
    if v is None or pd.isna(v):
        return "n/a"
    digits = 2 if abs(v) < 1 else 1
    return f"{v:,.{digits}f}{unit}"


def fmt_bn(mm) -> str:
    """$ millions -> '$1.2B' / '$850M'."""
    if mm is None or pd.isna(mm):
        return "n/a"
    return f"${mm / 1e3:,.1f}B" if abs(mm) >= 1e3 else f"${mm:,.0f}M"


KEEP_UPPER = {"BMO", "PNC", "TD", "USA", "SSB", "U.S.", "N.A.", "SVB"}
SPECIAL_CASE = {"JPMORGAN": "JPMorgan"}
LOWER_WORDS = {"OF", "AND", "THE"}


def display_name(filed_name: str) -> str:
    """'JPMORGAN CHASE BANK, NATIONAL ASSOCIATION' -> 'JPMorgan Chase Bank, National Association'."""
    words = []
    for i, word in enumerate(filed_name.split()):
        core = word.rstrip(",")
        if core in SPECIAL_CASE:
            out = SPECIAL_CASE[core]
        elif core in KEEP_UPPER:
            out = core
        elif core in LOWER_WORDS and i > 0:
            out = core.lower()
        else:
            out = "-".join(part.capitalize() for part in core.split("-"))
        words.append(out + word[len(core):])
    return " ".join(words)


# ---------------------------------------------------------------------------
# Text builders (pure functions: tested in tests/test_credit_memo.py)
# ---------------------------------------------------------------------------
def outlook(score_change_4q, flag_ids: set[str]) -> tuple[str, str]:
    """Negative / Stable / Positive, with the reason. Score: higher = weaker."""
    if "EW1" in flag_ids:
        return "Negative", "composite downgraded this quarter to 3 or worse (EW1)"
    if score_change_4q is not None and not pd.isna(score_change_4q):
        if score_change_4q >= OUTLOOK_CHANGE:
            return "Negative", f"composite score weakened by {score_change_4q:.2f} over 4 quarters"
        if score_change_4q <= -OUTLOOK_CHANGE and not flag_ids & {"EW3", "EW5"}:
            return "Positive", f"composite score improved by {-score_change_4q:.2f} over 4 quarters"
    return "Stable", "no material change in the composite score over 4 quarters"


def migration_phrase(rating: int, prior_q, prior_y) -> str:
    def vs(prior, label):
        if prior is None or pd.isna(prior):
            return None
        prior = int(prior)
        if prior == rating:
            return f"unchanged from {label}"
        return f"{'down' if rating > prior else 'up'} from {prior} {label}"
    q, y = vs(prior_q, "last quarter"), vs(prior_y, "a year ago")
    if q and y and q.removesuffix(" last quarter") == y.removesuffix(" a year ago"):
        return f"{q} and a year ago"
    parts = [p for p in (q, y) if p]
    return "; ".join(parts) if parts else "no prior rating in the window"


def relative_to_peers(value, median, direction: int) -> float | None:
    """Positive = better than the peer median, as a share of the median."""
    if value is None or median is None or pd.isna(value) or pd.isna(median) or median == 0:
        return None
    return direction * (value - median) / abs(median)


def metric_line(m) -> str:
    """'CET1 ratio 15.0% (band 1; peer median 12.4%)'."""
    basis = " (trailing 4Q)" if m.smoothing == "4q_avg" else ""
    return (f"{m.metric_name}{basis} {fmt_value(m.scored_value)} "
            f"(scores {int(m.score)}; peer median {fmt_value(m.peer_median)})")


def strengths(metrics: pd.DataFrame) -> list[str]:
    """Metrics scoring 1-2, furthest better than the peer median first."""
    m = metrics[(metrics.score <= 2) & metrics.rel.notna() & (metrics.rel > 0)]
    m = m.sort_values(["score", "rel", "metric_code"], ascending=[True, False, True])
    return [metric_line(r) for r in m.head(MAX_STRENGTHS).itertuples()]


def risks(metrics: pd.DataFrame) -> list[str]:
    """Metrics scoring 3+, worst score first, then furthest worse than the peer median."""
    m = metrics[metrics.score >= 3].copy()
    m["rel_sort"] = m.rel.fillna(0)
    m = m.sort_values(["score", "rel_sort", "metric_code"], ascending=[False, True, True])
    return [metric_line(r) for r in m.head(MAX_RISKS).itertuples()]


def follow_ups(ctx: dict) -> list[str]:
    """Questions for management, most urgent first. ctx keys documented in load_context."""
    r, v, flags = ctx["ratings"], ctx["values"], ctx["flag_ids"]
    qs = []
    if "EW5" in flags:
        qs.append(f"**Funding under stress.** Unrealized securities losses equal {fmt_value(v['unrealized_loss_pct_cet1'])} "
                  f"of CET1 and {fmt_value(v['uninsured_deposit_pct'])} of deposits are uninsured. If a third of "
                  "uninsured deposits left, what would fund the outflow (cash, Fed / FHLB capacity, collateral), "
                  "and which securities would have to be sold at a loss?")
    if r["S"] >= 4:
        qs.append("**Rate risk.** How much of the securities book is hedged, and how much of the HTM book "
                  "could be pledged rather than sold? Economic CET1 after +200bp is "
                  f"{fmt_value(v['econ_cet1_after_200bp'])}.")
    if v["uninsured_deposit_pct"] is not None and v["uninsured_deposit_pct"] > 60 and "EW5" not in flags:
        qs.append(f"**Deposit mix.** What share of the {fmt_value(v['uninsured_deposit_pct'])} uninsured deposits "
                  "is operational (custody, cash management) and how concentrated is it by client?")
    if r["A"] >= 3:
        qs.append(f"**Credit.** Which portfolios drive the {fmt_value(v['nco_rate_pct'])} net charge-off rate "
                  f"(trailing 4Q), and is reserve coverage of {fmt_value(v['acl_coverage_pct'])} of noncurrent "
                  "loans set for them?")
    if r["E"] >= 4:
        qs.append(f"**Earnings.** Trailing ROA is {fmt_value(v['roa_pct'])}: how much is one-off "
                  "(impairments, merger costs, fines), and what is the run rate?")
    if r["C"] >= 3:
        qs.append(f"**Capital.** CET1 is {fmt_value(v['cet1_ratio_pct'])} and Tier 1 leverage "
                  f"{fmt_value(v['tier1_leverage_pct'])}: what is the plan and timeline to rebuild toward the peer median?")
    over = [f"{label} is {fmt_value(v[key])} of total capital (guidance threshold {limit}%)"
            for label, key, limit in (("investor CRE", "investor_cre_pct_capital", 300),
                                      ("construction lending", "construction_pct_capital", 100))
            if v[key] is not None and not pd.isna(v[key]) and v[key] >= limit]
    if over:
        qs.append(f"**CRE concentration.** {'; '.join(over)[:1].upper()}{'; '.join(over)[1:]}. "
                  "How is the concentration managed, and what are the largest property types and markets?")
    if ctx["recent_events"]:
        qs.append(f"**Acquisition.** The last four quarters include {ctx['recent_events']}: how much of the "
                  "movement in ratios is purchase accounting rather than performance?")
    qs.append("**Management (M, not rated).** Governance, risk management and audit findings are not in "
              "public filings and need to be assessed directly.")
    return qs[:MAX_FOLLOW_UPS - 1] + qs[-1:] if len(qs) > MAX_FOLLOW_UPS else qs


def assessment(ctx: dict) -> str:
    r = ctx["rating_row"]
    comps = ctx["components"].sort_values(["component_score", "component"])
    # weakest = the scorecard's own pick (sql/07: ties go to the higher-weight component)
    best, worst = comps.iloc[0], comps.set_index("component", drop=False).loc[r.weakest_component]
    rating = int(r.composite_rating)
    out_word, out_reason = ctx["outlook"]
    text = (f"{ctx['short_name']} is rated **{rating} ({RATING_WORDS[rating]})** at {ctx['quarter']}, "
            f"{migration_phrase(rating, r.prior_q_rating, r.prior_y_rating)}. "
            f"Its composite score of {r.composite_score:.2f} {peer_position(r.composite_peer_percentile)}. "
            f"Strongest component: {COMPONENT_NAMES[best.component].lower()} ({int(best.component_rating)}); "
            f"weakest: {COMPONENT_NAMES[worst.component].lower()} ({int(worst.component_rating)}, "
            f"weakest metric {lower_metric(worst.weakest_metric)}).")
    if r.weakest_link_applied:
        link = comps[comps.component.isin(["C", "A", "L"])].sort_values(
            ["component_rating", "component"], ascending=[False, True]).iloc[0]
        text += (f" Weakest-link rule: {COMPONENT_NAMES[link.component].lower()} is rated "
                 f"{int(link.component_rating)}, so the composite can be no better than "
                 f"{int(link.component_rating) - 1}.")
    uncapped = [f"{COMPONENT_NAMES[c.component].lower()} ({int(c.component_rating)})"
                for c in comps.sort_values("component").itertuples()
                if c.component in ("E", "S") and c.component_rating >= 4]
    if uncapped:
        one = len(uncapped) == 1
        names = " and ".join(uncapped)
        text += (f" {names[:1].upper() + names[1:]} {'is' if one else 'are'} outside the weakest-link rule "
                 f"(capital, asset quality and liquidity only) and {'does' if one else 'do'} not cap the "
                 f"composite: read the rating together with {'it' if one else 'them'}.")
    text += f" **Outlook: {out_word}**, {out_reason}."
    return text


def peer_position(pct) -> str:
    if pct <= 0:
        return "is the weakest of the banks scored this quarter"
    if pct >= 100:
        return "is the strongest of the banks scored this quarter"
    return f"is better than {pct:.0f}% of the banks scored this quarter"


def lower_metric(name: str) -> str:
    return name if name[:2].isupper() else name[:1].lower() + name[1:]


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def table_exists(con, name: str) -> bool:
    return con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                       [name]).fetchall()[0][0] > 0


def load_context(con, cert: int, report_date) -> dict:
    q = lambda sql, *p: con.execute(sql, list(p)).df()
    rating_row = q("SELECT * FROM fct_camels_rating WHERE cert = ? AND report_date = ?", cert, report_date).iloc[0]
    bank = q("SELECT * FROM ref_bank WHERE cert = ?", cert).iloc[0]
    metrics_row = q("SELECT * FROM fct_bank_metrics WHERE cert = ? AND report_date = ?", cert, report_date).iloc[0]

    # Metric scores with the peer median of the core universe (backtest banks excluded)
    metrics = q("""
        WITH peers AS (
            SELECT s.metric_code, median(s.scored_value) AS peer_median
            FROM fct_camels_metric_score s JOIN ref_bank b USING (cert)
            WHERE s.report_date = ? AND b.backtest_role IS NULL
            GROUP BY s.metric_code
        )
        SELECT s.*, r.direction, p.peer_median
        FROM fct_camels_metric_score s
        JOIN ref_camels_metric r USING (metric_code, component)
        LEFT JOIN peers p USING (metric_code)
        WHERE s.cert = ? AND s.report_date = ? AND s.score IS NOT NULL
        ORDER BY s.component, s.metric_code""", report_date, cert, report_date)
    metrics["rel"] = [relative_to_peers(v, m, d) for v, m, d in
                      zip(metrics.scored_value, metrics.peer_median, metrics.direction)]
    components = q("""SELECT * FROM fct_camels_component WHERE cert = ? AND report_date = ?
                      ORDER BY component""", cert, report_date)
    watch = q("""SELECT flag_id, flag_name, detail FROM fct_camels_watchlist
                 WHERE cert = ? AND report_date = ? ORDER BY flag_id, component, detail""", cert, report_date)
    stress = q("""SELECT * FROM fct_stress_test WHERE cert = ? AND report_date = ?""", cert, report_date)
    securities = q("SELECT * FROM fct_securities_position WHERE cert = ? AND report_date = ?", cert, report_date)
    cre = q("SELECT * FROM fct_cre_concentration WHERE cert = ? AND report_date = ?", cert, report_date)
    exceptions = q("""SELECT rule_id, rule_name, severity, detail FROM exception_report
                      WHERE cert = ? AND report_date = ? AND resolution_status LIKE 'Open%'
                      ORDER BY rule_id, detail""", cert, report_date)
    events = q("""SELECT event_label FROM ref_structure_event
                  WHERE cert = ? AND change_code IN (810, 811)
                    AND quarter_end > (CAST(? AS DATE) - INTERVAL 12 MONTH) AND quarter_end <= ?
                  ORDER BY effective_date""", cert, report_date, report_date)
    moves = pd.DataFrame(columns=["commentary"])
    if table_exists(con, "fct_variance_report"):
        moves = q("""SELECT commentary FROM fct_variance_report
                     WHERE cert = ? AND report_date = ? AND comparison = 'QoQ' AND is_material
                       AND parent_code IS NULL ORDER BY sort_order""", cert, report_date)

    by_metric = dict(zip(metrics.metric_code, metrics.scored_value))
    sec = securities.iloc[0] if len(securities) else None
    cre_row = cre.iloc[0] if len(cre) else None
    values = {
        "cet1_ratio_pct": metrics_row.cet1_ratio_pct,
        "tier1_leverage_pct": metrics_row.tier1_leverage_pct,
        "uninsured_deposit_pct": metrics_row.uninsured_deposit_pct,
        "nco_rate_pct": by_metric.get("nco_rate_pct"),
        "acl_coverage_pct": by_metric.get("acl_coverage_pct"),
        "roa_pct": by_metric.get("roa_pct"),
        "unrealized_loss_pct_cet1": sec.unrealized_loss_pct_cet1 if sec is not None else None,
        "econ_cet1_after_200bp": by_metric.get("econ_cet1_after_200bp"),
        "investor_cre_pct_capital": cre_row.investor_cre_pct_capital if cre_row is not None else None,
        "construction_pct_capital": cre_row.construction_pct_capital if cre_row is not None else None,
    }
    flag_ids = set(watch.flag_id)
    ctx = {
        "cert": cert, "short_name": rating_row.short_name, "bank_name": bank.bank_name,
        "peer_group": bank.peer_group, "quarter": rating_row.quarter_label,
        "failure_date": bank.failure_date, "total_assets_mm": metrics_row.total_assets_mm,
        "rating_row": rating_row, "components": components, "metrics": metrics,
        "ratings": {c: int(components.loc[components.component == c, "component_rating"].iloc[0])
                    for c in COMPONENT_NAMES},
        "values": values, "flag_ids": flag_ids, "watch": watch, "stress": stress,
        "securities": sec, "cre": cre_row, "exceptions": exceptions, "moves": moves,
        "recent_events": "; ".join(events.event_label),
    }
    ctx["outlook"] = outlook(rating_row.score_change_4q, flag_ids)
    return ctx


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def render(ctx: dict) -> str:
    r = ctx["rating_row"]
    lines = [
        f"# Credit memo: {display_name(ctx['bank_name'])} ({ctx['short_name']})",
        "",
        f"**As of {ctx['quarter']}** · FDIC cert {ctx['cert']} · {ctx['peer_group']} · "
        f"total assets {fmt_bn(ctx['total_assets_mm'])}",
    ]
    if ctx["failure_date"] is not None and not pd.isna(ctx["failure_date"]):
        lines.append(f"_Backtest memo: written from data available at {ctx['quarter']}. "
                     f"The bank failed on {pd.Timestamp(ctx['failure_date']).date()}._")
    lines += [
        "",
        "> Generated from public Call Report data by `src/credit_memo.py`. It rates and flags; "
        "it is not a credit decision and needs analyst review. Bank-level data, not the holding company.",
        "",
        "## Assessment",
        "",
        assessment(ctx),
        "",
        "| Component | Rating | Score | Better than % of banks | Weakest metric |",
        "|---|---|---|---|---|",
    ]
    for c in ctx["components"].itertuples():
        lines.append(f"| {COMPONENT_NAMES[c.component]} | {int(c.component_rating)} | {c.component_score:.2f} | "
                     f"{c.peer_percentile:.0f} | {c.weakest_metric} |")
    lines.append(f"| **Composite** | **{int(r.composite_rating)}** | **{r.composite_score:.2f}** | "
                 f"**{r.composite_peer_percentile:.0f}** | |")
    lines += ["", "Management (M) is not rated from public data.", ""]

    lines += ["## Strengths", ""]
    lines += [f"- {s}" for s in strengths(ctx["metrics"])] or ["- No metric scores 1-2 and above the peer median."]
    lines += ["", "## Risks", ""]
    lines += [f"- {s}" for s in risks(ctx["metrics"])] or ["- No metric scores below satisfactory (3 or worse)."]

    lines += ["", "## Stress test", ""]
    st = ctx["stress"].set_index("scenario_id")
    if len(st):
        first = st.iloc[0]
        lines += [f"CET1 {fmt_value(first.cet1_ratio_start)} reported; "
                  f"{fmt_value(first.cet1_ratio_economic_start)} with unrealized securities losses recognized "
                  f"({fmt_value(ctx['values']['unrealized_loss_pct_cet1'])} of CET1). "
                  f"{'AOCI is' if first.aoci_in_cet1 else 'AOCI is not'} in regulatory CET1.", "",
                  "| Scenario | Loss before tax | CET1 after (regulatory) | CET1 after (economic) | "
                  "Quarters of PPNR |", "|---|---|---|---|---|"]
        for sid in STRESS_ROWS:
            if sid not in st.index:
                continue
            s = st.loc[sid]
            reg_flag = " ⚠" if s.breach_regulatory else ""
            econ_flag = " ⚠" if s.breach_economic else ""
            ppnr = "n/a" if pd.isna(s.ppnr_quarters) else f"{s.ppnr_quarters:.1f}"
            lines.append(f"| {s.scenario_name} | {fmt_bn(s.total_loss_pretax_mm)} | "
                         f"{fmt_value(s.cet1_ratio_post_regulatory)}{reg_flag} | "
                         f"{fmt_value(s.cet1_ratio_post_economic)}{econ_flag} | {ppnr} |")
        lines += ["", "⚠ = below 6.5% CET1 (or 5% Tier 1 leverage, regulatory view) after the shock."]
    if ctx["cre"] is not None:
        c = ctx["cre"]
        lines += ["", f"Investor CRE is {fmt_value(c.investor_cre_pct_capital)} of total capital "
                      f"(guidance threshold 300%); construction {fmt_value(c.construction_pct_capital)} (100%)."]

    lines += ["", "## Watchlist", ""]
    lines += [f"- **{w.flag_id} {w.flag_name}:** {w.detail}" for w in ctx["watch"].itertuples()] \
        or ["- No flags this quarter."]

    if len(ctx["moves"]):
        lines += ["", "## Material moves this quarter", ""]
        lines += [f"- {m}" for m in ctx["moves"].commentary]

    lines += ["", "## Data checks", ""]
    lines += [f"- {e.rule_id} {e.rule_name} ({e.severity}): {e.detail or 'see exception report'}"
              for e in ctx["exceptions"].itertuples()] or ["- All reconciliation checks pass for this filing."]

    lines += ["", "## Questions for management", ""]
    lines += [f"{i}. {qn}" for i, qn in enumerate(follow_ups(ctx), 1)]
    lines.append("")
    return "\n".join(lines)


def memo_targets(con) -> pd.DataFrame:
    """Which bank at which date. Main: every bank, latest quarter. Backtest: evaluation dates."""
    if SCOPE == "backtest":
        return con.execute("""
            SELECT t.cert, t.short_name, t.report_date
            FROM fct_backtest_summary s
            JOIN fct_backtest_timeline t ON t.short_name = s.short_name AND t.quarter_label = s.eval_quarter
            ORDER BY t.short_name""").df()
    return con.execute("""
        SELECT cert, short_name, report_date FROM fct_camels_rating
        WHERE report_date = (SELECT max(report_date) FROM fct_camels_rating)
        ORDER BY short_name""").df()


def file_name(short_name: str, quarter: str) -> str:
    return f"{short_name.replace(' ', '_')}_{quarter}.md"


def main() -> None:
    MEMO_DIR.mkdir(parents=True, exist_ok=True)
    for old in MEMO_DIR.glob("*.md"):          # a bank that left the universe must not keep a stale memo
        old.unlink()
    index = []
    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        for t in memo_targets(con).itertuples():
            ctx = load_context(con, int(t.cert), t.report_date)
            name = file_name(ctx["short_name"], ctx["quarter"])
            (MEMO_DIR / name).write_text(render(ctx), encoding="utf-8")
            r = ctx["rating_row"]
            index.append({"short_name": ctx["short_name"], "quarter_label": ctx["quarter"],
                          "composite_rating": int(r.composite_rating),
                          "composite_score": round(float(r.composite_score), 2),
                          "outlook": ctx["outlook"][0], "outlook_reason": ctx["outlook"][1],
                          "weakest_component": COMPONENT_NAMES[r.weakest_component],
                          "flags": ", ".join(sorted(ctx["flag_ids"])),
                          "memo_path": (MEMO_DIR / name).relative_to(ROOT).as_posix()})
    full = pd.DataFrame(index).sort_values(["composite_rating", "composite_score", "short_name"],
                                           ascending=[False, False, True])
    TABLEAU_DIR.mkdir(parents=True, exist_ok=True)
    full.to_csv(TABLEAU_DIR / "credit_memo_index.csv", index=False)
    idx = pd.DataFrame({
        "Bank": [f"[{b}]({Path(p).name})" for b, p in zip(full.short_name, full.memo_path)],
        "As of": full.quarter_label, "Rating": full.composite_rating, "Score": full.composite_score,
        "Outlook": full.outlook, "Weakest": full.weakest_component,
        "Flags": full["flags"].replace("", "-")})
    lines = ["# Credit memos", "",
             "Generated by `src/credit_memo.py` from the pipeline's tables. "
             "Rating 1 (strong) to 5 (critically deficient); sorted weakest first.", "",
             "| " + " | ".join(idx.columns) + " |", "|" + "---|" * len(idx.columns)]
    idx["Score"] = idx.Score.map("{:.2f}".format)
    lines += ["| " + " | ".join(str(v) for v in row) + " |" for row in idx.itertuples(index=False)]
    (MEMO_DIR / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  {len(index)} credit memos -> {MEMO_DIR}")


if __name__ == "__main__":
    main()

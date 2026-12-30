# Bank Regulatory Reporting & Credit Risk Analytics

An end-to-end version of two quarterly jobs, built on public **FFIEC Call Report** data for the 20 largest U.S. banks. Steps 1–5 are what a **Controller / Regulatory Reporting** team does: get the numbers in, prove they tie, explain how they moved. Steps 6–9 are what a **credit risk analyst** does with them: stress, rate, flag and write up each bank, then check whether the method would have caught the banks that failed in 2023. Step 10 is the **FP&A** loop on the same filings: plan next quarter's expenses, compare with what was spent, and explain the gap.

1. **Ingest** the filings into a database, with a data dictionary
2. **Reconcile** them: automated checks that totals tie to their components, ratios recompute, and nothing is missing. Failures go to an **exception report** with a severity
3. **Compute** capital, profitability, asset-quality and liquidity metrics
4. **Run variance (flux) analysis**: QoQ and YoY movement on every line item, materiality flags, and a one-sentence, driver-based explanation for each material move
5. **Benchmark** JPMorgan Chase Bank, N.A. against its peers, with extracts for a Tableau dashboard
6. **Stress-test** capital against an interest-rate shock and commercial real estate (CRE) losses, with the securities duration calibrated to what the 2022 rate rise actually did
7. **Rate credit risk** with a CAMELS-style scorecard: a 1–5 rating per component and a composite for every bank and quarter, rating migration, and an early-warning watchlist
8. **Backtest** the stress test and scorecard on the four banks that failed in 2023–24 and four regional banks that came under the same pressure and survived
9. **Write a one-page credit memo** for every bank from those tables: rating and outlook, strengths and risks against peers, stress results, flags, and the questions the data cannot answer
10. **Plan noninterest expense one quarter ahead** from headcount, comp per FTE and seasonality, score the plan against the next quarter's filings (pulled separately, so the plan cannot see them), and write a plan-vs-actual variance pack with a headcount / rate bridge for compensation

| | |
|---|---|
| **Source** | [FDIC BankFind Suite API](https://banks.data.fdic.gov/docs/): Call Report (FFIEC 031/041) financials, institution data and structure-change history |
| **Scope** | Top 20 U.S. insured banks by total assets (as of 2026Q2), **34 quarters** (2018Q1–2026Q2), with 2017 as the YoY base |
| **Stack** | Python (requests, pandas), DuckDB SQL, Tableau Public |
| **Scale** | 680 bank-quarter filings × 122 fields ≈ 83K data points; 35 check rules → 27.2K rule evaluations; 92K variances computed; 6 stress scenarios × 680 filings; 5 rated components × 680 filings; 28 credit memos; 660 one-quarter-ahead expense plans |

> Run numbers come from [`output/pipeline_summary.md`](output/pipeline_summary.md), which is regenerated on every run.

**Five minutes?** Read [JPM's credit memo](output/credit_memos/JPM_2026Q2.md), then [SVB's memo as of 2022Q4](output/backtest/credit_memos/SIVB_2022Q4.md) (the same template, run on the last filing before the March 2023 run), then the [backtest results](#8-backtest-the-202324-failures) and [key findings](#key-findings).

---

## Pipeline

```
FDIC BankFind API
   │  src/extract.py      top-20 universe, 38 quarters x 122 fields, institution info, merger history
   │  src/expense_plan.py --extract   next quarter's expense lines, kept apart as the plan's holdout
   ▼
data/raw/*.json           raw snapshot (audit trail, lets the pipeline re-run offline)
   │  src/load.py         typed tables + data dictionary (docs/data_dictionary.*)
   ▼
DuckDB  data/bank_reporting.duckdb
   │  sql/01_staging.sql               wide + long staging, YTD -> quarterly de-cumulation
   │  sql/02_reconciliation_checks.sql 35 rules -> recon_results, exception_report
   │  sql/03_metrics.sql               22 metrics per bank-quarter
   │  sql/04_variance.sql              68 line items x QoQ/YoY, materiality flags
   │  src/variance_commentary.py       driver-based commentary for material moves
   │  sql/05_peer_benchmark.sql        rank / percentile vs peers, JPM scorecard
   │  sql/06_stress_test.sql           rate shock + CRE losses -> post-stress capital
   │  sql/07_camels_scorecard.sql      C/A/E/L/S ratings, composite, migration, watchlist
   ▼
   │  src/credit_memo.py               one-page credit memo per bank, latest quarter
   │  src/expense_plan.py              expense plan vs actual, rolling backtest, variance pack
   ▼
output/tableau/*.csv  ──►  Tableau Public dashboard (Overview · Variance · Exceptions · Credit · Stress · Backtest)
                         + Bank Expense Plan vs Actual (built by src/tableau_expense_page.py)
output/credit_memos/*.md
output/expense_plan/*.md

Backtest run (--backtest): top-20 snapshot + 8 backtest banks -> data/raw_backtest
   │  sql/01-03, 06-07 unchanged; sql/08_backtest.sql evaluates them
   ▼
output/backtest/          backtest_summary.md + CSVs, credit_memos/ at each bank's evaluation date
```

```bash
pip install -r requirements.txt
python run_pipeline.py                 # pull from the API and rebuild everything (~25s)
python run_pipeline.py --skip-extract  # rebuild from data/raw without network
python run_pipeline.py --backtest      # score failed / survivor banks with the same SQL
python -m pytest tests                 # unit tests: commentary, stress test, scorecard, credit memo, expense plan
```

---

## 1. Ingestion & data dictionary

- The universe is chosen by rule, not by hand: the 20 largest banks by total assets in the latest quarter. Peer groups (Universal, Super-Regional, Consumer/Card, IB/Wealth, Trust & Custody) live in `src/config.py`.
- FDIC reports dollars in **thousands**. Staging keeps thousands so every number traces back to the filing; presentation tables convert to $ millions.
- **Income-statement fields in the Call Report are year-to-date.** A QoQ comparison on raw YTD numbers is wrong (Q2 YTD vs Q1 YTD always looks like +100%). `stg_income_quarterly` turns them into single quarters (`Q1 = YTD`, `Qn = YTD(n) − YTD(n−1)`). Check XP01 then tests that result against FDIC's own quarterly fields.
- [`docs/data_dictionary.md`](docs/data_dictionary.md) gives every field's business name, statement, period type (point-in-time / YTD / quarterly / ratio), unit and official FDIC title.

## 2. Reconciliation & data integrity

35 rules in [`sql/02_reconciliation_checks.sql`](sql/02_reconciliation_checks.sql), in 5 types:

| Type | Rules | Example |
|---|---|---|
| **Identity**: a total must equal the sum of its parts (±$5K rounding) | BS01–06, LN01–06, DP01–02, IS01–05 | `ASSET = LIAB + EQTOT`; `LNLSGR = Σ loan categories − unearned income`; `SC = HTM + AFS + equity securities − HTM allowance`; debt securities = Σ 14 maturity buckets; `NONIX = salaries + premises + amortization + other` |
| **Ratio recompute**: FDIC's ratio vs our rebuild from components | RT01–04 | `CET1 ratio = CET1 capital / RWA` |
| **Cross-period control** | XP01–02 | our YTD de-cumulation = FDIC quarterly; no missing quarters |
| **Data quality / reasonableness** | DQ01–02, RS01–04 | required fields present, no negative balances, total assets moving more than 20% QoQ |
| **Regulatory threshold** (PCA "well capitalized"; WARN within 1pp) | RG01–04 | Tier 1 leverage ≥ 5%, CET1 ≥ 6.5% |

**Severity** for a break is based on its size: CRITICAL at ≥ $1B or ≥ 5% of the line, HIGH at ≥ $100M or ≥ 1%, MEDIUM at ≥ $10M or ≥ 0.1%, LOW below that.

**Triage.** The pipeline also pulls FDIC's structure-change history (mergers, failed-bank acquisitions, reorganizations). A cross-period exception that falls in the same quarter as one of those events is tagged *Explained – structure change*. Everything else stays *Open – investigate*.

Some identities are not obvious until you test them against the data:
- Loan categories are reported **gross of unearned income**, but total loans (`LNLSGR`) is **net** of it. Summing the categories alone fails for 96 of 760 filings. The correct rule subtracts `UNINC`.
- Total securities ≠ HTM + AFS. Since ASU 2016-01 it also includes **equity securities at fair value**, and since CECL it is **net of the HTM allowance**. With both terms, the rule ties on every filing.

## 3. Key metrics

[`sql/03_metrics.sql`](sql/03_metrics.sql) has 22 metrics in 4 groups. Definitions and direction ("higher is better") are in the `ref_metric` table.

- **Capital**: Tier 1 leverage, CET1, Tier 1 / total risk-based ratios, RWA density
- **Profitability**: NIM, ROA, ROE, efficiency ratio, fee-income share
- **Asset quality**: net charge-off rate, noncurrent and 30–89 DPD ratios, allowance/loans, reserve coverage, provision/NCO
- **Liquidity**: loan-to-deposit, uninsured deposit share, noninterest-bearing deposit share, liquid assets/assets

Flow ratios use the **single quarter, annualized**, over a 2-point average balance. P&L uses FDIC's published quarterly fields (`NETINCQ`, `NIMQ`, …), which stay correct when a bank merges in another charter mid-year.

## 4. Variance (flux) analysis

- 68 line items (balance sheet, loan and deposit mix, capital, quarterly P&L), compared **QoQ** and **YoY**.
- **Materiality: |Δ%| ≥ 10% *and* |Δ$| ≥ $1B.** The AND removes two kinds of noise: large % moves on small balances, and $ moves that are tiny next to a multi-trillion balance sheet. If the prior value is ≤ 0 (for example a prior-quarter loss), % change is "n.m." and the $ test decides alone. Both thresholds are set in `src/config.py`.
- **Driver commentary.** Line items are arranged in a roll-up (`ref_line_item.parent_code`) that mirrors the identities verified in step 2, so a parent's change equals the signed sum of its children's changes. For each material move, `src/variance_commentary.py` names the largest children that drove it and the largest offset:

  > *Consumer loans +51.8% QoQ (+$114.5B), driven by credit card loans +$102.4B. Note: bank merged Discover Bank on 2025-05-18 – change includes acquired balances, not organic.*

  > *(JPM, 2023Q2) Net income +76.9% YoY (+$6.1B), driven by net interest income +$7.7B and noninterest income +$3.8B, partly offset by higher noninterest expense (+$2.3B). Note: bank acquired failed bank First Republic Bank on 2023-05-01 – change includes acquired balances, not organic.*

  Lines with no further breakdown in the Call Report say how much of their parent's move they explain, and ask for commentary from the business. The generator only explains what the data shows.

## 5. Peer benchmarking & dashboard

`fct_peer_benchmark` gives every bank, quarter and metric a peer median, P25/P75, peer-group median, rank and a direction-aware percentile (100 = best). `fct_focus_scorecard` is JPM's latest-quarter scorecard.

Tableau Public dashboard: **[JPM Peer Benchmark](https://public.tableau.com/app/profile/savannah.bai/viz/JPMPeerBenchmark/Overview)**, six pages: Overview, Variance, Exceptions, Credit Risk, Stress Test and Backtest. On the Credit Risk and Backtest pages, clicking a bank opens its credit memo on GitHub. Build steps are in [`docs/tableau_guide.md`](docs/tableau_guide.md). The expense plan has its own workbook, **[Bank Expense Plan vs Actual](https://public.tableau.com/app/profile/savannah.bai/viz/BankExpensePlanvsActual/ExpensePlan)** (see [section 10](#10-expense-plan-vs-actual)).


## 6. Stress test

[`sql/06_stress_test.sql`](sql/06_stress_test.sql) runs six scenarios on every bank and quarter: rates +100 / +200 / +300bp, moderate and severe CRE losses, and +200bp combined with severe CRE.

**Interest-rate shock on the securities book.** The Call Report gives three things that make this data-driven rather than assumed:
- AFS securities at amortized cost (`SCAA`) and HTM securities at fair value (`SCHF`), so the unrealized loss already in the book is reported, not estimated.
- Debt securities in 14 remaining-maturity buckets (RC-B Memorandum 2), split into non-mortgage, MBS pass-throughs and CMOs. Each bucket gets a duration (`ref_stress_duration`), and the bank's portfolio duration is the weighted average. Check BS06 confirms the buckets tie to total debt securities on every filing.
- A real shock to calibrate against. From 2021Q4 to 2022Q4 the 5-year Treasury yield rose 2.73pp. The duration implied by each bank's actual loss was a median **0.78×** the bucket model: MBS prepay and banks hedge, so maturity overstates duration. The model is scaled by that factor. Banks whose HTM book grew by more than 20% of debt securities are left out of the median, because moving securities from AFS to HTM resets their cost and hides part of the loss (PNC +71%, Schwab +44%).

Two capital views:
- **Regulatory**: AFS losses reduce CET1 only at Category I–II banks, which must include AOCI (`AOCI_IN_CET1` in `src/config.py`). HTM losses never do.
- **Economic**: every unrealized loss counts, existing and shocked. This is the question SVB raised: what is the capital worth if the bank has to sell?

**CRE losses** by type (`ref_stress_cre_loss`): severe = 15% construction, 12% investor nonfarm nonresidential, 6% multifamily, 4% owner-occupied. The script also computes CRE concentration against total capital, the 300% / 100% tests in the 2006 interagency guidance.

Losses hit CET1 at once after a 21% tax rate, with RWA held constant; `ppnr_quarters` shows how many quarters of pre-provision earnings each loss equals. Loans, deposits and hedges are not repriced: the Call Report has no repricing data for them, so net interest income sensitivity is out of scope.

What it shows (2026Q2):
- **Rate risk is the live exposure.** Bank of America reports 12.1% CET1, but recognizing the unrealized losses on its securities brings that to 7.9%, and +200bp takes it to 4.9%. Under the regulatory view, the binding constraint is BNY's Tier 1 leverage: it includes AOCI and starts at 6.2%, so +200bp takes it below 5%. That is the case in 10 quarters since 2020.
- **CRE is an earnings problem for these banks, not a capital one.** The most concentrated, Citizens, holds investor CRE of 95% of total capital, a third of the 300% guidance line. Severe CRE losses cost at most 1.4pp of CET1 (First Citizens), or up to 4.3 quarters of pre-provision earnings (BMO).

## 7. CAMELS-style credit scorecard

[`sql/07_camels_scorecard.sql`](sql/07_camels_scorecard.sql) rates every bank and quarter on the CAMELS scale (1 = strong, 5 = critical).

| Component | Weight | Metrics (band cut-offs in `ref_camels_metric`) |
|---|---|---|
| **C** Capital | 25% | CET1, Tier 1 leverage, total risk-based ratio. Below the PCA well-capitalized line (6.5% / 5% / 10%) scores 5 |
| **A** Asset quality | 25% | Noncurrent loans, 30–89 DPD, net charge-off rate (trailing 4Q), reserve coverage |
| **E** Earnings | 15% | ROA (trailing 4Q, double weight), efficiency ratio (trailing 4Q) |
| **L** Liquidity | 20% | Liquid assets / assets, uninsured deposit share, loan-to-deposit |
| **S** Sensitivity | 15% | Unrealized securities losses / CET1; economic CET1 left after +200bp (from the stress test) |
| **M** Management | – | Not rated: it needs examiner judgment on governance and controls that public filings do not show |

Rules:

- **Absolute bands, not peer percentiles.** A percentile always puts two of twenty banks in the bottom decile, even when all are healthy, and calls a bank "fine" when the whole sector deteriorates. The peer percentile is kept next to each rating as context.
- **Flow metrics use a trailing 4-quarter average**, so a single quarter (a securities gain, a merger quarter) does not swing the rating.
- **S is scored on capital left, not capital lost.** A securities-heavy bank with low risk weights shows a large drop in ratio points (Schwab 2026Q2: −9.2pp under +200bp) but may still hold plenty (10.4% after).
- **Weakest link:** the composite can be at most one notch better than the worst of C, A and L. Earnings is left out of this rule because capital absorbs an earnings hit. Truist's non-cash goodwill impairment in 2023Q4 took its trailing ROA to −0.15% (E = 5) while CET1 stayed at 11.7%; with E in the rule, Truist would have been rated 4. S is left out too: an unrealized loss becomes real only in a forced sale, which is a liquidity question, so the combination gets its own flag (EW5).
- **Watchlist** (`fct_camels_watchlist`): EW1 composite downgraded into 3 or worse; EW2 composite score up ≥ 0.5 over 4 quarters; EW3 a component rated 4–5; EW4 a component rated 3+ in the bottom peer decile for two quarters, flagged once when it starts; EW5 the SVB pattern, S rated 4+ while uninsured deposits exceed 60%.

What it shows: the 20 largest banks sit at composite 1–2 in 671 of 680 bank-quarters. The 3s are Citizens in 2020Q1 (liquidity: loan-to-deposit 95%, liquid assets 17% of total assets), Truist and BNY in 2022–2023Q1 as rates rose (S rated 4–5), and BMO in 2023Q3 and Truist in 2023Q4–2024Q1 on earnings. EW5 fires only for BNY and State Street in 2022–2024: unrealized losses of 35–71% of CET1 with over 90% of deposits uninsured. Custody deposits are mostly operational and stickier than SVB's venture deposits, so the flag says where to look, not that a run is likely.

This is survivorship: the universe is the 20 largest banks *today*, so the banks that failed in 2023 are not in it. The scorecard's real test is the backtest on SVB, Signature and First Republic in section 8.


## 8. Backtest: the 2023–24 failures

`python run_pipeline.py --backtest` scores eight more banks with the same SQL (sql/01–03, 06–07), in a separate database, without touching the main outputs. [`sql/08_backtest.sql`](sql/08_backtest.sql) evaluates the results; [`output/backtest/backtest_summary.md`](output/backtest/backtest_summary.md) has the full tables.

| Failed | Failure date | | Survived (control group) |
|---|---|---|---|
| Silicon Valley Bank (SIVB) | 2023-03-10 | | Western Alliance (WAL) |
| Signature Bank (SBNY) | 2023-03-12 | | Pacific Western (PACW) |
| First Republic (FRC) | 2023-05-01 | | Zions (ZION) |
| Republic First (FRBK) | 2024-04-26 | | Comerica (CMA) |

The top-20 records are copied from the main snapshot, so the peer set is the same; only the eight banks are pulled from the API, with failure dates taken from FDIC (closing code 211). The duration calibration uses the top-20 banks only, so the failed banks' own 2022 losses do not shape the model that judges them (the factor stays 0.78).

**Results.** Failed banks are judged at their last filing before failure; everyone else at 2022Q4, the last filing before the March 2023 runs.

- **The composite rating missed SVB.** SVB was rated 2 at every filing in 2022, 17th weakest of 28 banks at 2022Q4. Capital (CET1 15.3%) and asset quality were strong, earnings satisfactory. Its liquidity was rated 2 because the liquid-asset ratio counts HTM securities at amortized cost: 62% of assets "liquid", of which 44 points were HTM bonds worth less than their book value. Those bonds were the problem. The composite did rank Republic First and First Republic as the two weakest banks at 2022Q4; the third was Western Alliance, which survived.
- **Rate losses alone do not pick the failures out.** Ranked by economic CET1 after +200bp, the five weakest banks at 2022Q4 were Schwab, Republic First, SVB, Bank of America and First Republic. Schwab and Bank of America had large losses but stable deposits, and did not fail.
- **The combination does. At 2022Q4, the last filing before the March 2023 runs, EW5 (sensitivity rated 4+ with uninsured deposits above 60%) flagged all four banks that later failed**, and 3 of the other 24: BNY and State Street (custody banks, whose uninsured deposits are mostly operational) and Comerica. It first fired for SVB in 2022Q1 (12 months before failure), Signature in 2022Q2 (9 months), First Republic in 2022Q1 (14 months) and Republic First in 2022Q1 (25 months). No bank got an EW5 from 2018 to 2021, when rates were near zero and unrealized losses small or negative. It switched off once depositors had left: First Republic's uninsured share was 48% at 2023Q1, after the run, and Republic First's fell to 60% by 2023Q2 while its capital kept weakening (C rated 5 by 2023Q4).
- **The broad red flags are too broad.** Red flags as a whole (mostly EW3, any component rated 4–5) hit the four survivors in 4–8 of their 8 quarters in 2022–23, nearly as often as the failures. By 2022Q3, 19 of the 28 banks had S rated 4 or 5.

**How far to trust this.** The thresholds were set before the backtest data was pulled, from regulatory lines and the top-20 data. But EW5 was designed knowing what happened to SVB in 2023, so this shows that the thresholds separate these banks, not that someone in 2021 would have thought to build EW5. Eight banks is a small sample. The liquidity lesson (value HTM securities at fair value, or net of unrealized losses, when counting liquid assets) is **not** applied to the model: applying it now would fit the model to the test.

## 9. Credit memo

[`src/credit_memo.py`](src/credit_memo.py) turns the tables above into a one-page Markdown memo per bank: [index](output/credit_memos/README.md), e.g. [JPM](output/credit_memos/JPM_2026Q2.md) and [Bank of America](output/credit_memos/BAC_2026Q2.md). It follows the rule of the variance commentary: every sentence states what the data shows, and where the data runs out the memo asks management a question instead of guessing.

| Section | Built from |
|---|---|
| Assessment: rating, migration, outlook | `fct_camels_rating`, `fct_camels_component`. Outlook is Negative on a downgrade into 3+ (EW1) or a composite score 0.25 weaker over 4 quarters, Positive on 0.25 better with no EW3 / EW5 flag, otherwise Stable |
| Strengths / risks | metrics scoring 1–2 and better than the peer median; metrics scoring 3+, worst first |
| Stress test | `fct_stress_test`: CET1 after each scenario, regulatory and economic view; CRE concentration vs. the 300% / 100% guidance |
| Watchlist, material moves, data checks | `fct_camels_watchlist`, top-level material QoQ variances, open exceptions for the filing |
| Questions for management | rules: EW5 → funding a deposit outflow; S 4+ → hedging, pledging HTM; uninsured > 60% → operational share; A, E, C weak; CRE over guidance; recent merger. Management (M) is always listed as not assessed |

The memo gives a rating and an outlook but no credit decision (limits, amounts) and says it needs analyst review. The backtest run writes the same memo for the eight backtest banks at their evaluation dates ([index](output/backtest/credit_memos/README.md)). **[SVB's memo at 2022Q4](output/backtest/credit_memos/SIVB_2022Q4.md)**, what the template would have said in January 2023, rates it 2 with a Stable outlook and lists "liquid assets 62% of total assets" as a strength, the same blind spot as the liquidity rating. But its watchlist carries EW5 and its first question is how SVB would fund an outflow of uninsured deposits (94% of the total) while unrealized losses equal 104% of CET1. A reader who stopped at the rating would have missed it; one who read the page would not.

## 10. Expense plan vs. actual

[`src/expense_plan.py`](src/expense_plan.py) runs the quarterly FP&A loop on the four noninterest expense lines of Schedule RI (salaries & benefits, premises, amortization & impairment, all other) and full-time-equivalent headcount. Output: **[2026Q3 expense variance pack](output/expense_plan/2026Q3_expense_variance_pack.md)**.

**The plan** uses only data up to the base quarter:

| Line | Plan | Why |
|---|---|---|
| Salaries & benefits | planned average FTE × planned comp per FTE | headcount grows at its recent median rate; comp per FTE takes the bank's usual seasonal step into that quarter. At JPM comp per FTE rises a median 19% into Q1 (payroll taxes, stock awards) and falls 8% into Q4 (incentive true-up) |
| Premises & equipment | last quarter × seasonal step | steady, mildly seasonal |
| Amortization & impairment, other expense | median of the last three quarters | these lines carry one-offs (goodwill impairment, FDIC special assessments, litigation); one spike should not become next quarter's plan |

The rule for each line was picked on the rolling backtest below, dollar-weighted. The 2026Q3 holdout played no part in choosing it.

**No look-ahead.** The snapshot in `data/raw` stops at 2026Q2. The 2026Q3 filings are pulled into a separate file (`data/raw/expense_actuals.json`) and only used to score the plan. If a later re-extract moves the snapshot forward, the module refuses the old holdout instead of scoring a plan against data it was built on. The holdout pull gets the same checks as the snapshot: components sum to total expense (IS05), de-cumulated Q3 ties to FDIC's quarterly figure (XP01), and the base quarter has not been amended since the snapshot.

**Variance.** Actual − plan by line, favorable (F) / unfavorable (U) from an expense point of view, material at ≥ 5% *and* ≥ $50M. The compensation gap is split into a headcount (volume) and a comp-per-FTE (rate) effect that add up to it exactly:

> *(GS, 2026Q3) Expense $1.8B vs plan $1.9B, $97M under (5.1%). Mainly salaries & benefits $97M under (headcount +$3M, pay rate -$100M).*

> *(BAC, 2026Q3) Expense $13.8B vs plan $12.1B, $1.7B over (14.0%). Mainly other expense $1.5B over. The Call Report has no further breakdown; check the 10-Q for one-time items.*

**How good is the plan?** The same plan is rebuilt one quarter ahead for every quarter since 2018 and scored against two baselines. Error is dollar-weighted (dollars missed / dollars spent); merger and reorganization quarters are scored separately.

| Total noninterest expense | Rolling backtest, 594 organic bank-quarters | 2026Q3 holdout, 16 organic banks |
|---|---|---|
| Driver-based plan | **5.7%** (within ±5% in 60% of bank-quarters) | 5.1% |
| Last quarter repeated | 6.5% | 4.9% |
| Same quarter last year | 8.8% | 11.2% |

Most of the gain is in compensation (4.7% vs 5.9% for last quarter repeated) and in the one-off lines (amortization 39% vs 61%). On the single holdout quarter the plan and the run rate are level on dollars; one quarter is a small sample, and the backtest is the better guide.

Tableau Public: **[Bank Expense Plan vs Actual](https://public.tableau.com/app/profile/savannah.bai/viz/BankExpensePlanvsActual/ExpensePlan)**, one page: each bank's 2026Q3 variance vs plan, the compensation variance split into headcount and pay rate (filter by bank), and plan error by method. [`src/tableau_expense_page.py`](src/tableau_expense_page.py) writes the workbook from the `expense_page_*.csv` extracts; with the optional `tableauhyperapi` package it also builds the extracts, so the workbook opens straight in Tableau Public.

---

## Key findings

**1. The filings tie out, once two reporting rules are applied.** 31 of the 35 checks pass on all 680 filings. Two identities only tied after reading the reporting instructions: loan categories are reported gross of unearned income while total loans are net of it (summing the categories alone breaks on 96 of 760 filings), and total securities include equity securities at fair value (ASU 2016-01), net of the HTM allowance (CECL). All 41 YTD de-cumulation breaks (XP01) fall in quarters where a bank merged in another charter, and each is matched to an FDIC structure event. The 67 deposit-insurance warnings (RS01, mostly HBAN and FITB before 2023) are still open.

**2. March 2020 shows up as a flight to cash at custody banks and brokers.** In 2020Q1 total assets jumped 48% at State Street, 24–25% at BNY and Schwab, and 22–28% at the two Morgan Stanley banks, the largest QoQ moves in the data. Deposit inflows account for most of it (BNY: deposits +$74B vs. assets +$76B; Schwab: +$46B vs. +$54B; State Street: +$76B vs. +$117B). State Street gave back 23% of its assets in 2020Q2. The extra assets also diluted leverage: Schwab's Tier 1 leverage ratio fell from 6.9% to 5.5% by 2020Q4, within 1pp of the 5% well-capitalized line.

**3. JPM has top-quartile CET1 but bottom-quartile leverage: same capital, different denominators.** At 2026Q2, JPM's CET1 ratio is 15.0% (5th of 20) while its Tier 1 leverage ratio is 7.5% (16th). The gap comes from RWA density: risk-weighted assets are only 49% of total assets (peer median 63%), because 37% of the balance sheet is cash, securities and reverse repos with low risk weights. The two ratios are linked: leverage ratio ÷ RWA density = 7.49% ÷ 0.492 ≈ 15.2%, close to the reported CET1 ratio (Tier 1 capital equals CET1 at this bank).

**4. JPM shows higher losses but holds reserves to match.** JPM's net charge-off rate (0.61%) and 30–89 day delinquency rate rank in the bottom quartile, while its reserve coverage of noncurrent loans (213%) ranks 4th of 20. This fits its loan mix: credit cards are $216B, about 14% of gross loans, and card portfolios run higher loss rates than secured lending.

**5. A one-time item drove JPM's 2026Q2 earnings.** Net income rose $3.4B (+24%) QoQ, but securities gains alone added $4.2B pre-tax (from $81M to $4.3B), alongside a jump in equity securities from $0.7B to $4.0B. Without that line the quarter would have been roughly flat. A flux review has to separate recurring drivers from one-time items before reading a headline move.

**6. Rate losses alone did not single out the 2023 failures; rate losses plus run-prone deposits did.** At 2022Q4, Schwab and Bank of America had economic CET1 after a +200bp shock as weak as SVB's, but stable deposits, and survived. The CAMELS-style composite rated SVB 2, 17th weakest of 28 banks, partly because its liquidity metric counted underwater HTM bonds as liquid. The flag that combines the two, unrealized losses with more than 60% uninsured deposits (EW5), picked out all four banks that later failed, 9–25 months ahead, with 3 other banks flagged among 24. The flag was designed after the fact, so this is a check on the thresholds, not a forecast anyone made in 2022.

**7. Expense overruns sit in the line the Call Report cannot explain.** In 2026Q3 the 20 banks spent $95.8B against a plan of $93.3B (+2.6%), and five breached materiality. Compensation came in under plan at 14 of 20 banks; the large overruns are in "other expense" (BAC +$1.5B, JPM +$1.2B), which mixes technology, marketing, legal and FDIC assessments. The pack names the gap and sends the reader to the 10-Q for the item; it does not guess. One filing also shows why a plan needs the same checks as the actuals: BMO's de-cumulated Q3 "other expense" is -$1.0B: a charge of about $1.45B that its Q2 filing put in other expense sits in "amortization & goodwill impairment" in the Q3 year-to-date filing, most likely a goodwill impairment reclassified within the year. Total expense still ties; the line split does not, and the pack flags it.

---

## Limitations

- **Bank level, not holding company.** The Call Report covers the insured bank (e.g. JPMorgan Chase Bank, N.A.), not JPMorgan Chase & Co. Holding-company figures (FR Y-9C) differ, so these numbers won't match the 10-Q.
- Average-balance ratios use 2 points (this and prior quarter end); FDIC's YTD ratios use more. The difference is small; both are stored.
- In merger quarters, YTD-derived lines without an FDIC quarterly equivalent (e.g. interest income, taxes) are not comparable. Those rows carry the merger in `structure_events`.
- Fields first reported in 2018 (e.g. equity securities under ASU 2016-01) have no 2017 base, so 2018 YoY roll-ups for those parents are incomplete.
- The backtest covers four failures and four survivors. The SVB-pattern flag (EW5) was designed after 2023, so its result is evidence that the thresholds separate these banks, not proof that the signal would have been designed in advance. First Republic's largest losses were on fixed-rate mortgage loans, which the securities-only rate shock does not mark.
- The expense plan is rebuilt from filings, not a bank's internal budget, and Call Report expense lines are coarse. Bank-level charters leave out most of the expense base at GS and MS (broker-dealers, asset management), so their bank-subsidiary comp per FTE is volatile and the plan is weakest there.
- The stress test shocks the securities book only. Deposit repricing, loan repricing and hedges are not in the Call Report, so the effect of rates on net interest income is not modeled, and hedged AFS positions overstate the loss. The 0.78 duration calibration absorbs part of this on average, not bank by bank. CRE loss rates are assumptions, not estimates from the data.

## Repository layout

```
run_pipeline.py            orchestrates all steps
src/                       config, extract, load, run_sql, variance_commentary, export, backtest, credit_memo, expense_plan
sql/                       01_staging → 07_camels_scorecard (numbered, run in order); 08_backtest
docs/                      data dictionary (.md/.csv), Tableau build guide (7 pages)
data/raw/                  raw API snapshot (JSON) + FDIC field definitions
data/raw_backtest/         backtest snapshot: top-20 copy + failed / survivor banks
output/tableau/            Tableau extracts (CSV)
output/pipeline_summary.md numbers from the latest run
output/credit_memos/       one memo per bank, latest quarter, with an index
output/expense_plan/       plan-vs-actual variance pack for the holdout quarter
output/backtest/           backtest summary and CSVs; credit_memos/ for the backtest banks
tests/                     unit tests
```

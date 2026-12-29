# 2026Q3 Noninterest Expense - Plan vs. Actual

**Plan built from:** Call Report data through 2026Q2 only &nbsp;|&nbsp; **Actuals:** FDIC 2026Q3 filings, pulled separately after the plan &nbsp;|&nbsp; **Banks:** 20 largest U.S. banks (bank-level charters, not holding companies)

## Summary
- Aggregate expense $95.8B vs plan $93.3B (+2.6%). 5 of 20 banks breached the materiality threshold (|variance| >= 5% and >= $50M).
- Over 594 organic bank-quarters of rolling one-quarter-ahead backtest, the plan misses total expense by 5.7% of dollars spent, vs 6.5% for repeating last quarter and 8.8% for the same quarter last year. In 2026Q3: 5.1% vs 4.9% and 11.2% (organic banks). One quarter is a small sample; the backtest is the better guide to which method to trust.

## Bank by bank (U = over plan, F = under plan)
| Bank | Plan ($B) | Actual ($B) | Var ($M) | Var % | F/U | Material | Merger/reorg |
|---|---|---|---|---|---|---|---|
| JPM | 23.96 | 24.99 | +1,024 | +4.3% | U |  |  |
| BAC | 12.10 | 13.79 | +1,692 | +14.0% | U | yes |  |
| WFC | 10.36 | 10.20 | -165 | -1.6% | F |  | yes |
| C | 9.50 | 9.47 | -35 | -0.4% | F |  | yes |
| COF | 8.48 | 8.29 | -186 | -2.2% | F |  |  |
| USB | 4.14 | 4.11 | -28 | -0.7% | F |  |  |
| PNC | 3.81 | 3.61 | -198 | -5.2% | F | yes | yes |
| TFC | 2.77 | 2.79 | +18 | +0.6% | U |  |  |
| BK | 2.49 | 2.69 | +202 | +8.1% | U | yes |  |
| STT | 2.40 | 2.36 | -38 | -1.6% | F |  |  |
| FITB | 2.04 | 2.05 | +8 | +0.4% | U |  | yes |
| TD US | 1.94 | 1.95 | +9 | +0.5% | U |  |  |
| GS | 1.91 | 1.81 | -97 | -5.1% | F | yes |  |
| HBAN | 1.66 | 1.74 | +84 | +5.0% | U | yes |  |
| FCNCA | 1.57 | 1.64 | +66 | +4.2% | U |  |  |
| CFG | 1.31 | 1.33 | +18 | +1.3% | U |  |  |
| BMO US | 1.24 | 1.30 | +61 | +4.9% | U |  |  |
| MS | 1.07 | 1.10 | +29 | +2.7% | U |  |  |
| MS PB | 0.32 | 0.30 | -21 | -6.7% | F |  |  |
| SCHW | 0.23 | 0.24 | +12 | +5.2% | U |  |  |

## Largest variances
- **BAC**: Noninterest expense $13.8B vs plan $12.1B: +$1.7B (+14.0%), unfavorable. Driven by all other expense +$1.5B U. The Call Report does not break this line down further - check the bank's 10-Q for one-off items (litigation, impairment, FDIC assessments).
- **BK**: Noninterest expense $2.7B vs plan $2.5B: +$202M (+8.1%), unfavorable. Driven by all other expense +$144M U and salaries & benefits +$56M U (headcount +$9M, comp per FTE +$47M). The Call Report does not break this line down further - check the bank's 10-Q for one-off items (litigation, impairment, FDIC assessments).
- **PNC**: Noninterest expense $3.6B vs plan $3.8B: -$198M (-5.2%), favorable. Driven by salaries & benefits -$361M F (headcount -$17M, comp per FTE -$344M), partly offset by all other expense +$126M U. Note: bank merged FirstBank on 2026-06-18 - the plan was built on the pre-event base.
- **GS**: Noninterest expense $1.8B vs plan $1.9B: -$97M (-5.1%), favorable. Driven by salaries & benefits -$97M F (headcount +$3M, comp per FTE -$100M).

## How good is the plan?
| Method | Backtest $-weighted error | Backtest avg % error | Backtest within ±5% | 2026Q3 $-weighted error |
|---|---|---|---|---|
| Driver-based plan | 5.7% | 7.3% | 60% | 5.1% |
| Run-rate (last quarter) | 6.5% | 8.2% | 56% | 4.9% |
| Same quarter last year | 8.8% | 11.9% | 43% | 11.2% |

$-weighted error = total dollars missed / total dollars spent. Avg % error weights every bank equally, so small, volatile charters (GS, MS, SCHW bank subsidiaries) dominate it.

$-weighted error by expense line (rolling backtest, organic quarters):

| Line | Plan | Run-rate |
|---|---|---|
| Noninterest expense | 5.7% | 6.5% |
| Salaries & benefits | 4.7% | 5.9% |
| Premises & equipment | 4.4% | 4.5% |
| Amortization & impairment | 38.9% | 61.1% |
| All other expense | 11.6% | 13.3% |

## Method
- **Salaries & benefits** = planned average FTE x planned comp per FTE. FTE grows from the base quarter at the median QoQ rate of the last four quarters; comp per FTE is the base-quarter rate times the bank's median seasonal step into that quarter in prior years (e.g. Q4 incentive true-ups, Q1 payroll taxes and stock awards).
- **Premises** = base-quarter run rate x median seasonal step. **Amortization, all other expense** = median of the last three quarters, so a single one-off (goodwill impairment, FDIC special assessment, litigation charge) does not become next quarter's plan.
- The rule for each line was picked on the rolling backtest; 2026Q3 was not used to choose it.- **Compensation variance** is split into a headcount (volume) and a comp-per-FTE (rate) effect; the two add up to the total exactly.

## Data checks on the holdout pull
- IS05 on holdout: NONIX = sum of expense components: 20 / 20 banks pass
- XP01 on holdout: YTD(Q) - YTD(Q-1) = FDIC NONIXQ: 20 / 20 banks pass
- Base quarter unchanged since snapshot (no amendment): 20 / 20 banks pass
- Negative single-quarter expense lines (amounts reclassified between lines within the year; total still ties): BMO US all other expense

## Limitations
- Public data: this is a plan rebuilt from filings, not a bank's internal budget. Bank-level charters exclude holding-company and non-bank subsidiaries (e.g. most of GS and MS).
- Call Report expense lines are coarse; "all other expense" mixes technology, marketing, legal and FDIC assessments, so its drivers cannot be separated here.
- One-off items (goodwill impairment, special assessments, litigation) are not forecastable from run rates; they show up as variances and should be explained, not planned.

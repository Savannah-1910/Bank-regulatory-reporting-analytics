"""
Run the full pipeline end to end.

    python run_pipeline.py                            # extract from FDIC API + everything else
    python run_pipeline.py --skip-extract             # reuse data/raw/*.json (no network)
    python run_pipeline.py --backtest                 # failed / survivor banks (see src/backtest.py)
    python run_pipeline.py --backtest --skip-extract  # reuse data/raw_backtest/*.json
"""
import argparse
import os
import sys
import time
from pathlib import Path


def step(title: str, fn, *args) -> None:
    t0 = time.time()
    print(f"\n== {title}")
    fn(*args)
    print(f"   done in {time.time() - t0:.1f}s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skip-extract", action="store_true", help="reuse raw JSON already on disk")
    parser.add_argument("--backtest", action="store_true",
                        help="score the backtest banks in a separate database and output folder")
    args = parser.parse_args()

    # config reads the scope when it is first imported, so set it before any import
    os.environ["PIPELINE_SCOPE"] = "backtest" if args.backtest else "main"
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    import credit_memo           # noqa: E402
    import load                  # noqa: E402
    import run_sql               # noqa: E402

    if args.backtest:
        import backtest          # noqa: E402
        if not args.skip_extract:
            step("1. Extract  (backtest banks from FDIC API + top-20 snapshot -> data/raw_backtest)",
                 backtest.extract)
        step("2. Load     (raw JSON -> data/backtest.duckdb)", load.main)
        step("3. Staging + reconciliation checks + metrics  (sql/01-03)", run_sql.run_scripts, ["01", "02", "03"])
        step("4. Stress test + CAMELS-style scorecard  (sql/06-07, unchanged)", run_sql.run_scripts, ["06", "07"])
        step("5. Backtest evaluation  (sql/08)", run_sql.run_scripts, ["08"])
        step("6. Export  (output/backtest)", backtest.export)
        step("7. Credit memos at each bank's evaluation date  (output/backtest/credit_memos)", credit_memo.main)
        return

    import expense_plan          # noqa: E402
    import export                # noqa: E402
    import extract               # noqa: E402
    import variance_commentary   # noqa: E402

    if not args.skip_extract:
        step("1. Extract  (FDIC BankFind API -> data/raw)", extract.main)
        step("1b. Extract holdout quarter for the expense plan  (-> data/raw/expense_actuals.json)",
             expense_plan.extract_holdout)
    step("2. Load     (raw JSON -> DuckDB, data dictionary)", load.main)
    step("3. Staging + reconciliation checks + metrics  (sql/01-03)", run_sql.run_scripts, ["01", "02", "03"])
    step("4. Variance analysis  (sql/04 + driver commentary)", lambda: (run_sql.run_scripts(["04"]),
                                                                        variance_commentary.main()))
    step("5. Peer benchmark  (sql/05)", run_sql.run_scripts, ["05"])
    step("6. Stress test: rate shock + CRE losses  (sql/06)", run_sql.run_scripts, ["06"])
    step("7. CAMELS-style scorecard + watchlist  (sql/07)", run_sql.run_scripts, ["07"])
    step("8. Export  (Tableau CSVs + run summary)", export.main)
    step("9. Credit memos, latest quarter  (output/credit_memos)", credit_memo.main)
    step("10. Expense plan vs actual  (output/expense_plan)", expense_plan.main)


if __name__ == "__main__":
    main()

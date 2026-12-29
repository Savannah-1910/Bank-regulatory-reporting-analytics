"""
Project configuration: bank universe, Call Report fields, peer groups, thresholds.

All dollar amounts in the FDIC BankFind API are reported in THOUSANDS of USD.
We keep raw values in thousands in the staging layer and convert to $ millions
only in presentation tables (metrics / Tableau extracts).
"""
import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Scope: which run this is. Set by `run_pipeline.py --backtest` through the
# PIPELINE_SCOPE environment variable before any module imports config.
#   main      top-20 universe: data/raw -> data/bank_reporting.duckdb -> output/
#   backtest  top-20 + BACKTEST_BANKS: data/raw_backtest -> data/backtest.duckdb
#             -> output/backtest/. Same SQL; the main outputs are not touched.
# ---------------------------------------------------------------------------
SCOPE = os.environ.get("PIPELINE_SCOPE", "main")
if SCOPE not in ("main", "backtest"):
    raise ValueError(f"PIPELINE_SCOPE must be 'main' or 'backtest', not {SCOPE!r}")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
MAIN_RAW_DIR = ROOT / "data" / "raw"
SQL_DIR = ROOT / "sql"
DOCS_DIR = ROOT / "docs"
if SCOPE == "main":
    RAW_DIR = MAIN_RAW_DIR
    DB_PATH = ROOT / "data" / "bank_reporting.duckdb"
    OUTPUT_DIR = ROOT / "output"
    TABLEAU_DIR = OUTPUT_DIR / "tableau"
else:
    RAW_DIR = ROOT / "data" / "raw_backtest"
    DB_PATH = ROOT / "data" / "backtest.duckdb"
    OUTPUT_DIR = ROOT / "output" / "backtest"
    TABLEAU_DIR = OUTPUT_DIR

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
API_BASE = "https://banks.data.fdic.gov/api"
# Official field dictionary (YAML). Used to pull FDIC titles into our data dictionary.
FIELD_DICTIONARY_URL = "https://api.fdic.gov/banks/docs/risview_properties.yaml"

# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------
TOP_N = 20                      # largest banks by total assets at the latest quarter
EXTRACT_START = "20170331"      # pull 2017 so that 2018 quarters have a YoY comparison base
ANALYSIS_START = "2018-03-31"   # reporting window starts 2018Q1
FOCUS_CERT = 628                # JPMorgan Chase Bank, N.A. (FDIC certificate number)

# ---------------------------------------------------------------------------
# Peer groups (by FDIC CERT). The universe is chosen dynamically (top N by
# assets) - any bank not listed here falls into "Other".
# Ticker is the parent holding company ticker, used as a short label.
# ---------------------------------------------------------------------------
BANK_LABELS = {
    # cert: (short_name, peer_group)
    628:   ("JPM",   "Universal / Money-Center"),
    3510:  ("BAC",   "Universal / Money-Center"),
    7213:  ("C",     "Universal / Money-Center"),
    3511:  ("WFC",   "Universal / Money-Center"),
    6548:  ("USB",   "Super-Regional"),
    6384:  ("PNC",   "Super-Regional"),
    9846:  ("TFC",   "Super-Regional"),
    18409: ("TD US", "Super-Regional"),
    6672:  ("FITB",  "Super-Regional"),
    6560:  ("HBAN",  "Super-Regional"),
    16571: ("BMO US", "Super-Regional"),
    11063: ("FCNCA", "Super-Regional"),
    57957: ("CFG",   "Super-Regional"),
    588:   ("MTB",   "Super-Regional"),
    17534: ("KEY",   "Super-Regional"),
    4297:  ("COF",   "Consumer / Card"),
    27471: ("AXP",   "Consumer / Card"),
    57803: ("ALLY",  "Consumer / Card"),
    33124: ("GS",    "Investment Bank / Wealth"),
    32992: ("MS",    "Investment Bank / Wealth"),
    34221: ("MS PB", "Investment Bank / Wealth"),
    57450: ("SCHW",  "Investment Bank / Wealth"),
    639:   ("BK",    "Trust & Custody"),
    14:    ("STT",   "Trust & Custody"),
    913:   ("NTRS",  "Trust & Custody"),
}

# ---------------------------------------------------------------------------
# Backtest banks: scored with the same pipeline to see whether it would have
# warned before the failures. Survivors are the control group: regional banks
# that came under pressure in spring 2023 and did not fail. A model that flags
# them as loudly as the failures cannot tell the two apart.
# cert: (short_name, role)
# ---------------------------------------------------------------------------
BACKTEST_BANKS = {
    24735: ("SIVB", "failed"),     # Silicon Valley Bank, failed 2023-03-10
    57053: ("SBNY", "failed"),     # Signature Bank, failed 2023-03-12
    59017: ("FRC",  "failed"),     # First Republic Bank, failed 2023-05-01
    27332: ("FRBK", "failed"),     # Republic First (Republic Bank), failed 2024-04-26
    57512: ("WAL",  "survived"),   # Western Alliance Bank
    24045: ("PACW", "survived"),   # Pacific Western Bank (Banc of California after its 2023 merger)
    2270:  ("ZION", "survived"),   # Zions Bancorporation, N.A.
    983:   ("CMA",  "survived"),   # Comerica Bank (merged into Fifth Third, 2026)
}

# ---------------------------------------------------------------------------
# Banks whose CET1 includes AOCI (unrealized gains/losses on AFS securities).
# Under the 2019 tailoring rules, Category I-II firms (U.S. GSIBs and their bank
# subsidiaries, plus Northern Trust) must include AOCI; Category III-IV firms may
# opt out, and the large regionals in this universe did. Used by the stress test:
# an AFS loss hits regulatory CET1 only at these banks. HTM losses never do.
# ---------------------------------------------------------------------------
AOCI_IN_CET1 = {628, 3510, 7213, 3511, 33124, 32992, 34221, 639, 14, 913}

# ---------------------------------------------------------------------------
# Variance (flux) materiality thresholds
# A line item is flagged only if BOTH conditions hold:
#   |% change| >= PCT  AND  |$ change| >= AMOUNT
# Using AND avoids two kinds of noise:
#   - big % moves on tiny balances (e.g. OREO +300% from $2M to $8M)
#   - big $ moves that are immaterial relative to a $4T balance sheet
# ---------------------------------------------------------------------------
VARIANCE_PCT_THRESHOLD = 0.10
VARIANCE_AMOUNT_THRESHOLD_K = 1_000_000   # $1B expressed in $ thousands

# ---------------------------------------------------------------------------
# Expense plan vs actual (src/expense_plan.py)
# A plan variance is material if BOTH |variance| >= PCT of plan AND >= AMOUNT.
# Tighter than the flux thresholds: a plan is a commitment, so a 5% miss on a
# quarter's expense base is already worth explaining.
# Seasonal steps need at least FPA_SEASONAL_MIN_YEARS prior years; with fewer
# the plan uses the plain run rate for that line.
# ---------------------------------------------------------------------------
FPA_VARIANCE_PCT_THRESHOLD = 0.05
FPA_VARIANCE_AMOUNT_THRESHOLD_K = 50_000    # $50M expressed in $ thousands
FPA_SEASONAL_MIN_YEARS = 2

# ---------------------------------------------------------------------------
# Call Report fields to extract.
# code: (business_name, statement, category, period_type)
#   period_type:
#     point_in_time - balance as of quarter end
#     ytd           - year-to-date flow (Call Report income statement convention)
#     quarterly     - FDIC-derived single-quarter flow (used to verify our own de-cumulation)
#     ratio_pct     - ratio computed by FDIC, in percent
# ---------------------------------------------------------------------------
FIELDS = {
    # ---- Balance sheet: assets
    "ASSET":    ("Total assets", "Balance Sheet", "Assets", "point_in_time"),
    "CHBAL":    ("Cash & balances due from depository institutions", "Balance Sheet", "Assets", "point_in_time"),
    "FREPO":    ("Fed funds sold & reverse repos", "Balance Sheet", "Assets", "point_in_time"),
    "SC":       ("Total securities (HTM + AFS + equity, net of HTM allowance)", "Balance Sheet", "Assets", "point_in_time"),
    "SCHA":     ("Held-to-maturity securities", "Balance Sheet", "Assets", "point_in_time"),
    "SCAF":     ("Available-for-sale securities", "Balance Sheet", "Assets", "point_in_time"),
    "SCEQFV":   ("Equity securities w/ readily determinable fair value", "Balance Sheet", "Assets", "point_in_time"),
    "SCHTMRES": ("Allowance for credit losses on HTM securities", "Balance Sheet", "Assets", "point_in_time"),
    # ---- Securities detail (stress test): fair value vs. amortized cost, debt securities by
    # remaining maturity / next repricing (Call Report RC-B Memorandum 2)
    "SCAA":     ("AFS securities at amortized cost", "Balance Sheet", "Securities Detail", "point_in_time"),
    "SCHF":     ("HTM securities at fair value", "Balance Sheet", "Securities Detail", "point_in_time"),
    "SCRDEBT":  ("Debt securities (HTM + AFS)", "Balance Sheet", "Securities Detail", "point_in_time"),
    "SCMTGBK":  ("Mortgage-backed securities", "Balance Sheet", "Securities Detail", "point_in_time"),
    "SCNM3LES": ("Non-mortgage debt securities - 3 months or less", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCNM3T12": ("Non-mortgage debt securities - 3 to 12 months", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCNM1T3":  ("Non-mortgage debt securities - 1 to 3 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCNM3T5":  ("Non-mortgage debt securities - 3 to 5 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCNM5T15": ("Non-mortgage debt securities - 5 to 15 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCNMOV15": ("Non-mortgage debt securities - over 15 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPT3LES": ("MBS pass-throughs - 3 months or less", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPT3T12": ("MBS pass-throughs - 3 to 12 months", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPT1T3":  ("MBS pass-throughs - 1 to 3 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPT3T5":  ("MBS pass-throughs - 3 to 5 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPT5T15": ("MBS pass-throughs - 5 to 15 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCPTOV15": ("MBS pass-throughs - over 15 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCO3YLES": ("Other MBS (CMOs) - 3 years or less", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "SCOOV3Y":  ("Other MBS (CMOs) - over 3 years", "Balance Sheet", "Securities Maturity", "point_in_time"),
    "TRADE":    ("Trading assets", "Balance Sheet", "Assets", "point_in_time"),
    "LNLSGR":   ("Gross loans & leases", "Balance Sheet", "Loans", "point_in_time"),
    "UNINC":    ("Unearned income", "Balance Sheet", "Loans", "point_in_time"),
    "LNATRES":  ("Allowance for credit losses (loans)", "Balance Sheet", "Loans", "point_in_time"),
    "LNLSNET":  ("Net loans & leases", "Balance Sheet", "Assets", "point_in_time"),
    "BKPREM":   ("Premises & fixed assets", "Balance Sheet", "Assets", "point_in_time"),
    "ORE":      ("Other real estate owned", "Balance Sheet", "Assets", "point_in_time"),
    "INTAN":    ("Intangible assets", "Balance Sheet", "Assets", "point_in_time"),
    "INTANGW":  ("Goodwill", "Balance Sheet", "Assets", "point_in_time"),
    "AOA":      ("All other assets", "Balance Sheet", "Assets", "point_in_time"),
    "ERNAST":   ("Total earning assets", "Balance Sheet", "Assets", "point_in_time"),
    # ---- Loan composition
    "LNRE":     ("Real estate loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNREDOM":  ("Real estate loans - domestic offices", "Balance Sheet", "Loans", "point_in_time"),
    "LNREFOR":  ("Real estate loans - foreign offices", "Balance Sheet", "Loans", "point_in_time"),
    "LNRECONS": ("Construction & land development loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNREAG":   ("Farmland loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNRERES":  ("1-4 family residential mortgages", "Balance Sheet", "Loans", "point_in_time"),
    "LNREMULT": ("Multifamily loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNRENRES": ("Non-farm non-residential CRE loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNRENROW": ("Non-farm non-residential CRE - owner-occupied", "Balance Sheet", "Loans", "point_in_time"),
    "LNRENROT": ("Non-farm non-residential CRE - other (investor)", "Balance Sheet", "Loans", "point_in_time"),
    "LNCI":     ("C&I loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNCON":    ("Consumer loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNCRCD":   ("Credit card loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNAUTO":   ("Auto loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNCONRP":  ("Other revolving consumer loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNCONOTH": ("Other consumer loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNAG":     ("Agricultural loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNDEP":    ("Loans to depository institutions", "Balance Sheet", "Loans", "point_in_time"),
    "LNMUNI":   ("Loans to states & municipalities", "Balance Sheet", "Loans", "point_in_time"),
    "LNFG":     ("Loans to foreign governments", "Balance Sheet", "Loans", "point_in_time"),
    "LS":       ("Lease financing receivables", "Balance Sheet", "Loans", "point_in_time"),
    "LNSOTHER": ("All other loans", "Balance Sheet", "Loans", "point_in_time"),
    "LNLSSALE": ("Loans held for sale", "Balance Sheet", "Loans", "point_in_time"),
    # ---- Liabilities
    "LIAB":     ("Total liabilities", "Balance Sheet", "Liabilities", "point_in_time"),
    "DEP":      ("Total deposits", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPDOM":   ("Deposits - domestic offices", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPFOR":   ("Deposits - foreign offices", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPIDOM":  ("Interest-bearing domestic deposits", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPNIDOM": ("Noninterest-bearing domestic deposits", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPINS":   ("Estimated insured deposits", "Balance Sheet", "Deposits", "point_in_time"),
    "DEPUNINS": ("Estimated uninsured deposits", "Balance Sheet", "Deposits", "point_in_time"),
    "FREPP":    ("Fed funds purchased & repos", "Balance Sheet", "Liabilities", "point_in_time"),
    "TRADEL":   ("Trading liabilities", "Balance Sheet", "Liabilities", "point_in_time"),
    "OTHBRF":   ("Other borrowed funds", "Balance Sheet", "Liabilities", "point_in_time"),
    "SUBND":    ("Subordinated notes & debentures", "Balance Sheet", "Liabilities", "point_in_time"),
    "ALLOTHL":  ("All other liabilities", "Balance Sheet", "Liabilities", "point_in_time"),
    # ---- Equity
    "EQTOT":    ("Total equity capital (incl. minority interest)", "Balance Sheet", "Equity", "point_in_time"),
    "EQ":       ("Bank equity capital", "Balance Sheet", "Equity", "point_in_time"),
    "EQCONSUB": ("Minority interest in consolidated subs", "Balance Sheet", "Equity", "point_in_time"),
    # ---- Headcount (Schedule RI Memorandum 1): full-time equivalent employees at quarter end.
    # A count, not dollars - see FIELD_UNITS.
    "NUMEMP":   ("Full-time equivalent employees", "Operating", "Headcount", "point_in_time"),
    # ---- Asset quality (point in time)
    "P3ASSET":  ("Loans 30-89 days past due", "Asset Quality", "Delinquency", "point_in_time"),
    "P9ASSET":  ("Loans 90+ days past due", "Asset Quality", "Delinquency", "point_in_time"),
    "NAASSET":  ("Nonaccrual assets", "Asset Quality", "Delinquency", "point_in_time"),
    "NCLNLS":   ("Noncurrent loans & leases", "Asset Quality", "Delinquency", "point_in_time"),
    # ---- Regulatory capital
    "RBCT1C":   ("Common equity tier 1 capital", "Regulatory Capital", "Capital", "point_in_time"),
    "RBCT1J":   ("Tier 1 capital", "Regulatory Capital", "Capital", "point_in_time"),
    "RBCT2":    ("Tier 2 capital", "Regulatory Capital", "Capital", "point_in_time"),
    "RWAJ":     ("Risk-weighted assets", "Regulatory Capital", "Capital", "point_in_time"),
    # ---- Income statement (YTD, Call Report convention)
    "INTINC":   ("Total interest income (YTD)", "Income Statement", "Revenue", "ytd"),
    "EINTEXP":  ("Total interest expense (YTD)", "Income Statement", "Expense", "ytd"),
    "NIM":      ("Net interest income (YTD)", "Income Statement", "Revenue", "ytd"),
    "NONII":    ("Noninterest income (YTD)", "Income Statement", "Revenue", "ytd"),
    "NONIX":    ("Noninterest expense (YTD)", "Income Statement", "Expense", "ytd"),
    # Noninterest expense by component (Schedule RI items 7.a-7.d): the expense plan's lines
    "ESAL":     ("Salaries & employee benefits (YTD)", "Income Statement", "Expense Detail", "ytd"),
    "EPREMAGG": ("Premises & fixed asset expense (YTD)", "Income Statement", "Expense Detail", "ytd"),
    "EAMINTAN": ("Amortization & goodwill impairment (YTD)", "Income Statement", "Expense Detail", "ytd"),
    "EOTHNINT": ("All other noninterest expense (YTD)", "Income Statement", "Expense Detail", "ytd"),
    "ELNATR":   ("Provision for credit losses (YTD)", "Income Statement", "Expense", "ytd"),
    "IGLSEC":   ("Realized gains/losses on securities (YTD)", "Income Statement", "Revenue", "ytd"),
    "IBEFTAX":  ("Income before taxes (YTD)", "Income Statement", "Profit", "ytd"),
    "ITAX":     ("Income taxes (YTD)", "Income Statement", "Expense", "ytd"),
    "EXTRA":    ("Discontinued operations, net (YTD)", "Income Statement", "Profit", "ytd"),
    "NETIMIN":  ("Net income attributable to minority interest (YTD)", "Income Statement", "Profit", "ytd"),
    "NETINC":   ("Net income (YTD)", "Income Statement", "Profit", "ytd"),
    "DRLNLS":   ("Gross charge-offs (YTD)", "Asset Quality", "Charge-offs", "ytd"),
    "CRLNLS":   ("Recoveries (YTD)", "Asset Quality", "Charge-offs", "ytd"),
    "NTLNLS":   ("Net charge-offs (YTD)", "Asset Quality", "Charge-offs", "ytd"),
    # ---- FDIC quarterly versions (control totals for our YTD -> quarter de-cumulation)
    "NETINCQ":  ("Net income (quarter, FDIC)", "Income Statement", "Control", "quarterly"),
    "NIMQ":     ("Net interest income (quarter, FDIC)", "Income Statement", "Control", "quarterly"),
    "NONIIQ":   ("Noninterest income (quarter, FDIC)", "Income Statement", "Control", "quarterly"),
    "NONIXQ":   ("Noninterest expense (quarter, FDIC)", "Income Statement", "Control", "quarterly"),
    "ELNATQ":   ("Provision for credit losses (quarter, FDIC)", "Income Statement", "Control", "quarterly"),
    "NTLNLSQ":  ("Net charge-offs (quarter, FDIC)", "Asset Quality", "Control", "quarterly"),
    # ---- FDIC-reported ratios (used to cross-check our recomputed ratios)
    "RBC1AAJ":  ("Tier 1 leverage ratio (FDIC)", "Ratios", "Capital", "ratio_pct"),
    "IDT1CER":  ("CET1 ratio (FDIC)", "Ratios", "Capital", "ratio_pct"),
    "IDT1RWAJR": ("Tier 1 risk-based capital ratio (FDIC)", "Ratios", "Capital", "ratio_pct"),
    "RBCRWAJ":  ("Total risk-based capital ratio (FDIC)", "Ratios", "Capital", "ratio_pct"),
    "NIMY":     ("Net interest margin, YTD annualized (FDIC)", "Ratios", "Profitability", "ratio_pct"),
    "ROA":      ("Return on assets, YTD annualized (FDIC)", "Ratios", "Profitability", "ratio_pct"),
    "ROE":      ("Return on equity, YTD annualized (FDIC)", "Ratios", "Profitability", "ratio_pct"),
    "EEFFR":    ("Efficiency ratio, YTD (FDIC)", "Ratios", "Profitability", "ratio_pct"),
    "NTLNLSR":  ("Net charge-off rate, YTD annualized (FDIC)", "Ratios", "Asset Quality", "ratio_pct"),
    "NCLNLSR":  ("Noncurrent loans / gross loans (FDIC)", "Ratios", "Asset Quality", "ratio_pct"),
    "LNRESNCR": ("Allowance / noncurrent loans (FDIC)", "Ratios", "Asset Quality", "ratio_pct"),
    "LNLSDEPR": ("Net loans / deposits (FDIC)", "Ratios", "Liquidity", "ratio_pct"),
}

ID_FIELDS = ["CERT", "REPDTE", "NAMEFULL"]

# Fields whose unit is not USD thousands (the data dictionary default for non-ratio fields)
FIELD_UNITS = {"NUMEMP": "employees (FTE)"}

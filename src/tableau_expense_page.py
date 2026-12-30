"""
Write a Tableau workbook (.twb) with the Expense Plan page, built on the three
pre-shaped extracts that src/expense_plan.py writes to output/tableau/:

  expense_page_banks.csv     -> "Plan vs Actual by Bank"   (diverging bars, $M over / under plan)
  expense_page_bridge.csv    -> "Compensation Bridge"      (waterfall: plan -> headcount -> pay rate -> actual)
  expense_page_accuracy.csv  -> "Plan Accuracy"            (error by method, backtest vs holdout)

and a dashboard "Expense Plan" that puts them on one page with a bank filter for the bridge.

Tableau Public cannot save workbooks locally, so this file is the local copy: open it in
Tableau Public, check it, then copy the sheets into the published workbook (or publish it
on its own) with File > Save to Tableau Public.

    python src/tableau_expense_page.py      # -> output/tableau/Bank Expense Plan vs Actual.twb
"""
from xml.sax.saxutils import escape, quoteattr

from config import TABLEAU_DIR

# The file name is the name the workbook gets on Tableau Public.
OUT = TABLEAU_DIR / "Bank Expense Plan vs Actual.twb"
DIR = TABLEAU_DIR.as_posix()

# datasource name -> (caption, csv file, [(column, datatype, role, type, default_format)])
SOURCES = {
    "federated.expense_banks": ("Expense - banks", "expense_page_banks.csv", [
        ("bank", "string", "dimension", "nominal", None),
        ("peer_group", "string", "dimension", "nominal", None),
        ("plan_mm", "real", "measure", "quantitative", "n#,##0"),
        ("actual_mm", "real", "measure", "quantitative", "n#,##0"),
        ("variance_mm", "real", "measure", "quantitative", "n+#,##0;-#,##0"),
        ("variance_pct", "real", "measure", "quantitative", "p+0.0%;-0.0%"),
        ("direction", "string", "dimension", "nominal", None),
        ("threshold", "string", "dimension", "nominal", None),
        ("merger_reorg", "string", "dimension", "nominal", None),
    ]),
    "federated.expense_bridge": ("Expense - comp bridge", "expense_page_bridge.csv", [
        ("bank", "string", "dimension", "nominal", None),
        ("step_order", "integer", "dimension", "ordinal", None),
        ("step", "string", "dimension", "nominal", None),
        ("bar_start_mm", "real", "measure", "quantitative", "n#,##0"),
        ("bar_size_mm", "real", "measure", "quantitative", "n+#,##0;-#,##0"),
        ("bar_type", "string", "dimension", "nominal", None),
    ]),
    "federated.expense_accuracy": ("Expense - plan accuracy", "expense_page_accuracy.csv", [
        ("method", "string", "dimension", "nominal", None),
        ("period", "string", "dimension", "nominal", None),
        ("error_pct", "real", "measure", "quantitative", "p0.0%"),
    ]),
}

# Bar colour on the waterfall. Aggregate, so it stays right when several banks are summed:
# a bank-level "Increase" row and another bank's "Decrease" row for the same step merge into one bar.
BRIDGE_COLOR_CALC = ('IF MIN([step_order]) = 3 THEN "Total" '
                     'ELSEIF SUM([bar_size_mm]) &gt;= 0 THEN "Increase" ELSE "Decrease" END')

# Field names as they show on axes and in tooltips.
CAPTIONS = {"bank": "Bank", "peer_group": "Peer group", "plan_mm": "Plan ($M)",
            "actual_mm": "Actual ($M)", "variance_mm": "Variance vs plan ($M)",
            "variance_pct": "Variance %", "direction": "Direction", "threshold": "Threshold",
            "merger_reorg": "Merger / reorg", "step_order": "Step order", "step": "Step",
            "bar_start_mm": "$M vs plan", "bar_size_mm": "Effect ($M)", "bar_type": "Bar type",
            "method": "Method", "period": "Period", "error_pct": "Plan error"}

RED, GREEN, GREY, BLUE = "#c44e52", "#55a868", "#8c8c8c", "#4c72b0"

# Colour assignments. Tableau keeps these on the datasource, not the worksheet, so every
# sheet that colours by the field gets the same colours.
PALETTES = {
    "federated.expense_banks": ("none:direction:nk", {"Over plan": RED, "Under plan": GREEN}),
    "federated.expense_bridge": ("usr:Calculation_bar_color:nk",
                                 {"Total": GREY, "Increase": RED, "Decrease": GREEN}),
    "federated.expense_accuracy": ("none:method:nk", {"Driver plan": BLUE, "Run-rate": GREY,
                                                      "Same qtr last year": "#bab0ac"}),
}


def datasource(name: str) -> str:
    caption, fname, cols = SOURCES[name]
    tname = fname.replace(".csv", "#csv")
    rel_cols = "\n".join(
        f"            <column datatype='{dt}' name='{c}' ordinal='{i}' />"
        for i, (c, dt, _, _, _) in enumerate(cols))
    meta = "\n".join(
        f"      <column caption={quoteattr(CAPTIONS[c])} datatype='{dt}' name='[{c}]' role='{role}' type='{typ}'"
        + (f" default-format={quoteattr(fmt)}" if fmt else "") + " />"
        for c, dt, role, typ, fmt in cols)
    calc = ""
    if name == "federated.expense_bridge":
        calc = (f"\n      <column caption='Bar Color' datatype='string' name='[Calculation_bar_color]' "
                f"role='dimension' type='nominal'>\n        <calculation class='tableau' "
                f"formula='{BRIDGE_COLOR_CALC}' />\n      </column>")
    # The colour map below refers to a column instance, which the datasource has to declare.
    inst = PALETTES[name][0]
    deriv, col = ("User", inst.split(":")[1]) if inst.startswith("usr:") else ("None", inst.split(":")[1])
    calc += (f"\n      <column-instance column='[{col}]' derivation='{deriv}' name='[{inst}]' "
             f"pivot='key' type='nominal' />")
    return f"""    <datasource caption='{caption}' inline='true' name='{name}' version='18.1'>
      <connection class='federated'>
        <named-connections>
          <named-connection caption='{fname[:-4]}' name='textscan.{name.split('.')[1]}'>
            <connection class='textscan' directory='{DIR}' filename='{fname}' password='' server='' />
          </named-connection>
        </named-connections>
        <relation connection='textscan.{name.split('.')[1]}' name='{fname}' table='[{tname}]' type='table'>
          <columns character-set='UTF-8' header='yes' locale='en_US' separator=','>
{rel_cols}
          </columns>
        </relation>
      </connection>
      <aliases enabled='yes' />
{meta}{calc}
      <extract count='-1' enabled='true' units='records'>
        <connection access_mode='readonly' author-locale='en_US' class='hyper' dbname='{DIR}/{fname[:-4]}.hyper' default-settings='hyper' schema='Extract' sslmode='' tablename='Extract' username=''>
          <relation name='Extract' table='[Extract].[Extract]' type='table' />
        </connection>
      </extract>
      <layout dim-ordering='alphabetic' dim-percentage='0.5' measure-ordering='alphabetic' measure-percentage='0.4' show-structure='true' />
      <style>
{color_map(*PALETTES[name])}
      </style>
    </datasource>"""


def deps(ds: str, columns: list[str], instances: list[tuple[str, str, str, str]], calc: bool = False) -> str:
    """columns: raw column names; instances: (column, derivation, instance name, type)."""
    _, _, cols = SOURCES[ds]
    meta = {c: (dt, role, typ, fmt) for c, dt, role, typ, fmt in cols}
    out = [f"          <datasource-dependencies datasource='{ds}'>"]
    for c in columns:
        dt, role, typ, fmt = meta[c]
        out.append(f"            <column caption={quoteattr(CAPTIONS[c])} datatype='{dt}' name='[{c}]' role='{role}' type='{typ}'"
                   + (f" default-format={quoteattr(fmt)}" if fmt else "") + " />")
    if calc:
        out.append("            <column caption='Bar Color' datatype='string' name='[Calculation_bar_color]' "
                   "role='dimension' type='nominal'>")
        out.append(f"              <calculation class='tableau' formula='{BRIDGE_COLOR_CALC}' />")
        out.append("            </column>")
    for col, deriv, inst, typ in instances:
        out.append(f"            <column-instance column='[{col}]' derivation='{deriv}' name='[{inst}]' "
                   f"pivot='key' type='{typ}' />")
    out.append("          </datasource-dependencies>")
    return "\n".join(out)


def color_map(field: str, mapping: dict[str, str]) -> str:
    maps = "\n".join(f"            <map to='{col}'>\n              <bucket>&quot;{escape(k)}&quot;</bucket>\n"
                     f"            </map>" for k, col in mapping.items())
    return f"""        <style-rule element='mark'>
          <encoding attr='color' field='[{field}]' type='palette'>
{maps}
          </encoding>
        </style-rule>"""


def worksheet(name: str, ds: str, view: str, style: str, mark: str, encodings: str,
              rows: str, cols: str, title: str) -> str:
    caption = SOURCES[ds][0]
    return f"""    <worksheet name='{name}'>
      <layout-options>
        <title>
          <formatted-text>
            <run bold='true' fontsize='12'>{escape(title)}</run>
          </formatted-text>
        </title>
      </layout-options>
      <table>
        <view>
          <datasources>
            <datasource caption='{caption}' name='{ds}' />
          </datasources>
{view}
          <aggregation value='true' />
        </view>
        <style>
{style}
        </style>
        <panes>
          <pane selection-relaxation-option='selection-relaxation-allow'>
            <view>
              <breakdown value='auto' />
            </view>
            <mark class='{mark}' />
            <encodings>
{encodings}
            </encodings>
            <style>
              <style-rule element='mark'>
                <format attr='mark-labels-show' value='true' />
              </style-rule>
            </style>
          </pane>
        </panes>
        <rows>{rows}</rows>
        <cols>{cols}</cols>
      </table>
    </worksheet>"""


def build() -> str:
    b, g, a = "federated.expense_banks", "federated.expense_bridge", "federated.expense_accuracy"

    ws1 = worksheet(
        "Plan vs Actual by Bank", b,
        deps(b, ["bank", "direction", "variance_mm", "variance_pct"], [
            ("bank", "None", "none:bank:nk", "nominal"),
            ("direction", "None", "none:direction:nk", "nominal"),
            ("variance_mm", "Sum", "sum:variance_mm:qk", "quantitative"),
            ("variance_pct", "Sum", "sum:variance_pct:qk", "quantitative")])
        + f"\n          <sort class='computed' column='[{b}].[none:bank:nk]' direction='DESC' "
          f"using='[{b}].[sum:variance_mm:qk]' />",
        "",
        "Bar",
        f"              <color column='[{b}].[none:direction:nk]' />\n"
        f"              <text column='[{b}].[sum:variance_pct:qk]' />",
        f"[{b}].[none:bank:nk]", f"[{b}].[sum:variance_mm:qk]",
        "2026Q3 noninterest expense vs plan ($M): red = over plan, green = under")

    ws2 = worksheet(
        "Compensation Bridge", g,
        deps(g, ["bank", "step", "bar_start_mm", "bar_size_mm", "step_order"], [
            ("bank", "None", "none:bank:nk", "nominal"),
            ("step", "None", "none:step:nk", "nominal"),
            ("bar_start_mm", "Sum", "sum:bar_start_mm:qk", "quantitative"),
            ("bar_size_mm", "Sum", "sum:bar_size_mm:qk", "quantitative"),
            ("Calculation_bar_color", "User", "usr:Calculation_bar_color:nk", "nominal")], calc=True)
        + f"""
          <filter class='categorical' column='[{g}].[none:bank:nk]'>
            <groupfilter function='level-members' level='[none:bank:nk]' user:ui-enumeration='all' user:ui-marker='enumerate' />
          </filter>
          <slices>
            <column>[{g}].[none:bank:nk]</column>
          </slices>""",
        "",
        "GanttBar",
        f"              <color column='[{g}].[usr:Calculation_bar_color:nk]' />\n"
        f"              <size column='[{g}].[sum:bar_size_mm:qk]' />\n"
        f"              <text column='[{g}].[sum:bar_size_mm:qk]' />",
        f"[{g}].[none:step:nk]", f"[{g}].[sum:bar_start_mm:qk]",
        "Comp variance vs plan: headcount vs pay rate ($M)")

    ws3 = worksheet(
        "Plan Accuracy", a,
        deps(a, ["method", "period", "error_pct"], [
            ("method", "None", "none:method:nk", "nominal"),
            ("period", "None", "none:period:nk", "nominal"),
            ("error_pct", "Sum", "sum:error_pct:qk", "quantitative")]),
        "",
        "Bar",
        f"              <color column='[{a}].[none:method:nk]' />\n"
        f"              <text column='[{a}].[sum:error_pct:qk]' />",
        f"[{a}].[none:method:nk]", f"([{a}].[none:period:nk] / [{a}].[sum:error_pct:qk])",
        "Plan error: dollars missed / dollars spent")

    dashboard = f"""    <dashboard name='Expense Plan'>
      <style />
      <size maxheight='1000' maxwidth='1200' minheight='1000' minwidth='1200' />
      <zones>
        <!-- is-fixed / fixed-size (px): without them Tableau sizes the rows itself and
             squeezes the bottom row; the bank chart takes whatever height is left. -->
        <zone h='100000' id='1' type-v2='layout-basic' w='100000' x='0' y='0'>
          <zone h='98000' id='2' param='vert' type-v2='layout-flow' w='98000' x='1000' y='1000'>
            <zone fixed-size='80' h='6000' id='3' is-fixed='true' type-v2='text' w='98000' x='1000' y='1000'>
              <formatted-text>
                <run bold='true' fontsize='18'>Noninterest Expense: 2026Q3 Plan vs. Actual</run>
                <run>Æ&#10;</run>
                <run fontcolor='#666666' fontsize='10'>Plan built from filings through 2026Q2. 20 largest U.S. banks, bank charters only.</run>
              </formatted-text>
            </zone>
            <zone h='44000' id='4' name='Plan vs Actual by Bank' w='98000' x='1000' y='7000' />
            <zone fixed-size='420' h='48000' id='5' is-fixed='true' param='horz' type-v2='layout-flow' w='98000' x='1000' y='51000'>
              <zone h='48000' id='7' param='vert' type-v2='layout-flow' w='48000' x='1000' y='51000'>
                <zone fixed-size='50' h='6000' id='8' is-fixed='true' mode='dropdown' name='Compensation Bridge' param='[{g}].[none:bank:nk]' type-v2='filter' w='48000' x='1000' y='51000' />
                <zone h='42000' id='6' name='Compensation Bridge' w='48000' x='1000' y='57000' />
              </zone>
              <zone h='48000' id='9' name='Plan Accuracy' w='50000' x='49000' y='51000' />
            </zone>
          </zone>
        </zone>
      </zones>
    </dashboard>"""

    windows = "\n".join(
        f"    <window class='worksheet' name='{n}'>\n      <cards>\n        <edge name='left'>\n"
        f"          <strip size='160'>\n            <card type='pages' />\n            <card type='filters' />\n"
        f"            <card type='marks' />\n          </strip>\n        </edge>\n"
        f"        <edge name='top'>\n          <strip size='2147483647'>\n            <card type='columns' />\n"
        f"          </strip>\n          <strip size='2147483647'>\n            <card type='rows' />\n"
        f"          </strip>\n          <strip size='31'>\n            <card type='title' />\n"
        f"          </strip>\n        </edge>\n      </cards>\n    </window>"
        for n in ["Plan vs Actual by Bank", "Compensation Bridge", "Plan Accuracy"])
    viewpoints = "".join(f"\n        <viewpoint name='{n}'>\n          <zoom type='entire-view' />\n        </viewpoint>"
                         for n in ["Plan vs Actual by Bank", "Compensation Bridge", "Plan Accuracy"])
    windows += (f"\n    <window class='dashboard' maximized='true' name='Expense Plan'>\n      <viewpoints>{viewpoints}"
                f"\n      </viewpoints>\n      <active id='-1' />\n    </window>")

    return f"""<?xml version='1.0' encoding='utf-8' ?>
<workbook original-version='18.1' source-build='2026.3.0 (20263.25.1015.0920)' source-platform='win' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <preferences>
    <preference name='ui.encoding.shelf.height' value='24' />
    <preference name='ui.shelf.height' value='26' />
  </preferences>
  <datasources>
{chr(10).join(datasource(n) for n in SOURCES)}
  </datasources>
  <worksheets>
{ws1}
{ws2}
{ws3}
  </worksheets>
  <dashboards>
{dashboard}
  </dashboards>
  <windows source-height='30'>
{windows}
  </windows>
</workbook>
"""


def write_extracts() -> None:
    """Build the .hyper extracts the workbook points at, so Tableau opens it without the
    'Extract Not Found' prompt. Needs the optional tableauhyperapi package; without it,
    Tableau offers to regenerate the extracts from the CSVs on first open."""
    try:
        from tableauhyperapi import (Connection, CreateMode, HyperProcess, Inserter,
                                     SqlType, TableDefinition, TableName, Telemetry)
    except ImportError:
        print("  tableauhyperapi not installed: skipping .hyper extracts")
        return
    import pandas as pd

    sql_types = {"string": SqlType.text(), "real": SqlType.double(), "integer": SqlType.big_int()}
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU,
                      parameters={"log_config": ""}) as hyper:
        for _, fname, cols in SOURCES.values():
            df = pd.read_csv(TABLEAU_DIR / fname)
            table = TableDefinition(TableName("Extract", "Extract"),
                                    [TableDefinition.Column(c, sql_types[dt]) for c, dt, *_ in cols])
            path = TABLEAU_DIR / fname.replace(".csv", ".hyper")
            with Connection(hyper.endpoint, path, CreateMode.CREATE_AND_REPLACE) as con:
                con.catalog.create_schema("Extract")
                con.catalog.create_table(table)
                rows = [[None if pd.isna(v) else (int(v) if dt == "integer" else v)
                         for v, (_, dt, *_) in zip(r, cols)]
                        for r in df[[c for c, *_ in cols]].itertuples(index=False)]
                with Inserter(con, table) as ins:
                    ins.add_rows(rows)
                    ins.execute()
            print(f"  wrote {path.name} ({len(rows)} rows)")


def main() -> None:
    OUT.write_text(build(), encoding="utf-8")
    print(f"  wrote {OUT.relative_to(TABLEAU_DIR.parents[1])}")
    write_extracts()


if __name__ == "__main__":
    main()

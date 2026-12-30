# Tableau Public 搭建指南(6 页 dashboard)

数据都在 `output/tableau/`,重新跑一次 `python run_pipeline.py` 会覆盖这些文件。第 6 页(回测)的数据在 `output/backtest/`,由 `python run_pipeline.py --backtest` 生成。
金额单位都是 **$ millions**(列名带 `_mm`),比率单位都是 **%**。

> 这一步建议你自己动手做:面试官很可能问"你在 Tableau 里是怎么做的"。下面只给结构和关键步骤,具体的配色和排版由你决定。

---

## 0. 连接数据

每个 CSV 都已经带了银行简称(`short_name`)和 peer group,所以**不用建关系**:每个 CSV 单独作为一个数据源连接就行,更简单,也不容易出现重复计算。

1. Tableau Public → **Connect → To a File → Text file**,选 `peer_benchmark.csv`(第 1 页主要用它)。
2. 以后要用其他文件时,点 **Data → New Data Source → Text file** 再连一个。需要连的有:
   - 第 1–3 页:`focus_scorecard.csv`、`variance_analysis.csv`、`exception_report.csv`、`recon_rule_summary.csv`
   - 第 4 页(信用):`camels_ratings.csv`、`camels_components.csv`、`camels_metric_scores.csv`、`camels_watchlist.csv`、`credit_memo_index.csv`
   - 第 5 页(压力测试):`stress_test.csv`、`stress_exposures.csv`
   - 第 7 页(费用预算):单独的工作簿,由脚本生成,见下面 Page 7
   - 第 6 页(回测):`output/backtest/` 下的 `backtest_cross_section_2022q4.csv`、`backtest_timeline.csv`、`credit_memo_index.csv`(和第 4 页的同名文件不是同一个,连接后改名为 `backtest_memo_index` 以免混淆)
3. 检查数据类型:`report_date` 是 Date,`is_material` / `is_focus_bank` 是 Boolean,`pct_change` 是 Number。

建议建的计算字段:

| 名称 | 公式 | 用途 |
|---|---|---|
| `Bank Highlight` | `IF [short_name] = "JPM" THEN "JPM" ELSE "Peers" END` | 颜色:JPM 高亮,同业灰色(每个数据源都可以建) |
| `Pct Change Label` | `IF ISNULL([pct_change]) THEN "n.m." ELSE STR(ROUND([pct_change]*100,1)) + "%" END` | 差异表显示 |
| `Is Latest Quarter` | `[report_date] = {FIXED : MAX([report_date])}` | 默认只看最新季度 |
| `Rating Label` | `STR([composite_rating]) + " – " + CASE [composite_rating] WHEN 1 THEN "Strong" WHEN 2 THEN "Satisfactory" WHEN 3 THEN "Less than satisfactory" WHEN 4 THEN "Deficient" ELSE "Critically deficient" END` | 信用页图例(`camels_ratings`、`credit_memo_index`) |
| `Memo URL` | `"https://github.com/Savannah-1910/Bank-regulatory-reporting-analytics/blob/main/" + [memo_path]` | 在 `credit_memo_index` 里建,用来点击打开 GitHub 上的 memo |

建议建的参数:
- `p_metric`(String,值来自 `peer_benchmark.metric_name`):让用户选要看的指标
- `p_bank`(String,默认 "JPM"):差异分析页选银行

---

## Page 1 — Overview(总览:JPM vs 同业)

| 图 | 数据 | 做法 |
|---|---|---|
| KPI 卡片 ×6 | `focus_scorecard` | CET1、Tier 1 leverage、ROE、NIM、NCO rate、Loan-to-deposit;每张卡显示 `value`、`peer_median`、`standing` |
| 趋势线 | `peer_benchmark` | Columns = `report_date`(季度),Rows = `value`;筛选 `metric_name = p_metric`;JPM 一条线,`peer_median` 做第二条线(Dual Axis 或 Measure Values) |
| 排名条形图 | `peer_benchmark` + `Is Latest Quarter` | 20 家银行横向条形,按 value 排序,颜色 = `Bank Highlight` 或 `peer_group` |
| 百分位热力图(可选) | `peer_benchmark` | Rows = `metric_name`,Columns = `quarter_label`,Color = `peer_percentile`,筛选 JPM,一眼看出哪些指标长期领先或落后 |

## Page 2 — Variance Analysis(差异分析)

| 图 | 数据 | 做法 |
|---|---|---|
| 筛选器 | `variance_analysis` | `short_name`(= p_bank)、`quarter_label`、`comparison`(QoQ/YoY)、`section`、只看 `is_material` |
| 差异明细表 | `variance_analysis` | Rows = `line_name`(按 `sort_order` 排序),列 = `prior_value_mm`、`value_mm`、`change_mm`、`Pct Change Label`;`is_material = True` 的行标红;**Tooltip 放 `commentary`** |
| 净利润桥(Waterfall) | `variance_analysis` 筛选 `parent_code = "NETINC_Q"` | 用 Gantt Bar + Running Total 做瀑布图,展示净利润 QoQ 变动由哪些科目构成 |
| 同业对比 | `variance_analysis` | 选一个科目(比如 Total deposits),横向条形显示 20 家银行同一季度的 `pct_change` |

## Page 3 — Exceptions(例外清单)

| 图 | 数据 | 做法 |
|---|---|---|
| 规则通过率 | `recon_rule_summary` | 条形图:`rule_id` × `pass_rate_pct`,颜色按 `category` |
| 严重程度汇总 | `exception_report` | Count by `severity` × `resolution_status`(Explained / Open) |
| 热力图 | `exception_report` | Rows = `short_name`,Columns = `quarter_label`,Color = 例外数量 |
| 例外明细表 | `exception_report` | `severity`、`rule_name`、`short_name`、`quarter_label`、`detail`、`structure_events`、`resolution_status` |

---

## Page 4 — Credit Risk(CAMELS 式评分)

评级是 1(最好)到 5(最差),颜色建议用**单色由浅到深**(1 浅、5 深),不要用红绿:大部分格子是 1–2,红绿会让整张图看起来都是"好",而且色盲不友好。

| 图 | 数据 | 做法 |
|---|---|---|
| 评级总表 | `credit_memo_index` | 每家银行一行:`short_name`、`Rating Label`、`composite_score`、`outlook`、`weakest_component`、`flags`。加 **Dashboard → Actions → Go to URL**,URL 用 `Memo URL`,点一行就打开那家银行的 memo |
| 综合评级热力图 | `camels_ratings` | Rows = `short_name`,Columns = `quarter_label`,Color = `composite_rating`(改成 Discrete),Tooltip 放 `weakest_component`、`score_change_4q`。能直接看到 2020Q1 的 Citizens、2022–23 的 Truist / BNY 变成 3 |
| 单家银行组成部分 | `camels_components` | 筛选 `short_name = p_bank`;Rows = `component_name`,Columns = `quarter_label`,Color = `component_rating`,Label = `component_rating`;Tooltip 放 `weakest_metric`、`peer_percentile` |
| 评级分布(迁移) | `camels_ratings` | Columns = `quarter_label`,Rows = `CNT(cert)`,Color = `composite_rating`,堆叠条形图:每个季度有几家是 1 / 2 / 3 |
| 指标下钻 | `camels_metric_scores` | 筛选银行和季度;Rows = `metric_name`,Columns = `score`(条形),Label 显示 `scored_value`;Tooltip 放 `band_1`–`band_4`,让人看到分数是怎么来的 |
| 预警清单 | `camels_watchlist` | `quarter_label`、`short_name`、`flag_id`、`flag_name`、`detail`;筛选器放 `flag_id`(EW1–EW5) |

## Page 5 — Stress Test(压力测试)

| 图 | 数据 | 做法 |
|---|---|---|
| 资本"三连跳"(哑铃图) | `stress_test`,筛选 `scenario_id = "RATE_200"` + `Is Latest Quarter` | 每家银行一行,三个点:`cet1_ratio_start`(报表 CET1)、`cet1_ratio_economic_start`(确认未实现亏损后)、`cet1_ratio_post_economic`(+200bp 后)。用 Measure Values 做圆点,再用 Line 连起来;加 **Reference Line = 6.5**。BAC 从 12.1% 到 7.9% 再到 4.9%,一眼可见 |
| SVB 模式散点图 | `stress_exposures`,筛选一个季度 | Columns = `unrealized_loss_pct_cet1`,Rows = `uninsured_deposit_pct`,Color = `svb_pattern`,Label = `short_name`;加 **Reference Line:Y = 60**(EW5 的未保险存款门槛)和 **X = 40**(未实现亏损指标评 4 分的界线;EW5 实际看的是 S 综合评级,所以以颜色为准)。右上角就是"利率亏损 + 挤兑风险"区域 |
| 情景表 | `stress_test`,筛选银行和季度 | Rows = `scenario_name`,列 = `total_loss_pretax_mm`、`cet1_ratio_post_regulatory`、`cet1_ratio_post_economic`、`ppnr_quarters`;`breach_regulatory` / `breach_economic` 为 True 的格子标色 |
| 杠杆率时间线 | `stress_test`,筛选 `RATE_200` | Columns = `report_date`,Rows = `tier1_leverage_post_regulatory`,筛选 BK;**Reference Line = 5**。BNY 在 2020 年以来有 10 个季度在 +200bp 下跌破 5% |
| CRE 集中度 | `stress_exposures` + `Is Latest Quarter` | 横向条形:`investor_cre_pct_capital`,**Reference Line = 300**(监管指引);第二张用 `construction_pct_capital`,线 = 100。前 20 大银行都远低于门槛,这张图的意思是"CRE 在这些银行是盈利问题,不是资本问题" |

## Page 6 — Backtest(2023–24 倒闭银行回测)

这一页是整个项目最有说服力的一页,建议放在 Story 的最后。

| 图 | 数据 | 做法 |
|---|---|---|
| 2022Q4 散点图(核心图) | `backtest_cross_section_2022q4` | 和第 5 页的散点图一样:X = `unrealized_loss_pct_cet1`,Y = `uninsured_deposit_pct`,Reference Line Y = 60;Color = `bank_group`(failed 用醒目色,survived 用第二种颜色,top-20 用灰色),Shape = `svb_pattern`,Label = `short_name`。四家倒闭银行都在右上角,但 BK、STT、CMA 也在:标题可以写 "EW5 flagged all 4 failures at 2022Q4, and 3 of 24 others" |
| 综合评分排名 | `backtest_cross_section_2022q4` | 横向条形:`composite_score`,按 `rank_composite` 排序,颜色 = `bank_group`。SVB 排在第 17 位:评级本身没认出 SVB,这是诚实的结果,要放出来 |
| 倒闭前时间线 | `backtest_timeline`,筛选 `backtest_role = "failed"` | Columns = `quarter_label`,Rows = `short_name`,Color = `composite_rating`,Shape / Label = `svb_pattern`(EW5 亮起的季度)。Tooltip 放 `months_to_failure`、`unrealized_loss_pct_cet1`、`uninsured_deposit_pct` |
| 回测 memo 表 | `backtest_memo_index` | 和第 4 页的评级总表一样,加 Go to URL 动作;SVB 那一行打开的就是"2023 年 1 月能写出来的 memo" |

## Page 7 — Expense Plan vs Actual(费用预算 vs 实际)

已发布:**[Bank Expense Plan vs Actual](https://public.tableau.com/app/profile/savannah.bai/viz/BankExpensePlanvsActual/ExpensePlan)**。这一页是单独的工作簿,不用手搭:

```
python src/expense_plan.py           # 写 output/tableau/expense_page_*.csv
python src/tableau_expense_page.py   # 写 output/tableau/Bank Expense Plan vs Actual.twb(装了 tableauhyperapi 还会写 .hyper)
```

用 Tableau Public 打开 .twb,**File → Save to Tableau Public**。Tableau Public 用文件名当作品名。.twb 和 .hyper 里有本机路径,不进 git。

| 图 | 数据 | 做法 |
|---|---|---|
| Plan vs Actual by Bank | `expense_page_banks.csv` | Rows = `bank`(按 `variance_mm` 降序),Columns = `variance_mm`,颜色 = `direction`(超支红、节省绿),标签 = `variance_pct` |
| Compensation Bridge | `expense_page_bridge.csv` | Gantt Bar:Rows = `step`,Columns = `bar_start_mm`,Size 和标签 = `bar_size_mm`。只画差异(人数 → 人均薪酬 → 合计),从 0 开始:预算和实际薪酬是差异的约 50 倍,从 0 画预算到实际会看不见中间两根。起点和长度在 CSV 里算好了,多家银行相加仍是一座正确的桥,所以右上角的银行筛选不需要表计算 |
| Plan Accuracy | `expense_page_accuracy.csv` | Rows = `method`,Columns = `period` / `error_pct`,颜色 = `method`。误差按金额加权(少算或多算的金额 / 实际花费) |

看板 1200 × 1000:标题行固定 80px,底部一行固定 420px(`is-fixed`),银行图占剩下的高度。不固定的话 Tableau 会自己分配高度,把底部压扁。

---|---|---|
| 预算 vs 实际条形图(核心图) | `expense_plan_vs_actual`,筛选 `is_holdout = True`、`line_code = "TOTAL"` | Rows = `short_name`(按 `actual_mm` 排序),Columns = `plan_mm` 和 `actual_mm` 并排(Measure Values),或用 Bullet Graph:bar = `actual_mm`,reference line = `plan_mm`。颜色 = `fav_unfav`(U 用红,F 用绿),`is_material` 的银行加粗 |
| 科目拆解 | 同上,`line_code` ≠ "TOTAL",筛选一家银行 | 横向条形:`line_name` × `variance_mm`,正数(U)往右、负数(F)往左。Tooltip 放 `structure_events` |
| 薪酬桥(Waterfall) | 同上,`line_code = "COMP"` | 三根柱:`plan_mm` → `volume_effect_mm`(人数)→ `rate_effect_mm`(人均薪酬)→ 实际。和第 2 页的净利润桥一样用 Gantt Bar + Running Total |
| 预测准确度 | `expense_plan_accuracy`,筛选 `line_code = "TOTAL"` | 分组条形:Columns = `scope`(回测 / 2026Q3),Rows = `wape_pct`,Color = `method`。标题可以写 "Driver plan misses 5.7% of dollars vs 6.5% for last-quarter run rate" |
| 回测时间线(可选) | `expense_plan_vs_actual`,`line_code = "TOTAL"`,筛选一家银行 | Columns = `report_date`,Rows = `actual_mm` 和 `plan_mm` 两条线;Q4、Q1 的季节性(年底奖金调整、年初工资税)一眼能看出来 |

---

## 发布

1. **Dashboard → New Dashboard**,六页分别做成六个 dashboard,再用 **Story** 或者导航按钮(Navigation object)串起来。顺序建议:Overview → Variance → Exceptions → Credit Risk → Stress Test → Backtest(前三页是报表质量,后三页是信用风险)。
2. Size 用 **Fixed**(固定尺寸在 Tableau Public 上显示最稳定),宽度统一 1200。高度按内容定:已发布的 workbook 里 Overview、Variance、Credit Risk、Stress Test、Backtest 是 1200 × 1000,Exceptions 有 32 条规则和 135 行明细,用 1200 × 1300(页面往下滚动)。
3. **File → Save to Tableau Public**,发布后把链接填进 README 的 "Tableau Public dashboard" 那一行,同时放到简历和 LinkedIn。

`variance_analysis.csv` 大约 9 万行,`camels_metric_scores.csv` 大约 1 万行。如果打开慢,可以在数据源页加 Extract filter,比如只保留 `report_date >= 2022-03-31`。

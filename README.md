# 电商互动游戏转化分析与智能分析工作流

可复现的仿真分析仓库：包含六臂广告 AB 实验与砸蛋活动严格顺序漏斗的 Excel 数据、Python 仿真/分析代码，以及由 `ab-experiment`、`funnel-analysis` 两个 skill 生成的正式离线 HTML 报告。

> **仿真声明**：所有用户、事件、转化和金额均由固定随机种子生成，仅用于验证统计与工作流方法，不代表真实业务效果。

## 正式报告

- AB 实验报告：[reports/ab-experiment/ecommerce-game-20261221/report.html](reports/ab-experiment/ecommerce-game-20261221/report.html)
- 漏斗分析报告：[reports/funnel-analysis/ecommerce-game-20261221/report.html](reports/funnel-analysis/ecommerce-game-20261221/report.html)

报告目录同时保留对应 skill 的 `plan.yaml`、`evidence.json`、`report.json`、`validation.json`、`run_manifest.json` 等审计产物。两个 `validation.json` 的 `ok` 均为 `true`。

## 数据与核心结果

### AB 实验

- 用户级工作簿：`data/ab_experiment_users.xlsx`，211,896 行、6 列。
- 六臂等比例：无广告对照 + 首页 Banner、Push 通知、搜索结果、好友分享、积分商城；每组 35,316 人。
- 主指标 CVR：五个渠道均正向且 Holm 校正后显著，绝对提升 1.37–1.82 个百分点。
- 辅助指标总 GMV：五个渠道均正向且 Holm 校正后显著，总额相对提升 6.29%–10.10%。
- SRM：`χ²=0`、`df=5`、`p=1.0000`，未检测到失衡。
- 判断：有条件推进，仅适合小步验证；未设置最小业务门槛，也未包含成本或完整护栏。

### 漏斗分析

- 事件明细工作簿：`data/funnel_events.xlsx`，275,289 行、6 列、60,000 名用户；时间覆盖 2026-11-01 至 2026-11-21，每天都有新曝光。
- 路径：`impression → activity_enter → egg_click → lottery_open → order_place → pay_success`。
- 支持同一用户多次参与：每个用户保留首次轮次，并可追加 0–3 个新 `impression` 开始的轮次；共 32,490 名用户多次曝光、7,428 名用户多次砸蛋，单用户最多参与 4 轮。
- `reward_type` 仅在 `lottery_open` 行有值，取值为无门槛券、满减券、积分、实物；其余行为空。
- 在截止日前可完成的窗口内生成 5,510 条 `platform_revisit` 留存事件：只对进入过活动页且 D+7 不晚于 2026-11-21 的用户生成；金额与奖励字段为空，它不属于漏斗六阶段。
- 漏斗 SQL 实时宽表保留全部 60,000 名用户的所有已观测行为且不筛窗口成熟度；`funnel-analysis` skill 报告按自身规则只纳入窗口已结束的 39,883 人，另有 20,117 名近期入组因未成熟被排除。成熟队列总体转化：39,883 → 3,726，最终支付转化率 9.3%（95% Wilson CI 9.1%–9.6%）。
- 最弱条件转化：`lottery_open → order_place`，条件转化率 26.9%，条件流失率 73.1%。
- 最大绝对流失：`lottery_open → order_place`，流失 12,223 人，占成熟入组 30.6%。
- 渠道差异为描述性关联，不做因果或 A/B 显著性宣称。

## 目录结构

```text
ecommerce-game-analytics/
├─ README.md
├─ requirements.txt
├─ .env.example
├─ .gitignore
├─ data/
│  ├─ ab_experiment_users.xlsx
│  ├─ funnel_events.xlsx
│  └─ funnel_events.csv              # MySQL LOAD DATA 导入副本
├─ sql/
│  └─ funnel_analysis.sql            # MySQL 导入与三张分析表
├─ src/
│  ├─ ab_experiment_simulate.py
│  ├─ ab_experiment.py
│  ├─ funnel_analysis_simulate.py
│  └─ funnel_analysis.py
├─ workflow/
│  ├─ run_workflow.py                # 重新运行已确认的两个 skill 计划
│  ├─ skills/
│  │  ├─ ab-experiment/
│  │  └─ funnel-analysis/
│  └─ __init__.py
├─ reports/
│  ├─ ab-experiment/ecommerce-game-20261221/
│  │  ├─ report.html
│  │  ├─ evidence.json / report.json / validation.json
│  │  └─ plan.yaml / run_manifest.json 等
│  └─ funnel-analysis/ecommerce-game-20261221/
│     ├─ report.html
│     ├─ delivery_summary.md
│     ├─ evidence.json / report.json / validation.json
│     └─ plan.yaml / confirmation.json / run_manifest.json 等
├─ scripts/run_all.py
├─ tests/test_pipeline.py
└─ docs/
   ├─ architecture.md
   ├─ metrics.md
   ├─ data_dictionary.md
   └─ methodology.md
```

`workflow/skills/` 是仓库内使用的工作副本；本次正式分析在其 `references/projects/` 下新增了数据约定 `ecommerce-game-ad-ab.yaml` 和 `ecommerce-game-funnel.yaml`。原始 `D:\Agent_Projects\ab-experiment`、`D:\Agent_Projects\funnel-analysis` 未被修改。

## 运行

环境：Python 3.13，依赖见 `requirements.txt`。

```powershell
cd D:\Agent_Projects\ecommerce-game-analytics

# 重新运行已确认的两套 skill 正式计划，并覆盖仓库内 reports/ 下对应产物
& 'D:\The_Anaconda\python.exe' -B scripts\run_all.py

# 核心测试
& 'D:\The_Anaconda\python.exe' -B -m pytest -q -p no:cacheprovider tests\test_pipeline.py
```

`scripts/run_all.py` 只运行已确认的计划，不重新生成或改写 Excel，因为漏斗计划的确认封签与输入工作簿哈希绑定；如需改变数据，应先重新生成数据并按 skill 流程重新确认计划。

## 当前范围

- 包含：AB 仿真/期末分析、漏斗仿真/严格顺序分析、两份正式 skill HTML 报告、审计产物与测试。
- 不包含：留存模型、CTR/ROI 等额外指标、旧版自定义 Markdown 报告以及 BI 辅助工作簿。
- 漏斗数据已额外导出 UTF-8 CSV，并配有 `sql/funnel_analysis.sql`：可导入 MySQL `exercises` 数据库并生成自然日实时用户宽表、活动第 1–21 天累计的“砸蛋次数分桶（1次/2次/3次以上）× 激励类型”组合转化快照和 7 日复访表；组合转化快照的分母为截至 `base_date` 的组合用户，分子为这些用户在完整观察期截止日前的最终支付，便于后续 Power BI 统一日期切片。
- `ads_retention_7d` 的日期骨架从 2026-11-01 补齐到数据截止日 2026-11-21，每天保留五种 `reward_type`；每个用户只归属首次 `activity_enter` 当天，`base_activity_uv` 每天保留真实首日入组人数；仅最近 7 个自然日（2026-11-15 至 2026-11-21）尚未成熟的 `day7_revisit_uv` 填 0。

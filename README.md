# 电商互动游戏转化分析与智能分析工作流

可复现的仿真分析仓库：包含六臂广告 AB 实验与砸蛋活动严格顺序漏斗的 Excel 数据、Python 仿真/分析代码、MySQL 分析层、由 `ab-experiment`/`funnel-analysis` 两个 skill 生成的正式离线 HTML 报告，以及可直接在 Power BI Desktop 中打开编辑的 PBIP 看板项目。

> **仿真声明**：所有用户、事件、转化和金额均由固定随机种子生成，仅用于验证统计与工作流方法，不代表真实业务效果。

## 正式报告

- AB 实验报告：[reports/ab-experiment/ecommerce-game-20261221/report.html](reports/ab-experiment/ecommerce-game-20261221/report.html)
- 漏斗分析报告：[reports/funnel-analysis/ecommerce-game-20261221/report.html](reports/funnel-analysis/ecommerce-game-20261221/report.html)

报告目录同时保留对应 skill 的 `plan.yaml`、`evidence.json`、`report.json`、`validation.json`、`run_manifest.json` 等审计产物。两个 `validation.json` 的 `ok` 均为 `true`。

## 效果预览

### AB 实验期末报告

[![AB 实验期末报告预览](reports/ab-experiment/ecommerce-game-20261221/preview.png)](reports/ab-experiment/ecommerce-game-20261221/report.html)

### 漏斗分析报告

[![漏斗分析报告预览](reports/funnel-analysis/ecommerce-game-20261221/preview.png)](reports/funnel-analysis/ecommerce-game-20261221/report.html)

### Power BI：活动大盘概览

[![Power BI 活动大盘概览](bi/screenshots/01_activity_overview_readme.png)](bi/电商互动游戏用户转化分析.pbip)

### Power BI：转化漏斗分析

[![Power BI 转化漏斗分析](bi/screenshots/02_conversion_funnel_readme.png)](bi/电商互动游戏用户转化分析.pbip)

> 点击报告图片可打开可离线查看的完整 HTML 报告；点击 Power BI 图片可进入 PBIP 项目目录说明。README 使用的展示版截图已裁去 Power BI 编辑器侧栏，原始截图也保留在 `bi/screenshots/`。

## Power BI 看板

可编辑项目：[bi/电商互动游戏用户转化分析.pbip](bi/电商互动游戏用户转化分析.pbip)

看板使用 Power BI Project（PBIP）格式，包含 TMDL 语义模型、页面 JSON 和 14 个 DAX 度量值。用 Power BI Desktop 打开 `.pbip` 后，从本地 MySQL `exercises` 数据库刷新即可。

### 页面 1：活动大盘概览

- 激励类型切片器与日期切片器，两页之间同步
- 当日总 GMV、活动用户 D7 留存率卡片及其较前日变化
- 按激励类型拆分的当日 GMV 饼图
- GMV 与 D7 留存率双轴折线图：选择某一天时显示 2026-11-01 至所选日的走势；未选择时默认到最大日期 2026-11-21
- `无激励` 仅作为模型内部技术成员保障关系完整性，已从业务切片器和饼图中过滤

### 页面 2：转化漏斗分析

- 激励类型与日期切片器
- 六阶段 UV 漏斗：曝光、进入活动页、砸蛋、开奖、下单、支付；漏斗标签显示数值及相对上一步转化率
- “激励类型 × 砸蛋次数分桶”矩阵：
  - 横轴：`积分 / 满减券 / 无门槛券 / 实物`
  - 纵轴：`1次 / 2次 / 3次以上`
  - 值：全观察期最终支付人数 / 截至观察日累计组合人数
- 原始事件表中非开奖行的空 `reward_type` 不再直连激励维度，避免出现 `(空白)` 成员

### 数据源与刷新

| MySQL 表 | 用途 |
|---|---|
| `dws_user_daily_funnel` | 自然日实时漏斗宽表：UV、GMV、奖励及行为标记 |
| `ads_retention_7d` | 按首日入组日与奖励类型聚合的 D7 复访；最近 7 日 `day7_revisit_uv=0`，但 `base_activity_uv` 保留真实新增 |
| `ads_egg_click_reward_conversion` | 活动第 1–21 天累计组合快照；只包含实际获得奖励且至少砸蛋一次的用户 |

MySQL 连接配置在 TMDL 分区中指向 `localhost / exercises`，仓库不保存数据库密码。PBIP 下的 `.pbi/` 缓存、`localSettings.json` 以及二进制 `.pbix/.pbit` 已由 `.gitignore` 排除，不应提交。

### 口径区别：漏斗报告 vs 实时 BI

- `funnel-analysis` HTML 报告使用**成熟观察窗口**：只把 7 天观察窗已结束的实体纳入主分母，当前为 39,883 人，另有 20,117 人未成熟被排除。
- MySQL/Power BI 实时漏斗宽表**不筛成熟度**：按自然日保留全部已观测用户，当前覆盖 60,000 人。
- 两种口径回答的问题不同，相同筛选条件下的 UV 与转化率不能直接对等比较。

## 数据与核心结果

### AB 实验

- 用户级工作簿：`data/ab_experiment_users.xlsx`，211,896 行、6 列。
- 六臂等比例：无广告对照 + 首页 Banner、Push 通知、搜索结果、好友分享、积分商城；每组 35,316 人。
- 主指标 CVR：五个渠道经合并比例 z 检验与 Holm 校正后均正向显著，绝对提升 1.37–1.82 个百分点。
- 辅助指标总 GMV：采用普通双样本 t 检验（合并方差、等方差假设，自由度 `n₁+n₂−2`），五个渠道经 Holm 校正后均正向显著，总额相对提升 6.29%–10.10%。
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
├─ bi/
│  ├─ 电商互动游戏用户转化分析.pbip
│  ├─ screenshots/                    # Power BI 双页看板截图
│  ├─ 电商互动游戏用户转化分析.Report/
│  │  └─ definition/                 # 两页布局、视觉对象与筛选器
│  └─ 电商互动游戏用户转化分析.SemanticModel/
│     ├─ definition/tables/          # MySQL 表、维度表、DAX 度量值表
│     └─ definition/relationships.tmdl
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

- 包含：AB 仿真/期末分析、漏斗仿真/严格顺序分析、两份正式 skill HTML 报告、MySQL 三张分析表、PBIP Power BI 双页看板、审计产物与测试。
- 不包含：预测型留存模型、CTR/ROI 等额外指标、旧版自定义 Markdown 报告。
- 漏斗数据已额外导出 UTF-8 CSV，并配有 `sql/funnel_analysis.sql`：可导入 MySQL `exercises` 数据库并生成自然日实时用户宽表、活动第 1–21 天累计的“砸蛋次数分桶（1次/2次/3次以上）× 激励类型”组合转化快照和 7 日复访表；组合转化快照的分母为截至 `base_date` 的组合用户，分子为这些用户在完整观察期截止日前的最终支付，便于后续 Power BI 统一日期切片。
- `ads_retention_7d` 的日期骨架从 2026-11-01 补齐到数据截止日 2026-11-21，每天保留五种 `reward_type`；每个用户只归属首次 `activity_enter` 当天，`base_activity_uv` 每天保留真实首日入组人数；仅最近 7 个自然日（2026-11-15 至 2026-11-21）尚未成熟的 `day7_revisit_uv` 填 0。

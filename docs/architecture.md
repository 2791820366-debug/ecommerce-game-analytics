# 项目架构

## 目标

本仓库把两条分析链路放在同一个可复现工程中：

1. **AB 实验**：六臂等比例广告实验的仿真、SRM、CVR/总 GMV 期末检验和 Holm 多重检验。
2. **漏斗分析**：砸蛋活动事件明细仿真、严格顺序漏斗、条件/绝对流失、Wilson 区间与分渠道下钻。

项目使用 Python、Excel 与一份 MySQL 漏斗导入 SQL；不包含留存预测或真实业务数据。

## 目录与职责

```text
ecommerce-game-analytics/
├─ README.md
├─ requirements.txt
├─ .env.example
├─ .gitignore
├─ src/
│  ├─ ab_experiment_simulate.py      # 六臂用户级仿真，导出 CSV/XLSX
│  ├─ ab_experiment.py               # SRM + CVR/GMV + Holm
│  ├─ funnel_analysis_simulate.py    # 严格顺序事件流仿真，导出 CSV/XLSX
│  └─ funnel_analysis.py             # 严格顺序漏斗与渠道下钻
├─ workflow/
│  ├─ skills/
│  │  ├─ ab-experiment/              # 原 ab-experiment skill 的完整副本
│  │  └─ funnel-analysis/            # 原 funnel-analysis skill 的完整副本
│  ├─ run_workflow.py                # 重跑已确认的两个 skill 正式计划
│  └─ __init__.py
├─ data/
│  ├─ ab_experiment_users.xlsx       # AB 用户级数据
│  ├─ funnel_events.xlsx             # 漏斗事件明细
│  └─ funnel_events.csv              # UTF-8 CSV，供 MySQL LOAD DATA 使用
├─ sql/
│  └─ funnel_analysis.sql            # 导入 MySQL 并生成三张分析表
├─ reports/
│  ├─ ab-experiment/ecommerce-game-20261221/
│  │  └─ report.html + evidence/validation/manifest/plan 等
│  └─ funnel-analysis/ecommerce-game-20261221/
│     └─ report.html + delivery_summary/evidence/validation/manifest/plan 等
├─ scripts/run_all.py                # 一键入口
├─ tests/test_pipeline.py
└─ docs/
   ├─ architecture.md
   ├─ metrics.md
   ├─ data_dictionary.md
   └─ methodology.md
```

## 数据流

```text
固定随机种子
    ├─ AB 仿真 ──> data/ab_experiment_users.xlsx
    │                    │
    │                    ├─ SRM / CVR / 总 GMV / Holm
    │                    └─ ab-experiment skill 报告与审计产物
    │
    └─ 漏斗仿真 ─> data/funnel_events.xlsx
                         │
                         ├─ 严格顺序匹配 / 条件转化 / 双视角流失 / 分渠道
                         └─ funnel-analysis skill 报告与审计产物
```

## 两层实现

- `src/` 下四个模块是轻量、可直接运行的项目实现，适合 Excel 导出与教学演示。
- `workflow/skills/` 是用户原有两个 skill 的完整副本，保留其原始规范、脚本、模板和测试。它们作为可复用的 AI 工作流方法层，不修改原始目录。
- `workflow/run_workflow.py` 只调用已确认的两个 skill 正式计划，把报告和审计产物写入仓库内 `reports/`；它不生成旧版自定义报告。Power BI 双页看板以可编辑 PBIP 项目保存在 `bi/`，连接本地 MySQL 的 `exercises` 数据库。

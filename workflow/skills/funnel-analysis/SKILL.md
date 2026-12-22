---
name: funnel-analysis
description: 从事件明细 CSV/XLSX 生成按实体首次进入、严格顺序匹配的漏斗分析草稿、正式计划和单文件离线 HTML 报告，包含证据 ID、完整观察队列、耗时、趋势、分群与数据质量说明。不用于阶段汇总表反推路径、因果判断、A/B 显著性检验或持续监控。
---

# 事件明细漏斗分析

固定脚本负责测绘、计算、证据校验、结论文本重放和 HTML 渲染；Codex 只负责把数据事实理解成业务语义、写出 draft，并在用户确认后运行正式链路。不要手算指标、编造结论、手改正式计划或拼 HTML。

## 输出目录约定

- 每次分析在工作区根的 `funnel-analysis-output/<run-dir>/` 下保存运行产物。
- 命令中的 `<run-dir>` 均指该目录；不要把运行产物写入 skill 目录。

## 先读

- 开始任务先读 [references/method.md](references/method.md) 和 [references/config-guide.md](references/config-guide.md)。
- 只读取真实需要的文件；不要把 `assets/` 当成提示词。`scripts/` 通过命令调用，除非排错否则不必通读。

## 工作流

### 1. 测绘并匹配已有项目约定

先运行确定性匹配，再决定复用还是新建：

```bash
python scripts/run_funnel.py match-project --input <data.csv|xlsx> --projects-dir references/projects --out-dir <run-dir>
```

- `reuse`：恰好一个约定结构兼容。仍要读该约定，并在 draft 中说明拟复用哪个约定及本次业务理解。
- `ambiguous`：把兼容约定及差异交给用户消除歧义，不静默挑选。
- `new_project`：不带 `--project` 运行 `profile`，从事实测绘中提出字段角色和新的项目约定候选。

```bash
python scripts/run_funnel.py profile --input <data> --out-dir <run-dir>
```

`profile.json` / `profile.md` 只给字段、缺失、类型、样例、价值分布和候选角色。候选角色不是业务事实。

### 2. 由 Codex 编写 draft，而不是把 draft 当成默认参数

在 `<run-dir>/plan.draft.yaml` 写出完整理解。draft 必须明确区分：

- 对项目的理解：业务问题、实体、事件语义、时间语义，并分别列出 `facts`、`inferences`、`assumptions`、`data_quality`、`limits`。
- 项目选择：`reuse` 现有名称，或 `new` 加完整 `proposed_convention`。新约定在确认前不得写入 `references/projects/`。
- 本次分析口径：标题、问题、实体、步骤、入组窗口、观察截止、转化窗口、分群、最小样本量和是否分析流失后去向。

draft 不预写分析结论。每个所选步骤事件都必须在 `understanding.event_semantics` 中说明业务含义。精确字段见配置说明。

写完先交给脚本校验并生成可读摘要：

```bash
python scripts/run_funnel.py check-draft --draft <run-dir>/plan.draft.yaml --input <data> --projects-dir references/projects --out-dir <run-dir>
```

若失败，按 `draft_check.json` 修正 draft，不改写旧项目约定来迁就一次分析。`draft_summary.md` 是给用户确认的语义材料，要完整展示项目映射（如有）、模型理解、事实/推断/假设/边界及分析口径，不只展示参数。

### 3. 一次确认，固化正式计划

把完整 `draft_summary.md` 和可回复选项发给用户。收到明确确认或明确修改指令后，才可执行：

```bash
python scripts/run_funnel.py confirm-plan --draft <run-dir>/plan.draft.yaml --input <data> --projects-dir references/projects --out-dir <run-dir>
```

`confirm-plan` 是唯一能创建 `plan.yaml` 与 `confirmation.json` 的入口，并在新项目时物化 `references/projects/<project>.yaml`。封签绑定草稿、输入、项目和正式计划；任何后续改动都会被 `run` 拒绝。需要改口径时重新形成 draft 并再次确认，不能手改 `plan.yaml`。

### 4. 只运行正式计划

```bash
python scripts/run_funnel.py run --input <data> --projects-dir references/projects --plan <run-dir>/plan.yaml --out-dir <run-dir>
```

脚本依次产出 `evidence.json`、`analysis_brief.*`、`report.json`、`report.html`、`validation.json`、`run_manifest.json`。只有 `validation.json` 的 `ok` 为 `true` 且退出码为 0 才能交付。失败时旧报告会被清除，不交付半成品。

交付时读取 `report.json` 与 `delivery_summary.md`，在对话中说明核心转化、最弱条件转化、最大绝对流失、关键限制，并给出 `report.html` 路径。所有对话结论仍引用证据 ID；完整呈现以离线 HTML 为准。

## 必须守住的口径

- 首版只接受事件明细；每个实体按入组窗口内首次符合条件的首步事件进入一次，主分母只保留转化窗口已完整结束的实体。
- 后续步骤必须严格晚于上一步并在该实体的转化窗口内；倒序或同刻事件不构成有效先后关系。
- 条件转化率、累计到达率、绝对流失和条件流失率分开；最弱转化率与最大绝对流失分别报告。
- 分群、队列和流失后事件只作描述性证据，不写因果结论或显著性宣称；A/B 期末判断交给专门 skill。
- `source.stream_coverage: funnel_only` 只表示无法判断流失后去向，主体漏斗照常运行。即使 `full_stream`，没有记录到后续事件也只能写“本次数据未记录到”，不能推断用户没有继续操作或已经离开。
- 证据账本只含聚合结果；HTML 不得出现原始实体 ID、外链资源或未渲染模板标记。
- 通用文档不保存具体项目字段值；只有经确认的 `references/projects/<project>.yaml` 保存项目约定。

## 参考

- [references/method.md](references/method.md)：队列、顺序匹配、数据质量分级、统计口径、证据与呈现规则。
- [references/config-guide.md](references/config-guide.md)：draft、项目约定、计划、命令与产物的精确格式。

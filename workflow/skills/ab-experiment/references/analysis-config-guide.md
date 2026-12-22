# 分析配置与运行说明

## 1. 职责与三层结构

本文件只定义通用的信息分层、配置格式、命令和脚本命名，不保存任何具体项目的字段名、组别或指标。具体项目值只能出现在 `references/projects/<project>.yaml`。

| 层 | 位置 | 保存什么 | 变化频率 |
|---|---|---|---|
| 通用方法与流程 | `SKILL.md`、`references/ab/*.md`、本文件、公共脚本 | 任何项目都成立的方法、契约、命令和路由规则 | 最低 |
| 项目数据约定 | `references/projects/<project>.yaml` | 同一项目/同一数据结构下可复用的字段角色、组别定义、事件含义和命名指标 | 中 |
| 单次实验计划 | `<run-dir>/plan.yaml` | 本次实验的问题、比例、主指标选择、护栏与决策门槛；由人工确认后形成 | 每次实验 |

运行产物（`evidence.json`、`report.json`、`report.html` 等）不属于配置层，只记录某次计划执行的结果。通用文档不得点名某一项目；具体项目约定不得承载其它项目或单次实验的特有选择。

## 2. 当前输入如何匹配三层

不要凭文件名、业务名称或列名相似度直接把新文件套进旧约定。固定入口先执行确定性匹配：

```bash
python scripts/run_ab_end_of_study.py match-project --input <data> --projects-dir references/projects --out <run-dir>
```

脚本逐个加载 `references/projects/*.yaml`，使用与实际准备阶段相同的检查核对：必需字段、组别集合、单元是否跨组、组标签一致性、时间可解析性、指标所需字段。输出 `project_matches.json`，按 `decision` 处理：

| `decision` | 条件 | Agent 必须做什么 |
|---|---|---|
| `reuse` | 恰好一个已有约定兼容 | 读取该约定；在计划确认中展示项目名和字段映射；确认后复用 |
| `ambiguous` | 多个约定同时兼容 | 不得静默选择；列出兼容项及差异，让用户确认，或新增更具体的约定 |
| `new_project` | 没有约定兼容 | 进入新项目约定流程；不得退回某个旧约定硬套 |

### 新项目约定流程

1. 运行不带 `--project` 的 `profile`，只获取字段类型、唯一值、事件分布、候选单元/组别等事实。
2. 根据事实提出角色候选；向用户一次性确认业务语义：随机化单元、组别及对照、事件含义、金额、指标和分母。
3. 在 `references/projects/` 新增一个独立 YAML；不要修改通用文档，也不要为了当前文件改写无关旧约定。
4. 用 `match-project` 和带 `--project` 的 `profile` 复查，直到唯一兼容且 `ready_for_plan` 为 `true`。

### 何时复用、更新或新增

- 相同结构、相同字段语义的新实验：复用已有项目约定；实验问题、比例和指标选择写入本次 `plan.yaml`。
- 单次实验的指标选择、护栏、分配比例、门槛不同：只改本次计划，不改项目约定。
- 字段或指标语义发生长期变化：与用户确认后新增更具体/版本化的项目约定，不静默改写旧文件。
- 新数据恰好列名相似但业务含义不同：按新项目处理，即使 `match-project` 给出兼容，也要在计划确认中让用户确认语义。

## 3. 项目数据约定格式

文件位置：`references/projects/<project>.yaml`。一个文件只描述一个可独立识别的数据约定。下面仅是格式示例，项目名和值均需按实际数据替换。

```yaml
schema_version: "1.0"
name: project-key
description: 该约定的适用范围

source:
  kind: event_detail          # 或 unit_summary
  unit_column: unit_key
  arm_column: variant
  arm_label_column: variant_label  # 可选，仅核对组名
  time_column: event_time          # 可选；存在时必须全部可解析
  event_column: event_name         # 事件明细必需
  sheet: null                      # 可选，XLSX 工作表名或索引

arms:
  control:
    id: "C"
    label: 对照组
  treatments:
    - id: "T1"
      label: 实验组

metrics:
  conversion:
    display_name: 转化率
    description: 至少发生一次目标事件的随机单元占比
    type: binary_event
    event_column: event_name
    event_value: target_event
    denominator: all_units
    higher_is_better: true
    value_unit: proportion
```

### 支持的指标定义

| `type` | 适用输入 | 必需字段 | 用户级结果 |
|---|---|---|---|
| `binary_event` | 事件明细 | `event_column`、`event_value` | 每单元是否至少命中一次，0/1 |
| `sum_event` | 事件明细 | `event_column`、`event_value`、`value_column` | 每单元命中事件的值之和 |
| `unit_field` | 用户汇总 | `column` | 直接使用既有单元级字段 |

`denominator` 首版只支持 `all_units`。`value_unit` 常用 `proportion`、`currency`、`number`；`unit_field` 的比例字段必须设 `proportion` 且只含 0/1。组别 ID 在 YAML 中统一写字符串，避免数字与文本类型混淆。

## 4. 单次实验计划格式

`plan.yaml` 是第三层“单次实验计划”的最终执行文件，不是新的第四层，也不是项目数据约定。它保存本次实验的决策：问什么、组别和计划比例、选择哪个主指标、有无护栏和业务门槛。

计划分两个明确阶段，文件必须分开：

1. `draft-plan` 生成 `<run-dir>/plan.draft.yaml`，其中 `status: draft`。它按项目约定生成完整建议：项目组别、等比例初值、首个已定义指标、无护栏、未设业务门槛和完整时间窗口。它是待确认建议，不是可执行计划。
2. Agent 把“可用分析类型”和整份建议放进一条编号选项。用户回复选项即同时确认分析类型和计划；Agent 运行 `confirm-plan`，把同一份草稿原样转为 `<run-dir>/plan.yaml` 并设 `status: confirmed`。`run` 只接受 `status: confirmed` 的 `plan.yaml`，拒绝草稿或缺少确认状态的文件。

建议草稿中的等比例和首个指标只是待确认初值，不能绕过选项直接运行。Agent 必须在选项中完整展示这些值；用户回复 `1` 后不得再次要求确认同一份计划。

`plan.yaml` 格式：

```yaml
status: confirmed
experiment_id: exp-001
title: 实验标题
question: 本次要回答的业务问题
window:
  mode: full_file
control: "C"
treatments: ["T1"]
allocation_ratio:
  "C": 1
  "T1": 1
primary_metric: conversion
guardrails: []
decision:
  minimum_relative_lift: null
  notes: 尚未指定业务门槛
```

- `control` 和 `treatments` 必须与所选项目约定完整一致。
- `allocation_ratio` 必须覆盖每个组且为正数；允许非等比例。
- `primary_metric`、`guardrails` 必须引用项目约定中的指标 ID；主指标不能重复出现在护栏中。
- `minimum_relative_lift` 可设非负小数（如 `0.05` 表示 5%）或留空。首版只记录为上下文，不自动判定业务门槛。
- `guardrails: []` 表示人工明确确认“本次不设护栏”；`minimum_relative_lift: null` 表示尚未指定业务门槛。空值必须来自确认，不能把“还没问用户”写成“没有”。

## 5. 命令

依赖见 `requirements.txt`，入口为 `scripts/run_ab_end_of_study.py`。

```bash
# 1. 把当前输入与全部现有项目约定比对
python scripts/run_ab_end_of_study.py match-project --input <data> --projects-dir references/projects --out <run-dir>

# 2a. 新项目：不带项目约定测绘
python scripts/run_ab_end_of_study.py profile --input <data> --out <run-dir>

# 2b. 已有/新建约定：带项目约定测绘
python scripts/run_ab_end_of_study.py profile --input <data> --project references/projects/<project>.yaml --out <run-dir>

# 3. 生成待确认计划草稿
python scripts/run_ab_end_of_study.py draft-plan --project references/projects/<project>.yaml --experiment-id <experiment-id> --out <run-dir>/plan.draft.yaml

# 4. 用户回复编号选项后，原样固化草稿为 plan.yaml（status: confirmed）
python scripts/run_ab_end_of_study.py confirm-plan --project references/projects/<project>.yaml --draft <run-dir>/plan.draft.yaml --out <run-dir>/plan.yaml

# 5. 运行已确认计划
python scripts/run_ab_end_of_study.py run --input <data> --project references/projects/<project>.yaml --plan <run-dir>/plan.yaml --out <run-dir>
```

支持 `.csv`（UTF-8/UTF-8 BOM/GB18030）与 `.xlsx`；不支持宏、密码保护工作簿和旧 `.xls`。

## 6. 脚本命名约定

原则：通用能力不带场景名，专属能力带完整场景名；只有被两个以上场景复用的代码才放到公共模块。

| 路径 | 层 | 责任 |
|---|---|---|
| `scripts/analysis_inputs.py` | 公共输入层 | 配置校验、项目匹配、数据测绘、事件或汇总表转随机化单元表 |
| `scripts/ab_end_of_study_stats.py` | AB 期末场景 | 期末 SRM、主/护栏指标效应、区间与多重比较 |
| `scripts/ab_end_of_study_report.py` | AB 期末场景 | 证据转结论、引用校验、SVG 图表与 HTML 渲染 |
| `scripts/run_ab_end_of_study.py` | AB 期末入口 | 命令入口、阶段编排、运行清单；只调用模块，不复制计算 |
| `assets/ab_end_of_study_report/` | AB 期末场景 | 该场景专用的固定 HTML、CSS 与 JS |

以后新增场景时使用 `run_ab_<scenario>.py`、`ab_<scenario>_stats.py`、`ab_<scenario>_report.py` 与 `assets/ab_<scenario>_report/`。

## 7. 运行产物

| 文件 | 用途 |
|---|---|
| `project_matches.json` | 当前输入与全部已有项目约定的兼容性、判定与问题 |
| `profile.json`、`profile.md` | 选定约定下的数据事实与问题 |
| `resolved_spec.json` | 项目约定与实验计划合并后的明确配置 |
| `prepared_units.csv` | 一行一个随机化单元的分析表；内部产物 |
| `prep_manifest.json` | 行数、单元数、组别、时间和指标对平 |
| `evidence.json` | SRM、指标效应、检验统计量（z 或 t）、自由度、95% 区间、原始/校正 p 值、诊断与证据 ID |
| `report.json` | 经过引用的结论、建议和限制 |
| `report.html` | 可离线打开的单文件报告 |
| `validation.json` | 硬校验结果 |
| `run_manifest.json` | 输入、项目约定、计划与输出哈希 |

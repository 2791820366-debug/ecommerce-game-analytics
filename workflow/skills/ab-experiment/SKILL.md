---
name: ab-experiment
description: 从按用户汇总或事件明细数据生成固定周期、用户随机化 A/B 的期末 HTML 报告，执行期末 SRM、主指标与护栏指标组间比较、Holm 校正、证据校验和有条件建议。不用于 AA 检查、逐日监控、序贯检验、灰度发布检查或非随机观察性分析。
---

# 固定周期 A/B 期末分析报告

把数据整理、统计计算、证据校验和离线 HTML 渲染交给固定脚本；只把业务口径与实验取舍交给人确认。不要手工重算统计量、改写生成的证据或自行拼 HTML。

## 输出目录约定

- 每次分析在工作区根的 `ab-experiment-outputs/<run-dir>/` 下保存运行产物。
- 命令中的 `<run-dir>` 均指该目录；不要把运行产物写入 skill 目录。

## 默认交互

用户只需要说“分析 `<文件路径>`”并调用本 skill，不需要提前写业务目标、指标或命令。Agent 先自行读数据、匹配项目约定并准备带完整默认值的编号选项，再把一次确认发给用户。用户回复选项后直接运行，不再重复确认同一份计划。

用户选择的选项同时确认“分析类型”和选项里展示的完整建议计划。只有缺少无法安全推断的语义或数据质量阻塞时，才在同一条消息里追加必要问题。

## 先读

- 开始任务时读 [references/ab/end-of-study.md](references/ab/end-of-study.md)。
- 需要新建或修改项目数据约定、实验计划时读 [references/analysis-config-guide.md](references/analysis-config-guide.md)。
- 不要读取或执行未支持的 AA、监控、序贯检验等规则。用户提出这些任务时，明确说明当前 skill 只支持固定周期期末报告。

## 工作流

### 1. 匹配项目约定并识别数据结构

先让脚本逐项比对 `references/projects/*.yaml`，不要凭文件名或业务印象直接挑一个旧项目：

```bash
python scripts/run_ab_end_of_study.py match-project --input <data.csv|xlsx> --projects-dir references/projects --out <run-dir>
```

按 `project_matches.json` 的 `decision` 行动：

- `reuse`：恰好一个已有约定通过字段、组别、标签、单元和时间检查。读取该约定，带 `--project` 运行 `profile`，确认 `ready_for_plan` 为 `true` 后再进入计划确认。
- `ambiguous`：多个约定同时兼容。停止自动选择，把兼容项和差异交给用户确认；必要时基于确认结果新增更具体的项目约定。
- `new_project`：没有已有约定通过检查。先运行通用测绘：

```bash
python scripts/run_ab_end_of_study.py profile --input <data.csv|xlsx> --out <run-dir>
```

根据测绘结果提出字段角色候选。把“新增项目约定”的候选和缺失口径交给用户确认，再在 `references/projects/<new-project>.yaml` 新建文件。不要为了一个新文件复用字段不完全匹配的旧约定，也不要因为一次实验的临时差异改写已有约定。

创建或确认项目约定后，带 `--project` 运行测绘：

```bash
python scripts/run_ab_end_of_study.py profile --input <data> --project references/projects/<project>.yaml --out <run-dir>
```

`profile.json` 的 `ready_for_plan` 为 `false` 时先解决 `issues`。不要绕过空用户、空分组、跨组用户、异常组别或坏时间戳。

### 2. 形成计划并确认一次

```bash
python scripts/run_ab_end_of_study.py draft-plan --project references/projects/<project>.yaml --experiment-id <experiment-id> --out <run-dir>/plan.draft.yaml
```

`draft-plan` 按匹配到的项目约定生成完整建议草稿，包含建议的标题、问题、组别、等比例初值、首个已定义指标、无护栏和未设业务门槛；它仍是 `status: draft`，不能直接运行。

把分析类型和整份建议计划放在**一条**编号消息里请用户选择，例如：

```text
检测到数据与项目约定 `<project>` 匹配。目前这个 skill 只支持一种分析：
1. 固定周期 A/B 期末分析
   建议方案：对照 0；实验组 1–5；计划比例 1:1:1:1:1:1；主指标 支付转化率；无护栏；未设业务门槛；使用完整时间范围。
回复 1 即按此方案继续；如需修改，直接回复“1 + 修改项”。
```

选项中的比例、主指标、护栏和门槛是**待确认建议**，必须完整展示，不能藏在后台。用户回复 `1` 即视为同时选择分析类型并确认整份建议计划；如果回复“1 + 修改项”，修改草稿后直接进入确认，不再追问第二次。

收到选择后运行：

```bash
python scripts/run_ab_end_of_study.py confirm-plan --project references/projects/<project>.yaml --draft <run-dir>/plan.draft.yaml --out <run-dir>/plan.yaml
```

`confirm-plan` 只把用户已选择的草稿转为 `status: confirmed` 并校验，不改变任何字段。`plan.yaml` 是三层结构中的第三层；`plan.draft.yaml` 留作候选记录。

如果 `match-project` 返回 `ambiguous` 或 `new_project`，仍只发一条合并确认：展示候选字段映射、可用分析类型 `1` 和完整建议计划。用户回复 `1` 时，先按已确认映射新建项目约定，再自动生成并确认计划并继续运行。若关键字段缺失导致无法给出安全选项，就在同一条消息中列出缺失项；不得猜测。

### 3. 运行固定链路

```bash
python scripts/run_ab_end_of_study.py run --input <data> --project references/projects/<project>.yaml --plan <run-dir>/plan.yaml --out <run-dir>
```

脚本依次生成：数据概览、已解析配置、用户级分析表、期末 SRM、效应证据、报告结构、`report.html` 和校验结果。任何硬校验失败都以非零状态退出，此时不要交付半成品。

成功时：

1. 读取 `validation.json`、`evidence.json` 和 `report.json`，确认 `ok` 为 `true`；
2. 在交付摘要中同时写明核心判断、SRM 状态、主要比较的效应、95% 置信区间、检验统计量（比例指标为 z，连续指标为 t 及自由度）、原始 p 值和 Holm 校正 p 值；完整结果以 `report.html` 为准；
3. 如需改口径，修改项目约定或计划后重新运行，不手工改 HTML。

## 硬规则

- SRM 只按随机化单元去重后的数量计算。事件明细中，事件行数绝不代替用户数。
- 用户级聚合从全部已分配随机单元出发，未支付或未发生目标事件的单元保留为 0。
- 每个随机化单元只能属于一个实验组；不满足时停止聚合，交给人确认数据或映射。
- 期末窗口首版固定为 `full_file`。时间列存在时必须全部可解析；显式截取部分窗口未实现，因为仅凭事件表可能不知道窗口内没有事件的随机用户。
- 多实验组共享一个项目约定中的公共对照组。每个指标内对所有处理组相对对照做 Holm 校正。
- 每个组间比较必须计算并在 `evidence.json` 与 `report.html` 中展示检验统计量、原始 p 值、Holm 校正 p 值和效应 95% 置信区间。比例指标使用合并比例双侧 z 检验并标记为 `z`；连续指标使用普通双样本双侧 t 检验（合并方差、等方差假设），标记为 `t` 并展示自由度 `n₁+n₂−2`，不得把 z 统计量标成 t。
- `validate_evidence` 必须校验检验统计量、自由度、区间和 p 值字段；`validate_html` 必须逐行校验这些结果已实际渲染，缺失时停止交付。
- SRM 严重失败时不得输出“可以全量”的建议；正向显著但缺少护栏或业务门槛时，只能给有条件的小步验证建议。
- 所有结论、建议必须引用证据 ID；`validate_report` 失败时不得渲染或交付。
- 生成物只保留聚合结果与证据，不把原始用户级样本写入报告。
- 通用说明和 `SKILL.md` 不保存具体项目字段值；只有 `references/projects/<project>.yaml` 保存项目约定。
- 只有一个约定兼容时才可复用；零个按新项目处理，多个先由用户消除歧义。
- 通用、可复用的字段和指标定义进入项目约定；单次实验的目标、比例、主/护栏指标和门槛进入本次 `plan.yaml`。
- 只有 `status: confirmed` 的 `plan.yaml` 才能进入 `run`；`status: draft` 或缺状态的文件是草稿，必须被脚本拒绝。
- 用户无需在首次调用时提供业务目标、指标或 YAML；Agent 必须先读数据和 skill，再发一次带完整建议计划的编号选择。
- 用户回复选项后不得再次要求确认同一份计划；只有在用户主动修改或出现新的阻塞时才继续对话。

## 参考文件

- [references/ab/end-of-study.md](references/ab/end-of-study.md)：首版唯一分析场景的检查顺序、统计方法和建议规则。
- [references/analysis-config-guide.md](references/analysis-config-guide.md)：三层信息结构、项目匹配与新增规则、通用字段格式和运行命令。
- `references/projects/*.yaml`：项目专属数据约定目录，按当前输入动态扫描，不在通用文档中指定具体项目。

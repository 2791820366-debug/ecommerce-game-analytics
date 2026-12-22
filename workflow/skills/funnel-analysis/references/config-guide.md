# 配置、draft 与运行契约

## 1. 三层结构

| 层 | 位置 | 内容 |
|---|---|---|
| 通用方法 | `SKILL.md`、`references/*.md`、脚本与模板 | 口径、校验、图表和命令 |
| 项目数据约定 | `references/projects/<project>.yaml` | 某类数据源的字段、实体、事件、维度与事件流覆盖声明 |
| 单次分析 | `<run-dir>/plan.draft.yaml` → `plan.yaml` + `confirmation.json` | 对项目的理解、本次问题和可执行口径 |

通用文件不得出现具体项目字段值。一个项目约定只描述可独立识别的一类数据；实验或分析目标不同只改本次计划。

## 2. draft 格式

`plan.draft.yaml` 由 Codex 结合 `profile.json` 编写。最小结构：

```yaml
schema_version: "1.0"
status: draft
input:
  sha256: "<当前输入文件哈希>"
understanding:
  summary: "<这段数据描述什么>"
  business_context: "<为什么做这次分析>"
  entity: "<所选实体列的业务含义>"
  event_semantics:
    <event-id>: "<该事件的业务含义>"
  time_semantics: "<时间列、时区、窗口语义>"
  facts:
    - "<从数据测绘直接观察到的事实>"
  inferences:
    - "<根据字段与分布做出的业务解释>"
  assumptions:
    - "<仍需业务确认或当前无法从数据验证的前提>"
  data_quality:
    - "<缺失、冲突、倒序、未成熟、覆盖限制等>"
  limits:
    - "<本次数据能回答和不能回答的边界>"
project:
  mode: new                  # 或 reuse
  name: "<project-name>"
  proposed_convention: {}    # mode=new 时必填完整约定；reuse 时省略
analysis:
  title: "<报告标题>"
  question: "<本次业务问题>"
  entity: "<entities 中的 ID>"
  steps:
    - id: "<step-id>"
      event: "<events 中的事件 ID>"
      label: "<展示名>"
  analysis_window:
    start: "YYYY-MM-DDTHH:MM:SS+08:00"
    entry_end: "YYYY-MM-DDTHH:MM:SS+08:00"
    observation_end: "YYYY-MM-DDTHH:MM:SS+08:00"
  conversion_window_days: 7
  breakdowns: []
  min_group_denominator: 30
  post_dropoff_path: true
```

约束：

- `facts`、`inferences`、`assumptions`、`data_quality`、`limits` 必须是字符串列表，可为空列表，但必须在确认摘要中逐项展示。
- 每个被步骤引用的事件都必须在 `event_semantics` 中有非空解释。
- `project.mode: reuse` 时必须已有同名约定；`new` 时必须给 `proposed_convention`，名称与 `project.name` 一致。不得覆盖内容不同的旧约定，长期变化使用版本化名称。
- draft 的 `input.sha256` 必须与当前输入完全一致；输入改动后重新测绘、重写 draft。

## 3. 项目数据约定格式

经确认的约定保存在 `references/projects/<name>.yaml`：

```yaml
schema_version: "1.0"
name: "<project-name>"
description: "<适用范围>"
source:
  kind: event_detail
  time_column: "<时间列>"
  event_column: "<原始事件列>"
  timezone: "<IANA 时区>"
  stream_coverage: funnel_only   # 或 full_stream
  sheet: null                    # 可选：XLSX 工作表
entities:
  <entity-id>:
    column: "<实体 ID 列>"
    label: "<展示名>"
events:
  <event-id>:
    label: "<展示名>"
    value: "<原始事件列中的值>"
    where: {}                    # 可选：其他列的相等过滤，值可为标量或标量列表
dimensions:
  <dimension-id>:
    label: "<展示名>"
    column: "<维度列>"
    max_groups: 12               # 1–30
```

说明：

- `stream_coverage` 是数据覆盖语义。只有能确认事件导出覆盖完整行为流时才声明 `full_stream`；仅包含漏斗相关事件的导出声明 `funnel_only`。
- `where` 只支持相等匹配。复杂事件谓词先由数据接入层生成明确布尔/标记列，再在约定中引用，不在计划里执行任意表达式。
- `max_groups` 是硬上限；运行时分群超过上限会阻塞，要求先分桶或修订约定，避免高基数维度挤爆报告。
- `dimensions` 可以为空。维度列必须存在；实体在时段内有多个非空值时归入冲突组，不阻断主体漏斗。

### 复用、更新与新增

- 结构检查兼容且语义一致的既有项目：`reuse`。
- 适配新项目的结构或新数据源：`new`，在用户确认 draft 后才首次写入。
- 已有项目新增事件或维度：仍通过 `new` 草稿提出新版本约定，使用版本化名称并等待确认；不要直接编辑正在被正式计划引用的 YAML。正式计划与项目约定有哈希绑定，改动会使旧计划失效。

## 4. 正式计划与封签

`confirm-plan` 生成：

- `plan.yaml`：`status: confirmed`，保留已确认的 `understanding` 与执行字段，并引用 `project.name/sha256`、`input.sha256`。
- `confirmation.json`：绑定 `plan_sha256`、`draft_sha256`、`input_sha256`、`project_sha256`、确认时间和边界声明。

`run` 只接受 `status: confirmed` 的正式计划并验证全部哈希；不会读取 draft。只要计划、项目约定或输入发生字节变化，就拒绝运行并清除本输出目录中的旧报告。

## 5. 命令

以下命令均在 skill 根目录执行，`<run-dir>` 是本次运行的独立目录。

```bash
# 1. 与所有已有约定比对
python scripts/run_funnel.py match-project --input <data> --projects-dir references/projects --out-dir <run-dir>

# 2. 测绘事实；可加 --project <yaml> 检查某个约定是否 ready_for_plan
python scripts/run_funnel.py profile --input <data> --out-dir <run-dir>
python scripts/run_funnel.py profile --input <data> --project references/projects/<name>.yaml --out-dir <run-dir>

# 3. Codex 编写 plan.draft.yaml 后校验并生成 draft_summary.md
python scripts/run_funnel.py check-draft --draft <run-dir>/plan.draft.yaml --input <data> --projects-dir references/projects --out-dir <run-dir>

# 4. 用户确认后固化
python scripts/run_funnel.py confirm-plan --draft <run-dir>/plan.draft.yaml --input <data> --projects-dir references/projects --out-dir <run-dir>

# 5. 运行正式计划
python scripts/run_funnel.py run --input <data> --projects-dir references/projects --plan <run-dir>/plan.yaml --out-dir <run-dir>
```

CSV 支持 UTF-8、UTF-8 BOM 与 GB18030；XLSX 支持普通工作簿和约定指定的 sheet，不支持旧 `.xls`、宏或密码保护文件。时间列须为可解析的日期时间字符串或工作簿日期单元格；整数/浮点 epoch 或 Excel 序列号须先在接入层明确转换，脚本不会猜测其单位。`match-project` / `profile` / `run` 均可用 `--sheet` 临时指定工作表。

## 6. 产物

| 文件 | 用途 |
|---|---|
| `project_matches.json` | 输入与全部既有项目的结构兼容性、判定与原因 |
| `profile.json` / `profile.md` | 字段事实、价值分布与候选角色 |
| `draft_check.json` / `draft_summary.md` | draft schema 校验结果与给用户确认的完整语义摘要 |
| `plan.yaml` / `confirmation.json` | 正式可执行计划与哈希封签 |
| `evidence.json` | 所有聚合事实、状态与证据 ID |
| `analysis_brief.json` / `.md` | 核心数字、双视角优先级与诊断可用性 |
| `report.json` | 固定模板重放后的发现、限制与建议 |
| `report.html` | 交互式单文件离线报告，数字与证据 ID 已校验 |
| `validation.json` | 硬校验是否通过及错误；失败时 `ok: false` |
| `run_manifest.json` | 输入、计划、项目、确认封签与各输出的 SHA-256 |
| `delivery_summary.md` | 可用于对话交付的简洁摘要 |

`evidence.json` 与报告只写聚合结果，不保存原始实体 ID。`run` 目录中保留的 draft、正式计划、证据与封签用于审计和复现。

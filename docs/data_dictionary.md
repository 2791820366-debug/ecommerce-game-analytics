# 数据字典

## 1. `data/ab_experiment_users.xlsx`

一行代表一个随机化用户，共 211,896 行、6 列。

| 字段 | 类型 | 允许值 / 约束 | 说明 |
|---|---|---|---|
| `user_id` | string | 唯一 | 合成用户编号 |
| `group_id` | int | 0–5 | 0=无广告对照；1–5=五个渠道实验组 |
| `timestamp` | datetime | 14 天入组窗口内 | 随机分流时间（本地时间） |
| `channel` | string | 与 `group_id` 一一对应 | 无广告、首页 Banner、Push 通知、搜索结果、好友分享、积分商城 |
| `is_converted` | 0/1 | 必须二值 | 24 小时内是否下单 |
| `payment_amount` | float | 未转化=0；转化>0 | 用户支付金额 |

各组固定 35,316 人：`group_id=0..5`。

## 2. `data/funnel_events.xlsx`

一行代表一个行为事件，共 275,289 行、6 列，实时快照覆盖 2026-11-01 至 2026-11-21。除漏斗六阶段外，`behavior_type` 还包含留存事件 `platform_revisit`。

| 字段 | 类型 | 允许值 / 约束 | 说明 |
|---|---|---|---|
| `user_id` | string | 可出现多行 | 合成用户编号；同一用户只属于一个渠道 |
| `timestamp` | datetime | 可解析且严格递增 | 行为发生时间 |
| `behavior_type` | string | 漏斗六阶段之一，或 `platform_revisit` | 行为事件名 |
| `channel` | string | 五个渠道之一 | 首页 Banner、Push 通知、搜索结果、好友分享、积分商城 |
| `payment_amount` | float / blank | **仅 `pay_success` 有正数，其余为空** | 支付金额 |
| `reward_type` | string / blank | **仅 `lottery_open` 有值**：无门槛券、满减券、积分、实物 | 开奖获得的奖励类型 |

事件路径：

```text
impression → activity_enter → egg_click → lottery_open → order_place → pay_success
```

每个用户有一个首次参与轮次，并可有 0–3 个追加轮次；每个轮次都从新的 `impression` 开始，是该路径的一个连续前缀，后续事件严格晚于同轮上一步且不晚于该轮曝光后 7 天。同一用户可多次出现相同 `behavior_type`。

`reward_type` 只在 `lottery_open` 事件记录；其他五个阶段必须为空，`payment_amount` 与 `reward_type` 不会在同一行同时有值。

`platform_revisit` 是单独的 7 日复访事件：仅对进入过活动页且 D+7 不晚于实时截止日 2026-11-21 的用户生成一次，时间为该用户首次 `activity_enter` 所在自然日加 7 天；其 `payment_amount` 与 `reward_type` 均为空。它不参与六阶段漏斗匹配。

`data/funnel_events.csv` 是与 Excel 等价的 UTF-8 导出副本，列顺序一致、换行为 `\n`，用于 `sql/funnel_analysis.sql` 的 `LOAD DATA LOCAL INFILE`。

## 3. 正式分析报告与证据

`reports/ab-experiment/ecommerce-game-20261221/` 与
`reports/funnel-analysis/ecommerce-game-20261221/` 保存两个 skill 的完整运行产物：

- `report.html`：离线交互报告；
- `report.json`、`evidence.json`：结论与数字证据账本；
- `validation.json`：硬校验结果；
- `plan.yaml`、`run_manifest.json` 等：正式计划和运行哈希。

原始 Excel 文件不做展示样式，字段保留中文渠道名称；可视化展示统一由 skill 的离线 HTML 报告完成。

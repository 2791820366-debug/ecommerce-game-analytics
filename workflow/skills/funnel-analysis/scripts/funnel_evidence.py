from __future__ import annotations

import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from funnel_core import (
    SCHEMA_VERSION,
    PipelineError,
    canonical_scalar,
    event_mask,
    parse_plan_time,
    parse_time_series,
)


Z_95 = 1.959963984540054
TOLERANCE = 1e-9


def wilson_interval(successes: int, total: int, z: float = Z_95) -> tuple[float, float] | tuple[None, None]:
    if total <= 0:
        return None, None
    rate = successes / total
    denominator = 1.0 + z * z / total
    center = (rate + z * z / (2.0 * total)) / denominator
    margin = (
        z
        * math.sqrt((rate * (1.0 - rate) + z * z / (4.0 * total)) / total)
        / denominator
    )
    return max(0.0, center - margin), min(1.0, center + margin)


def _rate_fields(successes: int, total: int, prefix: str = "") -> dict[str, Any]:
    if total <= 0:
        return {
            f"{prefix}rate": None,
            f"{prefix}ci_low": None,
            f"{prefix}ci_high": None,
        }
    low, high = wilson_interval(successes, total)
    return {
        f"{prefix}rate": successes / total,
        f"{prefix}ci_low": low,
        f"{prefix}ci_high": high,
    }


def _id_token(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper() or "ITEM"


def _dimension_label(dimension: dict[str, Any], group_key: str, raw: str | None) -> str:
    if group_key == "__unknown__":
        return "未记录"
    if group_key == "__conflict__":
        return "同实体多值冲突"
    return raw if raw is not None else "（空）"


def _prepare_dimension_values(
    scoped: pd.DataFrame,
    entity_column: str,
    dimension: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str], dict[str, Any]]:
    column = dimension["column"]
    values_by_entity: dict[str, set[str]] = defaultdict(set)
    for entity_key, raw_value in zip(scoped["_entity_key"].tolist(), scoped[column].tolist()):
        canonical = canonical_scalar(raw_value)
        if canonical is not None:
            values_by_entity[entity_key].add(canonical)
    group_keys: dict[str, str] = {}
    display: dict[str, str] = {}
    unknown_n = 0
    conflict_n = 0
    for entity_key in scoped["_entity_key"].drop_duplicates().tolist():
        values = values_by_entity.get(entity_key, set())
        if not values:
            group_key = "__unknown__"
            unknown_n += 1
        elif len(values) > 1:
            group_key = "__conflict__"
            conflict_n += 1
        else:
            group_key = "value:" + next(iter(values))
        group_keys[entity_key] = group_key
        display[group_key] = _dimension_label(
            dimension,
            group_key,
            next(iter(values)) if len(values) == 1 else None,
        )
    quality = {
        "dimension": dimension["name"],
        "group_count": len(set(group_keys.values())),
        "unknown_entities": unknown_n,
        "conflict_entities": conflict_n,
        "max_groups": dimension["max_groups"],
    }
    if quality["group_count"] > dimension["max_groups"]:
        raise PipelineError(
            f"维度 {dimension['name']!r} 产生 {quality['group_count']} 组，"
            f"超过项目约定 max_groups={dimension['max_groups']}；请先在项目约定中分桶或调低基数"
        )
    return group_keys, display, quality


def _build_stages_and_transitions(
    steps: list[dict[str, Any]],
    counts: list[int],
    entry_count: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    stages: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    for index, (step, reached) in enumerate(zip(steps, counts), start=1):
        evidence_id = f"FUNNEL.STAGE.{index:02d}"
        if index == 1:
            rate_fields = {"rate": 1.0, "ci_low": 1.0, "ci_high": 1.0}
            step_conversion_fields = {
                "step_conversion": None,
                "step_ci_low": None,
                "step_ci_high": None,
            }
        else:
            rate_fields = _rate_fields(reached, entry_count)
            previous = counts[index - 2]
            step_conversion_fields = {
                "step_conversion": (reached / previous) if previous else None,
                "step_ci_low": wilson_interval(reached, previous)[0] if previous else None,
                "step_ci_high": wilson_interval(reached, previous)[1] if previous else None,
            }
        stages.append(
            {
                "evidence_id": evidence_id,
                "kind": "stage",
                "order": index,
                "step_id": step["id"],
                "label": step["label"],
                "event_id": step["event"],
                "reached_n": reached,
                "overall_rate": rate_fields["rate"],
                "overall_ci_low": rate_fields["ci_low"],
                "overall_ci_high": rate_fields["ci_high"],
                **step_conversion_fields,
            }
        )
        if index > 1:
            previous_step = steps[index - 2]
            previous_n = counts[index - 2]
            dropoff_n = previous_n - reached
            transitions.append(
                {
                    "evidence_id": f"FUNNEL.TRANS.{index - 1:02d}.{index:02d}",
                    "kind": "transition",
                    "from_order": index - 1,
                    "to_order": index,
                    "from_step_id": previous_step["id"],
                    "to_step_id": step["id"],
                    "from_label": previous_step["label"],
                    "to_label": step["label"],
                    "label": f"{previous_step['label']} → {step['label']}",
                    "previous_n": previous_n,
                    "reached_n": reached,
                    "conversion_rate": (reached / previous_n) if previous_n else None,
                    "conversion_ci_low": wilson_interval(reached, previous_n)[0] if previous_n else None,
                    "conversion_ci_high": wilson_interval(reached, previous_n)[1] if previous_n else None,
                    "dropoff_n": dropoff_n,
                    "dropoff_rate": (dropoff_n / previous_n) if previous_n else None,
                    "loss_share_of_entry": dropoff_n / entry_count if entry_count else None,
                }
            )
    return stages, transitions


def _lag_evidence(records: list[dict[str, Any]], step_count: int, window_days: float) -> dict[str, Any]:
    durations = sorted(
        max(0.0, (record["step_times"][-1] - record["step_times"][0]).total_seconds() / 3600.0)
        for record in records
        if record["reached_count"] == step_count
    )
    if not durations:
        return {
            "evidence_id": "FUNNEL.LAG.CONVERSION",
            "kind": "lag",
            "label": "完整转化耗时",
            "availability": "insufficient_data",
            "reason": "没有实体完成全部步骤，无法计算转化耗时。",
            "conversion_window_days": window_days,
            "converted_n": 0,
            "p25_hours": None,
            "p50_hours": None,
            "p75_hours": None,
            "p90_hours": None,
            "curve": [],
        }
    array = np.asarray(durations, dtype=float)
    quantiles = {
        f"p{int(level * 100)}_hours": float(np.quantile(array, level))
        for level in (0.25, 0.5, 0.75, 0.9)
    }
    count = len(durations)
    if count == 1:
        indexes = [0]
    else:
        indexes = sorted({int(round(q * (count - 1))) for q in np.linspace(0.0, 1.0, min(49, count))})
    curve = [
        {"hours": float(durations[index]), "share": (index + 1) / count}
        for index in indexes
    ]
    return {
        "evidence_id": "FUNNEL.LAG.CONVERSION",
        "kind": "lag",
        "label": "完整转化耗时",
        "availability": "available",
        "reason": "耗时仅针对完成全部步骤的实体。",
        "conversion_window_days": window_days,
        "converted_n": count,
        **quantiles,
        "curve": curve,
    }


def _cohort_granularity(entry_times: list[pd.Timestamp]) -> str:
    span_days = (max(entry_times) - min(entry_times)).total_seconds() / 86400.0
    if span_days <= 62:
        return "day"
    if span_days <= 240:
        return "week"
    return "month"


def _cohort_key(timestamp: pd.Timestamp, granularity: str) -> tuple[pd.Timestamp, str]:
    local = timestamp.tz_localize(None)
    if granularity == "day":
        start = local.floor("D")
        label = start.strftime("%Y-%m-%d")
    elif granularity == "week":
        start = (local - pd.Timedelta(days=local.weekday())).floor("D")
        label = start.strftime("%Y-%m-%d")
    else:
        start = pd.Timestamp(year=local.year, month=local.month, day=1)
        label = start.strftime("%Y-%m")
    return start.tz_localize(timestamp.tz), label


def _trend_evidence(
    records: list[dict[str, Any]],
    step_count: int,
) -> dict[str, Any]:
    entry_times = [record["entry_ts"] for record in records]
    granularity = _cohort_granularity(entry_times)
    buckets: dict[pd.Timestamp, dict[str, Any]] = {}
    for record in records:
        key, label = _cohort_key(record["entry_ts"], granularity)
        bucket = buckets.setdefault(
            key,
            {
                "cohort_start": key.isoformat(),
                "label": label,
                "entry_n": 0,
                "final_converted_n": 0,
            },
        )
        bucket["entry_n"] += 1
        if record["reached_count"] == step_count:
            bucket["final_converted_n"] += 1
    cohorts: list[dict[str, Any]] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        rate = _rate_fields(bucket["final_converted_n"], bucket["entry_n"])
        cohorts.append(
            {
                **bucket,
                "final_rate": rate["rate"],
                "final_ci_low": rate["ci_low"],
                "final_ci_high": rate["ci_high"],
            }
        )
    available = len(cohorts) >= 2
    return {
        "evidence_id": "FUNNEL.TREND.OVERALL",
        "kind": "trend",
        "label": "入组队列趋势",
        "availability": "available" if available else "insufficient_data",
        "reason": (
            "按完整观察的入组时间形成队列；最近未成熟实体未进入主分母。"
            if available
            else "只有一个有效入组队列，无法观察跨队列变化。"
        ),
        "granularity": granularity,
        "cohorts": cohorts,
    }


def _segment_evidence(
    records: list[dict[str, Any]],
    analysis: dict[str, Any],
    project: dict[str, Any],
    entity_column: str,
    scoped: pd.DataFrame,
    counts: list[int],
    entry_count: int,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for dimension_id in analysis["breakdowns"]:
        raw_config = project["dimensions"][dimension_id]
        dimension = {**raw_config, "name": dimension_id}
        group_keys, display, quality = _prepare_dimension_values(scoped, entity_column, dimension)
        groups_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            groups_by_key[group_keys[record["entity_key"]]].append(record)
        ordered_keys = sorted(
            groups_by_key,
            key=lambda key: (
                key == "__unknown__",
                key == "__conflict__",
                display.get(key, key),
            ),
        )
        code = _id_token(dimension_id)
        group_items: list[dict[str, Any]] = []
        adequate_group_count = 0
        for index, group_key in enumerate(ordered_keys, start=1):
            group_records = groups_by_key[group_key]
            group_entry_n = len(group_records)
            adequate = group_entry_n >= analysis["min_group_denominator"]
            if adequate:
                adequate_group_count += 1
            group_counts = [0] * len(counts)
            for record in group_records:
                for stage_index in range(record["reached_count"]):
                    group_counts[stage_index] += 1
            stage_rows: list[dict[str, Any]] = []
            for stage_index, (step, reached_n) in enumerate(
                zip(analysis["steps"], group_counts),
                start=1,
            ):
                if stage_index == 1:
                    rate = {"rate": 1.0, "ci_low": 1.0, "ci_high": 1.0}
                else:
                    rate = _rate_fields(reached_n, group_entry_n)
                stage_rows.append(
                    {
                        "order": stage_index,
                        "step_id": step["id"],
                        "label": step["label"],
                        "reached_n": reached_n,
                        "overall_rate": rate["rate"],
                        "overall_ci_low": rate["ci_low"],
                        "overall_ci_high": rate["ci_high"],
                    }
                )
            final_stage = stage_rows[-1]
            group_items.append(
                {
                    "evidence_id": f"FUNNEL.SEGMENT.{code}.G{index:02d}",
                    "kind": "segment_group",
                    "dimension": dimension_id,
                    "dimension_label": raw_config["label"],
                    "group_key": group_key,
                    "group_label": display[group_key],
                    "entry_n": group_entry_n,
                    "adequate_sample": adequate,
                    "stages": stage_rows,
                    "final_rate": final_stage["overall_rate"],
                    "final_ci_low": final_stage["overall_ci_low"],
                    "final_ci_high": final_stage["overall_ci_high"],
                }
            )
        summary = {
            "evidence_id": f"FUNNEL.SEGMENT.{code}.SUMMARY",
            "kind": "segment_summary",
            "dimension": dimension_id,
            "dimension_label": raw_config["label"],
            "min_group_denominator": analysis["min_group_denominator"],
            "group_count": len(group_items),
            "adequate_group_count": adequate_group_count,
            "availability": "available" if adequate_group_count >= 2 else "insufficient_data",
            "reason": (
                "仅在入组人数达到最小样本量的组之间展示描述性差异。"
                if adequate_group_count >= 2
                else "达到最小样本量的组少于 2 个，不能进行组间差异描述。"
            ),
            "quality": quality,
            "group_evidence_ids": [item["evidence_id"] for item in group_items],
        }
        items.append(summary)
        items.extend(group_items)
    return items


def _post_dropoff_evidence(
    records: list[dict[str, Any]],
    transitions: list[dict[str, Any]],
    scoped: pd.DataFrame,
    steps: list[dict[str, Any]],
    analysis: dict[str, Any],
    project: dict[str, Any],
    window_end_by_entity: dict[str, pd.Timestamp],
) -> dict[str, Any]:
    base = {
        "evidence_id": "FUNNEL.PATH.DROPOFF",
        "kind": "post_dropoff",
        "label": "流失后记录到的下一步",
    }
    if not analysis["post_dropoff_path"]:
        return {
            **base,
            "availability": "not_requested",
            "reason": "本次计划未要求分析流失后的下一步事件。",
            "stages": [],
        }
    if project["source"]["stream_coverage"] != "full_stream":
        return {
            **base,
            "availability": "not_applicable",
            "reason": "项目约定声明事件流覆盖为 funnel_only，数据不支持判断流失后的去向。",
            "stages": [],
        }

    rows_by_entity: dict[str, list[tuple[pd.Timestamp, str]]] = defaultdict(list)
    event_column = project["source"]["event_column"]
    for entity_key, timestamp, raw_event in zip(
        scoped["_entity_key"].tolist(),
        scoped["_time"].tolist(),
        scoped[event_column].tolist(),
    ):
        rows_by_entity[entity_key].append((timestamp, canonical_scalar(raw_event) or "（空）"))

    stage_results: list[dict[str, Any]] = []
    total_dropped = 0
    total_with_later = 0
    for index, transition in enumerate(transitions):
        dropped = [
            record
            for record in records
            if record["reached_count"] == index + 1
        ]
        total_dropped += len(dropped)
        counter: Counter[str] = Counter()
        with_later = 0
        for record in dropped:
            previous_ts = record["step_times"][-1]
            end_ts = window_end_by_entity[record["entity_key"]]
            candidates = [
                (timestamp, label)
                for timestamp, label in rows_by_entity.get(record["entity_key"], [])
                if previous_ts < timestamp <= end_ts
            ]
            if not candidates:
                continue
            earliest = min(timestamp for timestamp, _ in candidates)
            labels = sorted({label for timestamp, label in candidates if timestamp == earliest})
            counter[" + ".join(labels)] += 1
            with_later += 1
        total_with_later += with_later
        top = sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:5]
        stage_results.append(
            {
                "transition_evidence_id": transition["evidence_id"],
                "from_step_id": transition["from_step_id"],
                "to_step_id": transition["to_step_id"],
                "label": transition["label"],
                "dropped_n": len(dropped),
                "recorded_next_n": with_later,
                "no_recorded_next_n": len(dropped) - with_later,
                "top_next_events": [
                    {
                        "event_label": label,
                        "entities": count,
                        "share_of_dropped": (count / len(dropped)) if dropped else None,
                    }
                    for label, count in top
                ],
            }
        )

    if total_dropped == 0:
        availability = "not_applicable"
        reason = "漏斗没有任何流失实体，不存在需要分析的流失去向。"
    elif total_with_later == 0:
        availability = "observed_no_recorded_event"
        reason = (
            "流失后转化窗口内均未记录到后续事件；只能说明本次数据未记录到后续行为，"
            "不能推断实体没有继续操作。"
        )
    else:
        availability = "available"
        reason = (
            "展示流失后窗口内最早记录到的原始事件；它只是下一步线索，不代表流失原因。"
        )
    return {**base, "availability": availability, "reason": reason, "stages": stage_results}


def prepare_and_compute_evidence(
    frame: pd.DataFrame,
    project: dict[str, Any],
    analysis: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    timing_enabled = os.environ.get("FUNNEL_TIMING") == "1"
    last_mark = time.perf_counter()

    def mark(name: str) -> None:
        nonlocal last_mark
        if timing_enabled:
            now = time.perf_counter()
            print(f"[funnel-timing] {name}: {now - last_mark:.2f}s", file=sys.stderr, flush=True)
            last_mark = now

    source = project["source"]
    zone_name = source["timezone"]
    start = parse_plan_time(analysis["analysis_window"]["start"], zone_name, "start")
    entry_end = parse_plan_time(analysis["analysis_window"]["entry_end"], zone_name, "entry_end")
    observation_end = parse_plan_time(
        analysis["analysis_window"]["observation_end"], zone_name, "observation_end"
    )
    conversion_window = pd.Timedelta(days=float(analysis["conversion_window_days"]))
    entity_id = analysis["entity"]
    entity_column = project["entities"][entity_id]["column"]

    working = frame.copy()
    working["_time"] = parse_time_series(working[source["time_column"]], zone_name)
    working["_entity_key"] = working[entity_column].map(canonical_scalar)
    if working["_entity_key"].isna().any():
        raise PipelineError(f"实体字段 {entity_column!r} 存在空值，无法构建漏斗")
    for optional_column in (
        [source["event_column"]]
        + [config["column"] for config in project.get("dimensions", {}).values()]
    ):
        if optional_column not in working.columns:
            working[optional_column] = None

    before_mask = working["_time"] < start
    after_mask = working["_time"] > observation_end
    raw_rows = len(working)
    raw_entities = int(working["_entity_key"].nunique())
    scoped = working.loc[~before_mask & ~after_mask].copy().reset_index(drop=True)
    scoped = scoped.sort_values("_time", kind="stable").reset_index(drop=True)
    if scoped.empty:
        raise PipelineError("分析时段内没有任何事件，无法执行漏斗")
    mark("read/parse/scope")

    step_events = [step["event"] for step in analysis["steps"]]
    masks: dict[str, pd.Series] = {}
    canonical_cache: dict[str, pd.Series] = {}
    for event_id in dict.fromkeys(step_events):
        masks[event_id] = event_mask(
            scoped,
            source,
            project["events"][event_id],
            canonical_cache,
        )
    mark("event masks")

    entity_values = scoped["_entity_key"].tolist()
    time_values = scoped["_time"].tolist()
    scoped_entities = set(entity_values)
    scoped["_row_order"] = np.arange(len(scoped), dtype=np.int64)
    mask_values = {
        event_id: mask.fillna(False).to_numpy(dtype=bool).tolist()
        for event_id, mask in masks.items()
    }

    dimension_maps: dict[str, dict[str, str]] = {}
    dimension_quality: list[dict[str, Any]] = []
    for dimension_id in analysis["breakdowns"]:
        raw_config = project["dimensions"][dimension_id]
        dimension = {**raw_config, "name": dimension_id}
        group_keys, _, quality = _prepare_dimension_values(scoped, entity_column, dimension)
        dimension_maps[dimension_id] = group_keys
        dimension_quality.append(quality)
    mark("dimension preparation")

    records: list[dict[str, Any]] = []
    window_end_by_entity: dict[str, pd.Timestamp] = {}
    first_flags = mask_values[step_events[0]]
    entry_candidates_frame = scoped.loc[
        np.asarray(first_flags, dtype=bool)
        & (scoped["_time"] >= start)
        & (scoped["_time"] < entry_end),
        ["_entity_key", "_time", "_row_order"],
    ].sort_values(["_entity_key", "_time", "_row_order"], kind="stable")
    entry_candidates_frame = entry_candidates_frame.drop_duplicates(
        "_entity_key", keep="first"
    ).copy()
    entry_candidates = int(len(entry_candidates_frame))
    entry_candidates_frame["_window_end"] = entry_candidates_frame["_time"] + conversion_window
    states = entry_candidates_frame.loc[
        entry_candidates_frame["_window_end"] <= observation_end
    ].copy()
    excluded_immature = entry_candidates - int(len(states))
    states["_step_01"] = states["_time"]
    states["_matched_time"] = states["_time"]
    states["_reached_count"] = 1
    step_columns = ["_step_01"]

    # 逐步左连接：先取 reached_previous，再直接左连接下一步行为的原始候选事件。
    # 过滤方向和个人窗口后，每个用户取最早一条；完整 states 再左连接该结果并更新命中者。
    for stage_order, step in enumerate(analysis["steps"][1:], start=2):
        step_flags = mask_values[step["event"]]
        candidate_rows = scoped.loc[
            np.asarray(step_flags, dtype=bool),
            ["_entity_key", "_time", "_row_order"],
        ]
        reached_previous = states.loc[
            states["_reached_count"] == stage_order - 1,
            ["_entity_key", "_matched_time", "_window_end"],
        ]
        joined = reached_previous.merge(
            candidate_rows,
            on="_entity_key",
            how="left",
        )
        possible = joined.loc[
            joined["_time"].notna()
            & (joined["_time"] > joined["_matched_time"])
            & (joined["_time"] <= joined["_window_end"])
        ]
        if possible.empty:
            next_match = pd.DataFrame(
                {"_entity_key": pd.Series(dtype="object"), "_next_time": pd.Series(dtype="object")}
            )
        else:
            next_match = (
                possible.sort_values(
                    ["_entity_key", "_time", "_row_order"], kind="stable"
                )
                .drop_duplicates("_entity_key", keep="first")
                .loc[:, ["_entity_key", "_time"]]
                .rename(columns={"_time": "_next_time"})
            )
        states = states.merge(next_match, on="_entity_key", how="left")
        step_column = f"_step_{stage_order:02d}"
        states[step_column] = None
        matched = states["_next_time"].notna()
        states.loc[matched, step_column] = states.loc[matched, "_next_time"]
        states.loc[matched, "_matched_time"] = states.loc[matched, "_next_time"]
        states.loc[matched, "_reached_count"] = stage_order
        states = states.drop(columns=["_next_time"])
        step_columns.append(step_column)

    entity_list = states["_entity_key"].tolist()
    reached_list = states["_reached_count"].astype(int).tolist()
    window_end_list = states["_window_end"].tolist()
    step_time_lists = [states[column].tolist() for column in step_columns]
    for position, entity_key in enumerate(entity_list):
        reached_count = int(reached_list[position])
        step_times = [
            step_time_lists[stage_index][position]
            for stage_index in range(reached_count)
        ]
        window_end = window_end_list[position]
        window_end_by_entity[entity_key] = window_end
        records.append(
            {
                "entity_key": entity_key,
                "entry_ts": step_times[0],
                "step_times": step_times,
                "reached_count": reached_count,
                "groups": {
                    dimension_id: mapping[entity_key]
                    for dimension_id, mapping in dimension_maps.items()
                },
            }
        )

    eligible_entries = len(records)
    if eligible_entries == 0:
        raise PipelineError(
            "没有符合条件且转化窗口已完整结束的入组实体："
            f"入组候选 {entry_candidates}，未成熟被排除 {excluded_immature}。"
        )
    mark("entity sequence matching")

    counts_work = [0] * len(analysis["steps"])
    for record in records:
        for stage_index in range(record["reached_count"]):
            counts_work[stage_index] += 1
    stages, transitions = _build_stages_and_transitions(
        analysis["steps"], counts_work, eligible_entries
    )
    final_count = counts_work[-1]
    summary = {
        "title": analysis["title"],
        "question": analysis["question"],
        "entity": entity_id,
        "entity_label": project["entities"][entity_id]["label"],
        "entry_count": eligible_entries,
        "final_reached_n": final_count,
        "overall_rate": final_count / eligible_entries,
        "overall_ci_low": wilson_interval(final_count, eligible_entries)[0],
        "overall_ci_high": wilson_interval(final_count, eligible_entries)[1],
        "conversion_window_days": float(analysis["conversion_window_days"]),
        "analysis_window": analysis["analysis_window"],
    }
    quality = {
        "evidence_id": "FUNNEL.QUALITY.COHORT",
        "kind": "quality",
        "label": "数据与队列边界",
        "timezone": zone_name,
        "stream_coverage": source["stream_coverage"],
        "raw_rows": raw_rows,
        "raw_entities": raw_entities,
        "scoped_rows": int(len(scoped)),
        "scoped_entities": len(scoped_entities),
        "excluded_rows_before_start": int(before_mask.sum()),
        "excluded_rows_after_observation_end": int(after_mask.sum()),
        "entry_candidates": entry_candidates,
        "eligible_entries": eligible_entries,
        "excluded_immature_entries": excluded_immature,
        "excluded_without_step_one": len(scoped_entities) - entry_candidates,
        "dimension_quality": dimension_quality,
        "cohort_rule": "first_eligible_entry; complete_observation_only",
        "sequence_rule": "strict_forward_time_order_inside_window",
    }
    items: list[dict[str, Any]] = [*stages, *transitions, quality]
    items.append(_lag_evidence(records, len(analysis["steps"]), float(analysis["conversion_window_days"])))
    items.append(_trend_evidence(records, len(analysis["steps"])))
    mark("lag/trend")
    items.extend(
        _segment_evidence(
            records,
            analysis,
            project,
            entity_column,
            scoped,
            counts_work,
            eligible_entries,
        )
    )
    mark("segments")
    items.append(
        _post_dropoff_evidence(
            records,
            transitions,
            scoped,
            analysis["steps"],
            analysis,
            project,
            window_end_by_entity,
        )
    )
    mark("post dropoff path")
    return {
        "schema_version": SCHEMA_VERSION,
        "input_sha256": context["input_sha256"],
        "plan_sha256": context["plan_sha256"],
        "project": {"name": project["name"], "sha256": context["project_sha256"]},
        "entity": entity_id,
        "entity_column": entity_column,
        "summary": summary,
        "items": items,
    }


def evidence_index(evidence: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        item["evidence_id"]: item
        for item in evidence.get("items", [])
        if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)
    }


def build_analysis_brief(evidence: dict[str, Any]) -> dict[str, Any]:
    items = evidence["items"]
    transitions = [item for item in items if item["kind"] == "transition"]
    weakest = min(
        transitions,
        key=lambda item: (-(item["dropoff_rate"] or 0.0), item["from_order"]),
    )
    largest_loss = min(
        transitions,
        key=lambda item: (-item["dropoff_n"], item["from_order"]),
    )
    lag = next(item for item in items if item["kind"] == "lag")
    trend = next(item for item in items if item["kind"] == "trend")
    path = next(item for item in items if item["kind"] == "post_dropoff")
    segment_summaries = [item for item in items if item["kind"] == "segment_summary"]
    return {
        "schema_version": SCHEMA_VERSION,
        "headline": {
            "title": evidence["summary"]["title"],
            "entry_n": evidence["summary"]["entry_count"],
            "final_n": evidence["summary"]["final_reached_n"],
            "overall_rate": evidence["summary"]["overall_rate"],
            "overall_ci": [
                evidence["summary"]["overall_ci_low"],
                evidence["summary"]["overall_ci_high"],
            ],
        },
        "priority": {
            "weakest_conditional_transition": weakest["evidence_id"],
            "largest_absolute_loss_transition": largest_loss["evidence_id"],
            "note": "条件流失率与绝对流失人数回答不同问题，两者都需看。",
        },
        "availability": {
            "lag": lag["availability"],
            "trend": trend["availability"],
            "post_dropoff_path": path["availability"],
            "segments": {
                item["dimension"]: item["availability"] for item in segment_summaries
            },
        },
        "recommended_reading_order": [
            "先确认数据边界、完整观察队列与排除数量",
            "再看整体到达和每一步条件转化",
            "同时检查最弱转化环节与最大绝对流失环节",
            "最后结合耗时、队列、分群及可用的流失后事件线索",
        ],
    }


def render_brief_markdown(brief: dict[str, Any]) -> str:
    headline = brief["headline"]
    availability = brief["availability"]
    ci = headline["overall_ci"]
    lines = [
        "# 分析简报",
        "",
        f"- 入组 {headline['entry_n']}，完成全部步骤 {headline['final_n']}，"
        f"总体转化 {headline['overall_rate']:.1%}（95% CI {ci[0]:.1%}–{ci[1]:.1%}）。",
        f"- 最弱条件转化：`{brief['priority']['weakest_conditional_transition']}`",
        f"- 最大绝对流失：`{brief['priority']['largest_absolute_loss_transition']}`",
        f"- 流失后去向状态：`{availability['post_dropoff_path']}`",
        "",
        "## 阅读顺序",
        "",
    ]
    lines.extend(f"{index}. {text}" for index, text in enumerate(brief["recommended_reading_order"], start=1))
    lines.append("")
    return "\n".join(lines)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _close(left: Any, right: Any, tolerance: float = TOLERANCE) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
        return False
    return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=tolerance)


def _check_ci(errors: list[str], success: int, total: int, low: Any, high: Any, label: str) -> None:
    expected_low, expected_high = wilson_interval(success, total)
    if not _close(low, expected_low) or not _close(high, expected_high):
        errors.append(f"{label} 的 Wilson 区间无法由分子分母复算")


def validate_evidence(evidence: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if evidence.get("schema_version") != SCHEMA_VERSION:
        errors.append("evidence.schema_version 不匹配")
    items = evidence.get("items")
    if not isinstance(items, list) or not items:
        return errors + ["evidence.items 必须是非空列表"]
    ids = [item.get("evidence_id") for item in items if isinstance(item, dict)]
    if len(ids) != len(set(ids)):
        errors.append("evidence_id 存在重复")
    if any(not isinstance(item, dict) or not isinstance(item.get("evidence_id"), str) for item in items):
        errors.append("每个证据都必须是含字符串 evidence_id 的对象")
        return errors
    index = evidence_index(evidence)
    stages = sorted(
        [item for item in items if item.get("kind") == "stage"],
        key=lambda item: item.get("order", 0),
    )
    transitions = sorted(
        [item for item in items if item.get("kind") == "transition"],
        key=lambda item: item.get("from_order", 0),
    )
    qualities = [item for item in items if item.get("kind") == "quality"]
    lags = [item for item in items if item.get("kind") == "lag"]
    trends = [item for item in items if item.get("kind") == "trend"]
    paths = [item for item in items if item.get("kind") == "post_dropoff"]
    if len(stages) < 2 or len(transitions) != len(stages) - 1:
        errors.append("stage 与 transition 数量不守恒")
    if len(qualities) != 1 or len(lags) != 1 or len(trends) != 1 or len(paths) != 1:
        errors.append("quality、lag、trend、post_dropoff 必须各恰有一个")
    if errors:
        return errors
    summary = evidence.get("summary", {})
    quality = qualities[0]
    entry_n = summary.get("entry_count")
    if not _is_int(entry_n) or entry_n <= 0:
        errors.append("summary.entry_count 必须是正整数")
        return errors
    if quality.get("eligible_entries") != entry_n:
        errors.append("quality.eligible_entries 与 summary.entry_count 不一致")
    if (
        quality.get("raw_rows")
        != quality.get("scoped_rows", 0)
        + quality.get("excluded_rows_before_start", 0)
        + quality.get("excluded_rows_after_observation_end", 0)
    ):
        errors.append("quality 原始行数、时段内行数与前后排除行数不守恒")
    if (
        quality.get("entry_candidates", 0)
        != entry_n + quality.get("excluded_immature_entries", 0)
    ):
        errors.append("quality 入组候选数必须等于完整入组数加未成熟排除数")
    if (
        quality.get("scoped_entities", 0)
        != quality.get("entry_candidates", 0) + quality.get("excluded_without_step_one", 0)
    ):
        errors.append("quality 时段内实体数必须等于入组候选数加无首步实体数")
    if quality.get("raw_entities", 0) < quality.get("scoped_entities", 0):
        errors.append("quality 原始实体数不能小于时段内实体数")
    for index_no, stage in enumerate(stages, start=1):
        if stage.get("order") != index_no:
            errors.append(f"stage {stage['evidence_id']} 顺序不连续")
        reached = stage.get("reached_n")
        if not _is_int(reached) or not 0 <= reached <= entry_n:
            errors.append(f"stage {stage['evidence_id']} reached_n 非法")
            continue
        if _close(stage.get("overall_rate"), reached / entry_n) is False:
            errors.append(f"stage {stage['evidence_id']} overall_rate 无法复算")
        if index_no == 1:
            if reached != entry_n or not _close(stage.get("overall_rate"), 1.0):
                errors.append("首步到达数必须等于入组数")
            if stage.get("step_conversion") is not None:
                errors.append("首步 step_conversion 应为空")
        else:
            _check_ci(
                errors,
                reached,
                entry_n,
                stage.get("overall_ci_low"),
                stage.get("overall_ci_high"),
                f"stage {stage['evidence_id']} overall",
            )
            prev_n = stages[index_no - 2]["reached_n"]
            expected_step = reached / prev_n if prev_n else None
            if not _close(stage.get("step_conversion"), expected_step):
                errors.append(f"stage {stage['evidence_id']} step_conversion 无法复算")
            if prev_n:
                _check_ci(
                    errors,
                    reached,
                    prev_n,
                    stage.get("step_ci_low"),
                    stage.get("step_ci_high"),
                    f"stage {stage['evidence_id']} step",
                )
    stage_counts = [stage["reached_n"] for stage in stages if _is_int(stage.get("reached_n"))]
    if any(left < right for left, right in zip(stage_counts, stage_counts[1:])):
        errors.append("stage 到达人数必须单调不增")
    if summary.get("final_reached_n") != stages[-1].get("reached_n"):
        errors.append("summary.final_reached_n 与末步不一致")
    if not _close(summary.get("overall_rate"), stages[-1].get("overall_rate")):
        errors.append("summary.overall_rate 与末步不一致")
    if not _close(summary.get("overall_ci_low"), stages[-1].get("overall_ci_low")) or not _close(
        summary.get("overall_ci_high"), stages[-1].get("overall_ci_high")
    ):
        errors.append("summary 总体区间与末步不一致")
    for index_no, transition in enumerate(transitions, start=1):
        previous_n = stages[index_no - 1]["reached_n"]
        reached_n = stages[index_no]["reached_n"]
        drop = previous_n - reached_n
        if transition.get("previous_n") != previous_n or transition.get("reached_n") != reached_n:
            errors.append(f"transition {transition['evidence_id']} 与相邻 stage 不一致")
        if transition.get("dropoff_n") != drop:
            errors.append(f"transition {transition['evidence_id']} dropoff_n 无法复算")
        if previous_n:
            if not _close(transition.get("conversion_rate"), reached_n / previous_n):
                errors.append(f"transition {transition['evidence_id']} conversion_rate 无法复算")
            if not _close(transition.get("dropoff_rate"), drop / previous_n):
                errors.append(f"transition {transition['evidence_id']} dropoff_rate 无法复算")
            _check_ci(
                errors,
                reached_n,
                previous_n,
                transition.get("conversion_ci_low"),
                transition.get("conversion_ci_high"),
                f"transition {transition['evidence_id']}",
            )
        if not _close(transition.get("loss_share_of_entry"), drop / entry_n):
            errors.append(f"transition {transition['evidence_id']} loss_share_of_entry 无法复算")
    if sum(item.get("dropoff_n", 0) for item in transitions) != entry_n - stages[-1]["reached_n"]:
        errors.append("各步流失人数之和与总流失人数不守恒")

    lag = lags[0]
    if lag.get("converted_n") != stages[-1]["reached_n"]:
        errors.append("lag.converted_n 与完整转化人数不一致")
    if lag.get("availability") == "available":
        quantile_keys = ["p25_hours", "p50_hours", "p75_hours", "p90_hours"]
        values = [lag.get(key) for key in quantile_keys]
        if any(not isinstance(value, (int, float)) or value < 0 for value in values):
            errors.append("lag 分位数缺失或为负")
        elif values != sorted(values):
            errors.append("lag 分位数必须单调不减")
        curve = lag.get("curve")
        if not isinstance(curve, list) or not curve:
            errors.append("可用 lag 证据缺少累计曲线")
        else:
            shares = [point.get("share") for point in curve]
            hours = [point.get("hours") for point in curve]
            if any(not isinstance(value, (int, float)) for value in shares + hours):
                errors.append("lag 曲线包含非法数值")
            elif shares != sorted(shares) or hours != sorted(hours):
                errors.append("lag 曲线必须按耗时和累计占比单调")

    trend = trends[0]
    cohorts = trend.get("cohorts")
    if not isinstance(cohorts, list):
        errors.append("trend.cohorts 必须是列表")
    elif cohorts:
        if sum(item.get("entry_n", 0) for item in cohorts) != entry_n:
            errors.append("trend 各队列入组数之和与总体不一致")
        if sum(item.get("final_converted_n", 0) for item in cohorts) != stages[-1]["reached_n"]:
            errors.append("trend 各队列转化数之和与总体不一致")
        for cohort in cohorts:
            if cohort.get("final_converted_n", 0) > cohort.get("entry_n", 0):
                errors.append("trend 某队列转化数大于入组数")
            if not _close(
                cohort.get("final_rate"),
                cohort.get("final_converted_n", 0) / cohort.get("entry_n", 1),
            ):
                errors.append(f"trend 队列 {cohort.get('label')} final_rate 无法复算")
            _check_ci(
                errors,
                cohort.get("final_converted_n", 0),
                cohort.get("entry_n", 1),
                cohort.get("final_ci_low"),
                cohort.get("final_ci_high"),
                f"trend 队列 {cohort.get('label')}",
            )
    summaries = [item for item in items if item.get("kind") == "segment_summary"]
    groups = [item for item in items if item.get("kind") == "segment_group"]
    for summary_item in summaries:
        dimension = summary_item.get("dimension")
        dimension_groups = [item for item in groups if item.get("dimension") == dimension]
        listed = summary_item.get("group_evidence_ids", [])
        if listed != [item["evidence_id"] for item in dimension_groups]:
            errors.append(f"分群 {dimension} 的组 ID 列表与证据不一致")
        if sum(item.get("entry_n", 0) for item in dimension_groups) != entry_n:
            errors.append(f"分群 {dimension} 入组数不能对平总体")
        for stage_index, stage in enumerate(stages):
            group_sum = sum(
                item.get("stages", [])[stage_index].get("reached_n", 0)
                if stage_index < len(item.get("stages", []))
                else 0
                for item in dimension_groups
            )
            if group_sum != stage["reached_n"]:
                errors.append(f"分群 {dimension} 第 {stage_index + 1} 步不能对平总体")
        for group in dimension_groups:
            if len(group.get("stages", [])) != len(stages):
                errors.append(f"分群组 {group.get('evidence_id')} 阶段数不一致")
                continue
            group_entry_n = group.get("entry_n", 0)
            for stage_index, stage_row in enumerate(group["stages"], start=1):
                reached = stage_row.get("reached_n", -1)
                if not _is_int(reached) or not 0 <= reached <= group_entry_n:
                    errors.append(f"分群组 {group.get('evidence_id')} reached_n 非法")
                    continue
                expected_rate = 1.0 if stage_index == 1 else (reached / group_entry_n if group_entry_n else None)
                if not _close(stage_row.get("overall_rate"), expected_rate):
                    errors.append(f"分群组 {group.get('evidence_id')} 占比无法复算")
                if stage_index > 1 and group_entry_n:
                    _check_ci(
                        errors,
                        reached,
                        group_entry_n,
                        stage_row.get("overall_ci_low"),
                        stage_row.get("overall_ci_high"),
                        f"分群组 {group.get('evidence_id')} 第 {stage_index} 步",
                    )
    path = paths[0]
    allowed_path_status = {
        "available",
        "not_applicable",
        "not_requested",
        "observed_no_recorded_event",
    }
    if path.get("availability") not in allowed_path_status:
        errors.append("post_dropoff.availability 非法")
    if path.get("availability") in {"not_applicable", "not_requested"} and path.get("stages"):
        errors.append("不可用的 post_dropoff 不应包含阶段结果")
    if path.get("availability") in {"available", "observed_no_recorded_event"}:
        if len(path.get("stages", [])) != len(transitions):
            errors.append("post_dropoff.stages 必须与 transition 一一对应")
        else:
            for index_no, (path_stage, transition) in enumerate(
                zip(path["stages"], transitions), start=1
            ):
                if path_stage.get("transition_evidence_id") != transition["evidence_id"]:
                    errors.append(f"post_dropoff 第 {index_no} 步引用的 transition 不一致")
                if path_stage.get("dropped_n") != transition.get("dropoff_n"):
                    errors.append(f"post_dropoff 第 {index_no} 步流失人数不一致")
                if (
                    path_stage.get("recorded_next_n", 0) + path_stage.get("no_recorded_next_n", 0)
                    != path_stage.get("dropped_n")
                ):
                    errors.append(f"post_dropoff 第 {index_no} 步有/无后续事件人数不守恒")
                top = path_stage.get("top_next_events", [])
                if sum(item.get("entities", 0) for item in top) > path_stage.get("recorded_next_n", 0):
                    errors.append(f"post_dropoff 第 {index_no} 步 top 事件人数超过有后续事件人数")
    return errors

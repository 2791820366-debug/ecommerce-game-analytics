from __future__ import annotations

import hashlib
import json
import math
import re
import warnings
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yaml


SCHEMA_VERSION = "1.0"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
SUPPORTED_OPERATORS_NOTE = "事件条件只支持相等匹配；where 中可为标量或标量列表。"


class PipelineError(RuntimeError):
    """A deterministic gate stopped the pipeline."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_yaml(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.exists():
        raise PipelineError(f"文件不存在：{file_path}")
    try:
        payload = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PipelineError(f"无法解析 YAML：{file_path}：{exc}") from exc
    if not isinstance(payload, dict):
        raise PipelineError(f"YAML 顶层必须是对象：{file_path}")
    return payload


def yaml_text(payload: Any) -> str:
    return yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=110,
    )


def write_yaml(path: str | Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(yaml_text(payload), encoding="utf-8", newline="\n")
    temp.replace(target)


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        numeric = float(value)
        return numeric if math.isfinite(numeric) else None
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    return str(value)


def write_json(path: str | Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(
        json.dumps(json_safe(payload), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    temp.replace(target)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_scalar(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except Exception:
        pass
    if isinstance(value, (bool, np.bool_)):
        return "true" if bool(value) else "false"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        numeric = float(value)
        if math.isfinite(numeric) and numeric.is_integer():
            return str(int(numeric))
        return format(numeric, ".15g")
    return str(value).strip()


def _read_csv(path: Path) -> pd.DataFrame:
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            frame = pd.read_csv(path, encoding=encoding)
            if frame.columns.empty:
                raise PipelineError(f"输入文件没有表头：{path}")
            return frame
        except (UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
            last_error = exc
    raise PipelineError(f"无法读取 CSV：{path}：{last_error}")


def read_table(
    input_path: str | Path,
    sheet: str | int | None = None,
) -> pd.DataFrame:
    path = Path(input_path)
    if not path.exists():
        raise PipelineError(f"输入文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        frame = _read_csv(path)
    elif suffix == ".xlsx":
        try:
            frame = pd.read_excel(path, sheet_name=0 if sheet is None else sheet, engine="openpyxl")
        except Exception as exc:
            raise PipelineError(f"无法读取 XLSX（不支持加密、宏或旧 .xls）：{path}：{exc}") from exc
    else:
        raise PipelineError(f"仅支持 .csv 与 .xlsx：{path}")
    if frame.empty:
        raise PipelineError(f"输入文件没有数据行：{path}")
    frame.columns = [str(column) for column in frame.columns]
    return frame


def _timestamp_parser(value: Any, tz_name: str) -> pd.Timestamp:
    zone = ZoneInfo(tz_name)
    if isinstance(value, (bool, np.bool_, int, np.integer, float, np.floating)):
        raise ValueError("numeric timestamps require an explicit access-layer conversion")
    try:
        timestamp = pd.Timestamp(value)
    except Exception as exc:
        raise ValueError(str(value)) from exc
    if pd.isna(timestamp):
        raise ValueError("missing timestamp")
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize(zone, ambiguous="raise", nonexistent="raise")
    else:
        timestamp = timestamp.tz_convert(zone)
    return timestamp


def parse_time_series(series: pd.Series, tz_name: str) -> pd.Series:
    zone = ZoneInfo(tz_name)
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        raise PipelineError(f"时间列 {series.name!r} 是数值类型；epoch/序列号须先在接入层明确转换")

    # 同构时间先用 pandas 向量化解析；混合带时区/不带时区或混合偏移会退化为对象列，
    # 这时再走逐行歧义检查，避免为了少数边界情况让常见大文件付出逐行成本。
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        vectorized = pd.to_datetime(series, errors="coerce", format="mixed")
    if isinstance(vectorized.dtype, pd.DatetimeTZDtype):
        vectorized = vectorized.dt.tz_convert(zone)
    elif pd.api.types.is_datetime64_any_dtype(vectorized):
        try:
            vectorized = vectorized.dt.tz_localize(zone, ambiguous="raise", nonexistent="raise")
        except Exception as exc:
            raise PipelineError(f"时间列 {series.name!r} 在时区 {tz_name} 存在歧义：{exc}") from exc

    if isinstance(vectorized.dtype, pd.DatetimeTZDtype) or pd.api.types.is_datetime64_any_dtype(vectorized):
        invalid_mask = vectorized.isna()
        if bool(invalid_mask.any()):
            samples = [json_safe(value) for value in series.loc[invalid_mask].iloc[:5].tolist()]
            raise PipelineError(
                f"时间列 {series.name!r} 有 {int(invalid_mask.sum())} 行无法解析；示例：{samples}"
            )
        return pd.Series(vectorized.to_numpy(), index=series.index, dtype=f"datetime64[ns, {zone.key}]")

    parsed: list[pd.Timestamp] = []
    invalid: list[int] = []
    for position, value in enumerate(series.tolist()):
        try:
            parsed.append(_timestamp_parser(value, tz_name))
        except Exception:
            invalid.append(position)
            parsed.append(pd.NaT)
    if invalid:
        samples = [json_safe(series.iloc[index]) for index in invalid[:5]]
        raise PipelineError(
            f"时间列 {series.name!r} 有 {len(invalid)} 行无法解析；示例：{samples}"
        )
    return pd.Series(parsed, index=series.index, dtype=f"datetime64[ns, {zone.key}]")


def parse_plan_time(value: Any, tz_name: str, label: str) -> pd.Timestamp:
    try:
        return _timestamp_parser(value, tz_name)
    except Exception as exc:
        raise PipelineError(f"计划时间 {label} 无效或无法按 {tz_name} 解析：{value!r}") from exc


def _scalar_sort_key(value: Any) -> str:
    return canonical_scalar(value) or "（空）"


def _sample_values(series: pd.Series, limit: int = 5) -> list[Any]:
    values: list[Any] = []
    for value in series.dropna().tolist():
        canonical = canonical_scalar(value)
        if canonical not in values:
            values.append(canonical)
        if len(values) >= limit:
            break
    return values


def _guess_time_columns(frame: pd.DataFrame) -> list[dict[str, Any]]:
    guesses: list[dict[str, Any]] = []
    for column in frame.columns:
        series = frame[column].dropna()
        if series.empty:
            continue
        if pd.api.types.is_datetime64_any_dtype(series):
            guesses.append({"column": column, "parse_rate": 1.0})
            continue
        if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
            continue
        sample = series.iloc[:3000]
        valid = 0
        for value in sample.tolist():
            try:
                timestamp = pd.Timestamp(value)
                if not pd.isna(timestamp):
                    valid += 1
            except Exception:
                pass
        rate = valid / len(sample)
        if rate >= 0.98 and (
            any(token in column.lower() for token in ("time", "date", "ts", "时间", "日期"))
            or rate == 1.0
        ):
            guesses.append({"column": column, "parse_rate": round(rate, 4)})
    return guesses


def profile_frame(frame: pd.DataFrame) -> dict[str, Any]:
    columns: list[dict[str, Any]] = []
    for column in frame.columns:
        series = frame[column]
        item: dict[str, Any] = {
            "name": column,
            "dtype": str(series.dtype),
            "missing": int(series.isna().sum()),
            "unique": int(series.nunique(dropna=True)),
            "samples": _sample_values(series),
        }
        if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
            non_null = series.dropna()
            if not non_null.empty:
                item["min"] = json_safe(non_null.min())
                item["max"] = json_safe(non_null.max())
        if not pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_datetime64_any_dtype(series):
            counts = series.map(canonical_scalar).value_counts(dropna=True).head(12)
            item["top_values"] = [
                {"value": key, "rows": int(count)} for key, count in counts.items()
            ]
        columns.append(item)

    time_guesses = _guess_time_columns(frame)
    entity_name_tokens = ("user_id", "uid", "session_id", "account_id", "customer_id", "device_id", "用户", "会话")
    event_name_tokens = ("event", "behavior", "action", "行为", "事件")
    entity_guesses = [
        column
        for column in frame.columns
        if any(token in column.lower() for token in entity_name_tokens)
    ]
    event_guesses = [
        column
        for column in frame.columns
        if any(token in column.lower() for token in event_name_tokens)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "rows": int(len(frame)),
        "columns_count": int(len(frame.columns)),
        "columns": columns,
        "candidate_roles": {
            "time_columns": time_guesses,
            "entity_columns": entity_guesses,
            "event_columns": event_guesses,
        },
        "note": "候选角色只依据字段名、类型和可解析率，不代表业务语义；语义由 draft 提交用户确认。",
    }


def render_profile_markdown(profile: dict[str, Any]) -> str:
    lines = [
        "# 数据测绘",
        "",
        f"- 数据行数：{profile['rows']}",
        f"- 字段数：{profile['columns_count']}",
        "- 本文件只记录数据事实和候选角色，不替代业务语义确认。",
        "",
        "## 字段概况",
        "",
        "| 字段 | 类型 | 缺失 | 唯一值 | 样例 |",
        "|---|---:|---:|---:|---|",
    ]
    for column in profile["columns"]:
        samples = "、".join(str(value) for value in column.get("samples", []))[:100]
        lines.append(
            f"| {column['name']} | {column['dtype']} | {column['missing']} | "
            f"{column['unique']} | {samples} |"
        )
    roles = profile["candidate_roles"]
    times = "、".join(
        f"{item['column']}（{item['parse_rate']:.0%}）" for item in roles["time_columns"]
    ) or "无"
    entities = "、".join(roles["entity_columns"]) or "无"
    events = "、".join(roles["event_columns"]) or "无"
    lines.extend(
        [
            "",
            "## 候选角色",
            "",
            f"- 时间字段候选：{times}",
            f"- 实体字段候选：{entities}",
            f"- 事件字段候选：{events}",
            "",
            profile["note"],
            "",
        ]
    )
    return "\n".join(lines)


def validate_project(project: dict[str, Any]) -> None:
    errors: list[str] = []
    if project.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version 必须为 {SCHEMA_VERSION}")
    name = project.get("name")
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        errors.append("name 必须为 2–63 位小写字母、数字、连字符或下划线")
    if not isinstance(project.get("description"), str) or not project["description"].strip():
        errors.append("description 不能为空")

    source = project.get("source")
    if not isinstance(source, dict):
        errors.append("source 必须是对象")
    else:
        if source.get("kind") != "event_detail":
            errors.append("source.kind 首版只支持 event_detail")
        for key in ("time_column", "event_column"):
            if not isinstance(source.get(key), str) or not source[key].strip():
                errors.append(f"source.{key} 必须是非空字符串")
        timezone_name = source.get("timezone")
        try:
            if not isinstance(timezone_name, str) or not timezone_name:
                raise ValueError
            ZoneInfo(timezone_name)
        except Exception:
            errors.append("source.timezone 必须是有效的 IANA 时区，如 Asia/Shanghai")
        if source.get("stream_coverage") not in {"full_stream", "funnel_only"}:
            errors.append("source.stream_coverage 只能是 full_stream 或 funnel_only")
        if source.get("sheet") is not None and not isinstance(source.get("sheet"), (str, int)):
            errors.append("source.sheet 只能是字符串、整数或 null")

    entities = project.get("entities")
    if not isinstance(entities, dict) or not entities:
        errors.append("entities 至少声明一个实体")
    else:
        seen_columns: set[str] = set()
        for entity_id, config in entities.items():
            if not isinstance(entity_id, str) or not SLUG_RE.fullmatch(entity_id):
                errors.append(f"实体 ID 不合法：{entity_id!r}")
            if not isinstance(config, dict):
                errors.append(f"entities.{entity_id} 必须是对象")
                continue
            if not isinstance(config.get("column"), str) or not config["column"].strip():
                errors.append(f"entities.{entity_id}.column 必须是非空字符串")
            elif config["column"] in seen_columns:
                errors.append(f"实体列重复：{config['column']}")
            else:
                seen_columns.add(config["column"])
            if not isinstance(config.get("label"), str) or not config["label"].strip():
                errors.append(f"entities.{entity_id}.label 必须是非空字符串")

    events = project.get("events")
    if not isinstance(events, dict) or not events:
        errors.append("events 至少声明一个事件")
    else:
        for event_id, config in events.items():
            if not isinstance(event_id, str) or not SLUG_RE.fullmatch(event_id):
                errors.append(f"事件 ID 不合法：{event_id!r}")
            if not isinstance(config, dict):
                errors.append(f"events.{event_id} 必须是对象")
                continue
            if not isinstance(config.get("label"), str) or not config["label"].strip():
                errors.append(f"events.{event_id}.label 必须是非空字符串")
            if canonical_scalar(config.get("value")) is None:
                errors.append(f"events.{event_id}.value 不能为空")
            where = config.get("where", {})
            if not isinstance(where, dict):
                errors.append(f"events.{event_id}.where 必须是对象")
                continue
            for column, expected in where.items():
                if not isinstance(column, str) or not column:
                    errors.append(f"events.{event_id}.where 的字段名必须是非空字符串")
                values = expected if isinstance(expected, list) else [expected]
                if not values or any(canonical_scalar(value) is None for value in values):
                    errors.append(f"events.{event_id}.where.{column} 必须是非空标量或标量列表")

    dimensions = project.get("dimensions", {})
    if dimensions is None:
        dimensions = {}
    if not isinstance(dimensions, dict):
        errors.append("dimensions 必须是对象")
    else:
        for dimension_id, config in dimensions.items():
            if not isinstance(dimension_id, str) or not SLUG_RE.fullmatch(dimension_id):
                errors.append(f"维度 ID 不合法：{dimension_id!r}")
            if not isinstance(config, dict):
                errors.append(f"dimensions.{dimension_id} 必须是对象")
                continue
            if not isinstance(config.get("label"), str) or not config["label"].strip():
                errors.append(f"dimensions.{dimension_id}.label 必须是非空字符串")
            if not isinstance(config.get("column"), str) or not config["column"].strip():
                errors.append(f"dimensions.{dimension_id}.column 必须是非空字符串")
            max_groups = config.get("max_groups", 12)
            if isinstance(max_groups, bool) or not isinstance(max_groups, int) or not 1 <= max_groups <= 30:
                errors.append(f"dimensions.{dimension_id}.max_groups 必须是 1–30 的整数")

    if errors:
        raise PipelineError("项目数据约定校验失败：\n- " + "\n- ".join(errors))


def project_required_columns(project: dict[str, Any]) -> list[str]:
    source = project["source"]
    columns = [
        source["time_column"],
        source["event_column"],
        *[config["column"] for config in project["entities"].values()],
        *[config["column"] for config in project.get("dimensions", {}).values()],
    ]
    for config in project["events"].values():
        columns.extend(str(column) for column in config.get("where", {}).keys())
    return sorted(set(columns))


def _canonical_column(
    frame: pd.DataFrame,
    column: str,
    cache: dict[str, pd.Series] | None = None,
) -> pd.Series:
    if cache is not None and column in cache:
        return cache[column]
    series = frame[column]
    if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
        canonical = series.map(canonical_scalar)
    elif pd.api.types.is_bool_dtype(series):
        canonical = series.map(canonical_scalar)
    else:
        canonical = series.astype("string").str.strip()
    canonical = canonical.astype("string")
    if cache is not None:
        cache[column] = canonical
    return canonical


def event_mask(
    frame: pd.DataFrame,
    source: dict[str, Any],
    config: dict[str, Any],
    canonical_cache: dict[str, pd.Series] | None = None,
) -> pd.Series:
    event_column = source["event_column"]
    expected = canonical_scalar(config["value"])
    mask = _canonical_column(frame, event_column, canonical_cache).eq(expected)
    for column, raw_expected in config.get("where", {}).items():
        allowed_raw = raw_expected if isinstance(raw_expected, list) else [raw_expected]
        allowed = {canonical_scalar(value) for value in allowed_raw}
        mask &= _canonical_column(frame, column, canonical_cache).isin(allowed)
    mask &= frame[event_column].notna()
    return mask.fillna(False)


def validate_project_against_frame(
    project: dict[str, Any],
    frame: pd.DataFrame,
) -> list[str]:
    validate_project(project)
    issues: list[str] = []
    missing_columns = [column for column in project_required_columns(project) if column not in frame.columns]
    if missing_columns:
        issues.append("缺少字段：" + "、".join(missing_columns))
        return issues

    source = project["source"]
    required_data_columns = [
        source["time_column"],
        source["event_column"],
        *[config["column"] for config in project["entities"].values()],
    ]
    for column in required_data_columns:
        missing = int(frame[column].isna().sum())
        if missing:
            issues.append(f"必需字段 {column} 有 {missing} 行缺失")

    try:
        parse_time_series(frame[source["time_column"]], source["timezone"])
    except PipelineError as exc:
        issues.append(str(exc))

    matched_any = pd.Series(False, index=frame.index)
    canonical_cache: dict[str, pd.Series] = {}
    for config in project["events"].values():
        matched_any |= event_mask(frame, source, config, canonical_cache)
    if not bool(matched_any.any()):
        issues.append("当前输入没有任何一行命中已声明事件")
    return issues


def match_projects(
    input_path: str | Path,
    projects_dir: str | Path,
    sheet: str | int | None = None,
) -> dict[str, Any]:
    directory = Path(projects_dir)
    candidates: list[dict[str, Any]] = []
    inspected: list[dict[str, Any]] = []
    project_files = sorted(directory.glob("*.yaml")) if directory.exists() else []
    frame_cache: dict[str | int | None, pd.DataFrame] = {}
    if not project_files:
        read_table(input_path, sheet=sheet)
    for project_path in project_files:
        project = load_yaml(project_path)
        validate_project(project)
        effective_sheet = sheet if sheet is not None else project["source"].get("sheet")
        if effective_sheet not in frame_cache:
            frame_cache[effective_sheet] = read_table(input_path, sheet=effective_sheet)
        candidate_frame = frame_cache[effective_sheet]
        issues = validate_project_against_frame(project, candidate_frame)
        record = {
            "name": project["name"],
            "path": str(project_path),
            "sha256": file_sha256(project_path),
            "compatible": not issues,
            "issues": issues,
            "description": project.get("description", ""),
        }
        inspected.append(record)
        if not issues:
            candidates.append(record)
    if len(candidates) == 1:
        decision = "reuse"
    elif len(candidates) > 1:
        decision = "ambiguous"
    else:
        decision = "new_project"
    return {
        "schema_version": SCHEMA_VERSION,
        "input_sha256": file_sha256(input_path),
        "decision": decision,
        "compatible_projects": candidates,
        "inspected_projects": inspected,
        "rule": "仅当恰好一个已有约定结构兼容时才复用；零个按新项目处理；多个必须由用户确认。",
    }


def _parse_analysis(analysis: Any, project: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(analysis, dict):
        raise PipelineError("analysis 必须是对象")
    for key in ("title", "question"):
        if not isinstance(analysis.get(key), str) or not analysis[key].strip():
            errors.append(f"analysis.{key} 必须是非空字符串")

    entity = analysis.get("entity")
    if entity not in project["entities"]:
        errors.append(f"analysis.entity 必须引用项目实体：{sorted(project['entities'])}")

    steps = analysis.get("steps")
    if not isinstance(steps, list) or not 2 <= len(steps) <= 12:
        errors.append("analysis.steps 必须包含 2–12 个步骤")
        steps = []
    seen_steps: set[str] = set()
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            errors.append(f"analysis.steps[{index}] 必须是对象")
            continue
        step_id = step.get("id")
        if not isinstance(step_id, str) or not SLUG_RE.fullmatch(step_id):
            errors.append(f"第 {index} 步 id 不合法")
        elif step_id in seen_steps:
            errors.append(f"步骤 ID 重复：{step_id}")
        else:
            seen_steps.add(step_id)
        if step.get("event") not in project["events"]:
            errors.append(f"步骤 {step_id!r} 引用了未声明事件：{step.get('event')!r}")
        if not isinstance(step.get("label"), str) or not step["label"].strip():
            errors.append(f"步骤 {step_id!r} 的 label 不能为空")

    zone_name = project["source"]["timezone"]
    window = analysis.get("analysis_window")
    parsed_window: dict[str, pd.Timestamp] = {}
    if not isinstance(window, dict):
        errors.append("analysis.analysis_window 必须是对象")
    else:
        for key in ("start", "entry_end", "observation_end"):
            try:
                parsed_window[key] = parse_plan_time(window.get(key), zone_name, key)
            except PipelineError as exc:
                errors.append(str(exc))
        if len(parsed_window) == 3:
            if not parsed_window["entry_end"] > parsed_window["start"]:
                errors.append("analysis_window.entry_end 必须晚于 start")
            if parsed_window["observation_end"] < parsed_window["entry_end"]:
                errors.append("analysis_window.observation_end 不能早于 entry_end")

    conversion_days = analysis.get("conversion_window_days")
    if (
        isinstance(conversion_days, bool)
        or not isinstance(conversion_days, (int, float))
        or not math.isfinite(float(conversion_days))
        or not 0 < float(conversion_days) <= 3650
    ):
        errors.append("analysis.conversion_window_days 必须是 (0, 3650] 内的数值")

    breakdowns = analysis.get("breakdowns", [])
    if not isinstance(breakdowns, list) or len(breakdowns) > 2:
        errors.append("analysis.breakdowns 必须是最多含 2 个维度的列表")
        breakdowns = []
    if len(set(breakdowns)) != len(breakdowns):
        errors.append("analysis.breakdowns 不能重复")
    for dimension in breakdowns:
        if dimension not in project.get("dimensions", {}):
            errors.append(f"analysis.breakdowns 引用了未声明维度：{dimension!r}")

    min_denominator = analysis.get("min_group_denominator")
    if isinstance(min_denominator, bool) or not isinstance(min_denominator, int) or min_denominator < 1:
        errors.append("analysis.min_group_denominator 必须是正整数")
    if not isinstance(analysis.get("post_dropoff_path"), bool):
        errors.append("analysis.post_dropoff_path 必须是布尔值")

    if errors:
        raise PipelineError("分析计划校验失败：\n- " + "\n- ".join(errors))
    normalized = deepcopy(analysis)
    normalized["breakdowns"] = breakdowns
    normalized["conversion_window_days"] = float(conversion_days)
    return normalized


def validate_understanding(understanding: Any, steps: list[dict[str, Any]]) -> None:
    errors: list[str] = []
    if not isinstance(understanding, dict):
        raise PipelineError("understanding 必须是对象")
    for key in ("summary", "business_context", "entity", "time_semantics"):
        if not isinstance(understanding.get(key), str) or not understanding[key].strip():
            errors.append(f"understanding.{key} 必须是非空字符串")
    event_semantics = understanding.get("event_semantics")
    if not isinstance(event_semantics, dict):
        errors.append("understanding.event_semantics 必须是 事件ID→业务含义 的对象")
        event_semantics = {}
    for step in steps:
        event_id = step.get("event")
        meaning = event_semantics.get(event_id)
        if not isinstance(meaning, str) or not meaning.strip():
            errors.append(f"understanding.event_semantics 缺少步骤事件 {event_id!r} 的业务含义")
    for key in ("facts", "inferences", "assumptions", "data_quality", "limits"):
        value = understanding.get(key)
        if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
            errors.append(f"understanding.{key} 必须是字符串列表")
    if errors:
        raise PipelineError("draft 对项目的理解不完整：\n- " + "\n- ".join(errors))


def check_draft_document(
    draft: dict[str, Any],
    draft_path: str | Path,
    input_path: str | Path,
    projects_dir: str | Path,
) -> dict[str, Any]:
    if draft.get("schema_version") != SCHEMA_VERSION:
        raise PipelineError(f"draft.schema_version 必须为 {SCHEMA_VERSION}")
    if draft.get("status") != "draft":
        raise PipelineError("只有 status: draft 的文件可以作为 draft 提交确认")
    input_info = draft.get("input")
    actual_input_hash = file_sha256(input_path)
    if not isinstance(input_info, dict) or input_info.get("sha256") != actual_input_hash:
        raise PipelineError("draft 绑定的输入哈希与当前输入不一致；请重新测绘并生成 draft")
    understanding = draft.get("understanding")
    if not isinstance(understanding, dict):
        raise PipelineError("draft.understanding 必须是对象")

    project_choice = draft.get("project")
    if not isinstance(project_choice, dict):
        raise PipelineError("draft.project 必须是对象")
    mode = project_choice.get("mode")
    name = project_choice.get("name")
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        raise PipelineError("draft.project.name 不合法")
    directory = Path(projects_dir)
    target_path = directory / f"{name}.yaml"

    if mode == "reuse":
        if not target_path.exists():
            raise PipelineError(f"draft 声称复用项目 {name!r}，但约定文件不存在：{target_path}")
        project = load_yaml(target_path)
        if project.get("name") != name:
            raise PipelineError(f"项目约定文件名与内部 name 不一致：{target_path}")
    elif mode == "new":
        proposed = project_choice.get("proposed_convention")
        if not isinstance(proposed, dict):
            raise PipelineError("新项目 draft 必须包含 project.proposed_convention")
        project = deepcopy(proposed)
        validate_project(project)
        if project.get("name") != name:
            raise PipelineError("project.name 必须与 proposed_convention.name 一致")
        if target_path.exists():
            existing = load_yaml(target_path)
            if existing != project:
                raise PipelineError(
                    f"项目 {name!r} 已存在且内容不同；不得覆盖旧约定，请使用版本化的新名称"
                )
    else:
        raise PipelineError("draft.project.mode 只能是 reuse 或 new")

    analysis = _parse_analysis(draft.get("analysis"), project)
    validate_understanding(understanding, analysis["steps"])

    sheet = project["source"].get("sheet")
    frame = read_table(input_path, sheet=sheet)
    issues = validate_project_against_frame(project, frame)
    if issues:
        raise PipelineError("当前输入与 draft 的项目约定不兼容：\n- " + "\n- ".join(issues))
    return {
        "project": project,
        "project_path": target_path,
        "analysis": analysis,
        "project_mode": mode,
        "project_exists": target_path.exists(),
        "input_sha256": actual_input_hash,
        "draft_sha256": file_sha256(draft_path),
    }


def render_draft_summary(draft: dict[str, Any], checked: dict[str, Any]) -> str:
    understanding = draft["understanding"]
    analysis = checked["analysis"]
    project = checked["project"]
    window = analysis["analysis_window"]
    entity_label = project["entities"][analysis["entity"]]["label"]
    events = project["events"]
    steps_text = " → ".join(
        (
            step["label"]
            if step["label"] == events[step["event"]]["label"]
            else f"{step['label']}（{events[step['event']]['label']}）"
        )
        for step in analysis["steps"]
    )
    dimensions = "、".join(
        project["dimensions"][dimension]["label"] for dimension in analysis["breakdowns"]
    ) or "不分群"
    if checked["project_mode"] == "new":
        project_text = f"新建 `{project['name']}`"
    else:
        project_text = f"复用 `{project['name']}`"
    lines = [
        "# Draft plan 待确认摘要",
        "",
        f"- 项目约定：{project_text}",
        f"- 标题：{analysis['title']}",
        f"- 目标问题：{analysis['question']}",
        f"- 实体：{entity_label}（`{project['entities'][analysis['entity']]['column']}`）",
        f"- 漏斗：{steps_text}",
        f"- 入组窗口：[{window['start']}, {window['entry_end']})",
        f"- 观察截止：{window['observation_end']}（含）",
        f"- 转化窗口：{analysis['conversion_window_days']:g} 天，自首次符合条件的首步事件起算",
        f"- 队列：首次进入；仅纳入转化窗口已完整结束的实体",
        f"- 分群：{dimensions}；分群最小入组人数 {analysis['min_group_denominator']}",
        f"- 流失后去向：{'请求分析' if analysis['post_dropoff_path'] else '不分析'}",
        "",
        "## 我对项目的理解",
        "",
        understanding["summary"],
        "",
        f"**业务背景**：{understanding['business_context']}",
        "",
        f"**实体含义**：{understanding['entity']}",
        "",
        f"**时间语义**：{understanding['time_semantics']}",
        "",
        "**事件含义**",
        "",
    ]
    for event_id, meaning in understanding["event_semantics"].items():
        label = events.get(event_id, {}).get("label", "未在项目约定中声明")
        lines.append(f"- `{event_id}`（{label}）：{meaning}")
    for title, key in (
        ("观察到的事实", "facts"),
        ("模型推断", "inferences"),
        ("仍需业务确认的假设", "assumptions"),
        ("数据质量观察", "data_quality"),
        ("当前数据边界", "limits"),
    ):
        lines.extend(["", f"**{title}**", ""])
        if understanding[key]:
            lines.extend(f"- {item}" for item in understanding[key])
        else:
            lines.append("- 无")
    lines.extend(
        [
            "",
            "## 项目约定能力",
            "",
            f"- 事件流覆盖：`{project['source']['stream_coverage']}`",
            "- `funnel_only` 只表示无法判断流失后去向，不阻塞主体漏斗；"
            "`full_stream` 且没有后续记录时，也只能表述为“未记录到后续事件”。",
            "",
            "确认后，`confirm-plan` 才会把以上理解和可执行字段固化为正式计划，并物化新项目约定。",
            "",
        ]
    )
    return "\n".join(lines)


def formal_plan_from_checked(
    draft: dict[str, Any],
    checked: dict[str, Any],
    project_sha256: str,
) -> dict[str, Any]:
    analysis = checked["analysis"]
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "confirmed",
        "title": analysis["title"],
        "question": analysis["question"],
        "entity": analysis["entity"],
        "steps": deepcopy(analysis["steps"]),
        "analysis_window": deepcopy(analysis["analysis_window"]),
        "conversion_window_days": analysis["conversion_window_days"],
        "breakdowns": deepcopy(analysis["breakdowns"]),
        "min_group_denominator": analysis["min_group_denominator"],
        "post_dropoff_path": analysis["post_dropoff_path"],
        "project": {"name": checked["project"]["name"], "sha256": project_sha256},
        "input": {"sha256": checked["input_sha256"]},
        "understanding": deepcopy(draft["understanding"]),
    }


def validate_formal_plan(plan: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise PipelineError(f"正式计划 schema_version 必须为 {SCHEMA_VERSION}")
    if plan.get("status") != "confirmed":
        raise PipelineError("run 只接受 status: confirmed 的正式计划")
    normalized = _parse_analysis(plan, project)
    validate_understanding(plan.get("understanding"), normalized["steps"])
    project_ref = plan.get("project")
    if not isinstance(project_ref, dict) or project_ref.get("name") != project["name"]:
        raise PipelineError("正式计划引用的项目名称与项目约定不一致")
    if not isinstance(project_ref.get("sha256"), str) or len(project_ref["sha256"]) != 64:
        raise PipelineError("正式计划缺少有效的项目约定哈希")
    input_ref = plan.get("input")
    if not isinstance(input_ref, dict) or not isinstance(input_ref.get("sha256"), str):
        raise PipelineError("正式计划缺少输入哈希")
    return normalized


def verify_confirmation(
    plan_path: str | Path,
    plan: dict[str, Any],
    confirmation_path: str | Path,
    input_path: str | Path,
    projects_dir: str | Path,
) -> dict[str, Any]:
    confirmation = load_yaml(confirmation_path) if Path(confirmation_path).suffix.lower() in {".yaml", ".yml"} else None
    if confirmation is None:
        try:
            confirmation = json.loads(Path(confirmation_path).read_text(encoding="utf-8"))
        except Exception as exc:
            raise PipelineError(f"无法读取确认封签：{confirmation_path}：{exc}") from exc
    if not isinstance(confirmation, dict):
        raise PipelineError("确认封签格式无效")
    if confirmation.get("schema_version") != SCHEMA_VERSION:
        raise PipelineError("确认封签 schema_version 不匹配")
    if confirmation.get("boundary") != "Only confirm-plan may create this formal plan; run verifies all hashes.":
        raise PipelineError("确认封签缺少有效的硬隔离边界声明")
    if confirmation.get("plan_sha256") != file_sha256(plan_path):
        raise PipelineError("正式计划在确认后被改动（plan 哈希不匹配）")
    if plan.get("input", {}).get("sha256") != file_sha256(input_path):
        raise PipelineError("输入文件在确认后被改动，或不是 draft 绑定的同一文件")
    if confirmation.get("input_sha256") != file_sha256(input_path):
        raise PipelineError("确认封签与当前输入不一致")
    project_name = plan.get("project", {}).get("name")
    if not isinstance(project_name, str) or not SLUG_RE.fullmatch(project_name):
        raise PipelineError("正式计划中的项目名称不合法")
    project_path = Path(projects_dir) / f"{project_name}.yaml"
    if not project_path.exists():
        raise PipelineError(f"正式计划引用的项目约定不存在：{project_path}")
    project_hash = file_sha256(project_path)
    if plan.get("project", {}).get("sha256") != project_hash:
        raise PipelineError("项目约定在计划确认后被改动（项目约定哈希不匹配）")
    if confirmation.get("project_sha256") != project_hash:
        raise PipelineError("确认封签与当前项目约定不一致")
    project = load_yaml(project_path)
    validate_project(project)
    if project["name"] != project_name:
        raise PipelineError("项目约定内部名称与文件名不一致")
    return {
        "confirmation": confirmation,
        "project": project,
        "project_path": project_path,
        "project_sha256": project_hash,
    }


def read_events_for_project(
    input_path: str | Path,
    project: dict[str, Any],
    sheet_override: str | int | None = None,
) -> pd.DataFrame:
    sheet = sheet_override if sheet_override is not None else project["source"].get("sheet")
    frame = read_table(input_path, sheet=sheet)
    issues = validate_project_against_frame(project, frame)
    if issues:
        raise PipelineError("输入数据不满足项目约定：\n- " + "\n- ".join(issues))
    return frame


def stable_unique(values: Iterable[Any]) -> list[Any]:
    seen: set[Any] = set()
    result: list[Any] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def warning_list(items: Iterable[str]) -> list[str]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return list(items)

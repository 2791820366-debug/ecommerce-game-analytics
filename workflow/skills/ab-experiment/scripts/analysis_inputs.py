"""Project/plan contracts, data profiling, and unit-level data preparation."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml


class PipelineError(RuntimeError):
    """An actionable validation or data-contract failure."""


RESERVED_METRIC_IDS = {"unit_id", "arm_id"}
METRIC_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
PROPORTION = "proportion"


def load_yaml(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        raise PipelineError(f"配置文件不存在：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PipelineError(f"YAML 无法解析：{path}\n{exc}") from exc
    if not isinstance(data, dict):
        raise PipelineError(f"配置文件顶层必须是映射：{path}")
    return data


def canonical_scalar(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (np.integer, int)) and not isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (np.floating, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        if number.is_integer():
            return str(int(number))
        return format(number, ".15g")
    return str(value).strip()


def canonical_keys(mapping: dict[Any, Any] | None) -> dict[str, Any]:
    if not isinstance(mapping, dict):
        return {}
    result: dict[str, Any] = {}
    for key, value in mapping.items():
        canonical = canonical_scalar(key)
        if canonical is None:
            continue
        result[canonical] = value
    return result


def json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        value = float(value)
        return value if math.isfinite(value) else None
    if isinstance(value, pd.Timestamp):
        return value.isoformat(sep=" ")
    if value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path: str | Path, payload: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(json_safe(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_table(path: str | Path, sheet: str | int | None = None) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        raise PipelineError(f"数据文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        errors: list[str] = []
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return pd.read_csv(path, encoding=encoding)
            except UnicodeDecodeError as exc:
                errors.append(f"{encoding}: {exc}")
            except pd.errors.ParserError as exc:
                raise PipelineError(f"CSV 结构无法解析：{path}\n{exc}") from exc
        raise PipelineError(
            f"CSV 编码无法识别（已尝试 UTF-8 与 GB18030）：{path}\n"
            + "\n".join(errors)
        )
    if suffix == ".xlsx":
        try:
            return pd.read_excel(path, sheet_name=sheet or 0)
        except Exception as exc:
            raise PipelineError(f"Excel 文件无法读取：{path}\n{exc}") from exc
    raise PipelineError(
        f"首版仅支持 .csv 与 .xlsx，当前文件为 {suffix or '未知格式'}：{path}"
    )


def _safe_samples(series: pd.Series, limit: int = 5) -> list[Any]:
    values: list[Any] = []
    seen: set[str] = set()
    for value in series.dropna().tolist():
        normalized = canonical_scalar(value)
        if normalized is None or normalized in seen:
            continue
        seen.add(normalized)
        values.append(value.item() if hasattr(value, "item") else value)
        if len(values) >= limit:
            break
    return values


def profile_table(
    frame: pd.DataFrame,
    project: dict[str, Any] | None = None,
    *,
    input_path: str | Path | None = None,
) -> dict[str, Any]:
    columns: list[dict[str, Any]] = []
    for name in frame.columns:
        series = frame[name]
        columns.append(
            {
                "name": str(name),
                "pandas_dtype": str(series.dtype),
                "non_missing": int(series.notna().sum()),
                "missing": int(series.isna().sum()),
                "unique": int(series.nunique(dropna=True)),
                "samples": _safe_samples(series),
            }
        )

    profile: dict[str, Any] = {
        "schema_version": "1.0",
        "input": {
            "path": str(Path(input_path).resolve()) if input_path else None,
            "rows": int(len(frame)),
            "columns_count": int(len(frame.columns)),
        },
        "columns": columns,
        "candidate_roles": {
            "unit_columns": [
                name
                for name in frame.columns
                if re.search(r"(^|_)(user|uid|account|customer|member)(_?id)?$", str(name), re.I)
            ],
            "low_cardinality_columns": [
                name
                for name in frame.columns
                if 1 < frame[name].nunique(dropna=True) <= 20
            ],
            "numeric_columns": [
                str(name)
                for name in frame.select_dtypes(include=[np.number]).columns
            ],
        },
        "issues": [],
        "ready_for_plan": False,
    }

    if project is None:
        profile["note"] = (
            "此文件只给出通用测绘结果。确认项目字段约定后，带 --project 重跑以检查分组和指标。"
        )
        return profile

    validate_project(project)
    source = project["source"]
    issues = profile["issues"]
    missing_columns = [col for col in _required_source_columns(project) if col not in frame.columns]
    if missing_columns:
        issues.append(
            {
                "severity": "error",
                "code": "missing_columns",
                "message": "项目约定中的字段不存在：" + "、".join(missing_columns),
            }
        )
        return profile

    unit_col = source["unit_column"]
    arm_col = source["arm_column"]
    units = frame[unit_col].map(canonical_scalar)
    arms = frame[arm_col].map(canonical_scalar)
    if units.isna().any():
        issues.append(
            {
                "severity": "error",
                "code": "missing_unit",
                "message": f"{unit_col} 有 {int(units.isna().sum())} 行为空。",
            }
        )
    if arms.isna().any():
        issues.append(
            {
                "severity": "error",
                "code": "missing_arm",
                "message": f"{arm_col} 有 {int(arms.isna().sum())} 行为空。",
            }
        )

    allowed_arms = [arm["id"] for arm in _project_arms(project)]
    unexpected = sorted(set(arms.dropna()) - set(allowed_arms))
    if unexpected:
        issues.append(
            {
                "severity": "error",
                "code": "unexpected_arms",
                "message": "数据包含项目约定之外的组别：" + "、".join(unexpected),
            }
        )
    missing_arms = sorted(set(allowed_arms) - set(arms.dropna()))
    if missing_arms:
        issues.append(
            {
                "severity": "error",
                "code": "missing_arms",
                "message": "数据缺少项目约定中的组别：" + "、".join(missing_arms),
            }
        )

    if source.get("arm_label_column") and source["arm_label_column"] in frame.columns:
        source_labels = frame[source["arm_label_column"]].map(canonical_scalar)
        label_frame = pd.DataFrame({"arm": arms, "label": source_labels}).dropna(
            subset=["arm"]
        )
        missing_labels = int(label_frame["label"].isna().sum())
        if missing_labels:
            issues.append(
                {
                    "severity": "error",
                    "code": "missing_arm_labels",
                    "message": (
                        f"{source['arm_label_column']} 有 {missing_labels} 行为空，"
                        "无法核对组别名称。"
                    ),
                }
            )
        label_counts = label_frame.dropna(subset=["label"]).groupby("arm")["label"].nunique()
        inconsistent_arms = label_counts[label_counts > 1]
        if not inconsistent_arms.empty:
            issues.append(
                {
                    "severity": "error",
                    "code": "arm_label_inconsistent",
                    "message": (
                        "以下组别对应多个来源标签："
                        + "、".join(inconsistent_arms.index.tolist())
                    ),
                }
            )

    temp = pd.DataFrame({"unit": units, "arm": arms}).dropna()
    if not temp.empty:
        multi = temp.groupby("unit")["arm"].nunique()
        multi_count = int((multi > 1).sum())
        if multi_count:
            issues.append(
                {
                    "severity": "error",
                    "code": "users_in_multiple_arms",
                    "message": f"{multi_count} 个用户在多个实验组中出现，不能直接聚合。",
                }
            )

    arm_summaries: list[dict[str, Any]] = []
    for arm in _project_arms(project):
        rows_mask = arms == arm["id"]
        arm_summaries.append(
            {
                "id": arm["id"],
                "label": arm["label"],
                "role": arm["role"],
                "event_rows": int(rows_mask.sum()),
                "unique_units": int(units[rows_mask].nunique(dropna=True)),
            }
        )
    profile["project"] = project.get("name")
    profile["source_kind"] = source["kind"]
    profile["arms"] = arm_summaries

    if source.get("time_column") and source["time_column"] in frame.columns:
        parsed = pd.to_datetime(frame[source["time_column"]], errors="coerce")
        invalid = int(parsed.isna().sum())
        if invalid:
            issues.append(
                {
                    "severity": "error",
                    "code": "invalid_timestamps",
                    "message": f"{source['time_column']} 有 {invalid} 行无法解析。",
                }
            )
        if parsed.notna().any():
            profile["time"] = {
                "column": source["time_column"],
                "min": parsed.min(),
                "max": parsed.max(),
                "invalid_rows": invalid,
            }

    if source.get("event_column") and source["event_column"] in frame.columns:
        events = frame[source["event_column"]].map(canonical_scalar)
        event_rows = (
            events.value_counts(dropna=False).rename_axis("event").reset_index(name="rows")
        )
        profile["events"] = json_safe(event_rows.to_dict(orient="records"))
        if events.isna().any():
            issues.append(
                {
                    "severity": "error",
                    "code": "missing_event",
                    "message": f"{source['event_column']} 有 {int(events.isna().sum())} 行为空。",
                }
            )

    profile["metrics"] = [
        {
            "id": metric_id,
            "display_name": metric["display_name"],
            "type": metric["type"],
        }
        for metric_id, metric in project["metrics"].items()
    ]
    profile["ready_for_plan"] = not any(issue["severity"] == "error" for issue in issues)
    return json_safe(profile)


def _required_source_columns(project: dict[str, Any]) -> list[str]:
    source = project["source"]
    required = [source["unit_column"], source["arm_column"]]
    if source.get("kind") == "event_detail":
        required.append(source.get("event_column"))
        if source.get("arm_label_column"):
            required.append(source["arm_label_column"])
    for metric in project["metrics"].values():
        if metric["type"] == "binary_event":
            required.append(metric["event_column"])
        elif metric["type"] == "sum_event":
            required.extend([metric["event_column"], metric["value_column"]])
        elif metric["type"] == "unit_field":
            required.append(metric["column"])
    return list(dict.fromkeys(col for col in required if col))


def match_project_conventions(
    frame: pd.DataFrame,
    projects_dir: str | Path,
    *,
    input_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compare an input table with every project convention in a directory.

    Matching is deterministic and conservative: a convention is compatible only
    when the declared required columns, arms, labels, units, and timestamps pass
    the same profile checks used before planning. Compatibility does not choose
    among multiple matching conventions.
    """

    directory = Path(projects_dir)
    if not directory.is_dir():
        raise PipelineError(f"项目约定目录不存在：{directory}")

    convention_paths = sorted(
        [*directory.glob("*.yaml"), *directory.glob("*.yml")],
        key=lambda path: path.name.lower(),
    )
    matches: list[dict[str, Any]] = []
    for path in convention_paths:
        try:
            project = load_yaml(path)
            validate_project(project)
            profile = profile_table(frame, project, input_path=input_path)
            matches.append(
                {
                    "file": str(path.resolve()),
                    "name": project.get("name") or path.stem,
                    "compatible": bool(profile["ready_for_plan"]),
                    "issues": profile.get("issues", []),
                    "source_kind": project["source"]["kind"],
                    "required_columns": _required_source_columns(project),
                    "metric_ids": list(project["metrics"]),
                    "arm_ids": [arm["id"] for arm in _project_arms(project)],
                }
            )
        except PipelineError as exc:
            matches.append(
                {
                    "file": str(path.resolve()),
                    "name": path.stem,
                    "compatible": False,
                    "issues": [
                        {
                            "severity": "error",
                            "code": "invalid_project_convention",
                            "message": str(exc),
                        }
                    ],
                    "source_kind": None,
                    "required_columns": [],
                    "metric_ids": [],
                    "arm_ids": [],
                }
            )

    compatible = [item["name"] for item in matches if item["compatible"]]
    if len(compatible) == 1:
        decision = "reuse"
        guidance = "恰好一个已有项目约定通过全部匹配检查；向用户确认业务语义后可复用。"
    elif len(compatible) > 1:
        decision = "ambiguous"
        guidance = "多个已有项目约定同时兼容；不得静默选择，请让用户确认或建立更具体的项目约定。"
    else:
        decision = "new_project"
        guidance = "没有已有约定通过匹配；先测绘输入并与用户确认字段语义，再新增项目约定。"

    return json_safe(
        {
            "schema_version": "1.0",
            "input": {
                "path": str(Path(input_path).resolve()) if input_path else None,
                "rows": int(len(frame)),
                "columns": [str(column) for column in frame.columns],
            },
            "projects_dir": str(directory.resolve()),
            "profiles_scanned": len(convention_paths),
            "decision": decision,
            "compatible_profiles": compatible,
            "guidance": guidance,
            "matches": matches,
        }
    )


def _project_arms(project: dict[str, Any]) -> list[dict[str, str]]:
    arms = project["arms"]
    result = [
        {
            "id": canonical_scalar(arms["control"]["id"]),
            "label": str(arms["control"].get("label", arms["control"]["id"])),
            "role": "control",
        }
    ]
    for item in arms["treatments"]:
        result.append(
            {
                "id": canonical_scalar(item["id"]),
                "label": str(item.get("label", item["id"])),
                "role": "treatment",
            }
        )
    return result


def validate_project(project: dict[str, Any]) -> None:
    errors: list[str] = []
    source = project.get("source")
    if not isinstance(source, dict):
        errors.append("缺少 source 配置")
    else:
        kind = source.get("kind")
        if kind not in {"event_detail", "unit_summary"}:
            errors.append("source.kind 必须是 event_detail 或 unit_summary")
        for key in ("unit_column", "arm_column"):
            if not source.get(key):
                errors.append(f"source.{key} 不能为空")
        if kind == "event_detail" and not source.get("event_column"):
            errors.append("事件明细必须配置 source.event_column")

    arms = project.get("arms")
    arm_ids: list[str] = []
    if not isinstance(arms, dict):
        errors.append("缺少 arms 配置")
    else:
        control = arms.get("control")
        treatments = arms.get("treatments")
        if not isinstance(control, dict) or control.get("id") is None:
            errors.append("arms.control 必须包含 id")
        else:
            arm_ids.append(canonical_scalar(control.get("id")) or "")
        if not isinstance(treatments, list) or not treatments:
            errors.append("arms.treatments 至少需要一个实验组")
        else:
            for index, item in enumerate(treatments):
                if not isinstance(item, dict) or item.get("id") is None:
                    errors.append(f"arms.treatments[{index}] 必须包含 id")
                else:
                    arm_ids.append(canonical_scalar(item.get("id")) or "")
        if len(arm_ids) != len(set(arm_ids)):
            errors.append("arms 中存在重复组别 ID")

    metrics = project.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        errors.append("metrics 至少需要定义一个项目指标")
    else:
        for metric_id, metric in metrics.items():
            if not METRIC_ID_PATTERN.match(str(metric_id)) or metric_id in RESERVED_METRIC_IDS:
                errors.append(f"指标 ID 不合法或使用了保留名：{metric_id}")
            if not isinstance(metric, dict):
                errors.append(f"指标 {metric_id} 必须是映射")
                continue
            if not metric.get("display_name"):
                errors.append(f"指标 {metric_id} 缺少 display_name")
            metric_type = metric.get("type")
            if metric_type not in {"binary_event", "sum_event", "unit_field"}:
                errors.append(f"指标 {metric_id} 的 type 不受支持：{metric_type}")
            if metric_type == "binary_event":
                for key in ("event_column", "event_value"):
                    if metric.get(key) is None:
                        errors.append(f"指标 {metric_id} 缺少 {key}")
                if metric.get("denominator", "all_units") != "all_units":
                    errors.append(f"指标 {metric_id} 的分母首版只支持 all_units")
            if metric_type == "sum_event":
                for key in ("event_column", "event_value", "value_column"):
                    if metric.get(key) is None:
                        errors.append(f"指标 {metric_id} 缺少 {key}")
                if metric.get("denominator", "all_units") != "all_units":
                    errors.append(f"指标 {metric_id} 的分母首版只支持 all_units")
            if metric_type == "unit_field":
                if not metric.get("column"):
                    errors.append(f"指标 {metric_id} 缺少 column")
                if source and source.get("kind") != "unit_summary":
                    errors.append(
                        f"指标 {metric_id} 使用 unit_field，但 source.kind 不是 unit_summary"
                    )
    if errors:
        raise PipelineError("项目数据约定无效：\n- " + "\n- ".join(errors))


def compile_spec(project: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    validate_project(project)
    errors: list[str] = []

    if plan.get("status") != "confirmed":
        errors.append(
            "分析计划尚未完成人工确认：plan.status 必须为 confirmed；"
            "draft-plan 生成的草稿不是可执行计划"
        )

    required_text = ("experiment_id", "title", "question", "primary_metric")
    for key in required_text:
        if not isinstance(plan.get(key), str) or not plan[key].strip():
            errors.append(f"plan.{key} 必须是非空字符串")

    window = plan.get("window")
    if not isinstance(window, dict) or window.get("mode") != "full_file":
        errors.append("首版只支持 plan.window.mode: full_file")

    project_arms = _project_arms(project)
    project_arm_ids = [arm["id"] for arm in project_arms]
    control = canonical_scalar(plan.get("control"))
    treatments_raw = plan.get("treatments")
    treatments = (
        [canonical_scalar(item) for item in treatments_raw]
        if isinstance(treatments_raw, list)
        else []
    )
    if control != project_arms[0]["id"]:
        errors.append(
            f"plan.control={control!r} 与项目约定对照组 {project_arms[0]['id']!r} 不一致"
        )
    if not treatments or any(item is None for item in treatments):
        errors.append("plan.treatments 必须是非空组别列表")
    elif len(treatments) != len(set(treatments)):
        errors.append("plan.treatments 存在重复组别")
    elif set(treatments) != set(project_arm_ids[1:]):
        errors.append(
            "plan.treatments 必须与项目约定的实验组集合一致；"
            f"期望 {project_arm_ids[1:]}，实际 {treatments}"
        )

    ratio = canonical_keys(plan.get("allocation_ratio"))
    expected_keys = [control] + treatments
    if set(ratio) != set(item for item in expected_keys if item is not None):
        errors.append(
            "plan.allocation_ratio 必须为每个实验组明确给出正数计划比例；"
            f"期望键 {expected_keys}，实际 {list(ratio)}"
        )
    else:
        for arm_id, value in ratio.items():
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                errors.append(f"allocation_ratio[{arm_id}] 不是数字")
                continue
            if not math.isfinite(numeric) or numeric <= 0:
                errors.append(f"allocation_ratio[{arm_id}] 必须大于 0")

    metrics = project["metrics"]
    primary = plan.get("primary_metric")
    if primary not in metrics:
        errors.append(f"主指标 {primary!r} 未在项目数据约定中定义")
    guardrails_raw = plan.get("guardrails", [])
    guardrails = guardrails_raw if isinstance(guardrails_raw, list) else []
    if not isinstance(guardrails_raw, list):
        errors.append("plan.guardrails 必须是列表，可为空")
    for metric_id in guardrails:
        if metric_id not in metrics:
            errors.append(f"护栏指标 {metric_id!r} 未在项目数据约定中定义")
    if primary in guardrails:
        errors.append("主指标不能同时出现在 guardrails 中")
    if len(guardrails) != len(set(guardrails)):
        errors.append("plan.guardrails 存在重复指标")

    decision = plan.get("decision") or {}
    if not isinstance(decision, dict):
        errors.append("plan.decision 必须是映射")
        decision = {}
    threshold = decision.get("minimum_relative_lift")
    if threshold is not None:
        try:
            threshold_value = float(threshold)
        except (TypeError, ValueError):
            errors.append("decision.minimum_relative_lift 必须为空或非负数字")
        else:
            if not math.isfinite(threshold_value) or threshold_value < 0:
                errors.append("decision.minimum_relative_lift 必须为空或非负数字")

    if errors:
        raise PipelineError("分析计划未通过校验：\n- " + "\n- ".join(errors))

    normalized_plan = copy.deepcopy(plan)
    normalized_plan["control"] = control
    normalized_plan["treatments"] = treatments
    normalized_plan["allocation_ratio"] = {
        key: float(value) for key, value in ratio.items()
    }
    normalized_plan["guardrails"] = guardrails

    metric_specs: list[dict[str, Any]] = []
    for role, ids in (("primary", [primary]), ("guardrail", guardrails)):
        for metric_id in ids:
            metric = copy.deepcopy(metrics[metric_id])
            metric["id"] = metric_id
            metric["role"] = role
            metric.setdefault("denominator", "all_units")
            metric.setdefault("higher_is_better", True)
            metric.setdefault("value_unit", PROPORTION if metric["type"] == "binary_event" else "number")
            metric_specs.append(metric)

    return {
        "schema_version": "1.0",
        "experiment": {
            "id": plan["experiment_id"],
            "title": plan["title"],
            "question": plan["question"],
            "window": {"mode": "full_file"},
            "decision": {
                "minimum_relative_lift": threshold,
                "notes": decision.get("notes"),
            },
        },
        "project": {
            "name": project.get("name"),
            "source": copy.deepcopy(project["source"]),
            "metrics": copy.deepcopy(project["metrics"]),
        },
        "arms": [
            {
                "id": arm["id"],
                "label": arm["label"],
                "role": arm["role"],
                "ratio": float(ratio[arm["id"]]),
            }
            for arm in project_arms
        ],
        "metrics": metric_specs,
    }


def prepare_units(
    frame: pd.DataFrame,
    spec: dict[str, Any],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    source = spec["project"]["source"]
    kind = source["kind"]
    unit_col = source["unit_column"]
    arm_col = source["arm_column"]
    missing = [col for col in _required_source_columns(spec["project"]) if col not in frame.columns]
    if missing:
        raise PipelineError("数据缺少项目约定字段：" + "、".join(missing))

    work = pd.DataFrame(
        {
            "unit_id": frame[unit_col].map(canonical_scalar),
            "arm_id": frame[arm_col].map(canonical_scalar),
            "_source_row": np.arange(len(frame), dtype=np.int64),
        }
    )
    if work["unit_id"].isna().any():
        raise PipelineError(
            f"{unit_col} 有 {int(work['unit_id'].isna().sum())} 行为空，不能确定随机化单元。"
        )
    if work["arm_id"].isna().any():
        raise PipelineError(
            f"{arm_col} 有 {int(work['arm_id'].isna().sum())} 行为空，不能确定实验组。"
        )

    allowed = [arm["id"] for arm in spec["arms"]]
    unexpected = sorted(set(work["arm_id"]) - set(allowed))
    if unexpected:
        raise PipelineError("数据包含计划之外的组别：" + "、".join(unexpected))
    if set(work["arm_id"]) != set(allowed):
        absent = sorted(set(allowed) - set(work["arm_id"]))
        raise PipelineError("计划中的组别在数据中缺失：" + "、".join(absent))

    arm_per_unit = work.groupby("unit_id")["arm_id"].nunique()
    multi_arm_units = int((arm_per_unit > 1).sum())
    if multi_arm_units:
        raise PipelineError(
            f"{multi_arm_units} 个用户在多个实验组中出现；随机化单元不稳定，已停止聚合。"
        )

    if source.get("arm_label_column"):
        label_col = source["arm_label_column"]
        labels = frame[label_col].map(canonical_scalar)
        label_frame = pd.DataFrame({"arm_id": work["arm_id"], "label": labels})
        if label_frame["label"].isna().any():
            raise PipelineError(f"{label_col} 存在空值，无法核对组别名称。")
        label_counts = label_frame.groupby("arm_id")["label"].nunique()
        inconsistent = label_counts[label_counts > 1]
        if not inconsistent.empty:
            names = "、".join(inconsistent.index.tolist())
            raise PipelineError(f"以下组别对应多个名称，字段约定需要确认：{names}")
    else:
        labels = None

    time_info: dict[str, Any] | None = None
    if source.get("time_column"):
        time_col = source["time_column"]
        parsed_time = pd.to_datetime(frame[time_col], errors="coerce")
        invalid_time = int(parsed_time.isna().sum())
        if invalid_time:
            raise PipelineError(
                f"{time_col} 有 {invalid_time} 行不存在或无法解析；请先明确时间处理规则。"
            )
        time_info = {
            "column": time_col,
            "start": parsed_time.min(),
            "end": parsed_time.max(),
            "invalid_rows": 0,
        }

    if kind == "unit_summary":
        unit_table = work[["unit_id", "arm_id"]].copy()
        if len(unit_table) != unit_table["unit_id"].nunique():
            duplicate_count = len(unit_table) - unit_table["unit_id"].nunique()
            raise PipelineError(
                f"用户汇总数据仍有 {duplicate_count} 行重复用户；首版要求一行一个随机化单元。"
            )
        unit_index = pd.Index(unit_table["unit_id"])
    else:
        if source.get("event_column"):
            event_series = frame[source["event_column"]].map(canonical_scalar)
            if event_series.isna().any():
                raise PipelineError(
                    f"{source['event_column']} 有 {int(event_series.isna().sum())} 行为空，"
                    "无法可靠归属行为事件。"
                )
        unit_table = (
            work[["unit_id", "arm_id"]]
            .drop_duplicates(subset=["unit_id"])
            .sort_values("unit_id", kind="stable")
            .reset_index(drop=True)
        )
        unit_index = pd.Index(unit_table["unit_id"])

    metric_manifest: list[dict[str, Any]] = []
    for metric in spec["metrics"]:
        metric_id = metric["id"]
        metric_type = metric["type"]
        if metric_type == "binary_event":
            event_col = metric["event_column"]
            if event_col not in frame.columns:
                raise PipelineError(f"指标 {metric_id} 需要字段 {event_col}")
            events = frame[event_col].map(canonical_scalar)
            if events.isna().any():
                raise PipelineError(
                    f"指标 {metric_id} 的事件字段 {event_col} 有 "
                    f"{int(events.isna().sum())} 行为空，无法可靠判断事件是否发生。"
                )
            target = canonical_scalar(metric["event_value"])
            if target is None:
                raise PipelineError(f"指标 {metric_id} 的 event_value 无效")
            hit = events == target
            per_unit = hit.groupby(work["unit_id"]).max().reindex(unit_index, fill_value=False)
            series = per_unit.astype("int8").reset_index(drop=True)
        elif metric_type == "sum_event":
            event_col = metric["event_column"]
            value_col = metric["value_column"]
            for col in (event_col, value_col):
                if col not in frame.columns:
                    raise PipelineError(f"指标 {metric_id} 需要字段 {col}")
            events = frame[event_col].map(canonical_scalar)
            if events.isna().any():
                raise PipelineError(
                    f"指标 {metric_id} 的事件字段 {event_col} 有 "
                    f"{int(events.isna().sum())} 行为空，无法可靠归属金额。"
                )
            hit = events == canonical_scalar(metric["event_value"])
            numeric = pd.to_numeric(frame[value_col], errors="coerce")
            invalid_values = hit & (~np.isfinite(numeric))
            if invalid_values.any():
                raise PipelineError(
                    f"指标 {metric_id} 在命中的 {int(invalid_values.sum())} 行上存在空值或非数字金额。"
                )
            contributions = numeric.where(hit, 0.0)
            per_unit = contributions.groupby(work["unit_id"]).sum().reindex(unit_index, fill_value=0.0)
            series = per_unit.astype(float).reset_index(drop=True)
        elif metric_type == "unit_field":
            column = metric["column"]
            if column not in frame.columns:
                raise PipelineError(f"指标 {metric_id} 需要字段 {column}")
            numeric = pd.to_numeric(frame[column], errors="coerce")
            if numeric.isna().any() or not np.isfinite(numeric).all():
                raise PipelineError(
                    f"用户汇总指标 {metric_id} 有 {int(numeric.isna().sum())} 个空值或非数字值；"
                    "首版不会静默填补。"
                )
            if metric.get("value_unit") == PROPORTION or metric.get("binary", False):
                if not numeric.isin([0, 1]).all():
                    raise PipelineError(
                        f"比例型汇总指标 {metric_id} 只能包含 0/1，发现其他取值。"
                    )
                series = numeric.astype("int8").reset_index(drop=True)
            else:
                series = numeric.astype(float).reset_index(drop=True)
        else:
            raise PipelineError(f"未知指标类型：{metric_type}")
        unit_table[metric_id] = series.to_numpy()
        metric_manifest.append(
            {
                "id": metric_id,
                "display_name": metric["display_name"],
                "type": metric_type,
                "unit": metric.get("value_unit"),
                "non_zero_units": int((series != 0).sum()),
                "total": float(series.sum()),
            }
        )

    arm_rows = work.groupby("arm_id").size().to_dict()
    arm_units = unit_table.groupby("arm_id").size().to_dict()
    arm_label_map: dict[str, str] = {}
    if labels is not None:
        for arm_id in allowed:
            matching = labels[work["arm_id"] == arm_id]
            arm_label_map[arm_id] = str(canonical_scalar(matching.iloc[0]))
    arm_manifest = []
    for arm in spec["arms"]:
        arm_manifest.append(
            {
                "id": arm["id"],
                "label": arm["label"],
                "role": arm["role"],
                "event_rows": int(arm_rows.get(arm["id"], 0)),
                "unique_units": int(arm_units.get(arm["id"], 0)),
                "source_label": arm_label_map.get(arm["id"]),
            }
        )
    manifest = {
        "schema_version": "1.0",
        "source_kind": kind,
        "source_rows": int(len(frame)),
        "unit_count": int(len(unit_table)),
        "arms": arm_manifest,
        "time": time_info,
        "metrics": metric_manifest,
        "checks": [
            {
                "code": "single_arm_per_unit",
                "status": "passed",
                "detail": "每个随机化单元只属于一个实验组",
            },
            {
                "code": "arm_values_match_plan",
                "status": "passed",
                "detail": "数据中的组别与计划完全一致",
            },
        ],
    }
    return unit_table, json_safe(manifest)


def draft_plan(project: dict[str, Any], experiment_id: str) -> dict[str, Any]:
    validate_project(project)
    arms = _project_arms(project)
    primary_metric_id = next(iter(project["metrics"]))
    primary_metric = project["metrics"][primary_metric_id]
    metric_name = primary_metric["display_name"]
    control_label = arms[0]["label"]
    treatment_labels = [arm["label"] for arm in arms[1:]]
    if len(treatment_labels) == 1:
        title = f"{metric_name}固定周期 A/B 期末分析"
        question = f"“{treatment_labels[0]}”相比“{control_label}”是否改变了{metric_name}？"
    else:
        quoted = "、".join(f"“{label}”" for label in treatment_labels)
        title = f"{metric_name}固定周期多组 A/B 期末分析"
        question = f"{quoted}分别相比“{control_label}”是否改变了{metric_name}？"
    return {
        "status": "draft",
        "experiment_id": experiment_id,
        "title": title,
        "question": question,
        "window": {"mode": "full_file"},
        "control": arms[0]["id"],
        "treatments": [arm["id"] for arm in arms[1:]],
        "allocation_ratio": {arm["id"]: 1 for arm in arms},
        "primary_metric": primary_metric_id,
        "guardrails": [],
        "decision": {
            "minimum_relative_lift": None,
            "notes": None,
        },
    }


def confirm_plan(project: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """Promote an explicitly selected draft into an executable plan without edits."""

    if draft.get("status") != "draft":
        raise PipelineError("只有 status: draft 的计划草稿可以进入 confirm-plan。")
    confirmed = copy.deepcopy(draft)
    confirmed["status"] = "confirmed"
    compile_spec(project, confirmed)
    return confirmed

"""Deterministic fixed-horizon A/B statistics and evidence construction."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from analysis_inputs import PipelineError, json_safe


ALPHA = 0.05
CONFIDENCE = 0.95
Z_95 = float(stats.norm.ppf(0.975))
SRM_FAIL_THRESHOLD = 0.001
SRM_WARN_THRESHOLD = 0.01


def _wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    if n <= 0:
        raise PipelineError("比例置信区间需要正样本量。")
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def _newcombe_difference_interval(
    success_control: int,
    n_control: int,
    success_treatment: int,
    n_treatment: int,
) -> tuple[float, float]:
    p_control = success_control / n_control
    p_treatment = success_treatment / n_treatment
    low_control, high_control = _wilson_interval(success_control, n_control)
    low_treatment, high_treatment = _wilson_interval(success_treatment, n_treatment)
    difference = p_treatment - p_control
    lower = difference - math.sqrt(
        (p_treatment - low_treatment) ** 2 + (high_control - p_control) ** 2
    )
    upper = difference + math.sqrt(
        (high_treatment - p_treatment) ** 2 + (p_control - low_control) ** 2
    )
    return max(-1.0, lower), min(1.0, upper)


def _two_proportion_test(
    success_control: int,
    n_control: int,
    success_treatment: int,
    n_treatment: int,
) -> tuple[float, float]:
    p_control = success_control / n_control
    p_treatment = success_treatment / n_treatment
    pooled = (success_control + success_treatment) / (n_control + n_treatment)
    standard_error = math.sqrt(
        pooled * (1 - pooled) * (1 / n_control + 1 / n_treatment)
    )
    if standard_error == 0:
        return 0.0, 1.0
    z_score = (p_treatment - p_control) / standard_error
    return float(z_score), float(2 * stats.norm.sf(abs(z_score)))


def _holm_adjust(p_values: list[float]) -> list[float]:
    count = len(p_values)
    order = sorted(range(count), key=lambda index: p_values[index])
    adjusted = [1.0] * count
    running_max = 0.0
    for rank, index in enumerate(order):
        candidate = min(1.0, (count - rank) * p_values[index])
        running_max = max(running_max, candidate)
        adjusted[index] = running_max
    return adjusted


def check_srm(unit_table: pd.DataFrame, arms: list[dict[str, Any]]) -> dict[str, Any]:
    observed = (
        unit_table.groupby("arm_id").size().reindex([arm["id"] for arm in arms], fill_value=0)
    )
    ratios = np.asarray([arm["ratio"] for arm in arms], dtype=float)
    probabilities = ratios / ratios.sum()
    total = int(observed.sum())
    expected = total * probabilities
    statistic, p_value = stats.chisquare(f_obs=observed.to_numpy(), f_exp=expected)
    if p_value < SRM_FAIL_THRESHOLD:
        status = "fail"
        label = "检测到失衡"
    elif p_value < SRM_WARN_THRESHOLD:
        status = "warn"
        label = "存在失衡风险"
    else:
        status = "pass"
        label = "未检测到失衡"

    groups = []
    for arm, obs, exp, probability in zip(arms, observed.tolist(), expected, probabilities):
        groups.append(
            {
                "arm_id": arm["id"],
                "label": arm["label"],
                "role": arm["role"],
                "observed_units": int(obs),
                "expected_units": float(exp),
                "planned_share": float(probability),
                "planned_ratio": float(arm["ratio"]),
                "deviation_from_expected": float((obs - exp) / exp) if exp else None,
            }
        )

    warnings: list[str] = []
    if bool(np.any(expected < 5)):
        warnings.append("至少一个组的 SRM 期望人数小于 5，卡方近似可能不稳定。")
    warnings.append("SRM 只比较随机化单元的期末分配；通过不等于曝光、埋点和随机化全链路已被验证。")

    return {
        "evidence_id": "srm",
        "method": "chi_square_goodness_of_fit",
        "unit": "随机化单元去重后的用户数",
        "status": status,
        "label": label,
        "statistic": float(statistic),
        "degrees_of_freedom": len(arms) - 1,
        "p_value": float(p_value),
        "warn_threshold": SRM_WARN_THRESHOLD,
        "fail_threshold": SRM_FAIL_THRESHOLD,
        "total_units": total,
        "groups": groups,
        "warnings": warnings,
    }


def _binary_control(series: pd.Series, arm: dict[str, Any]) -> dict[str, Any]:
    values = series.to_numpy(dtype=int)
    n = int(len(values))
    successes = int(values.sum())
    low, high = _wilson_interval(successes, n)
    return {
        "arm_id": arm["id"],
        "label": arm["label"],
        "evidence_id": f"{series.name}:control",
        "n": n,
        "successes": successes,
        "value": successes / n,
        "ci_low": low,
        "ci_high": high,
    }


def _binary_comparison(
    metric_id: str,
    control_series: pd.Series,
    treatment_series: pd.Series,
    control_arm: dict[str, Any],
    treatment_arm: dict[str, Any],
) -> dict[str, Any]:
    control_n = int(len(control_series))
    treatment_n = int(len(treatment_series))
    control_success = int(control_series.sum())
    treatment_success = int(treatment_series.sum())
    p_control = control_success / control_n
    p_treatment = treatment_success / treatment_n
    difference = p_treatment - p_control
    low, high = _newcombe_difference_interval(
        control_success, control_n, treatment_success, treatment_n
    )
    value_low, value_high = _wilson_interval(treatment_success, treatment_n)
    z_score, p_value = _two_proportion_test(
        control_success, control_n, treatment_success, treatment_n
    )
    return {
        "arm_id": treatment_arm["id"],
        "label": treatment_arm["label"],
        "evidence_id": f"{metric_id}:vs:{treatment_arm['id']}",
        "test_method": "two_proportion_z_test",
        "test_statistic_name": "z",
        "test_statistic": z_score,
        "degrees_of_freedom": None,
        "n": treatment_n,
        "successes": treatment_success,
        "value": p_treatment,
        "value_ci_low": value_low,
        "value_ci_high": value_high,
        "control_value": p_control,
        "absolute_difference": difference,
        "relative_lift": difference / p_control if p_control > 0 else None,
        "ci_low": low,
        "ci_high": high,
        "p_value_raw": p_value,
    }


def _continuous_control(series: pd.Series, arm: dict[str, Any]) -> dict[str, Any]:
    values = series.to_numpy(dtype=float)
    n = int(len(values))
    if n < 2:
        raise PipelineError(f"连续指标需要每组至少 2 个单元，组 {arm['id']} 只有 {n} 个。")
    mean = float(values.mean())
    standard_deviation = float(values.std(ddof=1))
    standard_error = standard_deviation / math.sqrt(n)
    critical = float(stats.t.ppf(1 - (1 - CONFIDENCE) / 2, n - 1))
    return {
        "arm_id": arm["id"],
        "label": arm["label"],
        "evidence_id": f"{series.name}:control",
        "n": n,
        "value": mean,
        "standard_deviation": standard_deviation,
        "ci_low": mean - critical * standard_error,
        "ci_high": mean + critical * standard_error,
    }


def _continuous_comparison(
    metric_id: str,
    control_series: pd.Series,
    treatment_series: pd.Series,
    control_arm: dict[str, Any],
    treatment_arm: dict[str, Any],
) -> dict[str, Any]:
    control_values = control_series.to_numpy(dtype=float)
    treatment_values = treatment_series.to_numpy(dtype=float)
    n_control = len(control_values)
    n_treatment = len(treatment_values)
    if min(n_control, n_treatment) < 2:
        raise PipelineError("连续指标两组均至少需要 2 个单元。")
    mean_control = float(control_values.mean())
    mean_treatment = float(treatment_values.mean())
    variance_control = float(control_values.var(ddof=1))
    variance_treatment = float(treatment_values.var(ddof=1))
    difference = mean_treatment - mean_control
    term_control = variance_control / n_control
    term_treatment = variance_treatment / n_treatment
    standard_error = math.sqrt(term_control + term_treatment)
    value_standard_error = math.sqrt(term_treatment)
    value_critical = float(stats.t.ppf(1 - (1 - CONFIDENCE) / 2, n_treatment - 1))
    value_low = mean_treatment - value_critical * value_standard_error
    value_high = mean_treatment + value_critical * value_standard_error
    if standard_error == 0:
        ci_low = ci_high = difference
        t_statistic = None
        degrees_freedom = None
        p_value = 1.0 if difference == 0 else 0.0
    else:
        numerator = (term_control + term_treatment) ** 2
        denominator = (
            term_control**2 / (n_control - 1) + term_treatment**2 / (n_treatment - 1)
        )
        degrees_freedom = numerator / denominator
        critical = float(stats.t.ppf(1 - (1 - CONFIDENCE) / 2, degrees_freedom))
        ci_low = difference - critical * standard_error
        ci_high = difference + critical * standard_error
        t_statistic = difference / standard_error
        p_value = float(2 * stats.t.sf(abs(t_statistic), degrees_freedom))
    return {
        "arm_id": treatment_arm["id"],
        "label": treatment_arm["label"],
        "evidence_id": f"{metric_id}:vs:{treatment_arm['id']}",
        "test_method": "welch_two_sample_t_test",
        "test_statistic_name": "t",
        "test_statistic": t_statistic,
        "degrees_of_freedom": degrees_freedom,
        "n": int(n_treatment),
        "value": mean_treatment,
        "value_ci_low": value_low,
        "value_ci_high": value_high,
        "control_value": mean_control,
        "absolute_difference": difference,
        "relative_lift": difference / abs(mean_control) if mean_control != 0 else None,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "p_value_raw": p_value,
    }


def analyze_units(
    unit_table: pd.DataFrame,
    spec: dict[str, Any],
    prep_manifest: dict[str, Any],
) -> dict[str, Any]:
    arms = spec["arms"]
    control_arm = next(arm for arm in arms if arm["role"] == "control")
    treatment_arms = [arm for arm in arms if arm["role"] == "treatment"]
    srm = check_srm(unit_table, arms)

    arm_masks = {arm["id"]: unit_table["arm_id"] == arm["id"] for arm in arms}
    metrics_output: list[dict[str, Any]] = []
    for metric in spec["metrics"]:
        metric_id = metric["id"]
        series = unit_table[metric_id].copy()
        series.name = metric_id
        is_binary = metric.get("value_unit") == "proportion" or metric["type"] == "binary_event"
        if series.isna().any():
            raise PipelineError(f"指标 {metric_id} 在用户级表中仍有缺失，不能进入统计计算。")
        if is_binary:
            if not series.isin([0, 1]).all():
                raise PipelineError(f"比例指标 {metric_id} 只能包含 0/1。")
            control = _binary_control(series[arm_masks[control_arm["id"]]], control_arm)
            comparisons = [
                _binary_comparison(
                    metric_id,
                    series[arm_masks[control_arm["id"]]],
                    series[arm_masks[arm["id"]]],
                    control_arm,
                    arm,
                )
                for arm in treatment_arms
            ]
            metric_kind = "binary"
        else:
            control = _continuous_control(series[arm_masks[control_arm["id"]]], control_arm)
            comparisons = [
                _continuous_comparison(
                    metric_id,
                    series[arm_masks[control_arm["id"]]],
                    series[arm_masks[arm["id"]]],
                    control_arm,
                    arm,
                )
                for arm in treatment_arms
            ]
            metric_kind = "continuous"

        adjusted = _holm_adjust([item["p_value_raw"] for item in comparisons])
        direction_sign = 1 if metric.get("higher_is_better", True) else -1
        for item, adjusted_p in zip(comparisons, adjusted):
            delta = item["absolute_difference"]
            item["p_value_adjusted"] = float(adjusted_p)
            item["significant"] = bool(adjusted_p < ALPHA)
            if delta > 0:
                item["direction"] = "increase"
            elif delta < 0:
                item["direction"] = "decrease"
            else:
                item["direction"] = "unchanged"
            item["favorable"] = bool(item["significant"] and delta * direction_sign > 0)
            item["unfavorable"] = bool(item["significant"] and delta * direction_sign < 0)
            item["direction_beneficial"] = bool(delta * direction_sign > 0)

        metrics_output.append(
            {
                "id": metric_id,
                "display_name": metric["display_name"],
                "description": metric.get("description"),
                "role": metric["role"],
                "metric_kind": metric_kind,
                "value_unit": metric.get("value_unit"),
                "higher_is_better": bool(metric.get("higher_is_better", True)),
                "control": control,
                "comparisons": comparisons,
                "multiple_comparison": {
                    "method": "holm",
                    "alpha": ALPHA,
                    "family_size": len(comparisons),
                },
            }
        )

    diagnostics: list[dict[str, Any]] = []
    if srm["status"] == "fail":
        diagnostics.append(
            {
                "code": "srm_fail",
                "severity": "high",
                "message": "期末样本比例与计划显著不符，应暂停据此给出扩量建议并检查随机化或数据链路。",
                "evidence_ids": ["srm"],
            }
        )
    elif srm["status"] == "warn":
        diagnostics.append(
            {
                "code": "srm_warn",
                "severity": "medium",
                "message": "期末样本比例存在失衡风险，应谨慎解释效果并复核分配过程。",
                "evidence_ids": ["srm"],
            }
        )
    if prep_manifest["source_kind"] == "event_detail":
        diagnostics.append(
            {
                "code": "event_rows_not_randomization_units",
                "severity": "info",
                "message": "事件明细按用户聚合；SRM 使用去重用户数，事件行数不参与样本比例检验。",
                "evidence_ids": ["source", "srm"],
            }
        )
    if not any(metric["role"] == "guardrail" for metric in spec["metrics"]):
        diagnostics.append(
            {
                "code": "no_guardrails",
                "severity": "info",
                "message": "本次未设置护栏指标；正向信号不能单独证明可以安全全量。",
                "evidence_ids": ["plan:guardrails"],
            }
        )
    if spec["experiment"]["decision"].get("minimum_relative_lift") is None:
        diagnostics.append(
            {
                "code": "no_minimum_lift",
                "severity": "info",
                "message": "未约定最小业务提升幅度；显著性不等于业务收益足以覆盖成本。",
                "evidence_ids": ["plan:decision"],
            }
        )

    return json_safe(
        {
            "schema_version": "1.0",
            "experiment": spec["experiment"],
            "source": {
                "kind": prep_manifest["source_kind"],
                "rows": prep_manifest["source_rows"],
                "units": prep_manifest["unit_count"],
                "arms": prep_manifest["arms"],
                "time": prep_manifest["time"],
            },
            "srm": srm,
            "metrics": metrics_output,
            "diagnostics": diagnostics,
            "method": {
                "confidence_level": CONFIDENCE,
                "alpha": ALPHA,
                "binary_effect": "实验组比例 - 对照组比例",
                "binary_ci": "Newcombe-Wilson 95% 区间（单个比较）",
                "binary_p_value": "合并比例的双侧 z 检验",
                "continuous_effect": "实验组均值 - 对照组均值",
                "continuous_ci": "Welch 均值差 95% 区间",
                "continuous_p_value": "Welch 双侧 t 检验",
                "multiplicity": "每个指标内，对所有实验组相对对照组的 p 值做 Holm 校正",
                "significance_rule": "Holm 校正后 p < 0.05",
            },
        }
    )

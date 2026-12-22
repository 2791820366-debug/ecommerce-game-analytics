"""Evidence-bound report claims, validators, SVG charts, and HTML rendering."""

from __future__ import annotations

import html
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from analysis_inputs import PipelineError


GOOD = "good"
WARN = "warn"
BAD = "bad"
NEUTRAL = "neutral"
VALID_TONES = {GOOD, WARN, BAD, NEUTRAL}


def pct(value: float, digits: int = 2, signed: bool = False) -> str:
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value * 100:.{digits}f}%"


def pp(value: float, digits: int = 2, signed: bool = True) -> str:
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value * 100:.{digits}f} 个百分点"


def format_p(value: float) -> str:
    if value < 0.0001:
        return "<0.0001"
    if value < 0.01:
        return f"{value:.4f}"
    return f"{value:.3f}"


def format_metric_value(value: float, metric: dict[str, Any]) -> str:
    if metric.get("value_unit") == "proportion":
        return pct(value)
    if metric.get("value_unit") == "currency":
        return f"¥{value:,.2f}"
    return f"{value:,.2f}"


def format_delta(value: float, metric: dict[str, Any]) -> str:
    if metric.get("value_unit") == "proportion":
        return pp(value)
    if metric.get("value_unit") == "currency":
        sign = "+" if value > 0 else ""
        return f"{sign}¥{value:,.2f}"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,.2f}"


def format_interval(comparison: dict[str, Any], metric: dict[str, Any]) -> str:
    if metric.get("value_unit") == "proportion":
        return f"[{comparison['ci_low'] * 100:.2f}, {comparison['ci_high'] * 100:.2f}] 个百分点"
    if metric.get("value_unit") == "currency":
        return f"[¥{comparison['ci_low']:,.2f}, ¥{comparison['ci_high']:,.2f}]"
    return f"[{comparison['ci_low']:,.2f}, {comparison['ci_high']:,.2f}]"


def format_value_interval(result: dict[str, Any], metric: dict[str, Any]) -> str:
    low = result["value_ci_low"] if "value_ci_low" in result else result["ci_low"]
    high = result["value_ci_high"] if "value_ci_high" in result else result["ci_high"]
    return f"{format_metric_value(low, metric)} — {format_metric_value(high, metric)}"


def format_test_statistic(comparison: dict[str, Any]) -> str:
    statistic = comparison.get("test_statistic")
    name = comparison.get("test_statistic_name")
    if statistic is None:
        return f"{name} 统计量不可计算"
    if name == "t":
        degrees_freedom = comparison.get("degrees_of_freedom")
        if isinstance(degrees_freedom, (int, float)) and math.isfinite(degrees_freedom):
            return f"t(df={degrees_freedom:,.1f}) = {statistic:,.3f}"
        return f"t = {statistic:,.3f}"
    return f"{name} = {statistic:,.3f}"


def _format_axis_tick(value: float, metric: dict[str, Any]) -> str:
    if metric.get("value_unit") == "proportion":
        return f"{value * 100:.1f}%"
    if metric.get("value_unit") == "currency":
        return f"¥{value:,.1f}"
    return f"{value:,.1f}"


def evidence_tokens(evidence: dict[str, Any]) -> set[str]:
    tokens = {"srm", "source", "plan:guardrails", "plan:decision"}
    for metric in evidence["metrics"]:
        tokens.add(metric["control"]["evidence_id"])
        for comparison in metric["comparisons"]:
            tokens.add(comparison["evidence_id"])
    for diagnostic in evidence.get("diagnostics", []):
        tokens.update(diagnostic.get("evidence_ids", []))
    return tokens


def _metric_overview(metric: dict[str, Any]) -> str:
    control = metric["control"]
    comparisons = metric["comparisons"]
    higher = metric["higher_is_better"]
    best = (max if higher else min)(comparisons, key=lambda item: item["value"])
    return (
        f"对照组的{metric['display_name']}为 {format_metric_value(control['value'], metric)}"
        f"（{control.get('successes', '—')}/{control['n']}）。"
        f"{len(comparisons)} 个实验组中，最高的是“{best['label']}”，"
        f"为 {format_metric_value(best['value'], metric)}"
        f"（{best.get('successes', '—')}/{best['n']}）。"
    )


def _comparison_claim(metric: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    direction_word = "提高" if item["absolute_difference"] > 0 else (
        "降低" if item["absolute_difference"] < 0 else "持平于"
    )
    delta = item["absolute_difference"]
    if direction_word == "持平于":
        effect_text = f"与对照组持平（{format_delta(delta, metric)}）"
    else:
        effect_text = f"较对照组{direction_word} {format_delta(abs(delta), metric).lstrip('+')}"
    if item["relative_lift"] is not None:
        relative_text = f"，相对变化 {pct(item['relative_lift'], signed=True)}"
    else:
        relative_text = ""
    if item["favorable"]:
        interpretation = "方向有利，且通过 Holm 校正后的显著性门槛。"
        tone = GOOD
    elif item["unfavorable"]:
        interpretation = "方向不利，且通过 Holm 校正后的显著性门槛。"
        tone = BAD
    else:
        interpretation = "校正后未达到显著性门槛；这不等于证明该组没有效果。"
        tone = NEUTRAL
    return {
        "id": f"claim_{metric['id']}_{item['arm_id']}",
        "title": item["label"],
        "text": (
            f"{item['label']}的{metric['display_name']}为 "
            f"{format_metric_value(item['value'], metric)}"
            f"（{item.get('successes', '—')}/{item['n']}），{effect_text}{relative_text}；"
            f"差值的单个比较 95% CI 为 {format_interval(item, metric)}，"
            f"检验统计量 {format_test_statistic(item)}，"
            f"原始 p = {format_p(item['p_value_raw'])}，"
            f"Holm 校正后 p = {format_p(item['p_value_adjusted'])}。{interpretation}"
        ),
        "evidence_refs": [item["evidence_id"]],
        "tone": tone,
    }


def _supported_labels(metric: dict[str, Any], key: str) -> list[str]:
    return [item["label"] for item in metric["comparisons"] if item.get(key)]


def derive_decision(evidence: dict[str, Any]) -> dict[str, str]:
    srm_status = evidence["srm"]["status"]
    primary = evidence["metrics"][0]
    favorable = _supported_labels(primary, "favorable")
    unfavorable = _supported_labels(primary, "unfavorable")
    if srm_status == "fail":
        return {
            "code": "pause",
            "label": "暂缓扩量判断",
            "headline": "期末样本比例失衡，当前结果不适合直接支持扩量决策。",
            "summary": "先核查分组、数据接入或用户去重链路，再决定是否重新分析；不要把指标高低直接归因于实验干预。",
            "tone": BAD,
        }
    if favorable:
        names = "、".join(f"“{name}”" for name in favorable)
        if srm_status == "warn":
            return {
                "code": "review_first",
                "label": "先复核，再小步验证",
                "headline": f"{names}出现正向统计信号，但期末分配存在失衡风险。",
                "summary": "先复核样本比例异常，再讨论是否扩大流量；当前结果不足以支持直接全量。",
                "tone": WARN,
            }
        return {
            "code": "conditional_advance",
            "label": "有条件推进",
            "headline": f"{names}的{primary['display_name']}提升具有统计证据，可以进入小步验证。",
            "summary": "建议先补齐护栏指标和最小业务提升门槛，再分阶段增加流量；当前结果不支持跳过这些条件直接全量。",
            "tone": GOOD,
        }
    if unfavorable:
        return {
            "code": "hold",
            "label": "暂缓推进",
            "headline": "至少一个实验组出现显著不利变化，当前不适合扩大流量。",
            "summary": "优先定位不利变化来源，并复核指标口径、样本比例和实验执行，再决定是否继续。",
            "tone": BAD,
        }
    return {
        "code": "insufficient_evidence",
        "label": "证据不足以推进",
        "headline": "当前期末数据未检出方向有利且通过多重比较校正的显著提升。",
        "summary": "这不等同于证明实验没有效果；应结合置信区间、样本量、业务门槛和护栏补齐后再决定是否继续实验。",
        "tone": WARN,
    }


def build_report(evidence: dict[str, Any]) -> dict[str, Any]:
    srm = evidence["srm"]
    source = evidence["source"]
    primary = evidence["metrics"][0]
    decision = derive_decision(evidence)
    srm_status_text = {
        "pass": "未检测到失衡",
        "warn": "存在失衡风险",
        "fail": "检测到失衡",
    }[srm["status"]]
    srm_tone = {"pass": GOOD, "warn": WARN, "fail": BAD}[srm["status"]]

    srm_text = (
        f"期末 SRM 使用 {srm['total_units']:,} 个去重随机化单元，按计划比例检验各组的期末人数，"
        f"结果为“{srm_status_text}”（χ² = {srm['statistic']:.3f}，df = {srm['degrees_of_freedom']}，"
        f"p = {format_p(srm['p_value'])}）。"
    )
    if srm["status"] == "pass":
        srm_text += "这说明期末累计人数与计划比例相容，但不能替代对曝光日志、埋点和随机化实现的全面验证。"
    elif srm["status"] == "warn":
        srm_text += "建议先复核样本分配过程，再解释各组效果。"
    else:
        srm_text += "该异常优先于效果解读，应暂停据此给出扩量建议。"

    claims: list[dict[str, Any]] = [
        {
            "id": "claim_srm",
            "title": "期末样本比例（SRM）",
            "text": srm_text,
            "evidence_refs": ["srm"],
            "tone": srm_tone,
        }
    ]
    if source["kind"] == "event_detail":
        row_range = (
            f"{min(arm['event_rows'] for arm in source['arms']):,}–"
            f"{max(arm['event_rows'] for arm in source['arms']):,}"
        )
        unit_values = [arm["unique_units"] for arm in source["arms"]]
        unit_text = (
            f"各为 {unit_values[0]:,} 个"
            if len(set(unit_values)) == 1
            else f"介于 {min(unit_values):,}–{max(unit_values):,} 个"
        )
        claims.append(
            {
                "id": "claim_grain",
                "title": "从事件明细还原随机化单元",
                "text": (
                    f"输入包含 {source['rows']:,} 条事件。各组事件行数为 {row_range}，"
                    f"但去重后的随机化用户数{unit_text}。SRM 使用后者，避免把行为频次差异误判为样本失衡。"
                ),
                "evidence_refs": ["source", "srm"],
                "tone": NEUTRAL,
            }
        )
    else:
        claims.append(
            {
                "id": "claim_grain",
                "title": "用户级汇总输入",
                "text": f"输入已是用户级汇总表，共 {source['rows']:,} 行、{source['units']:,} 个随机化单元。",
                "evidence_refs": ["source"],
                "tone": NEUTRAL,
            }
        )

    for metric in evidence["metrics"]:
        claims.append(
            {
                "id": f"claim_{metric['id']}_overview",
                "title": f"{metric['display_name']}总览",
                "text": _metric_overview(metric),
                "evidence_refs": [metric["control"]["evidence_id"]]
                + [item["evidence_id"] for item in metric["comparisons"]],
                "tone": NEUTRAL,
            }
        )
        for item in metric["comparisons"]:
            claims.append(_comparison_claim(metric, item))

    recommendations: list[dict[str, Any]] = []
    favorable = [item for item in primary["comparisons"] if item["favorable"]]
    unfavorable = [item for item in primary["comparisons"] if item["unfavorable"]]
    inconclusive = [
        item for item in primary["comparisons"] if not item["favorable"] and not item["unfavorable"]
    ]

    if srm["status"] == "fail":
        recommendations.append(
            {
                "id": "rec_srm_hold",
                "condition": "在样本比例异常解决之前",
                "action": "暂停扩量，先检查实验分组、用户去重和期末数据接入。",
                "reason": "SRM 异常可能意味着随机化或观察数据存在选择偏差，此时效应估计的可信度不足。",
                "evidence_refs": ["srm"],
                "tone": BAD,
            }
        )
    elif srm["status"] == "warn":
        recommendations.append(
            {
                "id": "rec_srm_review",
                "condition": "在扩大实验流量之前",
                "action": "复核样本分配过程，并确认异常来自随机波动还是数据链路。",
                "reason": f"SRM p = {format_p(srm['p_value'])}，处于风险提示区间。",
                "evidence_refs": ["srm"],
                "tone": WARN,
            }
        )

    for item in favorable:
        recommendations.append(
            {
                "id": f"rec_advance_{item['arm_id']}",
                "condition": f"若考虑推进“{item['label']}”",
                "action": "先补齐护栏指标和最小业务提升门槛，再采用分阶段扩量或延长观察周期验证。",
                "reason": (
                    f"{primary['display_name']}差值为 {format_delta(item['absolute_difference'], primary)}，"
                    f"95% CI 为 {format_interval(item, primary)}，Holm 校正后 p = "
                    f"{format_p(item['p_value_adjusted'])}。"
                ),
                "evidence_refs": [item["evidence_id"], "plan:guardrails", "plan:decision"],
                "tone": GOOD if srm["status"] == "pass" else WARN,
            }
        )
    for item in unfavorable:
        recommendations.append(
            {
                "id": f"rec_hold_{item['arm_id']}",
                "condition": f"对“{item['label']}”继续投入前",
                "action": "暂缓扩量，先定位不利变化并复核指标定义与实验执行。",
                "reason": (
                    f"校正后出现显著不利方向（差值 {format_delta(item['absolute_difference'], primary)}，"
                    f"Holm 校正后 p = {format_p(item['p_value_adjusted'])}）。"
                ),
                "evidence_refs": [item["evidence_id"]],
                "tone": BAD,
            }
        )
    if inconclusive:
        names = "、".join(f"“{item['label']}”" for item in inconclusive)
        recommendations.append(
            {
                "id": "rec_inconclusive",
                "condition": f"对校正后未显著的{names}",
                "action": "不要据此宣称“没有效果”，也不要仅凭点估计较高就优先扩量。",
                "reason": "当前结果尚不能排除抽样波动；应结合置信区间、样本量和后续实验设计判断。",
                "evidence_refs": [item["evidence_id"] for item in inconclusive],
                "tone": NEUTRAL,
            }
        )
    if not any(metric["role"] == "guardrail" for metric in evidence["metrics"]):
        recommendations.append(
            {
                "id": "rec_guardrail",
                "condition": "进入更大流量前",
                "action": "补充至少一个关键护栏指标，并观察足够长的周期。",
                "reason": "本次分析未设置护栏，支付转化率的正向信号无法单独证明整体体验或其他关键指标安全。",
                "evidence_refs": ["plan:guardrails"],
                "tone": WARN,
            }
        )
    if evidence["experiment"]["decision"].get("minimum_relative_lift") is None:
        recommendations.append(
            {
                "id": "rec_threshold",
                "condition": "把统计提升解释为业务收益前",
                "action": "补充可接受的最小业务提升幅度、实施成本与风险标准。",
                "reason": "本次计划未约定业务门槛，因此报告只能判断统计证据，不能替代投入产出或上线决策。",
                "evidence_refs": ["plan:decision"],
                "tone": NEUTRAL,
            }
        )

    source_limit = (
        "期末 SRM 只验证累计分配人数；即使原始表是事件明细，当前分析也只覆盖已接入的事件，"
        "无法直接验证曝光日志、页面埋点或每次事件是否完整上报。"
        if source["kind"] == "event_detail"
        else "期末 SRM 只验证累计分配人数；用户汇总输入无法直接验证曝光日志、页面埋点或用户全程分组一致性。"
    )
    limitations = [
        "观察窗口为文件覆盖的完整周期，不能自动外推到更长周期的留存、复购或新奇效应。",
        source_limit,
        "各比较的 95% 置信区间为单个比较区间；显著性判断使用每个指标内的 Holm 校正 p 值。",
        "统计显著不等于业务显著；报告不包含成本、实施风险或未测量的长期影响。",
    ]
    if not any(metric["role"] == "guardrail" for metric in evidence["metrics"]):
        limitations.append("本次未设置护栏指标，无法检验其他关键指标是否受损。")

    control = primary["control"]
    higher = primary["higher_is_better"]
    best = (max if higher else min)(primary["comparisons"], key=lambda item: item["value"])
    key_figures = [
        {
            "label": "对照组",
            "value": format_metric_value(control["value"], primary),
            "detail": f"{control['label']} · {control.get('successes', '—')}/{control['n']}",
            "tone": NEUTRAL,
        },
        {
            "label": f"{primary['display_name']}最高组",
            "value": format_metric_value(best["value"], primary),
            "detail": f"{best['label']} · {best.get('successes', '—')}/{best['n']}",
            "tone": GOOD if best["favorable"] else NEUTRAL,
        },
        {
            "label": "最高组相对变化",
            "value": pct(best["relative_lift"], signed=True) if best["relative_lift"] is not None else "不可计算",
            "detail": (
                f"{format_delta(best['absolute_difference'], primary)} · Holm p = "
                f"{format_p(best['p_value_adjusted'])}"
            ),
            "tone": GOOD if best["favorable"] else (BAD if best["unfavorable"] else NEUTRAL),
        },
        {
            "label": "期末 SRM",
            "value": srm_status_text,
            "detail": f"p = {format_p(srm['p_value'])} · {srm['total_units']:,} 个随机化用户",
            "tone": srm_tone,
        },
    ]

    return {
        "schema_version": "1.0",
        "experiment": evidence["experiment"],
        "decision": decision,
        "key_figures": key_figures,
        "claims": claims,
        "recommendations": recommendations,
        "limitations": limitations,
        "methodology": evidence["method"],
    }


def validate_evidence(evidence: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    srm = evidence.get("srm")
    if not isinstance(srm, dict):
        return ["evidence 缺少 srm"]
    if srm.get("status") not in {"pass", "warn", "fail"}:
        errors.append("SRM status 无效")
    groups = srm.get("groups", [])
    if not groups:
        errors.append("SRM 缺少组别明细")
    else:
        if sum(group["observed_units"] for group in groups) != srm["total_units"]:
            errors.append("SRM 各组人数之和与总人数不一致")
        if any(group["observed_units"] < 0 for group in groups):
            errors.append("SRM 出现负人数")
    p_value = srm.get("p_value")
    if not isinstance(p_value, (int, float)) or not 0 <= p_value <= 1:
        errors.append("SRM p 值不在 [0, 1]")
    metrics = evidence.get("metrics", [])
    if not metrics:
        errors.append("evidence 缺少指标结果")
    seen_ids: set[str] = {"srm", "source"}
    for metric in metrics:
        control = metric.get("control", {})
        comparisons = metric.get("comparisons", [])
        metric_kind = metric.get("metric_kind")
        expected_statistic_name = {"binary": "z", "continuous": "t"}.get(metric_kind)
        if expected_statistic_name is None:
            errors.append(f"指标 {metric.get('id')} 的 metric_kind 无效")
        if not comparisons:
            errors.append(f"指标 {metric.get('id')} 没有组间比较")
        for ref in [control.get("evidence_id")] + [item.get("evidence_id") for item in comparisons]:
            if not ref:
                errors.append(f"指标 {metric.get('id')} 存在空 evidence_id")
            elif ref in seen_ids:
                errors.append(f"evidence_id 重复：{ref}")
            else:
                seen_ids.add(ref)
        for item in comparisons:
            for key in ("p_value_raw", "p_value_adjusted"):
                value = item.get(key)
                if not isinstance(value, (int, float)) or not 0 <= value <= 1:
                    errors.append(f"{item.get('evidence_id')} 的 {key} 不在 [0, 1]")
            if item["p_value_adjusted"] + 1e-12 < item["p_value_raw"]:
                errors.append(f"{item.get('evidence_id')} 的校正 p 值小于原始 p 值")
            if item["ci_low"] > item["ci_high"]:
                errors.append(f"{item.get('evidence_id')} 的置信区间上下界颠倒")
            value_low = item.get("value_ci_low")
            value_high = item.get("value_ci_high")
            if (
                not isinstance(value_low, (int, float))
                or not isinstance(value_high, (int, float))
                or value_low > value_high
            ):
                errors.append(f"{item.get('evidence_id')} 的组内值 95% CI 无效")
            statistic_name = item.get("test_statistic_name")
            if expected_statistic_name and statistic_name != expected_statistic_name:
                errors.append(
                    f"{item.get('evidence_id')} 的检验统计量应为 {expected_statistic_name}，"
                    f"实际为 {statistic_name}"
                )
            statistic = item.get("test_statistic")
            degrees_freedom = item.get("degrees_of_freedom")
            if metric_kind == "binary":
                if (
                    not isinstance(statistic, (int, float))
                    or not math.isfinite(statistic)
                ):
                    errors.append(f"{item.get('evidence_id')} 缺少有限的 z 统计量")
                if degrees_freedom is not None:
                    errors.append(f"{item.get('evidence_id')} 的 z 检验不应设置自由度")
            elif metric_kind == "continuous":
                if statistic is not None and (
                    not isinstance(statistic, (int, float))
                    or not math.isfinite(statistic)
                ):
                    errors.append(f"{item.get('evidence_id')} 的 t 统计量不是有限数字")
                if statistic is not None and (
                    not isinstance(degrees_freedom, (int, float))
                    or not math.isfinite(degrees_freedom)
                    or degrees_freedom <= 0
                ):
                    errors.append(f"{item.get('evidence_id')} 缺少有效的 t 检验自由度")
                if statistic is None and degrees_freedom is not None:
                    errors.append(f"{item.get('evidence_id')} 的 t 统计量与自由度不一致")
            recomputed_significant = item["p_value_adjusted"] < evidence["method"]["alpha"]
            if item["significant"] != recomputed_significant:
                errors.append(f"{item.get('evidence_id')} 的显著性与校正 p 值不一致")
    return errors


def validate_report(report: dict[str, Any], evidence: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    tokens = evidence_tokens(evidence)
    claim_ids: set[str] = set()
    for claim in report.get("claims", []):
        if not claim.get("text") or not claim.get("title"):
            errors.append(f"claim {claim.get('id')} 缺少标题或正文")
        if claim.get("tone") not in VALID_TONES:
            errors.append(f"claim {claim.get('id')} tone 无效")
        refs = claim.get("evidence_refs", [])
        if not refs:
            errors.append(f"claim {claim.get('id')} 没有证据引用")
        for ref in refs:
            if ref not in tokens:
                errors.append(f"claim {claim.get('id')} 引用了不存在的证据 {ref}")
        if claim.get("id") in claim_ids:
            errors.append(f"claim ID 重复：{claim.get('id')}")
        claim_ids.add(claim.get("id"))
    for recommendation in report.get("recommendations", []):
        refs = recommendation.get("evidence_refs", [])
        if not refs:
            errors.append(f"建议 {recommendation.get('id')} 没有证据引用")
        for ref in refs:
            if ref not in tokens:
                errors.append(f"建议 {recommendation.get('id')} 引用了不存在的证据 {ref}")
    referenced = {
        ref
        for item in report.get("claims", []) + report.get("recommendations", [])
        for ref in item.get("evidence_refs", [])
    }
    for token in tokens:
        if token.startswith("plan:"):
            continue
        if token not in referenced:
            errors.append(f"证据 {token} 没有进入任何结论或建议")
    expected_decision = derive_decision(evidence)["code"]
    actual_decision = report.get("decision", {}).get("code")
    if actual_decision != expected_decision:
        errors.append(f"决策结论 {actual_decision!r} 与证据推导 {expected_decision!r} 不一致")
    if evidence["srm"]["status"] == "fail":
        if not any(item.get("id") == "rec_srm_hold" for item in report.get("recommendations", [])):
            errors.append("SRM 失败时缺少暂缓扩量建议")
    return errors


def _svg_text(value: Any) -> str:
    return html.escape(str(value), quote=True)


def forest_plot_svg(metric: dict[str, Any]) -> str:
    comparisons = metric["comparisons"]
    values = [0.0]
    for item in comparisons:
        values.extend([item["ci_low"], item["ci_high"], item["absolute_difference"]])
    low, high = min(values), max(values)
    span = max(high - low, 0.02)
    low -= span * 0.12
    high += span * 0.12
    if low > 0:
        low = 0.0
    if high < 0:
        high = 0.0

    width = 980
    top = 66
    row_height = 54
    height = top + row_height * len(comparisons) + 62
    x0, x1 = 238, 680

    def x(value: float) -> float:
        return x0 + (value - low) / (high - low) * (x1 - x0)

    parts = [
        f'<svg class="chart chart-forest" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_svg_text(metric["display_name"])}相对对照组的差值及 95% 置信区间">',
        '<rect width="980" height="100%" fill="none"/>',
    ]
    for index in range(5):
        tick = low + (high - low) * index / 4
        tx = x(tick)
        parts.append(
            f'<line x1="{tx:.1f}" y1="{top - 18}" x2="{tx:.1f}" y2="{height - 47}" '
            'stroke="#dde3e8" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{tx:.1f}" y="{height - 23}" text-anchor="middle" '
            f'class="svg-tick">{_svg_text(_format_axis_tick(tick, metric))}</text>'
        )
    zero_x = x(0)
    parts.append(
        f'<line x1="{zero_x:.1f}" y1="{top - 24}" x2="{zero_x:.1f}" y2="{height - 47}" '
        'stroke="#24313d" stroke-width="1.5" stroke-dasharray="5 5"/>'
    )
    parts.append(
        f'<text x="{zero_x:.1f}" y="{top - 34}" text-anchor="middle" class="svg-annotation">无差异</text>'
    )
    parts.append(f'<text x="18" y="{top - 34}" class="svg-axis-label">实验组</text>')
    parts.append(
        f'<text x="{x0}" y="{top - 34}" class="svg-axis-label">相对对照组差值</text>'
    )
    parts.append(
        f'<text x="714" y="{top - 34}" class="svg-axis-label">Holm 校正后</text>'
    )

    for index, item in enumerate(comparisons):
        y = top + index * row_height + 14
        if item["favorable"]:
            color = "#087f73"
        elif item["unfavorable"]:
            color = "#c34e3b"
        else:
            color = "#647481"
        parts.append(
            f'<text x="18" y="{y + 5}" class="svg-row-label">{_svg_text(item["label"])}</text>'
        )
        d_x = x(item["absolute_difference"])
        c_low = x(item["ci_low"])
        c_high = x(item["ci_high"])
        parts.append(
            f'<line x1="{c_low:.1f}" y1="{y}" x2="{c_high:.1f}" y2="{y}" '
            f'stroke="{color}" stroke-width="3" stroke-linecap="round" opacity="0.55"/>'
        )
        parts.append(
            f'<line x1="{c_low:.1f}" y1="{y - 6}" x2="{c_low:.1f}" y2="{y + 6}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        parts.append(
            f'<line x1="{c_high:.1f}" y1="{y - 6}" x2="{c_high:.1f}" y2="{y + 6}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        parts.append(
            f'<circle cx="{d_x:.1f}" cy="{y}" r="6.5" fill="{color}" stroke="#ffffff" stroke-width="2"/>'
        )
        parts.append(
            f'<text x="714" y="{y + 5}" class="svg-value">'
            f'{_svg_text(format_delta(item["absolute_difference"], metric))}</text>'
        )
        significance = "显著" if item["significant"] else "未显著"
        p_value_label = _svg_text(
            f'p = {format_p(item["p_value_adjusted"])} · {significance}'
        )
        parts.append(
            f'<text x="828" y="{y + 5}" class="svg-pvalue">{p_value_label}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def rate_chart_svg(metric: dict[str, Any]) -> str:
    items = [dict(metric["control"], favorable=False, unfavorable=False)] + metric["comparisons"]
    values = [item["value"] for item in items]
    maximum = max(values) * 1.2 if max(values) > 0 else 1.0
    if metric.get("value_unit") == "proportion":
        maximum = min(1.0, max(maximum, 0.05))
    width = 980
    top = 56
    row_height = 46
    height = top + row_height * len(items) + 42
    x0, x1 = 205, 760

    def x(value: float) -> float:
        return x0 + value / maximum * (x1 - x0)

    parts = [
        f'<svg class="chart chart-rates" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_svg_text(metric["display_name"])}分组对比">',
    ]
    for index in range(5):
        tick = maximum * index / 4
        tx = x(tick)
        parts.append(
            f'<line x1="{tx:.1f}" y1="{top - 18}" x2="{tx:.1f}" y2="{height - 38}" '
            'stroke="#dde3e8" stroke-width="1"/>'
        )
        tick_text = pct(tick, 0) if metric.get("value_unit") == "proportion" else f"{tick:,.1f}"
        parts.append(
            f'<text x="{tx:.1f}" y="{height - 16}" text-anchor="middle" class="svg-tick">{tick_text}</text>'
        )
    parts.append(f'<text x="18" y="{top - 29}" class="svg-axis-label">组别</text>')
    parts.append(
        f'<text x="{x0}" y="{top - 29}" class="svg-axis-label">{_svg_text(metric["display_name"])}</text>'
    )
    for index, item in enumerate(items):
        y = top + index * row_height
        if index == 0:
            color = "#263746"
        elif item["favorable"]:
            color = "#0b8d80"
        elif item["unfavorable"]:
            color = "#d05b45"
        else:
            color = "#8b9aa5"
        bar_x = x(item["value"])
        bar_width = max(2.0, bar_x - x0)
        parts.append(
            f'<text x="18" y="{y + 18}" class="svg-row-label">{_svg_text(item["label"])}</text>'
        )
        parts.append(
            f'<rect x="{x0}" y="{y}" width="{bar_width:.1f}" height="24" rx="4" fill="{color}" opacity="0.9"/>'
        )
        parts.append(
            f'<text x="{bar_x + 10:.1f}" y="{y + 17}" class="svg-bar-value">'
            f'{format_metric_value(item["value"], metric)}</text>'
        )
        count_label = (
            f'{item.get("successes", "—")}/{item["n"]}'
            if metric.get("metric_kind") == "binary"
            else f'n={item["n"]}'
        )
        parts.append(
            f'<text x="{bar_x + 86:.1f}" y="{y + 17}" class="svg-bar-detail">{count_label}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def srm_chart_svg(srm: dict[str, Any]) -> str:
    groups = srm["groups"]
    maximum = max(
        max(group["observed_units"], group["expected_units"]) for group in groups
    ) * 1.28
    maximum = max(maximum, 1.0)
    width = 980
    height = 330
    x0, x1 = 62, 920
    top, bottom = 62, 242
    step = (x1 - x0) / len(groups)
    bar_width = min(64, step * 0.48)
    color = "#0b8d80" if srm["status"] == "pass" else ("#d78b2f" if srm["status"] == "warn" else "#c34e3b")
    parts = [
        f'<svg class="chart chart-srm" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="各组观察人数与计划期望人数">',
    ]
    for index in range(5):
        tick_value = maximum * index / 4
        y = bottom - (bottom - top) * index / 4
        parts.append(
            f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" stroke="#dde3e8" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x0 - 10}" y="{y + 4:.1f}" text-anchor="end" class="svg-tick">{tick_value:,.0f}</text>'
        )
    parts.append(
        f'<text x="{x0}" y="34" class="svg-axis-label">随机化用户数</text>'
    )
    for index, group in enumerate(groups):
        center = x0 + step * (index + 0.5)
        observed_height = (bottom - top) * group["observed_units"] / maximum
        expected_height = (bottom - top) * group["expected_units"] / maximum
        y = bottom - observed_height
        parts.append(
            f'<rect x="{center - bar_width / 2:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
            f'height="{observed_height:.1f}" rx="6" fill="{color}" opacity="0.9"/>'
        )
        parts.append(
            f'<line x1="{center - bar_width / 2 - 8:.1f}" y1="{bottom - expected_height:.1f}" '
            f'x2="{center + bar_width / 2 + 8:.1f}" y2="{bottom - expected_height:.1f}" '
            'stroke="#f3a712" stroke-width="2.5" stroke-dasharray="5 4"/>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{y - 9:.1f}" text-anchor="middle" class="svg-bar-value">'
            f'{group["observed_units"]:,}</text>'
        )
        short_label = group["label"].replace("（对照）", "")
        parts.append(
            f'<text x="{center:.1f}" y="{bottom + 27}" text-anchor="middle" class="svg-srm-label">'
            f'{_svg_text(short_label)}</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{bottom + 47}" text-anchor="middle" class="svg-srm-detail">'
            f'计划 {group["expected_units"]:.0f}</text>'
        )
    parts.append(
        f'<line x1="656" y1="26" x2="684" y2="26" stroke="#f3a712" stroke-width="2.5" stroke-dasharray="5 4"/>'
        f'<text x="692" y="30" class="svg-annotation">计划期望人数</text>'
        f'<rect x="814" y="18" width="16" height="14" rx="3" fill="{color}"/>'
        f'<text x="838" y="30" class="svg-annotation">观察人数</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def render_html(
    report: dict[str, Any],
    evidence: dict[str, Any],
    assets_dir: str | Path,
) -> str:
    assets_dir = Path(assets_dir)
    env = Environment(
        loader=FileSystemLoader(str(assets_dir)),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("report.html.j2")
    primary = evidence["metrics"][0]
    charts = {
        "forest": forest_plot_svg(primary),
        "rates": rate_chart_svg(primary),
        "srm": srm_chart_svg(evidence["srm"]),
    }
    css = (assets_dir / "styles.css").read_text(encoding="utf-8")
    js = (assets_dir / "report.js").read_text(encoding="utf-8")
    rendered = template.render(
        report=report,
        evidence=evidence,
        primary=primary,
        charts=charts,
        css=css,
        js=js,
        format_p=format_p,
        format_delta=format_delta,
        format_metric_value=format_metric_value,
        format_interval=format_interval,
        format_value_interval=format_value_interval,
        format_test_statistic=format_test_statistic,
        pct=pct,
    )
    return rendered


def validate_html(document: str, evidence: dict[str, Any] | None = None) -> list[str]:
    errors: list[str] = []
    if not document.lower().startswith("<!doctype html>"):
        errors.append("HTML 缺少 doctype")
    if 'lang="zh-CN"' not in document:
        errors.append("HTML 缺少 zh-CN 语言声明")
    if "<title>" not in document:
        errors.append("HTML 缺少 title")
    if 'data-report-ready="true"' not in document:
        errors.append("HTML 缺少渲染完成标记")
    if "{{" in document or "}}" in document:
        errors.append("HTML 仍包含未渲染模板标记")
    if re.search(r'\b(?:src|href)=["\']https?://', document, re.I):
        errors.append("HTML 引用了外部资源，不满足离线单文件要求")
    if document.count("<svg") < 3:
        errors.append("HTML 缺少预期的内嵌 SVG 图表")
    for index, svg in enumerate(re.findall(r"<svg\b.*?</svg>", document, flags=re.S), start=1):
        try:
            ET.fromstring(svg)
        except ET.ParseError as exc:
            errors.append(f"第 {index} 个内嵌 SVG 不是合法 XML：{exc}")
    if evidence is not None:
        required_headers = ("检验统计量", "原始 p", "Holm 校正 p", "95% CI")
        for header in required_headers:
            if header not in document:
                errors.append(f"HTML 缺少统计展示字段：{header}")
        for metric in evidence.get("metrics", []):
            for comparison in metric.get("comparisons", []):
                evidence_id = html.escape(comparison["evidence_id"], quote=True)
                row_match = re.search(
                    rf'<tr\b[^>]*data-evidence-id="{re.escape(evidence_id)}"[^>]*>.*?</tr>',
                    document,
                    flags=re.S,
                )
                if row_match is None:
                    errors.append(f"HTML 缺少比较行：{comparison['evidence_id']}")
                    continue
                row = row_match.group(0)
                required_values = (
                    ("检验统计量", format_test_statistic(comparison)),
                    ("原始 p", format_p(comparison["p_value_raw"])),
                    ("Holm 校正 p", format_p(comparison["p_value_adjusted"])),
                    ("差值 95% CI", format_interval(comparison, metric)),
                    ("组内值 95% CI", format_value_interval(comparison, metric)),
                )
                for label, value in required_values:
                    if html.escape(value, quote=False) not in row:
                        errors.append(
                            f"HTML 比较行 {comparison['evidence_id']} 缺少{label}：{value}"
                        )
    if "TODO" in document or "[TODO" in document:
        errors.append("HTML 包含未完成占位内容")
    if len(document.encode("utf-8")) < 20_000:
        errors.append("HTML 体积异常小，可能未完整渲染")
    return errors

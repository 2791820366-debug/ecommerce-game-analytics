from __future__ import annotations

import html
import math
import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from funnel_core import SCHEMA_VERSION
from funnel_evidence import evidence_index, wilson_interval


CLAIM_TITLES = {
    "overall": "整体转化与观察口径",
    "weakest_transition": "条件转化最弱环节",
    "largest_loss": "绝对流失最大环节",
    "lag": "完整转化耗时",
    "trend": "入组队列变化",
    "segment_gap": "分群描述性差异",
    "segment_unavailable": "分群样本边界",
    "post_dropoff_available": "流失后记录到的下一步",
    "post_dropoff_absent": "未记录到流失后事件",
    "post_dropoff_unavailable": "流失后去向不可判断",
    "post_dropoff_not_requested": "本次未分析流失后去向",
    "recommendation_both": "优先核查双视角瓶颈",
    "recommendation_separate": "分别核查质量与规模瓶颈",
    "recommendation_path": "把后续事件当作线索",
    "recommendation_cohort": "先补齐观察窗口",
}


def pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.{digits}f}%"


def pp(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value * 100:+.{digits}f} 个百分点"


def hours_text(value: float | None) -> str:
    if value is None:
        return "—"
    if value < 24:
        return f"{value:.1f} 小时"
    return f"{value / 24:.1f} 天"


def _claim(template: str, evidence_ids: list[str], section: str) -> dict[str, Any]:
    return {
        "template": template,
        "section": section,
        "evidence_ids": evidence_ids,
        "title": CLAIM_TITLES[template],
        "text": "",
    }


def _render_claim_text(claim: dict[str, Any], index: dict[str, dict[str, Any]]) -> str:
    template = claim["template"]
    ids = claim["evidence_ids"]
    items = [index[evidence_id] for evidence_id in ids]
    if template == "overall":
        first, last, quality = items
        ci = f"{pct(last['overall_ci_low'])}–{pct(last['overall_ci_high'])}"
        immature = quality["excluded_immature_entries"]
        tail = (
            f"另有 {immature} 个已进入首步的实体因观察窗口未结束被排除。"
            if immature
            else "没有已进入首步但因观察窗口不足被排除的实体。"
        )
        return (
            f"共 {first['reached_n']} 个实体进入「{first['label']}」，"
            f"{last['reached_n']} 个完成「{last['label']}」；"
            f"总体转化率 {pct(last['overall_rate'])}（95% Wilson 区间 {ci}）。{tail}"
        )
    if template == "weakest_transition":
        item = items[0]
        ci = f"{pct(item['conversion_ci_low'])}–{pct(item['conversion_ci_high'])}"
        return (
            f"相邻步骤条件转化率最低的是「{item['label']}」："
            f"{item['previous_n']} 个到达上一步的实体中有 {item['reached_n']} 个继续，"
            f"条件转化率 {pct(item['conversion_rate'])}（95% 区间 {ci}），"
            f"该步流失 {item['dropoff_n']} 个（条件流失率 {pct(item['dropoff_rate'])}）。"
        )
    if template == "largest_loss":
        item = items[0]
        return (
            f"绝对流失人数最多的是「{item['label']}」：流失 {item['dropoff_n']} 个，"
            f"占全部入组实体的 {pct(item['loss_share_of_entry'])}，"
            "这是从总体规模看的优先级，不等同于条件流失率最高。"
        )
    if template == "lag":
        item = items[0]
        if item["availability"] != "available":
            return "没有实体完成全部步骤，因此无法计算完整转化耗时。"
        return (
            f"{item['converted_n']} 个完整转化实体的中位耗时 {hours_text(item['p50_hours'])}，"
            f"第 75 百分位 {hours_text(item['p75_hours'])}，"
            f"第 90 百分位 {hours_text(item['p90_hours'])}；"
            f"耗时只描述已转化实体，受 {item['conversion_window_days']:g} 天窗口限制。"
        )
    if template == "trend":
        item = items[0]
        if item["availability"] != "available":
            return "当前只有一个有效入组队列，无法描述跨队列变化。"
        first = item["cohorts"][0]
        last = item["cohorts"][-1]
        granularity = {"day": "日", "week": "周", "month": "月"}[item["granularity"]]
        return (
            f"按入组{ granularity }形成 {len(item['cohorts'])} 个完整观察队列："
            f"{first['label']} 队列的最终转化率为 {pct(first['final_rate'])}"
            f"（n={first['entry_n']}），{last['label']} 队列为 {pct(last['final_rate'])}"
            f"（n={last['entry_n']}）。该变化是描述性的，包含抽样波动与队列构成差异。"
        )
    if template == "segment_gap":
        low, high, summary = items
        gap = (high["final_rate"] or 0.0) - (low["final_rate"] or 0.0)
        return (
            f"在「{summary['dimension_label']}」中，达到最小样本阈值 {summary['min_group_denominator']} 的组里，"
            f"最终转化率最低的是「{low['group_label']}」{pct(low['final_rate'])}（n={low['entry_n']}），"
            f"最高的是「{high['group_label']}」{pct(high['final_rate'])}（n={high['entry_n']}），"
            f"相差 {gap * 100:.1f} 个百分点。该差异是描述性关联，不代表分群因素造成差异。"
        )
    if template == "segment_unavailable":
        item = items[0]
        return (
            f"「{item['dimension_label']}」达到最小样本阈值 "
            f"{item['min_group_denominator']} 的组只有 {item['adequate_group_count']} 个，"
            "不足以进行组间差异描述；全部组的人数仍保留在分群表中。"
        )
    if template == "post_dropoff_available":
        path, transition = items
        stage = next(
            item
            for item in path["stages"]
            if item["transition_evidence_id"] == transition["evidence_id"]
        )
        if stage.get("top_next_events"):
            top = stage["top_next_events"][0]
            event_text = (
                f"最常见的最早记录是「{top['event_label']}」"
                f"（{top['entities']} 个，占该步流失实体 {pct(top['share_of_dropped'])}）"
            )
        else:
            event_text = "没有可列出的后续事件"
        return (
            f"在「{stage['label']}」流失的 {stage['dropped_n']} 个实体中，"
            f"{stage['recorded_next_n']} 个在剩余窗口内记录到后续事件；{event_text}。"
            "这只描述流失后最早记录到的事件，不能直接解释流失原因。"
        )
    if template == "post_dropoff_absent":
        path = items[0]
        total_dropped = sum(stage["dropped_n"] for stage in path["stages"])
        return (
            f"项目约定声明完整事件流，但 {total_dropped} 个流失实体在各自剩余窗口内均未记录到后续事件。"
            "只能说明本次数据没有记录到后续行为，不能推断实体未继续操作或已经离开。"
        )
    if template == "post_dropoff_unavailable":
        item = items[0]
        return (
            "当前数据不支持判断流失后的去向：项目约定只声明覆盖漏斗相关事件（funnel_only）。"
            "主体漏斗仍可正常解读，但报告不展示去向图。"
        )
    if template == "post_dropoff_not_requested":
        return "本次计划没有要求分析流失后的下一步事件。"
    if template == "recommendation_both":
        weakest, largest = items
        return (
            f"优先核查「{weakest['label']}」之后的体验与事件记录："
            "它同时是条件流失率最高和绝对流失量最大的环节。"
        )
    if template == "recommendation_separate":
        weakest, largest = items
        return (
            f"分别核查两类问题：条件转化最弱的是「{weakest['label']}」，"
            f"绝对流失最多的是「{largest['label']}」。先确认数据记录和口径，再决定改进顺序。"
        )
    if template == "recommendation_path":
        return "把流失后最常见的已记录事件作为排查线索，再用路径分析或用户研究验证，不要直接当作流失原因。"
    if template == "recommendation_cohort":
        quality = items[0]
        return (
            f"当前有 {quality['excluded_immature_entries']} 个近期入组实体因观察窗口不足被排除；"
            "若这些近期队列是决策重点，应等待观察成熟或另设较短窗口后重新确认计划。"
        )
    raise ValueError(f"unknown claim template: {template}")


def build_report(evidence: dict[str, Any]) -> dict[str, Any]:
    items = evidence["items"]
    index = evidence_index(evidence)
    stages = sorted([item for item in items if item["kind"] == "stage"], key=lambda item: item["order"])
    transitions = sorted(
        [item for item in items if item["kind"] == "transition"],
        key=lambda item: item["from_order"],
    )
    quality = next(item for item in items if item["kind"] == "quality")
    lag = next(item for item in items if item["kind"] == "lag")
    trend = next(item for item in items if item["kind"] == "trend")
    path = next(item for item in items if item["kind"] == "post_dropoff")
    weakest = min(
        transitions,
        key=lambda item: (-(item["dropoff_rate"] or 0.0), item["from_order"]),
    )
    largest = min(
        transitions,
        key=lambda item: (-item["dropoff_n"], item["from_order"]),
    )
    segment_summaries = [item for item in items if item["kind"] == "segment_summary"]
    groups_by_dimension = {
        summary["dimension"]: [
            index[evidence_id] for evidence_id in summary["group_evidence_ids"]
        ]
        for summary in segment_summaries
    }

    findings = [
        _claim(
            "overall",
            [stages[0]["evidence_id"], stages[-1]["evidence_id"], quality["evidence_id"]],
            "findings",
        ),
        _claim("weakest_transition", [weakest["evidence_id"]], "findings"),
        _claim("largest_loss", [largest["evidence_id"]], "findings"),
        _claim("lag", [lag["evidence_id"]], "findings"),
        _claim("trend", [trend["evidence_id"]], "findings"),
    ]
    limitations: list[dict[str, Any]] = []
    for summary in segment_summaries:
        if summary["availability"] == "available":
            eligible = [
                group
                for group in groups_by_dimension[summary["dimension"]]
                if group["adequate_sample"]
            ]
            low = min(eligible, key=lambda item: (item["final_rate"], item["evidence_id"]))
            high = max(eligible, key=lambda item: (item["final_rate"], item["evidence_id"]))
            findings.append(
                _claim(
                    "segment_gap",
                    [low["evidence_id"], high["evidence_id"], summary["evidence_id"]],
                    "findings",
                )
            )
        else:
            limitations.append(
                _claim("segment_unavailable", [summary["evidence_id"]], "limitations")
            )

    path_status = path["availability"]
    path_stage_ref: tuple[dict[str, Any], dict[str, Any]] | None = None
    if path_status == "available":
        stage = max(path["stages"], key=lambda item: (item["dropped_n"], -index[item["transition_evidence_id"]]["from_order"]))
        transition = index[stage["transition_evidence_id"]]
        path_stage_ref = (stage, transition)
        findings.append(
            _claim(
                "post_dropoff_available",
                [path["evidence_id"], transition["evidence_id"]],
                "findings",
            )
        )
    elif path_status == "observed_no_recorded_event":
        findings.append(_claim("post_dropoff_absent", [path["evidence_id"]], "findings"))
    elif path_status == "not_applicable":
        limitations.append(
            _claim("post_dropoff_unavailable", [path["evidence_id"]], "limitations")
        )
    else:
        limitations.append(
            _claim("post_dropoff_not_requested", [path["evidence_id"]], "limitations")
        )

    rec_template = "recommendation_both" if weakest["evidence_id"] == largest["evidence_id"] else "recommendation_separate"
    recommendations = [
        _claim(
            rec_template,
            [weakest["evidence_id"], largest["evidence_id"]],
            "recommendations",
        )
    ]
    if path_status == "available":
        recommendations.append(
            _claim(
                "recommendation_path",
                [
                    path["evidence_id"],
                    path_stage_ref[1]["evidence_id"] if path_stage_ref else path["evidence_id"],
                ],
                "recommendations",
            )
        )
    if quality["excluded_immature_entries"] > 0:
        recommendations.append(
            _claim("recommendation_cohort", [quality["evidence_id"]], "recommendations")
        )

    claims: list[dict[str, Any]] = []
    counter = 1
    for claim in findings + limitations + recommendations:
        claim["claim_id"] = f"C{counter:02d}"
        claim["text"] = _render_claim_text(claim, index)
        claims.append(claim)
        counter += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "title": evidence["summary"]["title"],
        "question": evidence["summary"]["question"],
        "findings": [claim for claim in claims if claim["section"] == "findings"],
        "limitations": [claim for claim in claims if claim["section"] == "limitations"],
        "recommendations": [claim for claim in claims if claim["section"] == "recommendations"],
        "highlights": {
            "weakest_transition_id": weakest["evidence_id"],
            "largest_loss_transition_id": largest["evidence_id"],
            "post_dropoff_status": path_status,
            "path_stage_transition_id": path_stage_ref[1]["evidence_id"] if path_stage_ref else None,
        },
    }


def validate_report(report: dict[str, Any], evidence: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if report.get("schema_version") != SCHEMA_VERSION:
        errors.append("report.schema_version 不匹配")
    if report.get("title") != evidence["summary"]["title"]:
        errors.append("report.title 与证据标题不一致")
    if report.get("question") != evidence["summary"]["question"]:
        errors.append("report.question 与证据问题不一致")
    index = evidence_index(evidence)
    all_claims: list[dict[str, Any]] = []
    for section in ("findings", "limitations", "recommendations"):
        section_claims = report.get(section)
        if not isinstance(section_claims, list):
            errors.append(f"report.{section} 必须是列表")
            continue
        if section in {"findings", "recommendations"} and not section_claims:
            errors.append(f"report.{section} 不能为空")
        for claim in section_claims:
            if not isinstance(claim, dict):
                errors.append(f"report.{section} 含非对象结论")
                continue
            all_claims.append(claim)
            template = claim.get("template")
            if template not in CLAIM_TITLES:
                errors.append(f"未知 claim template：{template!r}")
                continue
            if claim.get("section") != section:
                errors.append(f"{claim.get('claim_id')} 的 section 与存放位置不一致")
            ids = claim.get("evidence_ids")
            if not isinstance(ids, list) or not ids:
                errors.append(f"{claim.get('claim_id')} 没有引用证据 ID")
                continue
            missing = [evidence_id for evidence_id in ids if evidence_id not in index]
            if missing:
                errors.append(f"{claim.get('claim_id')} 引用了不存在的证据：{missing}")
                continue
            if claim.get("title") != CLAIM_TITLES[template]:
                errors.append(f"{claim.get('claim_id')} 标题与模板不一致")
            try:
                expected = _render_claim_text(claim, index)
            except Exception as exc:
                errors.append(f"{claim.get('claim_id')} 无法按证据重放：{exc}")
                continue
            if claim.get("text") != expected:
                errors.append(f"{claim.get('claim_id')} 文本无法由证据与固定模板复算")
    claim_ids = [claim.get("claim_id") for claim in all_claims]
    if any(not isinstance(claim_id, str) for claim_id in claim_ids) or len(claim_ids) != len(set(claim_ids)):
        errors.append("claim_id 必须唯一且为非空字符串")
    referenced = {
        evidence_id
        for claim in all_claims
        for evidence_id in claim.get("evidence_ids", [])
        if isinstance(evidence_id, str)
    }
    stages = sorted([item for item in evidence["items"] if item["kind"] == "stage"], key=lambda item: item["order"])
    transitions = [item for item in evidence["items"] if item["kind"] == "transition"]
    weakest = min(
        transitions,
        key=lambda item: (-(item["dropoff_rate"] or 0.0), item["from_order"]),
    )
    largest = min(transitions, key=lambda item: (-item["dropoff_n"], item["from_order"]))
    mandatory = {
        stages[0]["evidence_id"],
        stages[-1]["evidence_id"],
        weakest["evidence_id"],
        largest["evidence_id"],
        next(item["evidence_id"] for item in evidence["items"] if item["kind"] == "quality"),
        next(item["evidence_id"] for item in evidence["items"] if item["kind"] == "lag"),
        next(item["evidence_id"] for item in evidence["items"] if item["kind"] == "trend"),
        next(item["evidence_id"] for item in evidence["items"] if item["kind"] == "post_dropoff"),
    }
    mandatory.update(
        item["evidence_id"]
        for item in evidence["items"]
        if item["kind"] == "segment_summary"
    )
    missing_mandatory = sorted(mandatory - referenced)
    if missing_mandatory:
        errors.append("关键证据未进入任何结论或边界说明：" + "、".join(missing_mandatory))
    return errors


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _short_label(value: str, limit: int = 18) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def funnel_chart_svg(evidence: dict[str, Any]) -> str:
    stages = sorted([item for item in evidence["items"] if item["kind"] == "stage"], key=lambda item: item["order"])
    transitions = sorted(
        [item for item in evidence["items"] if item["kind"] == "transition"],
        key=lambda item: item["from_order"],
    )
    row_h = 78
    gap = 38
    width = 1120
    height = 28 + len(stages) * row_h + max(0, len(stages) - 1) * gap + 18
    parts = [
        f'<svg data-chart="funnel" class="chart-svg funnel-svg" viewBox="0 0 {width} {height}" role="img" aria-label="漏斗总体到达图">',
        "<defs>",
        '<linearGradient id="funnelBar" x1="0" x2="1"><stop offset="0" stop-color="#0f766e"/><stop offset="1" stop-color="#14b8a6"/></linearGradient>',
        '<linearGradient id="funnelBarSoft" x1="0" x2="1"><stop offset="0" stop-color="#1d4ed8"/><stop offset="1" stop-color="#38bdf8"/></linearGradient>',
        "</defs>",
    ]
    bar_x, bar_max = 310, 610
    for index, stage in enumerate(stages):
        y = 24 + index * (row_h + gap)
        rate = stage["overall_rate"] or 0.0
        bar_w = max(7.0, bar_max * rate)
        fill = "url(#funnelBar)" if index == len(stages) - 1 else "url(#funnelBarSoft)"
        parts.extend(
            [
                f'<rect x="18" y="{y}" width="{width - 36}" height="{row_h}" rx="16" fill="#ffffff" stroke="#dbe5ea"/>',
                f'<circle cx="54" cy="{y + 39}" r="18" fill="{"#d1fae5" if index == len(stages) - 1 else "#dbeafe"}"/>',
                f'<text x="54" y="{y + 44}" text-anchor="middle" class="sv-tiny" fill="#0f172a">{index + 1}</text>',
                f'<text x="84" y="{y + 32}" class="sv-label" fill="#0f172a">{_esc(_short_label(stage["label"], 16))}</text>',
                f'<text x="84" y="{y + 55}" class="sv-small" fill="#64748b">{stage["reached_n"]} 个实体</text>',
                f'<rect x="{bar_x}" y="{y + 24}" width="{bar_max}" height="30" rx="15" fill="#eef3f6"/>',
                f'<rect x="{bar_x}" y="{y + 24}" width="{bar_w:.1f}" height="30" rx="15" fill="{fill}"/>',
                f'<text x="{bar_x + bar_w + 12:.1f}" y="{y + 45}" class="sv-value" fill="#0f172a">{pct(rate)}</text>',
            ]
        )
        if index < len(transitions):
            transition = transitions[index]
            cy = y + row_h
            parts.extend(
                [
                    f'<line x1="54" y1="{cy}" x2="54" y2="{cy + gap}" stroke="#94a3b8" stroke-width="2" stroke-dasharray="4 4"/>',
                    f'<rect x="80" y="{cy + 5}" width="680" height="28" rx="14" fill="#f1f5f9"/>',
                    f'<text x="94" y="{cy + 24}" class="sv-small" fill="#334155">相邻转化 {pct(transition["conversion_rate"])}（95% CI {pct(transition["conversion_ci_low"])}–{pct(transition["conversion_ci_high"])}） · 流失 {transition["dropoff_n"]} 个</text>',
                ]
            )
    parts.append("</svg>")
    return "".join(parts)


def loss_chart_svg(evidence: dict[str, Any], report: dict[str, Any]) -> str:
    transitions = sorted(
        [item for item in evidence["items"] if item["kind"] == "transition"],
        key=lambda item: item["from_order"],
    )
    weakest_id = report["highlights"]["weakest_transition_id"]
    largest_id = report["highlights"]["largest_loss_transition_id"]
    width = 1120
    row_h = 76
    height = 86 + len(transitions) * row_h + 12
    max_drop_n = max(item["dropoff_n"] for item in transitions) or 1
    parts = [
        f'<svg data-chart="loss" class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="条件流失率与绝对流失人数双视角">',
        '<text x="304" y="26" class="sv-small" fill="#64748b">条件流失率（占到达上一步人数）</text>',
        '<text x="760" y="26" class="sv-small" fill="#64748b">绝对流失人数（占全部入组）</text>',
    ]
    for index, item in enumerate(transitions):
        y = 48 + index * row_h
        row_fill = "#fff7ed" if item["evidence_id"] in {weakest_id, largest_id} else "#ffffff"
        rate_w = 390 * (item["dropoff_rate"] or 0.0)
        loss_w = 300 * item["dropoff_n"] / max_drop_n
        badges = []
        if item["evidence_id"] == weakest_id:
            badges.append("最弱")
        if item["evidence_id"] == largest_id:
            badges.append("流失最多")
        badge_text = " / ".join(badges)
        parts.extend(
            [
                f'<rect x="18" y="{y}" width="{width - 36}" height="{row_h - 12}" rx="16" fill="{row_fill}" stroke="#e2e8f0"/>',
                f'<text x="36" y="{y + 27}" class="sv-label" fill="#0f172a">{_esc(_short_label(item["label"], 18))}</text>',
                f'<text x="36" y="{y + 49}" class="sv-tiny" fill="#64748b">{_esc(badge_text) if badge_text else item["from_step_id"] + " → " + item["to_step_id"]}</text>',
                f'<rect x="304" y="{y + 17}" width="390" height="16" rx="8" fill="#fee2e2"/>',
                f'<rect x="304" y="{y + 17}" width="{max(4.0, rate_w):.1f}" height="16" rx="8" fill="#ef4444"/>',
                f'<text x="704" y="{y + 31}" class="sv-value" fill="#991b1b">{pct(item["dropoff_rate"])}</text>',
                f'<rect x="760" y="{y + 17}" width="300" height="16" rx="8" fill="#ffedd5"/>',
                f'<rect x="760" y="{y + 17}" width="{max(4.0, loss_w):.1f}" height="16" rx="8" fill="#f59e0b"/>',
                f'<text x="1074" y="{y + 31}" text-anchor="end" class="sv-value" fill="#9a3412">{item["dropoff_n"]}</text>',
            ]
        )
    parts.append("</svg>")
    return "".join(parts)


def lag_chart_svg(lag: dict[str, Any]) -> str:
    width, height = 540, 310
    left, right, top, bottom = 54, 22, 24, 48
    plot_w, plot_h = width - left - right, height - top - bottom
    curve = lag["curve"]
    max_hours = max(point["hours"] for point in curve) or max(1.0, lag["conversion_window_days"] * 24)
    max_hours = max(max_hours, 1.0)
    coords = [
        (
            left + plot_w * point["hours"] / max_hours,
            top + plot_h * (1.0 - point["share"]),
        )
        for point in curve
    ]
    polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area_points = f"{left},{top + plot_h} {polyline} {coords[-1][0]:.1f},{top + plot_h}"
    parts = [
        f'<svg data-chart="lag" class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="完整转化累计耗时曲线">',
        "<defs>",
        '<linearGradient id="lagArea" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0d9488" stop-opacity=".28"/><stop offset="1" stop-color="#0d9488" stop-opacity=".02"/></linearGradient>',
        "</defs>",
    ]
    for index, share in enumerate((0.0, 0.25, 0.5, 0.75, 1.0)):
        y = top + plot_h * (1 - share)
        parts.extend(
            [
                f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#e2e8f0"/>',
                f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" class="sv-tiny" fill="#64748b">{int(share * 100)}%</text>',
            ]
        )
    for index in range(5):
        ratio = index / 4
        x = left + plot_w * ratio
        label = f"{max_hours * ratio:.0f}h" if max_hours < 72 else f"{max_hours * ratio / 24:.1f}d"
        parts.extend(
            [
                f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" stroke="#f1f5f9"/>',
                f'<text x="{x:.1f}" y="{height - 20}" text-anchor="middle" class="sv-tiny" fill="#64748b">{label}</text>',
            ]
        )
    parts.extend(
        [
            f'<polygon points="{area_points}" fill="url(#lagArea)"/>',
            f'<polyline points="{polyline}" fill="none" stroke="#0f766e" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>',
            f'<circle cx="{coords[-1][0]:.1f}" cy="{coords[-1][1]:.1f}" r="5" fill="#ffffff" stroke="#0f766e" stroke-width="3"/>',
            f'<text x="{left + 8}" y="{top + 15}" class="sv-small" fill="#0f766e">中位 {hours_text(lag["p50_hours"])} · P75 {hours_text(lag["p75_hours"])}</text>',
            "</svg>",
        ]
    )
    return "".join(parts)


def trend_chart_svg(trend: dict[str, Any]) -> str:
    cohorts = trend["cohorts"]
    width, height = 1120, 330
    left, right, top, bottom = 66, 30, 30, 68
    plot_w, plot_h = width - left - right, height - top - bottom
    parts = [
        f'<svg data-chart="trend" class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="完整观察队列最终转化率">'
    ]
    for share in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = top + plot_h * (1 - share)
        parts.extend(
            [
                f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#e2e8f0"/>',
                f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="sv-tiny" fill="#64748b">{int(share * 100)}%</text>',
            ]
        )
    count = len(cohorts)
    step = plot_w / max(1, count - 1) if count > 1 else 0
    points: list[tuple[float, float]] = []
    label_every = max(1, math.ceil(count / 8))
    for index, cohort in enumerate(cohorts):
        x = left + (step * index if count > 1 else plot_w / 2)
        rate = cohort["final_rate"] or 0.0
        y = top + plot_h * (1 - rate)
        low_y = top + plot_h * (1 - (cohort["final_ci_low"] or 0.0))
        high_y = top + plot_h * (1 - (cohort["final_ci_high"] or 0.0))
        points.append((x, y))
        parts.extend(
            [
                f'<line x1="{x:.1f}" y1="{low_y:.1f}" x2="{x:.1f}" y2="{high_y:.1f}" stroke="#94a3b8" stroke-width="2"/>',
                f'<line x1="{x - 4:.1f}" y1="{low_y:.1f}" x2="{x + 4:.1f}" y2="{low_y:.1f}" stroke="#94a3b8" stroke-width="2"/>',
                f'<line x1="{x - 4:.1f}" y1="{high_y:.1f}" x2="{x + 4:.1f}" y2="{high_y:.1f}" stroke="#94a3b8" stroke-width="2"/>',
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#2563eb" stroke="#ffffff" stroke-width="2"/>',
            ]
        )
        if index % label_every == 0 or index == count - 1:
            parts.extend(
                [
                    f'<text x="{x:.1f}" y="{height - 40}" text-anchor="middle" class="sv-tiny" fill="#475569">{_esc(cohort["label"])}</text>',
                    f'<text x="{x:.1f}" y="{height - 23}" text-anchor="middle" class="sv-tiny" fill="#94a3b8">n={cohort["entry_n"]}</text>',
                ]
            )
    if len(points) > 1:
        polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        parts.insert(1, f'<polyline points="{polyline}" fill="none" stroke="#2563eb" stroke-width="3" stroke-linejoin="round" opacity=".55"/>')
    parts.append("</svg>")
    return "".join(parts)


def segment_chart_svg(summary: dict[str, Any], groups: list[dict[str, Any]]) -> str:
    width = 1120
    row_h = 52
    height = 60 + len(groups) * row_h + 26
    left, right = 280, 150
    plot_w = width - left - right
    parts = [
        f'<svg data-chart="segment-{_esc(summary["dimension"])}" class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="{_esc(summary["dimension_label"])}分群最终转化率">',
        f'<text x="{left}" y="24" class="sv-small" fill="#64748b">最终转化率与 95% Wilson 区间 · 实心点表示入组数 ≥ {summary["min_group_denominator"]}</text>',
    ]
    for share in (0.0, 0.5, 1.0):
        x = left + plot_w * share
        parts.extend(
            [
                f'<line x1="{x:.1f}" y1="40" x2="{x:.1f}" y2="{height - 24}" stroke="#e2e8f0" stroke-dasharray="4 5"/>',
                f'<text x="{x:.1f}" y="{height - 8}" text-anchor="middle" class="sv-tiny" fill="#64748b">{int(share * 100)}%</text>',
            ]
        )
    for index, group in enumerate(groups):
        y = 60 + index * row_h
        x = left + plot_w * (group["final_rate"] or 0.0)
        low_x = left + plot_w * (group["final_ci_low"] or 0.0)
        high_x = left + plot_w * (group["final_ci_high"] or 0.0)
        adequate = group["adequate_sample"]
        color = "#0f766e" if adequate else "#94a3b8"
        fill = color if adequate else "#ffffff"
        parts.extend(
            [
                f'<rect x="18" y="{y - 18}" width="{width - 36}" height="42" rx="12" fill="{"#f8fafc" if index % 2 else "#ffffff"}"/>',
                f'<text x="34" y="{y + 3}" class="sv-label" fill="#0f172a">{_esc(_short_label(group["group_label"], 17))}</text>',
                f'<text x="252" y="{y + 3}" text-anchor="end" class="sv-small" fill="#64748b">n={group["entry_n"]}</text>',
                f'<line x1="{left}" y1="{y}" x2="{left + plot_w}" y2="{y}" stroke="#eef2f6" stroke-width="8" stroke-linecap="round"/>',
                f'<line x1="{low_x:.1f}" y1="{y}" x2="{high_x:.1f}" y2="{y}" stroke="{color}" stroke-width="3" opacity=".7"/>',
                f'<line x1="{low_x:.1f}" y1="{y - 6}" x2="{low_x:.1f}" y2="{y + 6}" stroke="{color}" stroke-width="2"/>',
                f'<line x1="{high_x:.1f}" y1="{y - 6}" x2="{high_x:.1f}" y2="{y + 6}" stroke="{color}" stroke-width="2"/>',
                f'<circle cx="{x:.1f}" cy="{y}" r="7" fill="{fill}" stroke="{color}" stroke-width="3"/>',
                f'<text x="{width - 26}" y="{y + 4}" text-anchor="end" class="sv-value" fill="#0f172a">{pct(group["final_rate"])}</text>',
            ]
        )
    parts.append("</svg>")
    return "".join(parts)


def _evidence_detail(item: dict[str, Any]) -> str:
    kind = item["kind"]
    if kind == "stage":
        if item["order"] == 1:
            return f"第 {item['order']} 步「{item['label']}」：{item['reached_n']} 个实体入组（100%）。"
        return (
            f"第 {item['order']} 步「{item['label']}」：到达 {item['reached_n']} 个，"
            f"总体 {pct(item['overall_rate'])}（95% CI {pct(item['overall_ci_low'])}–{pct(item['overall_ci_high'])}），"
            f"相邻转化 {pct(item['step_conversion'])}。"
        )
    if kind == "transition":
        return (
            f"「{item['label']}」：{item['previous_n']} → {item['reached_n']}，"
            f"条件转化 {pct(item['conversion_rate'])}，流失 {item['dropoff_n']} 个，"
            f"占总入组损失 {pct(item['loss_share_of_entry'])}。"
        )
    if kind == "quality":
        return (
            f"原始 {item['raw_rows']} 行；入组候选 {item['entry_candidates']}，"
            f"完整观察入组 {item['eligible_entries']}，未成熟排除 {item['excluded_immature_entries']}，"
            f"无首步事件 {item['excluded_without_step_one']}。"
        )
    if kind == "lag":
        if item["availability"] == "available":
            return (
                f"已转化 {item['converted_n']} 个；中位 {hours_text(item['p50_hours'])}，"
                f"P75 {hours_text(item['p75_hours'])}，P90 {hours_text(item['p90_hours'])}。"
            )
        return item["reason"]
    if kind == "trend":
        return (
            f"{item['reason']} 共 {len(item['cohorts'])} 个队列，"
            f"入组合计 {sum(cohort['entry_n'] for cohort in item['cohorts'])}。"
        )
    if kind == "segment_summary":
        return (
            f"「{item['dimension_label']}」共 {item['group_count']} 组，"
            f"达到最小样本阈值 {item['adequate_group_count']} 组；{item['reason']}"
        )
    if kind == "segment_group":
        return (
            f"「{item['dimension_label']} / {item['group_label']}」：入组 {item['entry_n']}，"
            f"最终转化 {pct(item['final_rate'])}（95% CI {pct(item['final_ci_low'])}–{pct(item['final_ci_high'])}）。"
        )
    if kind == "post_dropoff":
        return item["reason"]
    return str(item)


def _kind_label(kind: str) -> str:
    return {
        "stage": "步骤",
        "transition": "相邻转化",
        "quality": "数据边界",
        "lag": "耗时",
        "trend": "队列",
        "segment_summary": "分群摘要",
        "segment_group": "分群组",
        "post_dropoff": "流失后去向",
    }.get(kind, kind)


def _anchor(evidence_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", evidence_id)


def _claim_view(claim: dict[str, Any]) -> dict[str, Any]:
    return {
        **claim,
        "evidence_links": [
            {"id": evidence_id, "anchor": _anchor(evidence_id)}
            for evidence_id in claim["evidence_ids"]
        ],
    }


def render_html(
    evidence: dict[str, Any],
    report: dict[str, Any],
    assets_dir: str | Path,
) -> str:
    assets = Path(assets_dir)
    env = Environment(
        loader=FileSystemLoader(str(assets)),
        autoescape=select_autoescape(["html", "xml"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("report.html.j2")
    items = evidence["items"]
    index = evidence_index(evidence)
    stages = sorted([item for item in items if item["kind"] == "stage"], key=lambda item: item["order"])
    transitions = sorted(
        [item for item in items if item["kind"] == "transition"],
        key=lambda item: item["from_order"],
    )
    quality = next(item for item in items if item["kind"] == "quality")
    lag = next(item for item in items if item["kind"] == "lag")
    trend = next(item for item in items if item["kind"] == "trend")
    path = next(item for item in items if item["kind"] == "post_dropoff")
    summaries = [item for item in items if item["kind"] == "segment_summary"]
    segment_views = []
    for summary in summaries:
        groups = [index[evidence_id] for evidence_id in summary["group_evidence_ids"]]
        segment_views.append(
            {
                "summary": summary,
                "groups": groups,
                "chart": segment_chart_svg(summary, groups),
            }
        )
    weakest = index[report["highlights"]["weakest_transition_id"]]
    largest = index[report["highlights"]["largest_loss_transition_id"]]
    charts = {
        "funnel": funnel_chart_svg(evidence),
        "loss": loss_chart_svg(evidence, report),
        "lag": lag_chart_svg(lag) if lag["availability"] == "available" else None,
        "trend": trend_chart_svg(trend) if trend["cohorts"] else None,
    }
    evidence_rows = [
        {
            **item,
            "anchor": _anchor(item["evidence_id"]),
            "kind_label": _kind_label(item["kind"]),
            "detail": _evidence_detail(item),
        }
        for item in items
    ]
    rendered = template.render(
        styles=(assets / "styles.css").read_text(encoding="utf-8"),
        script=(assets / "report.js").read_text(encoding="utf-8"),
        evidence=evidence,
        summary=evidence["summary"],
        report=report,
        stages=stages,
        transitions=transitions,
        quality=quality,
        lag=lag,
        trend=trend,
        path=path,
        segment_views=segment_views,
        charts=charts,
        weakest=weakest,
        largest=largest,
        evidence_rows=evidence_rows,
        findings=[_claim_view(claim) for claim in report["findings"]],
        limitations=[_claim_view(claim) for claim in report["limitations"]],
        recommendations=[_claim_view(claim) for claim in report["recommendations"]],
        pct=pct,
        hours_text=hours_text,
    )
    return rendered


def validate_html(
    document: str,
    evidence: dict[str, Any],
    report: dict[str, Any],
    sensitive_values: list[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    if 'data-report-ready="true"' not in document:
        errors.append("HTML 缺少 data-report-ready=true")
    if "{{" in document or "{%" in document:
        errors.append("HTML 仍包含未渲染的模板标记")
    if re.search(r"https?://|src=[\"']//|<link\b", document, re.IGNORECASE):
        errors.append("HTML 包含外部资源或外链引用，不是离线单文件")
    if "<style" not in document or "<script" not in document:
        errors.append("HTML 缺少内联 CSS 或 JS")
    if document.count("<svg") < 2:
        errors.append("HTML 缺少核心内联 SVG 图表")
    required_charts = {"funnel", "loss", "trend"}
    if next(item for item in evidence["items"] if item["kind"] == "lag")["availability"] == "available":
        required_charts.add("lag")
    for item in evidence["items"]:
        if item["kind"] == "segment_summary":
            required_charts.add(f"segment-{item['dimension']}")
    for chart in sorted(required_charts):
        if f'data-chart="{chart}"' not in document:
            errors.append(f"HTML 缺少必需图表：{chart}")

    ledger_ids = set(re.findall(r'data-evidence-id="([^"]+)"', document))
    evidence_ids = {item["evidence_id"] for item in evidence["items"]}
    missing_ids = sorted(evidence_ids - ledger_ids)
    if missing_ids:
        errors.append("HTML 证据账本缺少：" + "、".join(missing_ids))
    claim_ids = set(re.findall(r'data-claim-id="([^"]+)"', document))
    expected_claim_ids = {
        claim["claim_id"]
        for section in ("findings", "limitations", "recommendations")
        for claim in report[section]
    }
    missing_claims = sorted(expected_claim_ids - claim_ids)
    if missing_claims:
        errors.append("HTML 未渲染结论：" + "、".join(missing_claims))
    for section in ("findings", "limitations", "recommendations"):
        for claim in report[section]:
            if html.escape(claim["text"], quote=True) not in document and claim["text"] not in document:
                errors.append(f"HTML 中结论 {claim['claim_id']} 的文本被改动")

    path = next(item for item in evidence["items"] if item["kind"] == "post_dropoff")
    if path["availability"] in {"not_applicable", "not_requested"} and 'data-chart="post-dropoff"' in document:
        errors.append("流向不可用时不应渲染 post-dropoff 图")
    sensitive_tokens = {
        value
        for value in (sensitive_values or [])
        if isinstance(value, str) and len(value) >= 6
    }
    if sensitive_tokens:
        # 一次扫描 HTML 得到词元集合，再与敏感值求交集；避免对 20 万实体逐个执行子串搜索。
        document_tokens = set(re.findall(r"[\w@.\-]+", document, flags=re.UNICODE))
        if sensitive_tokens & document_tokens:
            errors.append("HTML 疑似包含原始实体 ID")
    return errors

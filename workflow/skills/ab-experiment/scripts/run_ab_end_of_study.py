#!/usr/bin/env python3
"""CLI entry point for the fixed-horizon A/B report skill."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from analysis_inputs import (  # noqa: E402
    PipelineError,
    compile_spec,
    confirm_plan,
    draft_plan,
    file_sha256,
    load_yaml,
    match_project_conventions,
    prepare_units,
    profile_table,
    read_table,
    write_json,
)
from ab_end_of_study_report import (  # noqa: E402
    build_report,
    format_delta,
    format_interval,
    format_p,
    format_test_statistic,
    render_html,
    validate_evidence,
    validate_html,
    validate_report,
)
from ab_end_of_study_stats import analyze_units  # noqa: E402


ASSETS_DIR = SKILL_DIR / "assets" / "ab_end_of_study_report"
SCHEMA_VERSION = "1.0"


def _project_sheet(project: dict[str, Any] | None) -> str | int | None:
    if not project:
        return None
    sheet = project.get("source", {}).get("sheet")
    return sheet if sheet not in {"", None} else None


def _profile_markdown(profile: dict[str, Any]) -> str:
    lines = [
        "# 数据概览",
        "",
        f"- 文件：`{profile['input']['path']}`",
        f"- 行数：{profile['input']['rows']:,}",
        f"- 字段数：{profile['input']['columns_count']}",
        f"- 可进入计划确认：{'是' if profile.get('ready_for_plan') else '否'}",
        "",
        "## 字段",
        "",
        "| 字段 | 类型 | 非空 | 唯一值 | 样例 |",
        "|---|---:|---:|---:|---|",
    ]
    for column in profile["columns"]:
        samples = "、".join(str(item) for item in column["samples"])
        lines.append(
            f"| `{column['name']}` | {column['pandas_dtype']} | {column['non_missing']:,} | "
            f"{column['unique']:,} | {samples} |"
        )
    if "arms" in profile:
        lines.extend(
            [
                "",
                "## 组别事实",
                "",
                "| 组别 | 名称 | 角色 | 事件行数 | 去重用户数 |",
                "|---|---|---|---:|---:|",
            ]
        )
        for arm in profile["arms"]:
            lines.append(
                f"| `{arm['id']}` | {arm['label']} | {arm['role']} | "
                f"{arm['event_rows']:,} | {arm['unique_units']:,} |"
            )
    if profile.get("time"):
        lines.extend(
            [
                "",
                f"时间范围：`{profile['time']['min']}` 至 `{profile['time']['max']}`。",
            ]
        )
    if profile.get("events"):
        lines.extend(["", "## 事件取值", "", "| 事件 | 行数 |", "|---|---:|"])
        for event in profile["events"]:
            lines.append(f"| `{event['event']}` | {event['rows']:,} |")
    if profile.get("issues"):
        lines.extend(["", "## 需要处理的问题", ""])
        for issue in profile["issues"]:
            lines.append(f"- **{issue['severity']} / {issue['code']}**：{issue['message']}")
    return "\n".join(lines) + "\n"


def command_profile(args: argparse.Namespace) -> int:
    project = load_yaml(args.project) if args.project else None
    frame = read_table(args.input, _project_sheet(project))
    profile = profile_table(frame, project, input_path=args.input)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "profile.json", profile)
    (out_dir / "profile.md").write_text(_profile_markdown(profile), encoding="utf-8")
    print(f"数据概览已写入：{out_dir / 'profile.md'}")
    print(f"行数={profile['input']['rows']}，字段数={profile['input']['columns_count']}")
    if project:
        print(f"可进入计划确认={profile['ready_for_plan']}")
        if profile.get("issues"):
            for issue in profile["issues"]:
                print(f"[{issue['severity']}] {issue['code']}: {issue['message']}")
    else:
        print("未提供项目约定：本次仅生成通用测绘结果，不能直接运行统计。")
    return 0


def command_match_project(args: argparse.Namespace) -> int:
    frame = read_table(args.input, args.sheet)
    matches = match_project_conventions(frame, args.projects_dir, input_path=args.input)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    output_path = out_dir / "project_matches.json"
    write_json(output_path, matches)
    print(f"项目约定匹配结果已写入：{output_path}")
    print(f"扫描约定数={matches['profiles_scanned']}，判定={matches['decision']}")
    if matches["compatible_profiles"]:
        print("兼容约定=" + "、".join(matches["compatible_profiles"]))
    print(matches["guidance"])
    return 0


def command_draft_plan(args: argparse.Namespace) -> int:
    project = load_yaml(args.project)
    out_path = Path(args.out)
    if out_path.exists() and not args.force:
        raise PipelineError(f"草稿已存在：{out_path}。如需覆盖请显式加 --force。")
    experiment_id = args.experiment_id or project.get("name") or "experiment"
    plan = draft_plan(project, experiment_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        yaml.safe_dump(plan, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    print(f"计划草稿已写入：{out_path}")
    print("请把草稿摘要放进一次编号确认；用户选择后再运行 confirm-plan。")
    return 0


def command_confirm_plan(args: argparse.Namespace) -> int:
    project = load_yaml(args.project)
    draft = load_yaml(args.draft)
    out_path = Path(args.out)
    if out_path.resolve() == Path(args.draft).resolve():
        raise PipelineError("确认计划必须写到新的 plan.yaml，不能覆盖 plan.draft.yaml。")
    confirmed = confirm_plan(project, draft)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        yaml.safe_dump(confirmed, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    print(f"已确认计划：{out_path}")
    print("用户选择已固化为 status: confirmed；现在可以运行 run。")
    return 0


def command_run(args: argparse.Namespace) -> int:
    input_path = Path(args.input).resolve()
    project_path = Path(args.project).resolve()
    plan_path = Path(args.plan).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    project = load_yaml(project_path)
    plan = load_yaml(plan_path)
    spec = compile_spec(project, plan)
    write_json(out_dir / "resolved_spec.json", spec)

    frame = read_table(input_path, _project_sheet(project))
    profile = profile_table(frame, project, input_path=input_path)
    write_json(out_dir / "profile.json", profile)
    (out_dir / "profile.md").write_text(_profile_markdown(profile), encoding="utf-8")
    if not profile["ready_for_plan"]:
        messages = "；".join(
            issue["message"] for issue in profile["issues"] if issue["severity"] == "error"
        )
        raise PipelineError(f"数据概览发现阻塞问题：{messages}")

    unit_table, prep_manifest = prepare_units(frame, spec)
    unit_table.to_csv(out_dir / "prepared_units.csv", index=False, encoding="utf-8-sig")
    write_json(out_dir / "prep_manifest.json", prep_manifest)

    evidence = analyze_units(unit_table, spec, prep_manifest)
    evidence_errors = validate_evidence(evidence)
    if evidence_errors:
        raise PipelineError("证据校验失败：\n- " + "\n- ".join(evidence_errors))
    write_json(out_dir / "evidence.json", evidence)

    report = build_report(evidence)
    report_errors = validate_report(report, evidence)
    if report_errors:
        raise PipelineError("报告结论校验失败：\n- " + "\n- ".join(report_errors))
    write_json(out_dir / "report.json", report)

    html_document = render_html(report, evidence, ASSETS_DIR)
    html_errors = validate_html(html_document, evidence)
    if html_errors:
        raise PipelineError("HTML 校验失败：\n- " + "\n- ".join(html_errors))
    html_path = out_dir / "report.html"
    html_path.write_text(html_document, encoding="utf-8")

    validation = {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "checks": [
            {"name": "project_and_plan", "status": "passed"},
            {"name": "data_profile", "status": "passed"},
            {"name": "unit_preparation", "status": "passed"},
            {"name": "evidence_invariants", "status": "passed"},
            {"name": "report_claims_and_references", "status": "passed"},
            {"name": "offline_html", "status": "passed"},
            {"name": "statistical_fields_rendered", "status": "passed"},
        ],
    }
    write_json(out_dir / "validation.json", validation)

    generated_at = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    run_manifest = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "input": {"path": str(input_path), "sha256": file_sha256(input_path)},
        "project_profile": {"path": str(project_path), "sha256": file_sha256(project_path)},
        "plan": {"path": str(plan_path), "sha256": file_sha256(plan_path)},
        "outputs": {
            "evidence": {"file": "evidence.json", "sha256": file_sha256(out_dir / "evidence.json")},
            "report_spec": {"file": "report.json", "sha256": file_sha256(out_dir / "report.json")},
            "html": {"file": "report.html", "sha256": file_sha256(html_path)},
        },
        "decision": evidence["experiment"]["decision"],
        "srm_status": evidence["srm"]["status"],
    }
    write_json(out_dir / "run_manifest.json", run_manifest)

    print(f"报告已生成：{html_path}")
    print(
        f"核心判断：{report['decision']['label']} — {report['decision']['headline']}"
    )
    print(
        f"期末 SRM：{evidence['srm']['label']}（p={evidence['srm']['p_value']:.4f}，"
        f"用户={evidence['srm']['total_units']}）"
    )
    for item in evidence["metrics"][0]["comparisons"]:
        metric = evidence["metrics"][0]
        marker = "显著" if item["significant"] else "未显著"
        print(
            f"- {item['label']} vs 对照：{format_delta(item['absolute_difference'], metric)}，"
            f"95% CI {format_interval(item, metric)}，{format_test_statistic(item)}，"
            f"原始 p={format_p(item['p_value_raw'])}，"
            f"Holm p={format_p(item['p_value_adjusted'])}（{marker}）"
        )
    print(f"全部校验通过：{out_dir / 'validation.json'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_ab_end_of_study.py",
        description="固定周期 A/B 期末报告：数据测绘、计划解析、统计证据与离线 HTML。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    profile_parser = subparsers.add_parser("profile", help="读取数据并生成概览")
    profile_parser.add_argument("--input", required=True, help="CSV 或 XLSX 文件")
    profile_parser.add_argument("--project", help="项目数据约定 YAML（可选）")
    profile_parser.add_argument("--out", required=True, help="概览输出目录")
    profile_parser.set_defaults(func=command_profile)

    match_parser = subparsers.add_parser(
        "match-project", help="将输入与项目约定目录逐项比对"
    )
    match_parser.add_argument("--input", required=True, help="CSV 或 XLSX 文件")
    match_parser.add_argument(
        "--projects-dir",
        required=True,
        help="项目约定目录，例如 references/projects",
    )
    match_parser.add_argument("--sheet", help="XLSX 工作表名或索引（可选）")
    match_parser.add_argument("--out", required=True, help="匹配结果输出目录")
    match_parser.set_defaults(func=command_match_project)

    draft_parser = subparsers.add_parser("draft-plan", help="按项目约定生成计划草稿")
    draft_parser.add_argument("--project", required=True, help="项目数据约定 YAML")
    draft_parser.add_argument("--out", required=True, help="计划 YAML 输出路径")
    draft_parser.add_argument("--experiment-id", help="实验 ID，默认使用项目名")
    draft_parser.add_argument("--force", action="store_true", help="允许覆盖已有草稿")
    draft_parser.set_defaults(func=command_draft_plan)

    confirm_parser = subparsers.add_parser(
        "confirm-plan", help="把用户选中的草稿固化为可执行计划"
    )
    confirm_parser.add_argument("--project", required=True, help="项目数据约定 YAML")
    confirm_parser.add_argument("--draft", required=True, help="用户已选择的草稿 YAML")
    confirm_parser.add_argument("--out", required=True, help="正式计划 plan.yaml 输出路径")
    confirm_parser.set_defaults(func=command_confirm_plan)

    run_parser = subparsers.add_parser("run", help="执行已确认计划并生成 HTML")
    run_parser.add_argument("--input", required=True, help="CSV 或 XLSX 文件")
    run_parser.add_argument("--project", required=True, help="项目数据约定 YAML")
    run_parser.add_argument("--plan", required=True, help="已确认的实验计划 YAML")
    run_parser.add_argument("--out", required=True, help="运行产物输出目录")
    run_parser.set_defaults(func=command_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PipelineError as exc:
        print(f"\n[校验失败] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # keep failures readable for the agent without hiding the type
        print(f"\n[运行失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

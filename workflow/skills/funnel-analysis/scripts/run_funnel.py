from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
from pathlib import Path
from typing import Any

from funnel_core import (
    SCHEMA_VERSION,
    PipelineError,
    check_draft_document,
    file_sha256,
    formal_plan_from_checked,
    load_yaml,
    match_projects,
    profile_frame,
    read_events_for_project,
    read_table,
    render_draft_summary,
    render_profile_markdown,
    utc_now_iso,
    validate_formal_plan,
    validate_project,
    validate_project_against_frame,
    verify_confirmation,
    write_json,
    write_yaml,
    yaml_text,
)
from funnel_evidence import (
    build_analysis_brief,
    prepare_and_compute_evidence,
    render_brief_markdown,
    validate_evidence,
)
from funnel_report import build_report, render_html, validate_html, validate_report


GENERATED_RUN_FILES = (
    "report.html",
    "report.json",
    "evidence.json",
    "analysis_brief.json",
    "analysis_brief.md",
    "delivery_summary.md",
    "validation.json",
    "run_manifest.json",
)
SENSITIVE_MIN_LENGTH = 6


def _skill_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _assets_dir() -> Path:
    return _skill_root() / "assets" / "funnel_report"


def _pipeline_sha256() -> str:
    digest = hashlib.sha256()
    root = _skill_root()
    files = [
        root / "scripts" / "funnel_core.py",
        root / "scripts" / "funnel_evidence.py",
        root / "scripts" / "funnel_report.py",
        root / "scripts" / "run_funnel.py",
        root / "assets" / "funnel_report" / "report.html.j2",
        root / "assets" / "funnel_report" / "styles.css",
        root / "assets" / "funnel_report" / "report.js",
    ]
    for file_path in files:
        digest.update(file_path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _print_ok(message: str) -> None:
    print(message)


def _print_error(message: str) -> None:
    print(f"错误：{message}", file=sys.stderr)


def _timing_stamp(label: str, started_at: float) -> float:
    now = time.perf_counter()
    if os.environ.get("FUNNEL_TIMING") == "1":
        print(f"[funnel-timing] runner/{label}: {now - started_at:.2f}s", file=sys.stderr, flush=True)
    return now


def command_match_project(args: argparse.Namespace) -> int:
    result = match_projects(args.input, args.projects_dir, sheet=args.sheet)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "project_matches.json", result)
    names = "、".join(item["name"] for item in result["compatible_projects"]) or "无"
    _print_ok(f"项目匹配决定：{result['decision']}；兼容约定：{names}；已写入 {out_dir / 'project_matches.json'}")
    return 0


def command_profile(args: argparse.Namespace) -> int:
    sheet = args.sheet
    project_payload: dict[str, Any] | None = None
    if args.project:
        project = load_yaml(args.project)
        validate_project(project)
        if sheet is None:
            sheet = project["source"].get("sheet")
    frame = read_table(args.input, sheet=sheet)
    profile = profile_frame(frame)
    profile["input_sha256"] = file_sha256(args.input)
    if args.project:
        issues = validate_project_against_frame(project, frame)
        project_payload = {
            "name": project["name"],
            "path": str(Path(args.project).resolve()),
            "sha256": file_sha256(args.project),
            "ready_for_plan": not issues,
            "issues": issues,
        }
        profile["project_check"] = project_payload
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "profile.json", profile)
    (out_dir / "profile.md").write_text(
        render_profile_markdown(profile), encoding="utf-8", newline="\n"
    )
    suffix = ""
    if project_payload:
        suffix = f"；项目约定 {project_payload['name']} ready_for_plan={project_payload['ready_for_plan']}"
    _print_ok(f"已完成数据测绘：{profile['rows']} 行、{profile['columns_count']} 列{suffix}。")
    return 0


def command_check_draft(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        draft = load_yaml(args.draft)
        checked = check_draft_document(
            draft,
            args.draft,
            args.input,
            args.projects_dir,
        )
        summary = render_draft_summary(draft, checked)
        (out_dir / "draft_summary.md").write_text(summary, encoding="utf-8", newline="\n")
        payload = {
            "schema_version": SCHEMA_VERSION,
            "ok": True,
            "errors": [],
            "draft_sha256": checked["draft_sha256"],
            "input_sha256": checked["input_sha256"],
            "project_name": checked["project"]["name"],
            "project_mode": checked["project_mode"],
            "project_exists": checked["project_exists"],
            "summary_path": str((out_dir / "draft_summary.md").resolve()),
        }
        write_json(out_dir / "draft_check.json", payload)
        _print_ok(f"Draft 校验通过；已生成确认摘要：{out_dir / 'draft_summary.md'}")
        return 0
    except PipelineError as exc:
        write_json(
            out_dir / "draft_check.json",
            {
                "schema_version": SCHEMA_VERSION,
                "ok": False,
                "errors": [str(exc)],
            },
        )
        _print_error(str(exc))
        return 2


def command_confirm_plan(args: argparse.Namespace) -> int:
    draft = load_yaml(args.draft)
    checked = check_draft_document(
        draft,
        args.draft,
        args.input,
        args.projects_dir,
    )
    projects_dir = Path(args.projects_dir)
    projects_dir.mkdir(parents=True, exist_ok=True)
    target_project = projects_dir / f"{checked['project']['name']}.yaml"
    if checked["project_mode"] == "new" and not target_project.exists():
        write_yaml(target_project, checked["project"])
    project_sha256 = file_sha256(target_project)
    formal_plan = formal_plan_from_checked(draft, checked, project_sha256)
    validate_formal_plan(formal_plan, checked["project"])

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_path = out_dir / "plan.yaml"
    write_yaml(plan_path, formal_plan)
    confirmation = {
        "schema_version": SCHEMA_VERSION,
        "plan_sha256": file_sha256(plan_path),
        "draft_sha256": checked["draft_sha256"],
        "input_sha256": checked["input_sha256"],
        "project_sha256": project_sha256,
        "confirmed_at": utc_now_iso(),
        "boundary": "Only confirm-plan may create this formal plan; run verifies all hashes.",
    }
    confirmation_path = out_dir / "confirmation.json"
    write_json(confirmation_path, confirmation)
    summary = render_draft_summary(draft, checked)
    (out_dir / "draft_summary.md").write_text(summary, encoding="utf-8", newline="\n")
    _print_ok(
        f"已固化正式计划：{plan_path}；确认封签：{confirmation_path}；"
        f"项目约定 {checked['project']['name']} sha256={project_sha256[:12]}。"
    )
    return 0


def _clean_generated_files(out_dir: Path) -> None:
    if not out_dir.exists():
        return
    for filename in GENERATED_RUN_FILES:
        target = out_dir / filename
        if target.exists() and target.is_file():
            target.unlink()


def _delivery_summary(report: dict[str, Any], evidence: dict[str, Any]) -> str:
    lines = [
        f"# {report['title']}",
        "",
        "## 核心发现",
        "",
    ]
    for claim in report["findings"]:
        lines.append(f"- {claim['text']}（证据：{'、'.join(claim['evidence_ids'])}）")
    if report["limitations"]:
        lines.extend(["", "## 边界与限制", ""])
        for claim in report["limitations"]:
            lines.append(f"- {claim['text']}（证据：{'、'.join(claim['evidence_ids'])}）")
    lines.extend(["", "## 下一步核查", ""])
    for claim in report["recommendations"]:
        lines.append(f"- {claim['text']}（证据：{'、'.join(claim['evidence_ids'])}）")
    lines.extend(
        [
            "",
            f"完整交互报告：`report.html`。证据账本含 {len(evidence['items'])} 条记录。",
            "",
        ]
    )
    return "\n".join(lines)


def command_run(args: argparse.Namespace) -> int:
    run_started = time.perf_counter()
    last_stamp = run_started
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _clean_generated_files(out_dir)
    plan_path = Path(args.plan)
    confirmation_path = (
        Path(args.confirmation)
        if args.confirmation
        else plan_path.with_name("confirmation.json")
    )
    try:
        plan = load_yaml(plan_path)
        verified = verify_confirmation(
            plan_path,
            plan,
            confirmation_path,
            args.input,
            args.projects_dir,
        )
        project = verified["project"]
        analysis = validate_formal_plan(plan, project)
        frame = read_events_for_project(args.input, project, sheet_override=args.sheet)
        last_stamp = _timing_stamp("load+validate-input", last_stamp)
        plan_sha256 = file_sha256(plan_path)
        input_sha256 = file_sha256(args.input)
        evidence = prepare_and_compute_evidence(
            frame,
            project,
            analysis,
            {
                "input_sha256": input_sha256,
                "plan_sha256": plan_sha256,
                "project_sha256": verified["project_sha256"],
            },
        )
        evidence_errors = validate_evidence(evidence)
        last_stamp = _timing_stamp("compute-evidence", last_stamp)
        if evidence_errors:
            raise PipelineError("证据校验失败：\n- " + "\n- ".join(evidence_errors))
        brief = build_analysis_brief(evidence)
        report = build_report(evidence)
        report_errors = validate_report(report, evidence)
        last_stamp = _timing_stamp("brief+report+validate", last_stamp)
        if report_errors:
            raise PipelineError("结论校验失败：\n- " + "\n- ".join(report_errors))
        document = render_html(evidence, report, _assets_dir())
        last_stamp = _timing_stamp("render-html", last_stamp)
        entity_column = evidence["entity_column"]
        sensitive_values = {
            value
            for value in frame[entity_column].dropna().drop_duplicates().astype(str).tolist()
            if len(value) >= SENSITIVE_MIN_LENGTH
        }
        html_errors = validate_html(document, evidence, report, sensitive_values=sensitive_values)
        last_stamp = _timing_stamp("validate-html", last_stamp)
        if html_errors:
            raise PipelineError("HTML 校验失败：\n- " + "\n- ".join(html_errors))

        write_json(out_dir / "evidence.json", evidence)
        write_json(out_dir / "analysis_brief.json", brief)
        (out_dir / "analysis_brief.md").write_text(
            render_brief_markdown(brief), encoding="utf-8", newline="\n"
        )
        write_json(out_dir / "report.json", report)
        (out_dir / "report.html").write_text(document, encoding="utf-8", newline="\n")
        (out_dir / "delivery_summary.md").write_text(
            _delivery_summary(report, evidence), encoding="utf-8", newline="\n"
        )
        validation = {
            "schema_version": SCHEMA_VERSION,
            "ok": True,
            "errors": [],
            "checks": {
                "confirmation_hashes": "passed",
                "evidence_invariants": "passed",
                "claim_replay": "passed",
                "offline_html": "passed",
                "entity_id_scan": "passed",
            },
            "validated_at": utc_now_iso(),
        }
        write_json(out_dir / "validation.json", validation)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "input_sha256": input_sha256,
            "plan_sha256": plan_sha256,
            "project_sha256": verified["project_sha256"],
            "confirmation_sha256": file_sha256(confirmation_path),
            "outputs": {
                name: file_sha256(out_dir / name)
                for name in (
                    "evidence.json",
                    "analysis_brief.json",
                    "analysis_brief.md",
                    "report.json",
                    "report.html",
                    "delivery_summary.md",
                    "validation.json",
                )
            },
            "tool": {"name": "funnel-analysis", "schema_version": SCHEMA_VERSION},
            "pipeline_sha256": _pipeline_sha256(),
            "completed_at": utc_now_iso(),
        }
        write_json(out_dir / "run_manifest.json", manifest)
        last_stamp = _timing_stamp("write-outputs", last_stamp)
        _print_ok(
            f"漏斗分析完成：{evidence['summary']['entry_count']} 个入组，"
            f"{evidence['summary']['final_reached_n']} 个完成全链路，"
            f"总体转化 {evidence['summary']['overall_rate']:.1%}；"
            f"报告：{out_dir / 'report.html'}"
        )
        if os.environ.get("FUNNEL_TIMING") == "1":
            print(
                f"[funnel-timing] runner/total: {time.perf_counter() - run_started:.2f}s",
                file=sys.stderr,
                flush=True,
            )
        return 0
    except PipelineError as exc:
        write_json(
            out_dir / "validation.json",
            {
                "schema_version": SCHEMA_VERSION,
                "ok": False,
                "errors": [str(exc)],
                "validated_at": utc_now_iso(),
            },
        )
        _print_error(str(exc))
        return 2
    except Exception as exc:
        write_json(
            out_dir / "validation.json",
            {
                "schema_version": SCHEMA_VERSION,
                "ok": False,
                "errors": [f"未预期的内部错误：{type(exc).__name__}: {exc}"],
                "validated_at": utc_now_iso(),
            },
        )
        _print_error(f"未预期的内部错误：{type(exc).__name__}: {exc}")
        return 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_funnel.py",
        description="确定性漏斗分析流水线：测绘、draft 校验、正式计划固化、计算与离线报告。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    match_parser = subparsers.add_parser("match-project", help="将输入与现有项目约定逐项比对")
    match_parser.add_argument("--input", required=True)
    match_parser.add_argument("--projects-dir", required=True)
    match_parser.add_argument("--out-dir", required=True)
    match_parser.add_argument("--sheet", default=None)
    match_parser.set_defaults(func=command_match_project)

    profile_parser = subparsers.add_parser("profile", help="测绘字段、类型、样例和候选角色")
    profile_parser.add_argument("--input", required=True)
    profile_parser.add_argument("--out-dir", required=True)
    profile_parser.add_argument("--project", default=None)
    profile_parser.add_argument("--sheet", default=None)
    profile_parser.set_defaults(func=command_profile)

    check_parser = subparsers.add_parser("check-draft", help="校验 draft 的语义信息和执行口径，输出确认摘要")
    check_parser.add_argument("--draft", required=True)
    check_parser.add_argument("--input", required=True)
    check_parser.add_argument("--projects-dir", required=True)
    check_parser.add_argument("--out-dir", required=True)
    check_parser.set_defaults(func=command_check_draft)

    confirm_parser = subparsers.add_parser("confirm-plan", help="用户确认后固化正式计划并物化新项目约定")
    confirm_parser.add_argument("--draft", required=True)
    confirm_parser.add_argument("--input", required=True)
    confirm_parser.add_argument("--projects-dir", required=True)
    confirm_parser.add_argument("--out-dir", required=True)
    confirm_parser.set_defaults(func=command_confirm_plan)

    run_parser = subparsers.add_parser("run", help="只运行带有效封签的正式计划")
    run_parser.add_argument("--input", required=True)
    run_parser.add_argument("--projects-dir", required=True)
    run_parser.add_argument("--plan", required=True)
    run_parser.add_argument("--out-dir", required=True)
    run_parser.add_argument("--confirmation", default=None)
    run_parser.add_argument("--sheet", default=None)
    run_parser.set_defaults(func=command_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PipelineError as exc:
        _print_error(str(exc))
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    raise SystemExit(main())

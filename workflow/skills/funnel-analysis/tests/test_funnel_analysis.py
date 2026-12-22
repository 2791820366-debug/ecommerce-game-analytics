from __future__ import annotations

import copy
import csv
import json
import sys
from pathlib import Path

import pandas as pd
import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from funnel_core import check_draft_document, file_sha256, load_yaml, read_events_for_project
from funnel_evidence import prepare_and_compute_evidence, validate_evidence
from funnel_report import build_report, render_html, validate_html, validate_report
from run_funnel import main


def write_csv(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["event_time", "user_id", "event_name", "channel"])
        writer.writerows(rows)


def commerce_rows() -> list[list[str]]:
    rows = [
        ["2026-01-01T10:00:00+08:00", "USER_ALPHA_01", "view", "web"],
        ["2026-01-01T11:00:00+08:00", "USER_ALPHA_01", "cart", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_ALPHA_01", "pay", "web"],
        ["2026-01-02T10:00:00+08:00", "USER_ALPHA_02", "view", "app"],
        ["2026-01-02T11:00:00+08:00", "USER_ALPHA_02", "cart", "app"],
        ["2026-01-02T12:00:00+08:00", "USER_ALPHA_02", "pay", "app"],
        ["2026-01-03T10:00:00+08:00", "USER_ALPHA_03", "view", "web"],
        ["2026-01-03T11:00:00+08:00", "USER_ALPHA_03", "cart", "web"],
        ["2026-01-03T15:00:00+08:00", "USER_ALPHA_03", "help_click", "web"],
        ["2026-01-04T09:00:00+08:00", "USER_ALPHA_04", "view", "web"],
        ["2026-01-04T09:30:00+08:00", "USER_ALPHA_04", "search", "app"],
        ["2026-01-05T10:00:00+08:00", "USER_ALPHA_05", "view", "app"],
        ["2026-01-05T11:00:00+08:00", "USER_ALPHA_05", "pay", "app"],
        ["2026-01-05T12:00:00+08:00", "USER_ALPHA_05", "cart", "app"],
        ["2026-01-06T10:00:00+08:00", "USER_ALPHA_06", "view", "web"],
        ["2026-01-06T11:00:00+08:00", "USER_ALPHA_06", "cart", "web"],
        ["2026-01-10T12:00:00+08:00", "USER_ALPHA_06", "pay", "web"],
        ["2026-01-30T10:00:00+08:00", "USER_ALPHA_07", "view", "web"],
        ["2026-01-30T11:00:00+08:00", "USER_ALPHA_07", "cart", "web"],
        ["2026-01-30T12:00:00+08:00", "USER_ALPHA_07", "pay", "web"],
        ["2026-01-01T09:00:00+08:00", "USER_ALPHA_08", "cart", "web"],
        ["2026-01-01T09:30:00+08:00", "USER_ALPHA_08", "pay", "web"],
        ["2025-12-31T23:50:00+08:00", "USER_ALPHA_09", "view", "web"],
        ["2026-01-10T09:00:00+08:00", "USER_ALPHA_10", "view", "app"],
        ["2026-01-10T10:00:00+08:00", "USER_ALPHA_10", "cart", "app"],
        ["2026-01-10T11:00:00+08:00", "USER_ALPHA_10", "pay", "app"],
    ]
    for number in range(11, 15):
        rows.append([f"2026-01-{number:02d}T08:00:00+08:00", f"USER_ALPHA_{number:02d}", "view", "web"])
    return rows


def convention(name: str = "demo-commerce", stream_coverage: str = "full_stream") -> dict:
    return {
        "schema_version": "1.0",
        "name": name,
        "description": "测试用电商浏览—加购—支付事件约定",
        "source": {
            "kind": "event_detail",
            "time_column": "event_time",
            "event_column": "event_name",
            "timezone": "Asia/Shanghai",
            "stream_coverage": stream_coverage,
        },
        "entities": {
            "user": {"column": "user_id", "label": "用户"},
        },
        "events": {
            "view": {"label": "浏览商品", "value": "view"},
            "cart": {"label": "加入购物车", "value": "cart"},
            "pay": {"label": "支付成功", "value": "pay"},
            "help_click": {"label": "点击帮助", "value": "help_click"},
            "search": {"label": "搜索", "value": "search"},
        },
        "dimensions": {
            "channel": {"label": "渠道", "column": "channel", "max_groups": 8},
        },
    }


def draft_document(
    input_path: Path,
    project_name: str = "demo-commerce",
    stream_coverage: str = "full_stream",
    steps: list[dict] | None = None,
) -> dict:
    chosen_steps = steps or [
        {"id": "view", "event": "view", "label": "浏览商品"},
        {"id": "cart", "event": "cart", "label": "加入购物车"},
        {"id": "pay", "event": "pay", "label": "支付成功"},
    ]
    return {
        "schema_version": "1.0",
        "status": "draft",
        "input": {"sha256": file_sha256(input_path)},
        "understanding": {
            "summary": "事件表记录用户从浏览商品、加入购物车到支付的先后行为。",
            "business_context": "评估购买路径中的主要流失环节，为后续体验排查提供优先级。",
            "entity": "user_id 表示同一用户；本分析以用户为实体跨事件匹配。",
            "event_semantics": {
                "view": "用户打开商品详情或商品列表并产生一次浏览。",
                "cart": "用户将商品加入购物车。",
                "pay": "用户完成一次支付成功记录。",
                "help_click": "用户点击帮助入口，仅作为流失后的可能后续事件。",
                "search": "用户发起站内搜索，仅作为流失后的可能后续事件。",
            },
            "time_semantics": "event_time 按 Asia/Shanghai 解释；分析窗口和同一时间戳严格先后规则以计划为准。",
            "facts": [
                "事件列包含 view、cart、pay、help_click、search。",
                "user_id、event_time 与 event_name 均无缺失。",
            ],
            "inferences": [
                "view→cart→pay 可表示一条商品购买漏斗，但该业务含义仍需确认。",
            ],
            "assumptions": [
                "同一用户跨场次行为可在转化窗口内连续匹配。",
            ],
            "data_quality": [
                "存在支付早于加购的倒序记录，严格顺序规则不会把倒序事件倒推为有效步骤。",
                "存在渠道在时段内不一致的用户，分群时单列为“同实体多值冲突”。",
                "观察截止附近存在转化窗口尚未结束的用户，主分母将排除这些未成熟队列。",
            ],
            "limits": [
                "漏斗是观察性描述，不用于因果推断或实验显著性判断。",
                "事件流覆盖在项目约定中声明；若不声明 full_stream，则不判断流失后去向。",
            ],
        },
        "project": {
            "mode": "new",
            "name": project_name,
            "proposed_convention": convention(project_name, stream_coverage),
        },
        "analysis": {
            "title": "浏览—加购—支付转化漏斗",
            "question": "用户从浏览商品到完成支付，主要在哪一步流失？",
            "entity": "user",
            "steps": chosen_steps,
            "analysis_window": {
                "start": "2026-01-01T00:00:00+08:00",
                "entry_end": "2026-01-31T23:00:00+08:00",
                "observation_end": "2026-01-31T23:59:59+08:00",
            },
            "conversion_window_days": 3,
            "breakdowns": ["channel"],
            "min_group_denominator": 3,
            "post_dropoff_path": True,
        },
    }


def write_yaml(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
        newline="\n",
    )


def prepare_confirmed(
    tmp_path: Path,
    *,
    rows: list[list[str]] | None = None,
    project_name: str = "demo-commerce",
    stream_coverage: str = "full_stream",
    steps: list[dict] | None = None,
    input_name: str = "events.csv",
) -> dict[str, Path]:
    input_path = tmp_path / input_name
    selected_rows = rows or commerce_rows()
    if input_path.suffix.lower() == ".xlsx":
        frame = pd.DataFrame(
            selected_rows,
            columns=["event_time", "user_id", "event_name", "channel"],
        )
        frame.to_excel(input_path, index=False, engine="openpyxl")
    else:
        write_csv(input_path, selected_rows)
    draft_path = tmp_path / "run" / "plan.draft.yaml"
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml(
        draft_path,
        draft_document(
            input_path,
            project_name=project_name,
            stream_coverage=stream_coverage,
            steps=steps,
        ),
    )
    projects_dir = tmp_path / "projects"
    run_dir = tmp_path / "run"
    assert main(
        [
            "confirm-plan",
            "--draft",
            str(draft_path),
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    return {
        "input": input_path,
        "draft": draft_path,
        "projects": projects_dir,
        "run": run_dir,
        "plan": run_dir / "plan.yaml",
        "confirmation": run_dir / "confirmation.json",
    }


def test_end_to_end_full_stream_and_hard_isolation(tmp_path: Path) -> None:
    input_path = tmp_path / "events.csv"
    write_csv(input_path, commerce_rows())
    projects_dir = tmp_path / "projects"
    run_dir = tmp_path / "run"
    draft_path = run_dir / "plan.draft.yaml"
    run_dir.mkdir()
    write_yaml(draft_path, draft_document(input_path))

    assert main(
        [
            "match-project",
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    matches = json.loads((run_dir / "project_matches.json").read_text(encoding="utf-8"))
    assert matches["decision"] == "new_project"

    assert main(["profile", "--input", str(input_path), "--out-dir", str(run_dir)]) == 0
    profile = json.loads((run_dir / "profile.json").read_text(encoding="utf-8"))
    assert profile["rows"] == len(commerce_rows())
    assert "event_name" in profile["candidate_roles"]["event_columns"]

    assert main(
        [
            "check-draft",
            "--draft",
            str(draft_path),
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    assert not (projects_dir / "demo-commerce.yaml").exists()
    summary = (run_dir / "draft_summary.md").read_text(encoding="utf-8")
    assert "我对项目的理解" in summary
    assert "浏览商品 → 加入购物车 → 支付成功" in summary

    # draft 本身绝不可执行
    assert main(
        [
            "run",
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--plan",
            str(draft_path),
            "--out-dir",
            str(run_dir),
        ]
    ) != 0
    assert not (run_dir / "report.html").exists()

    assert main(
        [
            "confirm-plan",
            "--draft",
            str(draft_path),
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    assert (projects_dir / "demo-commerce.yaml").exists()
    assert (run_dir / "plan.yaml").exists()
    assert (run_dir / "confirmation.json").exists()

    assert main(
        [
            "match-project",
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    matches = json.loads((run_dir / "project_matches.json").read_text(encoding="utf-8"))
    assert matches["decision"] == "reuse"
    assert matches["compatible_projects"][0]["name"] == "demo-commerce"

    assert main(
        [
            "run",
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--plan",
            str(run_dir / "plan.yaml"),
            "--out-dir",
            str(run_dir),
        ]
    ) == 0
    evidence = json.loads((run_dir / "evidence.json").read_text(encoding="utf-8"))
    stages = [item for item in evidence["items"] if item["kind"] == "stage"]
    transitions = [item for item in evidence["items"] if item["kind"] == "transition"]
    quality = next(item for item in evidence["items"] if item["kind"] == "quality")
    lag = next(item for item in evidence["items"] if item["kind"] == "lag")
    path = next(item for item in evidence["items"] if item["kind"] == "post_dropoff")
    trend = next(item for item in evidence["items"] if item["kind"] == "trend")
    summaries = [item for item in evidence["items"] if item["kind"] == "segment_summary"]
    groups = [item for item in evidence["items"] if item["kind"] == "segment_group"]

    assert evidence["summary"]["entry_count"] == 11
    assert [item["reached_n"] for item in stages] == [11, 6, 3]
    assert [item["dropoff_n"] for item in transitions] == [5, 3]
    assert transitions[0]["dropoff_rate"] == 5 / 11
    assert transitions[1]["dropoff_rate"] == 0.5
    assert quality["excluded_immature_entries"] == 1
    assert quality["excluded_without_step_one"] == 1
    assert lag["availability"] == "available"
    assert lag["converted_n"] == 3
    assert lag["p50_hours"] == 2.0
    assert trend["availability"] == "available"
    assert sum(item["entry_n"] for item in trend["cohorts"]) == 11
    assert path["availability"] == "available"
    assert path["stages"][0]["recorded_next_n"] == 1
    assert path["stages"][0]["top_next_events"][0]["event_label"] == "search"
    assert path["stages"][1]["top_next_events"][0]["event_label"] == "help_click"
    assert summaries[0]["adequate_group_count"] == 2
    assert sum(item["entry_n"] for item in groups) == 11
    assert any(item["group_label"] == "同实体多值冲突" for item in groups)

    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["highlights"]["weakest_transition_id"] == "FUNNEL.TRANS.02.03"
    assert report["highlights"]["largest_loss_transition_id"] == "FUNNEL.TRANS.01.02"
    assert all(
        claim["evidence_ids"]
        for section in ("findings", "limitations", "recommendations")
        for claim in report[section]
    )
    validation = json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))
    assert validation["ok"] is True
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"]["report.html"] == file_sha256(run_dir / "report.html")

    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert 'data-report-ready="true"' in html
    assert 'data-chart="funnel"' in html
    assert 'data-chart="loss"' in html
    assert 'data-chart="lag"' in html
    assert 'data-chart="trend"' in html
    assert 'data-chart="segment-channel"' in html
    assert "USER_ALPHA_01" not in html
    assert "http://" not in html and "https://" not in html
    assert "同实体多值冲突" in html
    assert (run_dir / "delivery_summary.md").exists()

    # 正式化后改动计划，run 拒绝执行并清除旧报告，避免交付过期结果
    with (run_dir / "plan.yaml").open("a", encoding="utf-8") as handle:
        handle.write("\n# changed after confirmation\n")
    assert main(
        [
            "run",
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--plan",
            str(run_dir / "plan.yaml"),
            "--out-dir",
            str(run_dir),
        ]
    ) != 0
    failed = json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))
    assert failed["ok"] is False
    assert "确认后被改动" in failed["errors"][0]
    assert not (run_dir / "report.html").exists()


def test_funnel_only_does_not_block_core_report(tmp_path: Path) -> None:
    paths = prepare_confirmed(
        tmp_path,
        project_name="demo-funnel-only",
        stream_coverage="funnel_only",
    )
    assert main(
        [
            "run",
            "--input",
            str(paths["input"]),
            "--projects-dir",
            str(paths["projects"]),
            "--plan",
            str(paths["plan"]),
            "--out-dir",
            str(paths["run"]),
        ]
    ) == 0
    evidence = json.loads((paths["run"] / "evidence.json").read_text(encoding="utf-8"))
    path = next(item for item in evidence["items"] if item["kind"] == "post_dropoff")
    report = json.loads((paths["run"] / "report.json").read_text(encoding="utf-8"))
    html = (paths["run"] / "report.html").read_text(encoding="utf-8")
    assert evidence["summary"]["entry_count"] == 11
    assert path["availability"] == "not_applicable"
    assert path["stages"] == []
    assert any(
        claim["template"] == "post_dropoff_unavailable"
        for claim in report["limitations"]
    )
    assert "当前数据不支持判断流失后的去向" in html
    assert 'data-chart="post-dropoff"' not in html


def test_full_stream_without_post_events_is_not_treated_as_absence(tmp_path: Path) -> None:
    rows = [
        ["2026-01-01T10:00:00+08:00", "USER_SILENT_01", "view", "web"],
        ["2026-01-02T10:00:00+08:00", "USER_SILENT_02", "view", "web"],
        ["2026-01-03T10:00:00+08:00", "USER_SILENT_03", "view", "app"],
    ]
    paths = prepare_confirmed(
        tmp_path,
        rows=rows,
        project_name="demo-silent-stream",
        stream_coverage="full_stream",
    )
    assert main(
        [
            "run",
            "--input",
            str(paths["input"]),
            "--projects-dir",
            str(paths["projects"]),
            "--plan",
            str(paths["plan"]),
            "--out-dir",
            str(paths["run"]),
        ]
    ) == 0
    evidence = json.loads((paths["run"] / "evidence.json").read_text(encoding="utf-8"))
    path = next(item for item in evidence["items"] if item["kind"] == "post_dropoff")
    report = json.loads((paths["run"] / "report.json").read_text(encoding="utf-8"))
    html = (paths["run"] / "report.html").read_text(encoding="utf-8")
    assert [stage["reached_n"] for stage in evidence["items"] if stage["kind"] == "stage"] == [3, 0, 0]
    assert path["availability"] == "observed_no_recorded_event"
    assert sum(stage["dropped_n"] for stage in path["stages"]) == 3
    assert any(
        claim["template"] == "post_dropoff_absent"
        for claim in report["findings"]
    )
    assert "不能推断实体未继续操作" in html


def test_tampered_evidence_claim_and_html_are_rejected(tmp_path: Path) -> None:
    paths = prepare_confirmed(tmp_path)
    project = load_yaml(paths["projects"] / "demo-commerce.yaml")
    plan = load_yaml(paths["plan"])
    analysis = {
        key: plan[key]
        for key in (
            "title",
            "question",
            "entity",
            "steps",
            "analysis_window",
            "conversion_window_days",
            "breakdowns",
            "min_group_denominator",
            "post_dropoff_path",
        )
    }
    frame = read_events_for_project(paths["input"], project)
    evidence = prepare_and_compute_evidence(
        frame,
        project,
        analysis,
        {
            "input_sha256": file_sha256(paths["input"]),
            "plan_sha256": file_sha256(paths["plan"]),
            "project_sha256": file_sha256(paths["projects"] / "demo-commerce.yaml"),
        },
    )
    assert validate_evidence(evidence) == []
    report = build_report(evidence)
    assert validate_report(report, evidence) == []
    document = render_html(evidence, report, ROOT / "assets" / "funnel_report")
    assert validate_html(document, evidence, report) == []

    tampered_evidence = copy.deepcopy(evidence)
    stage = next(item for item in tampered_evidence["items"] if item["evidence_id"] == "FUNNEL.STAGE.02")
    stage["reached_n"] += 1
    assert any("step_conversion" in error or "stage" in error for error in validate_evidence(tampered_evidence))

    tampered_report = copy.deepcopy(report)
    tampered_report["findings"][0]["text"] = "手工改写的结论"
    assert any("无法由证据" in error or "复算" in error for error in validate_report(tampered_report, evidence))

    broken_html = document.replace('data-chart="funnel"', 'data-chart="removed"', 1)
    broken_html = broken_html.replace("证据已校验", "已通过", 1)
    html_errors = validate_html(broken_html, evidence, report)
    assert any("funnel" in error for error in html_errors)


def test_confirm_checks_semantics_and_does_not_write_project_on_failure(tmp_path: Path) -> None:
    input_path = tmp_path / "events.csv"
    write_csv(input_path, commerce_rows())
    draft = draft_document(input_path)
    del draft["understanding"]["event_semantics"]["cart"]
    draft_path = tmp_path / "run" / "plan.draft.yaml"
    write_yaml(draft_path, draft)
    projects_dir = tmp_path / "projects"
    assert main(
        [
            "check-draft",
            "--draft",
            str(draft_path),
            "--input",
            str(input_path),
            "--projects-dir",
            str(projects_dir),
            "--out-dir",
            str(tmp_path / "run"),
        ]
    ) != 0
    assert not (projects_dir / "demo-commerce.yaml").exists()
    check = json.loads((tmp_path / "run" / "draft_check.json").read_text(encoding="utf-8"))
    assert check["ok"] is False
    assert "event_semantics" in check["errors"][0]


def test_reuse_still_requires_a_new_draft_and_ambiguous_projects_are_not_auto_picked(
    tmp_path: Path,
) -> None:
    initial = prepare_confirmed(tmp_path, project_name="demo-reuse")
    project_path = initial["projects"] / "demo-reuse.yaml"
    project_hash_before = file_sha256(project_path)

    reuse_run = tmp_path / "reuse-run"
    reuse_draft = reuse_run / "plan.draft.yaml"
    reuse_doc = draft_document(initial["input"], project_name="demo-reuse")
    reuse_doc["project"] = {"mode": "reuse", "name": "demo-reuse"}
    reuse_doc["analysis"]["title"] = "复用约定后的第二次漏斗分析"
    write_yaml(reuse_draft, reuse_doc)
    assert main(
        [
            "check-draft",
            "--draft",
            str(reuse_draft),
            "--input",
            str(initial["input"]),
            "--projects-dir",
            str(initial["projects"]),
            "--out-dir",
            str(reuse_run),
        ]
    ) == 0
    assert not (reuse_run / "plan.yaml").exists()
    assert main(
        [
            "confirm-plan",
            "--draft",
            str(reuse_draft),
            "--input",
            str(initial["input"]),
            "--projects-dir",
            str(initial["projects"]),
            "--out-dir",
            str(reuse_run),
        ]
    ) == 0
    assert main(
        [
            "run",
            "--input",
            str(initial["input"]),
            "--projects-dir",
            str(initial["projects"]),
            "--plan",
            str(reuse_run / "plan.yaml"),
            "--out-dir",
            str(reuse_run),
        ]
    ) == 0
    assert file_sha256(project_path) == project_hash_before
    report = json.loads((reuse_run / "report.json").read_text(encoding="utf-8"))
    assert report["title"] == "复用约定后的第二次漏斗分析"

    duplicate = load_yaml(project_path)
    duplicate["name"] = "demo-reuse-copy"
    write_yaml(initial["projects"] / "demo-reuse-copy.yaml", duplicate)
    assert main(
        [
            "match-project",
            "--input",
            str(initial["input"]),
            "--projects-dir",
            str(initial["projects"]),
            "--out-dir",
            str(reuse_run),
        ]
    ) == 0
    matches = json.loads((reuse_run / "project_matches.json").read_text(encoding="utf-8"))
    assert matches["decision"] == "ambiguous"
    assert len(matches["compatible_projects"]) == 2


def test_xlsx_input_runs_end_to_end(tmp_path: Path) -> None:
    paths = prepare_confirmed(
        tmp_path,
        project_name="demo-xlsx",
        input_name="events.xlsx",
    )
    assert main(
        [
            "run",
            "--input",
            str(paths["input"]),
            "--projects-dir",
            str(paths["projects"]),
            "--plan",
            str(paths["plan"]),
            "--out-dir",
            str(paths["run"]),
        ]
    ) == 0
    validation = json.loads((paths["run"] / "validation.json").read_text(encoding="utf-8"))
    assert validation["ok"] is True
    assert (paths["run"] / "report.html").exists()


def test_input_and_project_changes_after_confirmation_are_rejected(tmp_path: Path) -> None:
    input_case = prepare_confirmed(tmp_path / "input-case", project_name="demo-input-hash")
    with input_case["input"].open("a", encoding="utf-8", newline="") as handle:
        handle.write("\n")
    assert main(
        [
            "run",
            "--input",
            str(input_case["input"]),
            "--projects-dir",
            str(input_case["projects"]),
            "--plan",
            str(input_case["plan"]),
            "--out-dir",
            str(input_case["run"]),
        ]
    ) != 0
    input_validation = json.loads((input_case["run"] / "validation.json").read_text(encoding="utf-8"))
    assert input_validation["ok"] is False
    assert "输入" in input_validation["errors"][0]
    assert not (input_case["run"] / "report.html").exists()

    project_case = prepare_confirmed(tmp_path / "project-case", project_name="demo-project-hash")
    with (project_case["projects"] / "demo-project-hash.yaml").open("a", encoding="utf-8") as handle:
        handle.write("\n# changed after confirmation\n")
    assert main(
        [
            "run",
            "--input",
            str(project_case["input"]),
            "--projects-dir",
            str(project_case["projects"]),
            "--plan",
            str(project_case["plan"]),
            "--out-dir",
            str(project_case["run"]),
        ]
    ) != 0
    project_validation = json.loads(
        (project_case["run"] / "validation.json").read_text(encoding="utf-8")
    )
    assert project_validation["ok"] is False
    assert "项目约定" in project_validation["errors"][0]


def test_left_join_matching_cannot_skip_a_missed_step(tmp_path: Path) -> None:
    input_path = tmp_path / "skip-events.csv"
    rows = [
        ["2026-01-01T10:00:00+08:00", "USER_FULL_01", "view", "web"],
        ["2026-01-01T11:00:00+08:00", "USER_FULL_01", "cart", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_FULL_01", "pay", "web"],
        ["2026-01-01T13:00:00+08:00", "USER_FULL_01", "share", "web"],
        ["2026-01-01T10:00:00+08:00", "USER_SKIP_02", "view", "web"],
        ["2026-01-01T11:00:00+08:00", "USER_SKIP_02", "pay", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_SKIP_02", "share", "web"],
        ["2026-01-01T10:00:00+08:00", "USER_STOP_03", "view", "web"],
        ["2026-01-01T11:00:00+08:00", "USER_STOP_03", "cart", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_STOP_03", "share", "web"],
        ["2026-01-01T10:00:00+08:00", "USER_TIE_04", "view", "web"],
        ["2026-01-01T11:00:00+08:00", "USER_TIE_04", "cart", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_TIE_04", "pay", "web"],
        ["2026-01-01T12:00:00+08:00", "USER_TIE_04", "share", "web"],
    ]
    write_csv(input_path, rows)
    project = convention("skip-regression")
    project["events"]["share"] = {"label": "分享", "value": "share"}
    analysis = {
        "title": "跳步回归",
        "question": "未命中步骤是否会被错误跳过？",
        "entity": "user",
        "steps": [
            {"id": "view", "event": "view", "label": "浏览"},
            {"id": "cart", "event": "cart", "label": "加购"},
            {"id": "pay", "event": "pay", "label": "支付"},
            {"id": "share", "event": "share", "label": "分享"},
        ],
        "analysis_window": {
            "start": "2026-01-01T00:00:00+08:00",
            "entry_end": "2026-01-20T00:00:00+08:00",
            "observation_end": "2026-01-31T23:59:59+08:00",
        },
        "conversion_window_days": 3,
        "breakdowns": [],
        "min_group_denominator": 1,
        "post_dropoff_path": False,
    }
    evidence = prepare_and_compute_evidence(
        pd.read_csv(input_path),
        project,
        analysis,
        {
            "input_sha256": "0" * 64,
            "plan_sha256": "0" * 64,
            "project_sha256": "0" * 64,
        },
    )
    stages = [item for item in evidence["items"] if item["kind"] == "stage"]
    assert [item["reached_n"] for item in stages] == [4, 3, 2, 1]
    assert validate_evidence(evidence) == []

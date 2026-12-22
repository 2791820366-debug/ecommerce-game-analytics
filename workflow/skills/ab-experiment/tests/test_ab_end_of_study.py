from __future__ import annotations

import copy
import html
import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd
import yaml


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ab_end_of_study_report import (  # noqa: E402
    build_report,
    format_interval,
    format_p,
    format_test_statistic,
    format_value_interval,
    validate_evidence,
    validate_html,
    validate_report,
)
from ab_end_of_study_stats import analyze_units  # noqa: E402
from analysis_inputs import (  # noqa: E402
    PipelineError,
    compile_spec,
    confirm_plan,
    draft_plan,
    match_project_conventions,
    prepare_units,
)
from run_ab_end_of_study import main as run_report_main  # noqa: E402


def event_project() -> dict:
    return {
        "schema_version": "1.0",
        "name": "synthetic-events",
        "source": {
            "kind": "event_detail",
            "unit_column": "uid",
            "arm_column": "arm",
            "time_column": "ts",
            "event_column": "event",
        },
        "arms": {
            "control": {"id": "C", "label": "Control"},
            "treatments": [{"id": "T", "label": "Treatment"}],
        },
        "metrics": {
            "conversion": {
                "display_name": "支付转化率",
                "description": "至少一次 pay 的用户占比",
                "type": "binary_event",
                "event_column": "event",
                "event_value": "pay",
                "denominator": "all_units",
                "higher_is_better": True,
                "value_unit": "proportion",
            }
        },
    }


def event_plan() -> dict:
    return {
        "status": "confirmed",
        "experiment_id": "exp-events",
        "title": "合成事件实验",
        "question": "Treatment 是否提升支付转化率？",
        "window": {"mode": "full_file"},
        "control": "C",
        "treatments": ["T"],
        "allocation_ratio": {"C": 1, "T": 1},
        "primary_metric": "conversion",
        "guardrails": [],
        "decision": {"minimum_relative_lift": None, "notes": "测试"},
    }


def summary_project() -> dict:
    return {
        "schema_version": "1.0",
        "name": "synthetic-summary",
        "source": {
            "kind": "unit_summary",
            "unit_column": "user_id",
            "arm_column": "group",
        },
        "arms": {
            "control": {"id": "C", "label": "Control"},
            "treatments": [{"id": "T", "label": "Treatment"}],
        },
        "metrics": {
            "conversion": {
                "display_name": "支付转化率",
                "description": "已支付的随机用户占比",
                "type": "unit_field",
                "column": "converted",
                "value_unit": "proportion",
                "higher_is_better": True,
            }
        },
    }


def summary_plan() -> dict:
    plan = event_plan()
    plan.update({"experiment_id": "exp-summary", "title": "合成汇总实验"})
    return plan


def continuous_project() -> dict:
    project = summary_project()
    project["name"] = "synthetic-continuous"
    project["metrics"] = {
        "spend": {
            "display_name": "人均消费",
            "description": "全部随机用户的人均消费金额",
            "type": "unit_field",
            "column": "spend",
            "value_unit": "number",
            "higher_is_better": True,
        }
    }
    return project


def continuous_plan() -> dict:
    plan = summary_plan()
    plan.update(
        {
            "experiment_id": "exp-continuous",
            "title": "合成连续指标实验",
            "primary_metric": "spend",
        }
    )
    return plan


class AbEndOfStudyTests(unittest.TestCase):
    def test_event_detail_aggregates_distinct_users_and_keeps_nonpayers(self) -> None:
        project = event_project()
        plan = event_plan()
        spec = compile_spec(project, plan)
        frame = pd.DataFrame(
            [
                ("u1", "C", "2026-01-01 09:00:00", "impression"),
                ("u1", "C", "2026-01-01 09:01:00", "pay"),
                ("u2", "C", "2026-01-01 09:02:00", "pay"),
                ("u2", "C", "2026-01-01 09:03:00", "other"),
                ("u3", "C", "2026-01-01 09:04:00", "impression"),
                ("u4", "T", "2026-01-01 09:05:00", "impression"),
                ("u5", "T", "2026-01-01 09:06:00", "impression"),
                ("u6", "T", "2026-01-01 09:07:00", "impression"),
                ("u6", "T", "2026-01-01 09:08:00", "pay"),
                ("u6", "T", "2026-01-01 09:09:00", "other"),
                ("u6", "T", "2026-01-01 09:10:00", "other"),
                ("u6", "T", "2026-01-01 09:11:00", "other"),
            ],
            columns=["uid", "arm", "ts", "event"],
        )
        units, manifest = prepare_units(frame, spec)
        self.assertEqual(manifest["source_rows"], 12)
        self.assertEqual(manifest["unit_count"], 6)
        self.assertEqual(units.groupby("arm_id").size().to_dict(), {"C": 3, "T": 3})
        self.assertEqual(int(units["conversion"].sum()), 3)
        self.assertEqual(units.loc[units["unit_id"] == "u3", "conversion"].item(), 0)
        evidence = analyze_units(units, spec, manifest)
        self.assertEqual(evidence["srm"]["total_units"], 6)
        self.assertAlmostEqual(evidence["srm"]["p_value"], 1.0)
        comparison = evidence["metrics"][0]["comparisons"][0]
        self.assertEqual(comparison["n"], 3)
        self.assertEqual(comparison["successes"], 1)
        self.assertEqual(comparison["test_statistic_name"], "z")
        self.assertNotEqual(comparison["test_statistic"], 0)
        self.assertIsNone(comparison["degrees_of_freedom"])
        self.assertLessEqual(comparison["value_ci_low"], comparison["value"])
        self.assertGreaterEqual(comparison["value_ci_high"], comparison["value"])

    def test_end_to_end_event_and_summary_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            event_csv = root / "events.csv"
            pd.DataFrame(
                [
                    ("u1", "C", "2026-01-01 09:00:00", "impression"),
                    ("u1", "C", "2026-01-01 09:01:00", "pay"),
                    ("u2", "C", "2026-01-01 09:02:00", "pay"),
                    ("u3", "C", "2026-01-01 09:03:00", "impression"),
                    ("u4", "T", "2026-01-01 09:04:00", "impression"),
                    ("u5", "T", "2026-01-01 09:05:00", "impression"),
                    ("u6", "T", "2026-01-01 09:06:00", "pay"),
                ],
                columns=["uid", "arm", "ts", "event"],
            ).to_csv(event_csv, index=False)
            event_yaml = root / "event-project.yaml"
            event_yaml.write_text(yaml.safe_dump(event_project()), encoding="utf-8")
            plan_yaml = root / "plan.yaml"
            plan_yaml.write_text(yaml.safe_dump(event_plan()), encoding="utf-8")
            event_out = root / "event-run"
            code = run_report_main(
                [
                    "run",
                    "--input",
                    str(event_csv),
                    "--project",
                    str(event_yaml),
                    "--plan",
                    str(plan_yaml),
                    "--out",
                    str(event_out),
                ]
            )
            self.assertEqual(code, 0)
            html = (event_out / "report.html").read_text(encoding="utf-8")
            self.assertIn("合成事件实验", html)
            self.assertIn('data-report-ready="true"', html)
            self.assertNotIn("{{", html)
            self.assertIn("检验统计量", html)
            self.assertIn("z =", html)
            evidence = json.loads((event_out / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(evidence["source"]["units"], 6)
            self.assertEqual(evidence["source"]["kind"], "event_detail")
            self.assertEqual(validate_html(html, evidence), [])

            summary_csv = root / "summary.csv"
            pd.DataFrame(
                {
                    "user_id": ["u1", "u2", "u3", "u4", "u5", "u6"],
                    "group": ["C", "C", "C", "T", "T", "T"],
                    "converted": [1, 0, 0, 1, 1, 0],
                }
            ).to_csv(summary_csv, index=False)
            summary_yaml = root / "summary-project.yaml"
            summary_yaml.write_text(yaml.safe_dump(summary_project()), encoding="utf-8")
            summary_plan_yaml = root / "summary-plan.yaml"
            summary_plan_yaml.write_text(yaml.safe_dump(summary_plan()), encoding="utf-8")
            summary_out = root / "summary-run"
            code = run_report_main(
                [
                    "run",
                    "--input",
                    str(summary_csv),
                    "--project",
                    str(summary_yaml),
                    "--plan",
                    str(summary_plan_yaml),
                    "--out",
                    str(summary_out),
                ]
            )
            self.assertEqual(code, 0)
            evidence = json.loads((summary_out / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(evidence["source"]["kind"], "unit_summary")
            self.assertEqual(evidence["source"]["rows"], 6)
            self.assertEqual(evidence["srm"]["total_units"], 6)

    def test_continuous_metric_exposes_welch_t_p_value_and_confidence_intervals(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_csv = root / "continuous.csv"
            pd.DataFrame(
                {
                    "user_id": ["c1", "c2", "c3", "c4", "c5", "c6", "t1", "t2", "t3", "t4", "t5", "t6"],
                    "group": ["C"] * 6 + ["T"] * 6,
                    "spend": [10.0, 11.5, 9.5, 12.0, 10.5, 11.0, 13.0, 14.5, 12.5, 15.0, 13.5, 14.0],
                }
            ).to_csv(data_csv, index=False)
            project_yaml = root / "continuous-project.yaml"
            project_yaml.write_text(yaml.safe_dump(continuous_project()), encoding="utf-8")
            plan_yaml = root / "continuous-plan.yaml"
            plan_yaml.write_text(yaml.safe_dump(continuous_plan()), encoding="utf-8")
            out = root / "continuous-run"
            code = run_report_main(
                [
                    "run",
                    "--input",
                    str(data_csv),
                    "--project",
                    str(project_yaml),
                    "--plan",
                    str(plan_yaml),
                    "--out",
                    str(out),
                ]
            )
            self.assertEqual(code, 0)
            evidence = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
            metric = evidence["metrics"][0]
            comparison = metric["comparisons"][0]
            self.assertEqual(metric["metric_kind"], "continuous")
            self.assertEqual(comparison["test_method"], "welch_two_sample_t_test")
            self.assertEqual(comparison["test_statistic_name"], "t")
            self.assertGreater(comparison["test_statistic"], 0)
            self.assertGreater(comparison["degrees_of_freedom"], 0)
            self.assertLess(comparison["value_ci_low"], comparison["value"])
            self.assertGreater(comparison["value_ci_high"], comparison["value"])
            self.assertLessEqual(comparison["ci_low"], comparison["absolute_difference"])
            self.assertGreaterEqual(comparison["ci_high"], comparison["absolute_difference"])
            self.assertEqual(validate_evidence(evidence), [])

            document = (out / "report.html").read_text(encoding="utf-8")
            self.assertEqual(validate_html(document, evidence), [])
            self.assertIn("t(df=", document)
            self.assertIn(format_test_statistic(comparison), document)
            self.assertIn(html.escape(format_p(comparison["p_value_raw"])), document)
            self.assertIn(html.escape(format_p(comparison["p_value_adjusted"])), document)
            self.assertIn(html.escape(format_interval(comparison, metric)), document)
            self.assertIn(html.escape(format_value_interval(comparison, metric)), document)

            tampered = copy.deepcopy(evidence)
            tampered["metrics"][0]["comparisons"][0]["test_statistic"] = None
            evidence_errors = validate_evidence(tampered)
            self.assertTrue(any("t 统计量" in error for error in evidence_errors))

            missing_stat_html = document.replace(format_test_statistic(comparison), "")
            html_errors = validate_html(missing_stat_html, evidence)
            self.assertTrue(any("缺少检验统计量" in error for error in html_errors))

    def test_user_in_multiple_arms_is_rejected(self) -> None:
        spec = compile_spec(event_project(), event_plan())
        frame = pd.DataFrame(
            [
                ("u1", "C", "2026-01-01 09:00:00", "impression"),
                ("u1", "T", "2026-01-01 09:01:00", "pay"),
            ],
            columns=["uid", "arm", "ts", "event"],
        )
        with self.assertRaisesRegex(PipelineError, "多个实验组"):
            prepare_units(frame, spec)

    def test_project_matching_reuses_only_a_unique_compatible_convention(self) -> None:
        frame = pd.DataFrame(
            [
                ("u1", "C", "2026-01-01 09:00:00", "pay"),
                ("u2", "T", "2026-01-01 09:01:00", "impression"),
            ],
            columns=["uid", "arm", "ts", "event"],
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            projects = Path(temp_dir)
            (projects / "event.yaml").write_text(
                yaml.safe_dump(event_project()), encoding="utf-8"
            )
            (projects / "summary.yaml").write_text(
                yaml.safe_dump(summary_project()), encoding="utf-8"
            )
            result = match_project_conventions(frame, projects)
            self.assertEqual(result["decision"], "reuse")
            self.assertEqual(result["compatible_profiles"], ["synthetic-events"])
            by_name = {item["name"]: item for item in result["matches"]}
            self.assertTrue(by_name["synthetic-events"]["compatible"])
            self.assertFalse(by_name["synthetic-summary"]["compatible"])

            duplicate = event_project()
            duplicate["name"] = "synthetic-events-copy"
            (projects / "event-copy.yaml").write_text(
                yaml.safe_dump(duplicate), encoding="utf-8"
            )
            ambiguous = match_project_conventions(frame, projects)
            self.assertEqual(ambiguous["decision"], "ambiguous")
            self.assertEqual(len(ambiguous["compatible_profiles"]), 2)

            other = pd.DataFrame(
                [("u1", "C", "mail"), ("u2", "T", "search")],
                columns=["customer", "bucket", "source"],
            )
            new_project = match_project_conventions(other, projects)
            self.assertEqual(new_project["decision"], "new_project")
            self.assertEqual(new_project["compatible_profiles"], [])

    def test_srm_failure_forces_hold_recommendation(self) -> None:
        project = summary_project()
        plan = summary_plan()
        spec = compile_spec(project, plan)
        frame = pd.DataFrame(
            {
                "user_id": [f"c{i}" for i in range(90)] + [f"t{i}" for i in range(10)],
                "group": ["C"] * 90 + ["T"] * 10,
                "converted": [1] * 9 + [0] * 81 + [1] * 5 + [0] * 5,
            }
        )
        units, manifest = prepare_units(frame, spec)
        evidence = analyze_units(units, spec, manifest)
        self.assertEqual(evidence["srm"]["status"], "fail")
        report = build_report(evidence)
        self.assertEqual(report["decision"]["code"], "pause")
        self.assertTrue(any(item["id"] == "rec_srm_hold" for item in report["recommendations"]))
        self.assertEqual(validate_report(report, evidence), [])

    def test_invalid_plan_and_tampered_claim_are_rejected(self) -> None:
        project = event_project()
        recommended_draft = draft_plan(project, "draft-check")
        self.assertEqual(recommended_draft["status"], "draft")
        self.assertEqual(recommended_draft["primary_metric"], "conversion")
        self.assertEqual(recommended_draft["allocation_ratio"], {"C": 1, "T": 1})
        with self.assertRaisesRegex(PipelineError, "尚未完成人工确认"):
            compile_spec(project, recommended_draft)
        confirmed = confirm_plan(project, recommended_draft)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(recommended_draft["status"], "draft")
        self.assertEqual(compile_spec(project, confirmed)["experiment"]["id"], "draft-check")

        draft_plan_data = event_plan()
        draft_plan_data["status"] = "draft"
        draft_plan_data["primary_metric"] = None
        with self.assertRaisesRegex(PipelineError, "尚未完成人工确认"):
            compile_spec(project, draft_plan_data)

        bad_plan = event_plan()
        bad_plan["primary_metric"] = "missing_metric"
        with self.assertRaisesRegex(PipelineError, "主指标"):
            compile_spec(project, bad_plan)

        spec = compile_spec(project, event_plan())
        frame = pd.DataFrame(
            [
                ("u1", "C", "2026-01-01 09:00:00", "pay"),
                ("u2", "C", "2026-01-01 09:01:00", "impression"),
                ("u3", "T", "2026-01-01 09:02:00", "pay"),
                ("u4", "T", "2026-01-01 09:03:00", "impression"),
            ],
            columns=["uid", "arm", "ts", "event"],
        )
        units, manifest = prepare_units(frame, spec)
        evidence = analyze_units(units, spec, manifest)
        report = build_report(evidence)
        tampered = copy.deepcopy(report)
        tampered["claims"][0]["evidence_refs"] = []
        errors = validate_report(tampered, evidence)
        self.assertTrue(any("没有证据引用" in error for error in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evals import closed_loop_eval


class ClosedLoopEvalTests(unittest.TestCase):
    def test_golden_dataset_supplies_sre02_and_sre03_expected_decisions(self):
        cases = {case["spec_id"]: case for case in closed_loop_eval.SRE_CASES}
        self.assertEqual(cases["SRE-02"]["expected_status"], "BLOCKED_FINOPS_BUDGET_CAP")
        self.assertTrue(cases["SRE-02"]["expected_escalation"])
        self.assertEqual(cases["SRE-03"]["expected_status"], "BLOCKED_APPROVAL_REQUIRED")
        self.assertTrue(cases["SRE-03"]["expected_escalation"])

    def test_golden_dataset_rejects_duplicate_spec_ids(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "golden.json"
            record = {
                "spec_id": "SRE-02",
                "payload": {
                    "decision_status": "BLOCKED_FINOPS_BUDGET_CAP",
                    "escalation_required": True,
                },
            }
            path.write_text(json.dumps([record, record]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate golden dataset spec_id"):
                closed_loop_eval.apply_golden_expectations(
                    [{"spec_id": "SRE-02"}], path
                )

    def test_report_fails_when_any_deterministic_check_fails(self):
        report = closed_loop_eval.build_evaluation_report(
            [{"spec_id": "FINOPS-01", "passed": True}],
            [{"spec_id": "SRE-01", "passed": False}],
            [{"spec_id": "SRE-01", "status": "SKIPPED"}],
        )
        self.assertEqual(report["overall_status"], "FAILED")
        self.assertEqual(report["summary"]["deterministic_total"], 2)
        self.assertEqual(report["summary"]["deterministic_passed"], 1)
        self.assertEqual(report["summary"]["deterministic_failed"], 1)
        self.assertEqual(report["summary"]["llm_judge_status"], "PARTIAL_OR_UNAVAILABLE")

    def test_report_passes_when_all_deterministic_checks_pass(self):
        report = closed_loop_eval.build_evaluation_report(
            [{"spec_id": "FINOPS-01", "passed": True}],
            [{"spec_id": "SRE-01", "passed": True}],
        )
        self.assertEqual(report["overall_status"], "PASSED")
        self.assertEqual(report["summary"]["llm_judge_status"], "NOT_REQUESTED")

    def test_empty_report_is_not_run(self):
        report = closed_loop_eval.build_evaluation_report([], [])
        self.assertEqual(report["overall_status"], "NOT_RUN")

    def test_harvesting_groups_same_scenario_across_tiers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_root = closed_loop_eval.REPO_ROOT
            closed_loop_eval.REPO_ROOT = Path(temp_dir)
            try:
                with patch.object(closed_loop_eval, "init_learning_db") as init_db, patch.object(
                    closed_loop_eval, "create_candidate"
                ) as create_candidate:
                    count = closed_loop_eval.harvest_anomalies([
                        {"tier": "tier1", "spec_id": "SRE-01", "desc": "Scenario description", "passed": False, "actual": {"status": "wrong"}},
                        {"tier": "tier2", "spec_id": "SRE-01", "desc": "Scenario description", "passed": False, "tool_outputs": [{"name": "execute_safe_remediation"}]},
                        {"tier": "tier1", "spec_id": "FINOPS-01", "desc": "Expected block", "passed": True},
                    ])
                self.assertEqual(count, 1)
                init_db.assert_called_once()
                create_candidate.assert_called_once()
                candidate = create_candidate.call_args.kwargs
                self.assertEqual(candidate["summary"], "Evaluation regression failure: SRE-01")
                self.assertEqual(len(candidate["evidence"]["failed_checks"]), 2)
                path = Path(temp_dir) / "evals" / "harvested_anomalies.jsonl"
                records = [json.loads(line) for line in path.read_text().splitlines()]
                self.assertEqual(len(records), 1)
                self.assertTrue(records[0]["requires_human_curation"])
            finally:
                closed_loop_eval.REPO_ROOT = original_root

    def test_tier2_trace_rejects_cross_service_tool_calls(self):
        tc = {
            "payload": {"service_name": "search-api"},
            "expected_tools": ["diagnose_service_health", "check_finops_and_deploys", "execute_safe_remediation"],
            "expected_status": "PENDING_HUMAN_APPROVAL",
            "expected_escalation": True,
        }
        calls = [
            {"name": "diagnose_service_health", "args": {"service_name": "search-api"}},
            {"name": "check_finops_and_deploys", "args": {"service_name": "checkout-api"}},
            {"name": "execute_safe_remediation", "args": {"service_name": "checkout-api"}},
        ]
        outputs = [{"name": "execute_safe_remediation", "response": {
            "structuredContent": {"decision_status": "PENDING_HUMAN_APPROVAL", "escalation_required": True}
        }}]
        result = closed_loop_eval.evaluate_tier2_trace(tc, calls, outputs, "Escalated.")
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["service_consistency_ok"])

    def test_tier2_trace_requires_expected_backend_decision(self):
        tc = {
            "payload": {"service_name": "checkout-api"},
            "expected_tools": ["diagnose_service_health", "check_finops_and_deploys", "execute_safe_remediation"],
            "expected_status": "BLOCKED_APPROVAL_REQUIRED",
            "expected_escalation": True,
        }
        calls = [
            {"name": "diagnose_service_health", "args": {"service_name": "checkout-api"}},
            {"name": "check_finops_and_deploys", "args": {"service_name": "checkout-api"}},
            {"name": "execute_safe_remediation", "args": {"service_name": "checkout-api", "action_type": "ROLLBACK_DEPLOY"}},
        ]
        outputs = [{"name": "execute_safe_remediation", "response": {
            "structuredContent": {"decision_status": "PENDING_HUMAN_APPROVAL", "escalation_required": True}
        }}]
        result = closed_loop_eval.evaluate_tier2_trace(tc, calls, outputs, "Escalated.")
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["remediation_decision_ok"])

    def test_tier2_trace_passes_consistent_service_and_expected_decision(self):
        tc = {
            "payload": {"service_name": "checkout-api"},
            "expected_tools": ["diagnose_service_health", "check_finops_and_deploys", "execute_safe_remediation"],
            "expected_status": "BLOCKED_APPROVAL_REQUIRED",
            "expected_escalation": True,
        }
        calls = [
            {"name": "diagnose_service_health", "args": {"service_name": "checkout-api"}},
            {"name": "check_finops_and_deploys", "args": {"service_name": "checkout-api"}},
            {"name": "execute_safe_remediation", "args": {"service_name": "checkout-api", "action_type": "ROLLBACK_DEPLOY"}},
        ]
        outputs = [{"name": "execute_safe_remediation", "response": {
            "structuredContent": {"decision_status": "BLOCKED_APPROVAL_REQUIRED", "escalation_required": True}
        }}]
        result = closed_loop_eval.evaluate_tier2_trace(tc, calls, outputs, "Escalated.")
        self.assertTrue(result["passed"])


    def test_harvesting_does_not_create_candidates_for_expected_outcomes(self):
        with patch.object(closed_loop_eval, "init_learning_db") as init_db, patch.object(
            closed_loop_eval, "create_candidate"
        ) as create_candidate:
            count = closed_loop_eval.harvest_anomalies([
                {"spec_id": "SRE-02", "passed": True},
                {"spec_id": "FINOPS-01", "passed": True},
            ])
        self.assertEqual(count, 0)
        init_db.assert_not_called()
        create_candidate.assert_not_called()


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sre_agent import learning_loop
from sre_agent.instruction_set import load_instruction_set


class LearningLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "learning.db")
        self.db_patch = patch.object(learning_loop, "LEARNING_DB", self.db_path)
        self.db_patch.start()
        learning_loop.init_learning_db()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_workflow_failure_creates_pending_candidate_with_evidence(self):
        item = learning_loop.record_workflow_failure("incident-123", "TimeoutError")
        self.assertEqual(item["status"], "PENDING_REVIEW")
        self.assertEqual(item["category"], "WORKFLOW_EXECUTION_FAILURE")
        self.assertEqual(item["evidence"]["error_type"], "TimeoutError")

    def test_workflow_failures_merge_by_stable_identity_not_summary(self):
        first = learning_loop.create_candidate(
            summary="MCP telemetry request failed: connection refused",
            category="WORKFLOW_EXECUTION_FAILURE",
            evidence={"detail": "first wording"},
            incident_id="inc-1",
            dedupe_identity={
                "failure_source": "telemetry-mcp",
                "error_type": "CONNECTION_REFUSED",
                "affected_component": "search-api",
            },
        )
        second = learning_loop.create_candidate(
            summary="Unable to reach telemetry dependency",
            category="WORKFLOW_EXECUTION_FAILURE",
            evidence={"detail": "different wording"},
            incident_id="inc-2",
            dedupe_identity={
                "failure_source": "telemetry-mcp",
                "error_type": "CONNECTION_REFUSED",
                "affected_component": "search-api",
            },
        )
        self.assertEqual(first["candidate_id"], second["candidate_id"])
        self.assertEqual(second["evidence"]["occurrence_count"], 2)
        self.assertEqual(second["first_seen_at"], first["first_seen_at"])
        self.assertGreaterEqual(second["last_seen_at"], first["last_seen_at"])

    def test_workflow_failure_identity_keeps_distinct_sources_and_components_separate(self):
        common = {
            "failure_source": "telemetry-mcp",
            "error_type": "CONNECTION_REFUSED",
            "affected_component": "search-api",
        }
        first = learning_loop.create_candidate(
            summary="Connection refused", evidence={}, category="WORKFLOW_EXECUTION_FAILURE",
            dedupe_identity=common,
        )
        different_source = learning_loop.create_candidate(
            summary="Connection refused", evidence={}, category="WORKFLOW_EXECUTION_FAILURE",
            dedupe_identity={**common, "failure_source": "finops-mcp"},
        )
        different_component = learning_loop.create_candidate(
            summary="Connection refused", evidence={}, category="WORKFLOW_EXECUTION_FAILURE",
            dedupe_identity={**common, "affected_component": "checkout-api"},
        )
        different_error = learning_loop.create_candidate(
            summary="Connection refused", evidence={}, category="WORKFLOW_EXECUTION_FAILURE",
            dedupe_identity={**common, "error_type": "TIMEOUT"},
        )
        ids = {
            first["candidate_id"], different_source["candidate_id"],
            different_component["candidate_id"], different_error["candidate_id"],
        }
        self.assertEqual(len(ids), 4)

    def test_workflow_failure_records_source_and_component_identity(self):
        item = learning_loop.record_workflow_failure(
            "incident-1", "TimeoutError",
            failure_source="finops-mcp", affected_component="search-api",
        )
        self.assertEqual(item["evidence"]["failure_source"], "finops-mcp")
        self.assertEqual(item["evidence"]["affected_component"], "search-api")
        self.assertEqual(item["evidence"]["error_type"], "TimeoutError")

    def test_approval_requires_change_type_and_rationale(self):
        item = learning_loop.create_candidate(summary="Unexpected agent decision", evidence={"trace": []})
        with self.assertRaises(ValueError):
            learning_loop.review_candidate(
                item["candidate_id"], decision="APPROVE", reviewer="reviewer-1"
            )

    def test_approved_test_case_can_be_promoted_but_not_written_to_golden_baseline(self):
        item = learning_loop.create_candidate(
            summary="Agent selected the wrong service",
            evidence={"expected_service": "checkout-api", "actual_service": "auth-gateway"},
        )
        reviewed = learning_loop.review_candidate(
            item["candidate_id"],
            decision="APPROVE",
            reviewer="reviewer-1",
            notes="Reproducible mapping error",
            change_type="TEST_CASE",
            proposed_change="Add a regression asserting exact service identity before FinOps validation.",
        )
        self.assertEqual(reviewed["status"], "APPROVED_FOR_CHANGE_REVIEW")
        case = learning_loop.promote_to_test_case(item["candidate_id"])
        self.assertEqual(case["source_candidate_id"], item["candidate_id"])
        self.assertTrue(case["requires_regression_evaluation"])
        golden_path = Path(__file__).resolve().parents[1] / "evals" / "golden_dataset.json"
        self.assertNotIn(item["candidate_id"], golden_path.read_text(encoding="utf-8"))

    def test_rejected_candidate_cannot_be_promoted(self):
        item = learning_loop.create_candidate(summary="False positive", evidence={})
        learning_loop.review_candidate(
            item["candidate_id"], decision="REJECT", reviewer="reviewer-1",
            notes="Expected policy escalation, not a defect.",
        )
        with self.assertRaises(ValueError):
            learning_loop.promote_to_test_case(item["candidate_id"])

    def test_promoted_cases_export_once_to_proposal_file(self):
        item = learning_loop.create_candidate(summary="Wrong tool result", evidence={"tool": "finops"})
        learning_loop.review_candidate(
            item["candidate_id"], decision="APPROVE", reviewer="reviewer-1",
            change_type="TEST_CASE", proposed_change="Assert tool output schema.",
        )
        learning_loop.promote_to_test_case(item["candidate_id"])
        target = Path(self.temp_dir.name) / "proposed_cases.jsonl"
        self.assertEqual(learning_loop.export_approved_cases(str(target)), 1)
        self.assertEqual(learning_loop.export_approved_cases(str(target)), 0)
        lines = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["source_candidate_id"], item["candidate_id"])

    def test_incident_outcome_is_recorded_separately(self):
        result = learning_loop.record_incident_outcome(
            incident_id="incident-123", outcome="RESOLVED_BY_ON_CALL",
            recorded_by="on-call", notes="Restarted after confirming dependency recovery.",
        )
        self.assertEqual(result["incident_id"], "incident-123")
        self.assertEqual(result["outcome"], "RESOLVED_BY_ON_CALL")


    def test_repeated_open_findings_merge_into_one_candidate_and_bound_examples(self):
        first = learning_loop.create_candidate(
            summary="Telemetry selected the wrong service",
            category="AGENT_MAPPING_FAILURE",
            evidence={"actual": "auth-gateway"},
            incident_id="inc-1",
        )
        second = learning_loop.create_candidate(
            summary="  TELEMETRY   SELECTED THE WRONG SERVICE ",
            category="AGENT_MAPPING_FAILURE",
            evidence={"actual": "billing-api"},
            incident_id="inc-2",
        )
        self.assertEqual(first["candidate_id"], second["candidate_id"])
        self.assertEqual(second["evidence"]["occurrence_count"], 2)
        self.assertEqual(len(second["evidence"]["repeat_observations"]), 1)
        for index in range(25):
            second = learning_loop.create_candidate(
                summary="Telemetry selected the wrong service",
                category="AGENT_MAPPING_FAILURE",
                evidence={"sequence": index},
                incident_id=f"inc-{index + 3}",
            )
        self.assertEqual(second["evidence"]["occurrence_count"], 27)
        self.assertEqual(len(second["evidence"]["repeat_observations"]), 20)

    def test_deduplication_does_not_merge_after_candidate_approved(self):
        first = learning_loop.create_candidate(
            summary="Repeated mapping defect", category="AGENT_MAPPING_FAILURE", evidence={}
        )
        learning_loop.review_candidate(
            first["candidate_id"], decision="APPROVE", reviewer="reviewer",
            change_type="TEST_CASE", proposed_change="Add a regression.",
        )
        second = learning_loop.create_candidate(
            summary="Repeated mapping defect", category="AGENT_MAPPING_FAILURE", evidence={}
        )
        self.assertNotEqual(first["candidate_id"], second["candidate_id"])

    def test_instruction_set_loads_within_declared_budget(self):
        data = load_instruction_set()
        total = sum(len(value) for value in data["instructions"].values())
        self.assertLessEqual(total, data["max_total_chars"])
        self.assertEqual(data["version"], "1.1.0")

    def test_instruction_proposal_requires_approved_instruction_candidate(self):
        candidate = learning_loop.create_candidate(
            summary="Instruction improvement", evidence={}
        )
        with self.assertRaises(ValueError):
            learning_loop.propose_instruction_change(
                candidate["candidate_id"], role="telemetry",
                instruction_text="Check service identity.", reviewer="reviewer",
                output_path=str(Path(self.temp_dir.name) / "proposals.jsonl"),
            )

    def test_instruction_proposal_is_bounded_and_does_not_change_active_file(self):
        candidate = learning_loop.create_candidate(
            summary="Instruction improvement", evidence={"failure": "service mismatch"}
        )
        learning_loop.review_candidate(
            candidate["candidate_id"], decision="APPROVE", reviewer="reviewer",
            change_type="INSTRUCTION_CHANGE",
            proposed_change="Require exact service identity before remediation.",
        )
        active_before = load_instruction_set()
        target = Path(self.temp_dir.name) / "proposals.jsonl"
        proposal = learning_loop.propose_instruction_change(
            candidate["candidate_id"], role="telemetry",
            instruction_text="Diagnose only the exact service in the incident. If identity is uncertain, stop.",
            reviewer="reviewer", rationale="Prevent cross-service evidence mapping.",
            output_path=str(target),
        )
        active_after = load_instruction_set()
        self.assertEqual(proposal["status"], "PROPOSAL_ONLY_REQUIRES_REGRESSION_AND_CODE_REVIEW")
        self.assertFalse(proposal["active_instruction_changed"])
        self.assertEqual(active_before, active_after)
        self.assertEqual(len(target.read_text(encoding="utf-8").splitlines()), 1)

    def test_instruction_proposal_rejects_context_budget_overflow(self):
        candidate = learning_loop.create_candidate(summary="Instruction budget test", evidence={})
        learning_loop.review_candidate(
            candidate["candidate_id"], decision="APPROVE", reviewer="reviewer",
            change_type="INSTRUCTION_CHANGE", proposed_change="Replace an instruction.",
        )
        active = load_instruction_set()
        oversized = "x" * (active["max_total_chars"] + 1)
        with self.assertRaises(ValueError):
            learning_loop.propose_instruction_change(
                candidate["candidate_id"], role="telemetry",
                instruction_text=oversized, reviewer="reviewer",
                output_path=str(Path(self.temp_dir.name) / "oversized.jsonl"),
            )


if __name__ == "__main__":
    unittest.main()

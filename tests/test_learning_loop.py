import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sre_agent import learning_loop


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
        self.assertEqual(reviewed["status"], "APPROVED_FOR_TEST_AUTHORING")
        case = learning_loop.promote_to_test_case(item["candidate_id"])
        self.assertEqual(case["source_candidate_id"], item["candidate_id"])
        self.assertTrue(case["requires_regression_evaluation"])
        self.assertFalse(Path("evals/golden_dataset.json").read_text(encoding="utf-8").find(item["candidate_id"]) >= 0)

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


if __name__ == "__main__":
    unittest.main()

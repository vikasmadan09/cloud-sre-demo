import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import backend


class FinOpsEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_sre.db")
        self.db_patch = patch.object(backend, "DB_PATH", self.db_path)
        self.db_patch.start()
        backend.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def issue_ref(self, service="checkout-api"):
        from fastapi.testclient import TestClient
        with TestClient(backend.app) as client:
            response = client.post("/api/v1/finops/validate", params={"service_name": service})
            self.assertEqual(response.status_code, 200)
            return response.json()["validation_ref"]

    def remediate(self, service="checkout-api", ref=None, cost=15.0, replicas=3):
        request = backend.RemediationRequest(
            service_name=service,
            action_type="SCALE_PODS",
            target_replicas=replicas,
            estimated_hourly_cost_delta_usd=cost,
            finops_validation_ref=ref,
        )
        return backend.execute_remediation(request, authorization="Bearer test-token")

    def test_missing_evidence_is_blocked(self):
        result = self.remediate()
        self.assertEqual(result.decision_status, "BLOCKED_FINOPS_VALIDATION_REQUIRED")
        self.assertTrue(result.escalation_required)

    def test_valid_finops_evidence_only_creates_human_approval_proposal(self):
        ref = self.issue_ref()
        result = self.remediate(ref=ref)
        self.assertEqual(result.decision_status, "PENDING_HUMAN_APPROVAL")
        self.assertTrue(result.escalation_required)

    def test_evidence_for_another_service_is_rejected(self):
        ref = self.issue_ref("checkout-api")
        result = self.remediate(service="auth-gateway", ref=ref)
        self.assertEqual(result.decision_status, "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_expired_evidence_is_rejected(self):
        ref = self.issue_ref()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE finops_validation_evidence SET expires_at = ? WHERE validation_ref = ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), ref),
            )
        result = self.remediate(ref=ref)
        self.assertEqual(result.decision_status, "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_evidence_cannot_be_replayed(self):
        ref = self.issue_ref()
        first = self.remediate(ref=ref)
        second = self.remediate(ref=ref)
        self.assertEqual(first.decision_status, "PENDING_HUMAN_APPROVAL")
        self.assertEqual(second.decision_status, "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_budget_guardrail_still_applies_after_validation(self):
        ref = self.issue_ref("ml-inference-svc")
        result = self.remediate(service="ml-inference-svc", ref=ref, cost=180.0, replicas=12)
        self.assertEqual(result.decision_status, "BLOCKED_FINOPS_BUDGET_CAP")

    def test_cpu_saturation_fixture_has_consistent_telemetry_but_still_requires_human_approval(self):
        from fastapi.testclient import TestClient

        with TestClient(backend.app) as client:
            health = client.get("/api/v1/sre/services/search-api/health")
            self.assertEqual(health.status_code, 200)
            payload = health.json()
            self.assertIn("CPU saturation", payload["root_cause"])
            self.assertTrue(any("CPUThrottlingHigh" in trace for trace in payload["raw_stack_traces"]))
            self.assertFalse(any("HikariPool" in trace for trace in payload["raw_stack_traces"]))

        ref = self.issue_ref("search-api")
        result = self.remediate(service="search-api", ref=ref, cost=15.0, replicas=3)
        self.assertEqual(result.decision_status, "PENDING_HUMAN_APPROVAL")
        self.assertTrue(result.escalation_required)

    def test_concurrent_replay_has_only_one_winner(self):
        ref = self.issue_ref()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.remediate(ref=ref).decision_status, range(2)))
        self.assertEqual(results.count("PENDING_HUMAN_APPROVAL"), 1)
        self.assertEqual(results.count("BLOCKED_FINOPS_VALIDATION_INVALID"), 1)


if __name__ == "__main__":
    unittest.main()

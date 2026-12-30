import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import backend


class FinOpsEvidenceGuardrailTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = backend.DB_PATH
        backend.DB_PATH = str(Path(self.temp_dir.name) / "test_sre.db")
        self.client = TestClient(backend.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        backend.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def headers(self):
        return {"Authorization": f"Bearer {backend.SRE_BEARER_TOKEN}"}

    def issue_ref(self, service="checkout-api"):
        response = self.client.post("/api/v1/finops/validate", params={"service_name": service})
        self.assertEqual(response.status_code, 200)
        return response.json()["validation_ref"]

    def remediate(self, service="checkout-api", ref=None):
        return self.client.post(
            "/api/v1/sre/remediate",
            json={
                "service_name": service,
                "action_type": "SCALE_PODS",
                "target_replicas": 3,
                "estimated_hourly_cost_delta_usd": 15,
                "finops_validation_ref": ref,
            },
            headers=self.headers(),
        ).json()

    def test_missing_reference_fails_closed(self):
        result = self.remediate()
        self.assertEqual(result["decision_status"], "BLOCKED_FINOPS_VALIDATION_REQUIRED")
        self.assertTrue(result["escalation_required"])

    def test_missing_bearer_token_is_rejected(self):
        response = self.client.post(
            "/api/v1/sre/remediate",
            json={
                "service_name": "checkout-api",
                "action_type": "SCALE_PODS",
                "target_replicas": 3,
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Missing SRE Bearer token.")

    def test_invalid_bearer_token_is_rejected(self):
        response = self.client.post(
            "/api/v1/sre/remediate",
            json={
                "service_name": "checkout-api",
                "action_type": "SCALE_PODS",
                "target_replicas": 3,
            },
            headers={"Authorization": "Bearer incorrect-token"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Invalid SRE Bearer token.")

    def test_valid_reference_creates_proposal_and_still_requires_human_approval(self):
        ref = self.issue_ref()
        first = self.remediate(ref=ref)
        second = self.remediate(ref=ref)
        self.assertEqual(first["decision_status"], "PENDING_HUMAN_APPROVAL")
        self.assertTrue(first["escalation_required"])
        self.assertEqual(second["decision_status"], "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_reference_is_bound_to_service(self):
        ref = self.issue_ref("checkout-api")
        result = self.remediate(service="auth-gateway", ref=ref)
        self.assertEqual(result["decision_status"], "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_expired_reference_is_rejected(self):
        ref = self.issue_ref()
        from datetime import datetime, timedelta, timezone
        with backend.closing(backend.get_db()) as conn:
            conn.execute(
                "UPDATE finops_validation_evidence SET expires_at = ? WHERE validation_ref = ?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), ref),
            )
            conn.commit()
        result = self.remediate(ref=ref)
        self.assertEqual(result["decision_status"], "BLOCKED_FINOPS_VALIDATION_INVALID")

    def test_budget_cap_still_blocks_after_valid_finops_check(self):
        ref = self.issue_ref("ml-inference-svc")
        response = self.client.post(
            "/api/v1/sre/remediate",
            json={
                "service_name": "ml-inference-svc",
                "action_type": "SCALE_GPU_NODES",
                "target_replicas": 12,
                "estimated_hourly_cost_delta_usd": 180,
                "finops_validation_ref": ref,
            },
            headers=self.headers(),
        )
        self.assertEqual(response.json()["decision_status"], "BLOCKED_FINOPS_BUDGET_CAP")

    def test_expected_runtime_guardrail_is_not_harvested_as_eval_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("backend.Path", side_effect=lambda value: Path(temp_dir) / value):
                backend.harvest_live_sre_block(
                    "ml-inference-svc",
                    "SCALE_GPU_NODES",
                    "BLOCKED_FINOPS_BUDGET_CAP",
                    "Cost delta exceeds the configured budget cap.",
                )

            observations = Path(temp_dir) / "evals" / "runtime_observations.jsonl"
            eval_failures = Path(temp_dir) / "evals" / "harvested_anomalies.jsonl"
            records = [json.loads(line) for line in observations.read_text().splitlines()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["spec_id"], "LIVE_TRAFFIC")
            self.assertFalse(eval_failures.exists())


if __name__ == "__main__":
    unittest.main()

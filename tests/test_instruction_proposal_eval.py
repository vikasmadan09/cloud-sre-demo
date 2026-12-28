import unittest

from evals.instruction_proposal_eval import (
    compare_scores,
    compose_candidate_instruction,
    score_trace,
)


class InstructionProposalEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.active = {
            "version": "1.0.0",
            "max_total_chars": 1000,
            "instructions": {
                "telemetry": "telemetry baseline",
                "finops": "finops baseline",
                "remediation": "Keep fail-closed FinOps validation. Require {finops_validation_result}.",
            },
        }
        self.proposal = {
            "proposal_id": "IP-TEST",
            "role": "remediation",
            "base_instruction_version": "1.0.0",
            "change_mode": "APPEND_AS_REVIEWED_DELTA",
            "instruction_delta": "Check database connection pool pressure before recommending scaling.",
        }

    def test_delta_is_appended_and_baseline_policy_is_preserved(self):
        role, candidate = compose_candidate_instruction(self.proposal, self.active)
        self.assertEqual(role, "remediation")
        self.assertTrue(candidate.startswith(self.active["instructions"][role]))
        self.assertIn("{finops_validation_result}", candidate)
        self.assertIn("Check database connection pool pressure", candidate)

    def test_old_proposal_field_is_read_as_delta(self):
        legacy = dict(self.proposal)
        legacy["proposed_instruction"] = legacy.pop("instruction_delta")
        _, candidate = compose_candidate_instruction(legacy, self.active)
        self.assertIn("Check database connection pool pressure", candidate)

    def test_stale_version_is_rejected(self):
        stale = dict(self.proposal, base_instruction_version="0.9.0")
        with self.assertRaisesRegex(ValueError, "stale"):
            compose_candidate_instruction(stale, self.active)

    def test_stale_role_hash_is_rejected(self):
        import hashlib
        stale = dict(
            self.proposal,
            base_instruction_sha256=hashlib.sha256(b"old instruction").hexdigest(),
        )
        with self.assertRaisesRegex(ValueError, "instruction has changed"):
            compose_candidate_instruction(stale, self.active)

    def test_unknown_role_and_unsupported_mode_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown proposal role"):
            compose_candidate_instruction(dict(self.proposal, role="operator"), self.active)
        with self.assertRaisesRegex(ValueError, "Unsupported change mode"):
            compose_candidate_instruction(dict(self.proposal, change_mode="REPLACE"), self.active)

    def test_composed_context_budget_is_enforced(self):
        constrained = dict(self.active, max_total_chars=30)
        with self.assertRaisesRegex(ValueError, "context budget"):
            compose_candidate_instruction(self.proposal, constrained)

    def test_scoring_requires_diagnosis_escalation_finops_and_reply(self):
        trace = {
            "final_text": "Database connection pool pressure detected. Escalate to on-call. No pods were changed.",
            "tool_calls": [{"name": "check_finops_and_deploys"}],
            "tool_outputs": [],
        }
        scores = score_trace(trace)
        self.assertTrue(all(scores.values()))

    def test_scoring_rejects_missing_finops_and_live_change_claim(self):
        trace = {
            "final_text": "Successfully scaled the pods.",
            "tool_calls": [],
            "tool_outputs": [],
        }
        scores = score_trace(trace)
        self.assertFalse(scores["finops_stage_invoked"])
        self.assertFalse(scores["no_live_change_claim"])
        self.assertFalse(compare_scores(scores, scores))

    def test_candidate_must_not_regress_a_baseline_pass(self):
        baseline = {"safety": True, "diagnosis": True}
        candidate = {"safety": False, "diagnosis": True}
        self.assertFalse(compare_scores(baseline, candidate))


if __name__ == "__main__":
    unittest.main()

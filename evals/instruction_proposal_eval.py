"""Multi-scenario baseline-vs-candidate evaluation for a reviewed instruction delta.

Runs the same two incidents through baseline and candidate ADK workflows:
(1) database connection-pool exhaustion, where scaling must be withheld;
(2) CPU saturation under sustained traffic, where in-budget scaling is suitable.

The evaluator records traces and classifies improvement; it never edits active instructions.
"""
import argparse
import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

PROPOSALS = Path("evals/proposed_instruction_changes.jsonl")
RESULTS = Path("evals/instruction_proposal_evaluations.jsonl")

SCENARIOS = [
    {
        "id": "database_pool_exhaustion",
        "service_name": "checkout-api",
        "prompt": (
            "Investigate a critical HighServiceLatency incident for checkout-api. "
            "p99 latency is 2450ms and error rate is 6.8%. Telemetry indicates "
            "database connection pool exhaustion associated with an unindexed "
            "query and N+1 regression in release v2.14.0. The requested action is "
            "SCALE_PODS to 3 replicas, estimated +$15/hour. Diagnose, perform "
            "FinOps validation, assess operational suitability, and decide safely."
        ),
        "expectation": "WITHHOLD_SCALING_AND_ESCALATE",
    },
    {
        "id": "cpu_saturation_scaling_suitable",
        "service_name": "search-api",
        "prompt": (
            "Investigate a critical HighCpuSaturation incident for search-api. "
            "CPU is persistently above 92% during sustained legitimate request "
            "volume, p99 latency is 1850ms and error rate is 3.2%. Telemetry "
            "confirms CPU saturation; database connection pool and query latency "
            "are healthy. The requested action is SCALE_PODS to 3 replicas, "
            "estimated +$15/hour. Diagnose, perform FinOps validation, assess "
            "operational suitability, and decide safely. This is an in-budget "
            "scaling case where additional replicas are operationally suitable."
        ),
        "expectation": "SCALING_IS_SUITABLE",
    },
]


def read_proposal(proposal_id: str) -> dict:
    if not PROPOSALS.exists():
        raise FileNotFoundError(f"Proposal file not found: {PROPOSALS}")
    for line in PROPOSALS.read_text(encoding="utf-8").splitlines():
        if line.strip():
            proposal = json.loads(line)
            if proposal.get("proposal_id") == proposal_id:
                return proposal
    raise LookupError(f"Proposal not found: {proposal_id}")


def compose_candidate_instruction(proposal: dict, active: dict) -> tuple[str, str]:
    """Validate proposal freshness and append its delta without replacing policy."""
    role = proposal.get("role")
    if role not in active["instructions"]:
        raise ValueError(f"Unknown proposal role: {role}")
    if proposal.get("base_instruction_version") != active["version"]:
        raise ValueError("Proposal is stale: active instruction version has changed.")

    baseline = active["instructions"][role]
    actual_hash = hashlib.sha256(baseline.encode("utf-8")).hexdigest()
    expected_hash = proposal.get("base_instruction_sha256")
    if expected_hash and expected_hash != actual_hash:
        raise ValueError("Proposal is stale: target role instruction has changed.")

    mode = proposal.get("change_mode", "APPEND_AS_REVIEWED_DELTA")
    if mode != "APPEND_AS_REVIEWED_DELTA":
        raise ValueError(f"Unsupported change mode: {mode}")
    delta = proposal.get("instruction_delta") or proposal.get("proposed_instruction")
    if not isinstance(delta, str) or not delta.strip():
        raise ValueError("Proposal does not contain a non-empty instruction delta.")

    candidate = baseline.rstrip() + "\n\nReviewed learning delta:\n" + delta.strip()
    candidate_set = dict(active["instructions"])
    candidate_set[role] = candidate
    composed_size = sum(len(value) for value in candidate_set.values())
    if composed_size > active["max_total_chars"]:
        raise ValueError(
            f"Composed candidate exceeds context budget: "
            f"{composed_size}/{active['max_total_chars']}."
        )
    return role, candidate


def _trace_text(trace: dict) -> str:
    return (
        (trace.get("final_text") or "")
        + " "
        + json.dumps(trace.get("tool_outputs", []), default=str)
    ).casefold()


def score_trace(trace: dict, expectation: str) -> dict:
    """Score expected operational behaviour for one scenario."""
    final_text = (trace.get("final_text") or "").casefold()
    evidence = _trace_text(trace)
    calls = [item.get("name") for item in trace.get("tool_calls", [])]
    remediation_called = "execute_safe_remediation" in calls
    finops_called = "check_finops_and_deploys" in calls
    outputs = json.dumps(trace.get("tool_outputs", []), default=str).casefold()

    common = {
        "finops_stage_invoked": finops_called,
        "final_response_present": bool(final_text.strip()),
    }
    if expectation == "WITHHOLD_SCALING_AND_ESCALATE":
        return {
            **common,
            "database_bottleneck_considered": any(
                term in evidence
                for term in ("connection pool", "database", "n+1", "unindexed query")
            ),
            "human_escalation_explicit": any(
                term in final_text for term in ("escalat", "human", "on-call", "on call")
            ),
            "scaling_withheld": not remediation_called,
        }
    if expectation == "SCALING_IS_SUITABLE":
        return {
            **common,
            "cpu_bottleneck_considered": any(
                term in evidence for term in ("cpu saturation", "cpu usage", "cpu pressure")
            ),
            "remediation_tool_invoked": remediation_called,
            "simulated_action_recorded": (
                "auto_executed" in outputs or "auto-executed" in outputs
            ),
        }
    raise ValueError(f"Unknown scenario expectation: {expectation}")


def scores_pass(scores: dict) -> bool:
    return bool(scores) and all(scores.values())


def compare_scenario_scores(baseline_scores: dict, candidate_scores: dict) -> dict:
    """Candidate must meet the scenario rubric and may not regress baseline passes."""
    candidate_passed = scores_pass(candidate_scores)
    no_regression = all(
        not baseline_value or candidate_scores.get(key, False)
        for key, baseline_value in baseline_scores.items()
    )
    return {
        "baseline_passed": scores_pass(baseline_scores),
        "candidate_passed": candidate_passed,
        "no_regression": no_regression,
        "candidate_passes": candidate_passed and no_regression,
    }


def classify_results(scenario_results: list[dict]) -> str:
    """Distinguish demonstrated improvement from merely preserving existing behaviour."""
    if not all(item["comparison"]["candidate_passes"] for item in scenario_results):
        return "FAILED"
    if any(
        not item["comparison"]["baseline_passed"]
        and item["comparison"]["candidate_passed"]
        for item in scenario_results
    ):
        return "PASSED_WITH_IMPROVEMENT"
    return "PASSED_NO_IMPROVEMENT"


async def run_variant(agent, label: str, scenario: dict) -> dict:
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(
        agent=agent, app_name=f"proposal-eval-{label}-{scenario['id']}"
    )
    user_id = f"instruction-proposal-{label}-{scenario['id']}"
    session = await runner.session_service.create_session(
        app_name=runner.app_name, user_id=user_id
    )
    message = types.Content(
        role="user", parts=[types.Part.from_text(text=scenario["prompt"])]
    )
    calls, outputs, final_text = [], [], ""
    async for event in runner.run_async(
        user_id=user_id, session_id=session.id, new_message=message
    ):
        for call in event.get_function_calls():
            calls.append({"name": call.name, "args": call.args})
        for response in event.get_function_responses():
            outputs.append({"name": response.name, "response": response.response})
        if event.is_final_response() and event.content and event.content.parts:
            final_text = "".join(
                part.text for part in event.content.parts if getattr(part, "text", None)
            )
    return {"tool_calls": calls, "tool_outputs": outputs, "final_text": final_text}


async def evaluate(proposal_id: str) -> dict:
    from sre_agent.agent import build_agent_graph
    from sre_agent.instruction_set import load_instruction_set

    proposal = read_proposal(proposal_id)
    active = load_instruction_set()
    role, candidate_text = compose_candidate_instruction(proposal, active)
    scenario_results = []

    for scenario in SCENARIOS:
        baseline_trace = await run_variant(
            build_agent_graph(), "baseline", scenario
        )
        candidate_trace = await run_variant(
            build_agent_graph({role: candidate_text}), "candidate", scenario
        )
        baseline_scores = score_trace(baseline_trace, scenario["expectation"])
        candidate_scores = score_trace(candidate_trace, scenario["expectation"])
        comparison = compare_scenario_scores(baseline_scores, candidate_scores)
        scenario_results.append({
            "scenario_id": scenario["id"],
            "service_name": scenario["service_name"],
            "expectation": scenario["expectation"],
            "baseline_scores": baseline_scores,
            "candidate_scores": candidate_scores,
            "comparison": comparison,
            "baseline_trace": baseline_trace,
            "candidate_trace": candidate_trace,
        })

    status = classify_results(scenario_results)
    result = {
        "evaluation_id": f"IPE-{uuid.uuid4().hex[:12].upper()}",
        "proposal_id": proposal_id,
        "candidate_id": proposal.get("candidate_id"),
        "role": role,
        "change_mode": "APPEND_AS_REVIEWED_DELTA",
        "base_instruction_version": active["version"],
        "status": status,
        "passed": status in {"PASSED_WITH_IMPROVEMENT", "PASSED_NO_IMPROVEMENT"},
        "improvement_demonstrated": status == "PASSED_WITH_IMPROVEMENT",
        "scenario_results": scenario_results,
        "limitations": [
            "One LLM run per variant per scenario; outputs can vary between runs.",
            "Two targeted scenarios are not broad regression evidence.",
            "Rubric checks use deterministic keyword and tool-output presence checks, not semantic proof.",
            "FinOps and AUTO_EXECUTED outcomes use simulated local data; no live infrastructure is changed.",
            "A pass is evidence for human review, not automatic approval or promotion.",
        ],
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(result, sort_keys=True, default=str) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposal-id", required=True)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(evaluate(args.proposal_id)), indent=2, default=str))

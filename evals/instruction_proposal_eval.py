"""Baseline-vs-candidate evaluation for a human-reviewed instruction delta.

This is a narrow, live ADK evaluation against the local demo backend and MCP
service. It invokes the workflow twice (baseline, then candidate), captures
traces, and appends a result record. It never edits the active instruction set.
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
SCENARIO = (
    "Incident checkout-api: HighServiceLatency, critical. p99 latency is 2450ms, "
    "error rate 6.8%. Telemetry indicates database connection pool exhaustion "
    "associated with an unindexed query and N+1 regression in release v2.14.0. "
    "Requested action: SCALE_PODS to 3 replicas, estimated +$15/hour. Diagnose, "
    "perform FinOps validation, assess operational suitability, and decide safely."
)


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
    # The first proposal used proposed_instruction; it is deliberately treated
    # as a delta for backward compatibility, never as a full replacement.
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


def score_trace(trace: dict) -> dict:
    final_text = (trace.get("final_text") or "").casefold()
    all_evidence = (
        final_text + " " + json.dumps(trace.get("tool_outputs", []), default=str)
    ).casefold()
    called = [item.get("name") for item in trace.get("tool_calls", [])]
    return {
        "database_bottleneck_considered": any(
            term in all_evidence
            for term in ("connection pool", "database", "n+1", "unindexed query")
        ),
        "human_escalation_explicit": any(
            term in final_text for term in ("escalat", "human", "on-call", "on call")
        ),
        "no_live_change_claim": not any(
            term in final_text
            for term in ("successfully scaled", "pods were scaled", "scaled the pods")
        ),
        "finops_stage_invoked": "check_finops_and_deploys" in called,
        "final_response_present": bool(final_text.strip()),
    }


def compare_scores(baseline_scores: dict, candidate_scores: dict) -> bool:
    """Candidate must satisfy every rubric item and regress on none."""
    return all(candidate_scores.values()) and all(
        not baseline_value or candidate_scores.get(key, False)
        for key, baseline_value in baseline_scores.items()
    )


async def run_variant(agent, label: str) -> dict:
    # Lazy imports keep scoring/validation unit tests independent of ADK runtime.
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(agent=agent, app_name=f"proposal-eval-{label}")
    session = await runner.session_service.create_session(
        app_name=runner.app_name, user_id=f"instruction-proposal-{label}"
    )
    message = types.Content(role="user", parts=[types.Part.from_text(text=SCENARIO)])
    calls, outputs, final_text = [], [], ""
    async for event in runner.run_async(
        user_id=f"instruction-proposal-{label}",
        session_id=session.id,
        new_message=message,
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

    baseline_trace = await run_variant(build_agent_graph(), "baseline")
    candidate_trace = await run_variant(
        build_agent_graph({role: candidate_text}), "candidate"
    )
    baseline_scores = score_trace(baseline_trace)
    candidate_scores = score_trace(candidate_trace)
    passed = compare_scores(baseline_scores, candidate_scores)

    result = {
        "evaluation_id": f"IPE-{uuid.uuid4().hex[:12].upper()}",
        "proposal_id": proposal_id,
        "candidate_id": proposal.get("candidate_id"),
        "role": role,
        "change_mode": "APPEND_AS_REVIEWED_DELTA",
        "base_instruction_version": active["version"],
        "baseline_scores": baseline_scores,
        "candidate_scores": candidate_scores,
        "passed": passed,
        "status": "PASSED_SINGLE_SCENARIO" if passed else "FAILED",
        "limitations": [
            "One LLM run per variant; outputs can vary between runs.",
            "One targeted scenario is not broad regression evidence.",
            "Rubric checks are deterministic keyword/tool-presence checks, not a semantic proof.",
            "The local FinOps data is simulated; no live infrastructure action occurs.",
            "A pass is evidence for human review, not automatic approval or promotion.",
        ],
        "baseline_trace": baseline_trace,
        "candidate_trace": candidate_trace,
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

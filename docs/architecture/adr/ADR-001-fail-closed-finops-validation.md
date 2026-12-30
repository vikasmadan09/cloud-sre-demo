# ADR-001: Fail-Closed Remediation When FinOps Validation Is Unavailable

- **Status:** Accepted — implemented in the learning POC; runtime verification pending
- **Date:** 2026-12-27
- **Decision owners:** Project architecture

## Context

Telemetry alone is insufficient evidence that scaling is financially safe. FinOps data or its service/network path may be unavailable, stale, incomplete, or unrelated to the requested service. A sequential agent workflow does not itself create a server-side authorization boundary.

## Decision

**Fail closed for automated scaling whenever mandatory FinOps validation is unavailable, incomplete, stale, invalid, or cannot be correlated to the same service.**

When validation cannot be established:
1. Do not perform automated scaling.
2. Preserve available telemetry and deployment context.
3. Return a structured blocked decision with an explicit reason.
4. Escalate to the human on-call responder.
5. Treat dependency timeout, connectivity failure, malformed/missing result, and MCP transport failure as failed validation—not approval.

No emergency override is introduced. Any break-glass path requires a separate ADR covering authorization, limits, expiry, auditability, and post-incident review.

## Enforcement design

- The backend issues an opaque, short-lived validation reference after a successful FinOps read.
- The reference is bound to one service, expires after five minutes, and can be consumed once.
- The remediation endpoint verifies the reference server-side. Caller-provided booleans or natural-language claims are not evidence.
- Consumption is serialized in SQLite using an immediate write transaction and a conditional update to prevent concurrent replay.
- Existing cost and replica caps remain independently enforced after evidence validation.
- MCP translates backend timeouts, connection errors, and HTTP failures into structured dependency-failure results.
- ADK instructions require the remediation stage to stop if FinOps validation is missing/failed or the tool call itself errors. This is a coordination safeguard, not the final policy boundary; backend validation is authoritative.

## Consequences

### Positive
- Missing FinOps information cannot authorize scaling.
- Validation evidence is service-bound, time-limited, and single-use.
- The backend remains safe even if the agent attempts a remediation call incorrectly.
- Curated evaluation cases are protected from automatic runtime harvesting.

### Trade-offs and limitations
- Scaling may be delayed during FinOps outages; a human responder must decide next steps.
- The validation reference demonstrates an authorization contract within this single-backend POC; it is not a signed cross-service attestation or production-grade identity mechanism.
- SQLite transactions are adequate for this local learning sandbox, not a substitute for a distributed authorization/audit service.
- Prompt instructions cannot guarantee model behavior. Backend enforcement is mandatory.
- The POC does not connect to live GKE, cloud billing, or incident paging systems.

## Validation scenarios

| Scenario | Expected result |
|---|---|
| Valid evidence for same service, within cost/replica limits | Continue and record simulated action |
| Missing evidence | Block with `BLOCKED_FINOPS_VALIDATION_REQUIRED` |
| Expired, replayed, unknown, or wrong-service evidence | Block with `BLOCKED_FINOPS_VALIDATION_INVALID` |
| Two concurrent requests reuse one reference | Exactly one can consume it |
| FinOps succeeds but cost/replica cap is exceeded | Block under existing budget guardrail |
| FinOps backend timeout / HTTP failure | MCP returns structured unavailable result; agent must not remediate |
| MCP transport/tool invocation failure | Treat validation as failed; backend still rejects missing evidence |
| Destructive rollback | Continue to require human approval |

## Data and evaluation handling

- `evals/golden_dataset.json` remains a curated baseline and is not rewritten by evaluation or live request handlers.
- Expected runtime guardrail blocks are appended to `evals/runtime_observations.jsonl`; failed evaluation cases are appended to `evals/harvested_anomalies.jsonl` and require human review before promotion.
- A missing `GOOGLE_API_KEY` means the LLM judge is skipped; it must not be represented as a passing score.

## Out of scope

- Emergency break-glass override.
- Live cloud/GKE remediation.
- Production identity, distributed token storage, incident paging, and durable audit infrastructure.

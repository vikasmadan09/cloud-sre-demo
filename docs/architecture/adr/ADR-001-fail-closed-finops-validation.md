# ADR-001: Fail-Closed Remediation When FinOps Validation Is Unavailable

- **Status:** Accepted — implementation pending
- **Date:** 2026-12-27
- **Decision owners:** Project architecture

## Context

The workflow correlates service telemetry, deployment history, and FinOps data before recommending or attempting infrastructure remediation.

A latency or error-rate signal alone is not sufficient evidence that scaling is financially safe. FinOps data may be unavailable because its service, network path, or dependency is temporarily failing. Treating a missing response as a successful validation would turn an observability failure into an unsafe authorization decision.

The current proof of concept has deterministic cost and replica caps in the backend. However, the remediation API currently receives the requested action and estimated cost delta; it does not receive or verify evidence that the FinOps check completed successfully for the same service and incident. The agent sequence calls the FinOps tool before the remediation stage, but orchestration order alone is not a server-side safety boundary.

## Decision

**Fail closed for normal automated scaling when mandatory FinOps validation is unavailable, incomplete, stale, or cannot be correlated to the same service and decision.**

In that situation, the system must:

1. Block automated scaling; absence of FinOps evidence must never be interpreted as approval.
2. Preserve the telemetry findings and any available deployment context.
3. Record a structured blocked decision with a reason such as `FINOPS_VALIDATION_UNAVAILABLE`.
4. Escalate to the human on-call/incident responder with the evidence and the validation failure.
5. Allow bounded retries only within a defined timeout; retries must not silently convert a failed validation into approval.

This ADR does not introduce an emergency override. Any break-glass path is a separate decision requiring explicit authorization, bounded limits, expiry, auditability, and post-incident review.

## Rationale

- **Safety:** missing cost evidence cannot authorize a cost-impacting action.
- **Separation of concerns:** the agent may coordinate and explain; deterministic backend policy remains the enforcement point.
- **Resilience:** diagnostic work can continue even when a dependency is unavailable, while remediation is blocked.
- **Auditability:** the reason for withholding automation is visible and reviewable.

## Consequences

### Positive

- Prevents the agent from treating an unavailable FinOps dependency as a successful check.
- Makes the human escalation path explicit.
- Creates a testable policy boundary independent of model instructions.

### Trade-offs

- Some potentially beneficial scaling actions will be delayed during FinOps outages.
- Human responders may need to make time-sensitive decisions during a customer-impacting incident.
- The backend needs a trustworthy way to establish that FinOps validation succeeded and is relevant to the requested action.

## Implementation requirements

- Represent FinOps validation outcome explicitly; distinguish success, unavailable, invalid, and timed-out outcomes.
- Bind validation evidence to the service and remediation request. Do not trust a caller-provided boolean such as `finops_ok=true` as proof.
- Enforce the prerequisite in the backend immediately before recording/performing an automated remediation.
- Return a distinct blocked status and escalation reason when validation is unavailable.
- Add deterministic tests proving that missing, failed, or mismatched FinOps evidence blocks scaling, while valid evidence still proceeds through existing budget and replica caps.
- Keep the golden evaluation cases version-controlled and ensure evaluation runs do not silently erase previously curated cases.

## Validation scenarios

| Scenario | Expected decision |
|---|---|
| FinOps validation succeeds and requested scaling is within policy limits | Continue to existing deterministic budget/replica checks |
| FinOps service times out or is unavailable | Block automation and require human review |
| FinOps result is missing, invalid, stale, or for a different service | Block automation and require human review |
| FinOps succeeds but requested cost/replica limits are exceeded | Block under the existing FinOps budget/replica policy |
| A destructive rollback is requested | Continue to require the existing human approval path |

## Out of scope

- Automatic emergency overrides during major incidents.
- Live GKE or cloud-provider remediation integrations.
- Changes to production infrastructure.

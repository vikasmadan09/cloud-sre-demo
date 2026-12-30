# API reference

This document describes the HTTP surfaces implemented by the local Cloud SRE POC. It is not a public production API contract. The examples use localhost and demo data.

## 1. Service map

| Service | Base URL | Main routes |
|---|---|---|
| Policy backend | §http://localhost:8000§ | §/api/v1/finops/validate§, §/api/v1/sre/remediate§, §/metrics§, §/insights§ |
| MCP server | §http://localhost:8001§ | Streamable HTTP MCP endpoint §/mcp§; tools listed below |
| Event receiver | §http://localhost:8002§ | §/health§, §/webhooks/alertmanager§, §/incidents§, §/learning§ |

Interactive FastAPI documentation may be available at §/docs§ for the two FastAPI services while they are running.

## 2. Policy backend — port 8000

### GET /insights

Returns an HTML view of recorded remediation proposals and in-process counters. Open §http://localhost:8000/insights§ in a browser.

### GET /metrics

Returns Prometheus text exposition metrics:

- §sre_finops_checks_total§
- §sre_guardrail_blocks_total§
- §sre_remediation_proposals_total§

The first two counters are process-memory counters; the proposal count is read from the local SQLite action table.

### POST /api/v1/finops/validate

Issues short-lived FinOps validation evidence for a known seeded service. The service name is a query parameter. This local endpoint currently has no authentication layer; do not expose it outside the trusted demo environment.

Request:

§§§bash
curl -X POST "http://localhost:8000/api/v1/finops/validate?service_name=search-api"
§§§

Successful response shape:

§§§json
{
  "service_name": "search-api",
  "hourly_cost_usd": 30.0,
  "baseline_cost_usd": 28.0,
  "cost_spike_pct": 7.1,
  "recent_deploy": "v3.8.1 stable; sustained legitimate request volume",
  "status": "VALIDATED",
  "validation_ref": "<opaque-reference>",
  "expires_at": "<UTC-timestamp>"
}
§§§

The reference is bound to the service, expires after five minutes and can be consumed once by the remediation endpoint. A successful validation response is not operational approval.

Unknown service returns HTTP 404.

### POST /api/v1/sre/remediate

Submits a remediation decision request. It requires the exact bearer token configured in §SRE_BEARER_TOKEN§.

Request:

§§§bash
curl -X POST http://localhost:8000/api/v1/sre/remediate \
  -H "Authorization: Bearer $SRE_BEARER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "service_name": "search-api",
    "action_type": "SCALE_PODS",
    "target_replicas": 3,
    "estimated_hourly_cost_delta_usd": 15.0,
    "finops_validation_ref": "<reference-from-validation>"
  }'
§§§

Fields:

| Field | Type | Notes |
|---|---|---|
| §service_name§ | string | Seeded service identity; normalised to lowercase |
| §action_type§ | enum | §SCALE_PODS§, §SCALE_GPU_NODES§ or §ROLLBACK_DEPLOY§ |
| §target_replicas§ | integer | Defaults to 3; minimum 1 |
| §estimated_hourly_cost_delta_usd§ | number | Defaults to 15; minimum 0 |
| §finops_validation_ref§ | string/null | Required for scaling; not required for rollback |

Decision outcomes include:

| Status | Meaning |
|---|---|
| §BLOCKED_FINOPS_VALIDATION_REQUIRED§ | Scaling request omitted validation evidence |
| §BLOCKED_FINOPS_VALIDATION_INVALID§ | Evidence is unknown, expired, already consumed or bound to another service |
| §BLOCKED_FINOPS_BUDGET_CAP§ | Request exceeds 4 replicas or +$50/hour |
| §BLOCKED_APPROVAL_REQUIRED§ | Production rollback requires explicit on-call approval |
| §PENDING_HUMAN_APPROVAL§ | Evidence and deterministic limits passed; proposal recorded, no action executed |

All successful policy responses set §escalation_required§ to true. Missing or invalid bearer authentication returns HTTP 401. The backend does not expose an endpoint to approve and execute the proposal.

## 3. MCP server — port 8001

The server uses FastMCP Streamable HTTP at §http://localhost:8001/mcp§. It exposes three tools to the Google ADK agents:

| Tool | Purpose | Dependency |
|---|---|---|
| §diagnose_service_health(service_name)§ | Query live CPU, pod readiness and optional p99 histogram telemetry for §search-api§ | Prometheus HTTP API |
| §check_finops_and_deploys(service_name)§ | Retrieve seeded cost/deployment context and request a validation reference | Policy backend |
| §execute_safe_remediation(...)§ | Submit a decision request to deterministic backend guardrails | Policy backend |

Telemetry currently supports only the monitored §search-api§ workload. If CPU or pod series are missing, the tool returns an unavailable result rather than inventing telemetry. Latency is nullable when histogram samples are unavailable.

Dependency failures are normalised to an §UNAVAILABLE§ response with an error code and retryability indication. The agents must treat unavailable/invalid evidence as a reason not to proceed with remediation.

## 4. Event receiver — port 8002

### GET /health

Basic process health check:

§§§bash
curl http://localhost:8002/health
§§§

This confirms the event receiver process is responding. It does not prove that the backend, MCP, Prometheus or model API is healthy.

### POST /webhooks/alertmanager

Receives Alertmanager webhook JSON. The payload must contain an §alerts§ array. Firing alerts need a service identity in one of §labels.service§, §labels.service_name§ or §labels.app§. Resolved alerts are ignored. The parser uses labels and annotations to derive:

- alert name and severity;
- description from §annotations.description§ or §annotations.summary§;
- proposed action (defaults to §SCALE_PODS§);
- target replicas (defaults to 4);
- estimated hourly cost delta (defaults to 15);
- fingerprint and incident ID.

Numeric scaling annotations must parse as numbers. If §ALERTMANAGER_WEBHOOK_TOKEN§ is configured, send the matching §X-Alertmanager-Token§ header.

Example test payload:

§§§bash
curl -i -X POST http://localhost:8002/webhooks/alertmanager \
  -H "Content-Type: application/json" \
  -d '{
    "status": "firing",
    "alerts": [{
      "status": "firing",
      "fingerprint": "local-demo-fingerprint-001",
      "startsAt": "2026-12-30T08:00:00Z",
      "labels": {
        "alertname": "SearchAPIHighCPU",
        "service": "search-api",
        "severity": "warning"
      },
      "annotations": {
        "summary": "Search API CPU is elevated",
        "description": "Local webhook smoke test",
        "proposed_action": "SCALE_PODS",
        "target_replicas": "3",
        "estimated_hourly_cost_delta_usd": "15"
      }
    }]
  }'
§§§

Expected response is HTTP 202 with an accepted incident ID and status §QUEUED§. A repeated delivery for the same derived incident ID is reported as §DUPLICATE_IGNORED§. HTTP 202 means accepted/queued, not that the ADK workflow completed.

### GET /incidents/{incident_id}

Returns the incident ledger row and stored workflow result. Status progresses through §QUEUED§, §RUNNING§, then §COMPLETED§ or §FAILED§.

§§§bash
curl http://localhost:8002/incidents/<incident_id>
§§§

A failed result stores the exception class; the full traceback is in event receiver logs.

## 5. Human-governed learning API — port 8002

All §/learning/*§ routes and the incident outcome route use the §X-Learning-Review-Token§ header when §LEARNING_REVIEW_TOKEN§ is configured. If no token is configured, the route is not protected by this token check; keep the service on a trusted local environment.

| Method | Route | Purpose |
|---|---|---|
| POST | §/learning/candidates§ | Submit a human-reported unexpected outcome |
| GET | §/learning/candidates?status=PENDING_REVIEW§ | List candidates, optionally filtered by status |
| GET | §/learning/candidates/{candidate_id}§ | Retrieve candidate and evidence |
| GET | §/learning/candidates/{candidate_id}/history§ | Retrieve review audit history |
| POST | §/learning/candidates/{candidate_id}/review§ | Approve, reject or request investigation |
| POST | §/learning/candidates/{candidate_id}/instruction-proposal§ | Export approved instruction delta |
| POST | §/learning/candidates/{candidate_id}/promote§ | Promote approved test-case candidate to proposal |
| POST | §/learning/export-proposals§ | Export promoted regression cases |
| POST | §/incidents/{incident_id}/outcome§ | Record human-observed incident outcome |

### Submit a candidate

§§§bash
curl -X POST http://localhost:8002/learning/candidates \
  -H "Content-Type: application/json" \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN" \
  -d '{
    "summary": "The incident workflow did not preserve the service identity",
    "category": "HUMAN_REPORTED_UNEXPECTED_OUTCOME",
    "incident_id": "incident-id-if-known",
    "evidence": {
      "observation": "Describe what was observed",
      "expected": "Describe the expected behaviour"
    }
  }'
§§§

### Review a candidate

Decision must be §APPROVE§, §REJECT§ or §NEEDS_INVESTIGATION§. An approval must also include a valid §change_type§ and non-empty §proposed_change§.

Valid change types: §TEST_CASE§, §INSTRUCTION_CHANGE§, §POLICY_CHANGE§, §TOOL_FIX§.

§§§bash
curl -X POST http://localhost:8002/learning/candidates/<candidate_id>/review \
  -H "Content-Type: application/json" \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN" \
  -d '{
    "decision": "APPROVE",
    "reviewer": "on-call-reviewer",
    "notes": "Reproduced and confirmed with evidence.",
    "change_type": "TEST_CASE",
    "proposed_change": "Add a regression case that asserts service identity is preserved."
  }'
§§§

A review is an auditable human decision. It does not change active instructions, deterministic policy code or the curated golden dataset.

### Promote and export a test proposal

Only an approved §TEST_CASE§ candidate can be promoted:

§§§bash
curl -X POST http://localhost:8002/learning/candidates/<candidate_id>/promote \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN"

curl -X POST http://localhost:8002/learning/export-proposals \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN"
§§§

The exported proposal is appended to §evals/proposed_cases.jsonl§. A developer must review and manually incorporate a useful regression into version-controlled evaluation code/data.

### Export an instruction delta

Only an approved §INSTRUCTION_CHANGE§ candidate can create an instruction proposal:

§§§bash
curl -X POST http://localhost:8002/learning/candidates/<candidate_id>/instruction-proposal \
  -H "Content-Type: application/json" \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN" \
  -d '{
    "role": "remediation",
    "instruction_text": "Reviewed additive instruction delta.",
    "reviewer": "on-call-reviewer",
    "rationale": "Evidence-backed reason for the proposed change."
  }'
§§§

The role must be §telemetry§, §finops§ or §remediation§. The proposal is appended to §evals/proposed_instruction_changes.jsonl§ and is marked proposal-only. It captures the base instruction version/hash and does not mutate §sre_agent/instruction_set.json§.

### Record an incident outcome

§§§bash
curl -X POST http://localhost:8002/incidents/<incident_id>/outcome \
  -H "Content-Type: application/json" \
  -H "X-Learning-Review-Token: $LEARNING_REVIEW_TOKEN" \
  -d '{
    "outcome": "Human verified the service recovered after the approved operational action",
    "recorded_by": "on-call-reviewer",
    "notes": "Record only verified observations."
  }'
§§§

## 6. Error handling summary

| HTTP/status | Interpretation |
|---|---|
| 202 from webhook | Alert accepted/queued; workflow still runs asynchronously |
| 400 from webhook | Invalid payload, missing alerts array/service identity or malformed numeric annotations |
| 401 from webhook | Configured webhook token did not match |
| 401 from remediation API | Missing or invalid SRE bearer token |
| 404 | Unknown service, incident or candidate |
| 409 from review routes | Invalid transition, unsupported review choice or candidate not eligible for requested promotion/proposal |

## 7. API safety boundary

These endpoints are demonstration interfaces. They do not provide production identity federation, role-based access control, rate limiting, durable workflow orchestration, or a real approval/execution workflow. Do not expose them publicly.
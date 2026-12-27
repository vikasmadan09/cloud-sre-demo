# Event-driven Cloud SRE & FinOps — Architecture Learning POC

### Google ADK Runner · Alertmanager · FastAPI · FastMCP · Kubernetes (planned local integration)

A personal architecture sandbox exploring how monitoring events can trigger agent-assisted SRE investigation and governed operational decisions without a person starting a chat.

This is an established industry problem, not a claim of a novel or production-ready autonomous SRE platform. The focus is the architecture: event-driven execution, specialised agents, policy boundaries, failure handling, human escalation and evaluation.

## Target event-driven workflow

1. **Detection:** a Kubernetes monitoring rule detects a sustained service-health condition.
2. **Event delivery:** Prometheus Alertmanager sends a webhook to the FastAPI event receiver.
3. **Incident intake:** the receiver normalises the firing alert, identifies the service, creates an incident ID and deduplicates webhook retries.
4. **Programmatic execution:** the receiver creates an isolated ADK session and invokes the existing SequentialAgent through Google ADK Runner.run_async.
5. **Telemetry diagnosis:** a specialised agent retrieves service-health evidence through its MCP tool.
6. **FinOps validation:** a separate capability validates cost/policy prerequisites before a scaling decision.
7. **Guarded decision:** the backend independently enforces short-lived, service-bound validation evidence and deterministic limits.
8. **Human escalation:** missing or unavailable validation blocks scaling and retains incident evidence for an on-call responder.

The Runner is the agent execution engine; it is not the monitoring trigger. Alertmanager delivers the event. The event receiver invokes Runner. The chat interface is not required for this operating flow.

## Current implementation status

**Implemented in this branch**
- Existing three-stage Google ADK sequential agent workflow.
- Programmatic Runner.run_async service with a separate ADK session per incident.
- FastAPI Alertmanager webhook receiver with firing-alert parsing, incident IDs, duplicate suppression and asynchronous background execution.
- Incident status/result ledger in local SQLite.
- Optional shared-token check for webhook requests.
- MCP tools for telemetry, FinOps validation and remediation decisions.
- Backend-issued, five-minute, service-bound, single-use FinOps validation references.
- Backend rejection of missing, expired, replayed or wrong-service evidence.
- Deterministic cost/replica caps and human-approval guardrail for rollback.
- Alert payload unit tests and backend policy tests.

**Still to integrate and validate locally**
- A real local Kubernetes cluster and sample workload.
- Prometheus scraping actual workload metrics.
- Alertmanager rule evaluation and webhook delivery from that cluster.
- Connecting Prometheus-derived service metrics to the telemetry tool rather than the current seeded SQLite health data.
- Running the full webhook → Runner → MCP → decision path with a live Gemini-backed ADK execution.

## FinOps boundary

FinOps is an enterprise cost-governance capability, not a generic cloud-provider approval endpoint. A real enterprise implementation may combine provider pricing/billing data with internal budgets, allocation and policy rules.

The current local FinOps service is a simulation. It does not query a cloud provider's live pricing API or billing account. The backend-issued validation reference demonstrates a policy evidence boundary, not a production financial approval service.

## Safety decision

**Fail closed:** telemetry alone cannot authorize financially sensitive scaling. If FinOps validation is unavailable, incomplete, stale, or cannot be correlated to the requested service, automated scaling is blocked and the incident must be escalated.

The backend remains the final enforcement boundary regardless of agent instructions. The local AUTO_EXECUTED response is only a simulated decision record; it does not change Kubernetes or cloud infrastructure.

## Evaluation and learning loop

- evals/golden_dataset.json is a curated, version-controlled evaluation baseline.
- Backend policy tests cover missing, valid, wrong-service, expired and replayed validation evidence, plus cost/replica guardrails.
- Alert payload tests cover firing/resolved alerts, missing service identity and malformed scaling annotations.
- Runtime observations are kept separate from the curated baseline and must be reviewed before being promoted to evaluation cases or agent instructions.
- Agent instruction or policy changes should be versioned and regression-evaluated before release.

## Local run (after dependencies are installed)

Configure GOOGLE_API_KEY and optional GEMINI_MODEL, SRE_MCP_URL, SRE_BACKEND_URL, and ALERTMANAGER_WEBHOOK_TOKEN environment variables.

Start the local services:

```bash
./start.sh
```

The event receiver health endpoint is http://localhost:8002/health; the Alertmanager webhook is http://localhost:8002/webhooks/alertmanager. The local backend and MCP services listen on ports 8000 and 8001 respectively.

Run unit tests:

```bash
python -m unittest discover -s tests -v
```

Run the backend policy evaluation with the backend running:

```bash
python evals/closed_loop_eval.py
```

## Explicit limitations

This remains a local architecture POC. It does not yet have production identity, durable distributed event/session storage, a queue/broker, production paging, live cloud billing integration, live Kubernetes remediation, or production availability/security controls. The current telemetry and FinOps data are seeded/simulated until the local Kubernetes/Prometheus integration is completed.

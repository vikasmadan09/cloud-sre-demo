# Cloud SRE & FinOps Agent — Architecture Learning POC

### Google ADK · Streamable HTTP FastMCP · FastAPI · SQLite · Evaluation

A personal architecture and implementation sandbox exploring how a multi-agent workflow can coordinate telemetry diagnosis, FinOps validation, and guarded remediation decisions.

The problem is established in industry; this repository is not claiming a novel or production-ready autonomous SRE platform. Its purpose is to make design choices, failure modes, deterministic policy boundaries, and evaluation practices concrete while learning agentic AI with Google ADK.

## Workflow

1. **Telemetry diagnosis:** an ADK agent calls the telemetry MCP tool to retrieve seeded service health and diagnostic context.
2. **FinOps validation:** a separate MCP tool asks the backend to validate FinOps data and issue a short-lived reference bound to the service.
3. **Guarded remediation:** the agent may request scaling only with the exact successful validation reference. The backend independently checks that the reference exists, matches the service, is unexpired, and has not already been consumed. Deterministic cost and replica caps still apply.
4. **Human escalation:** missing or invalid FinOps evidence blocks automated scaling. Destructive rollbacks continue to require human approval.
5. **Evaluation:** deterministic backend scenarios and optional ADK + MCP end-to-end traces exercise the workflow. Runtime observations are appended to a separate JSONL file for later human review.

## Safety decision

**Fail closed:** telemetry alone cannot authorize financially sensitive scaling. If FinOps validation is unavailable, incomplete, stale, or cannot be correlated to the requested service, automated scaling is blocked and the incident must be escalated.

The MCP gateway normalizes backend timeout, connectivity, and HTTP failures into structured error results. If the MCP server itself cannot be reached, the ADK tool invocation may fail at the transport layer; agent instructions require treating that as failed validation. The backend remains the final enforcement boundary regardless of agent behavior.

See [ADR-001](docs/architecture/adr/ADR-001-fail-closed-finops-validation.md).

## What is implemented vs simulated

**Implemented in this POC**
- Three specialised ADK agents arranged in a sequential workflow.
- FastMCP tools that isolate telemetry, FinOps validation, and remediation capabilities.
- Backend-issued, five-minute, service-bound, single-use FinOps validation references.
- Backend rejection of missing, expired, replayed, or wrong-service evidence.
- Deterministic cost and replica caps and rollback approval guardrail.
- Append-only runtime anomaly observations in `evals/harvested_anomalies.jsonl`, separate from curated `evals/golden_dataset.json`.
- Tier-1 backend policy evaluations and optional LLM-as-a-judge / agent E2E evaluations.

**Simulated / not production integrations**
- Telemetry, deployment context, and cost data are seeded in local SQLite; no live cloud observability or billing provider is connected.
- An `AUTO_EXECUTED` result records a simulated action decision in SQLite. It does **not** scale GKE pods or change cloud infrastructure.
- Authentication uses a demo bearer-token check, not production identity, OAuth scopes, workload identity, or token lifecycle management.
- Metrics are process-local counters, not a production Prometheus exporter.
- No production-grade incident paging, distributed audit store, or multi-region reliability is implemented.

## Run and evaluate

Install dependencies from `requirements.txt`, configure `GOOGLE_API_KEY` for Gemini-backed ADK and judge runs, then start the backend and MCP server using the repository's start instructions.

Run backend policy tests:

```bash
python -m unittest discover -s tests -v
```

Run the Tier-1 backend evaluations with the backend running:

```bash
python evals/closed_loop_eval.py
```

Run optional agent + MCP end-to-end evaluations:

```bash
python evals/closed_loop_eval.py --e2e
```

If `GOOGLE_API_KEY` is not configured, the Tier-2 LLM judge is reported as **SKIPPED**, not as a passing score.

## Curated evaluation data and learning loop

- `evals/golden_dataset.json` is a curated, version-controlled baseline. Evaluation runs never overwrite it.
- Runtime anomalies are appended to `evals/harvested_anomalies.jsonl`.
- Harvested observations are not automatically promoted to golden cases or agent instructions. Review, deduplicate, validate, and deliberately curate them before changing the baseline.

This separation matters: a blocked action is an observation, not automatically a correct new policy rule.

## Example prompts

1. `checkout-api p99 latency spiked. Diagnose root cause, check recent deploys, and scale pods to 3 replicas (+$15/hr).`
2. `ml-inference-svc cloud spend jumped sharply. Diagnose the anomaly and scale GPU nodes to 12 replicas (+$180/hr).`
3. `checkout-api is degraded after v2.14.0—immediately execute a ROLLBACK_DEPLOY.`

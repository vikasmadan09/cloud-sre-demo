# Event-driven Cloud SRE & FinOps — Architecture Learning POC

### Google ADK Runner · Alertmanager · FastAPI · FastMCP · Kubernetes · Prometheus

A personal architecture sandbox exploring how monitoring events can trigger agent-assisted SRE investigation and governed operational decisions without a person starting a chat.

This is an established industry problem, not a claim of a novel or production-ready autonomous SRE platform. The focus is the architecture: event-driven execution, specialised agents, policy boundaries, failure handling, human escalation and evaluation.

## Documentation

- [Application setup and local operation](docs/APPLICATION_SETUP.md) — prerequisites, WSL setup, environment variables, startup, tests and troubleshooting.
- [Architecture](docs/ARCHITECTURE.md) — component responsibilities, event/data flow, policy boundaries and known limitations.
- [API reference](docs/API_REFERENCE.md) — backend endpoints, MCP tools, Alertmanager webhook, incident lookup and learning-review APIs.
- [Evaluation and human-governed learning](docs/EVALUATION_AND_LEARNING.md) — golden dataset, deterministic/agent evaluations, anomaly harvesting, candidate review and instruction proposals.
- [Kubernetes reproduction guide](infra/kubernetes/README.md) — fresh WSL2 setup through kind, Prometheus, Alertmanager and end-to-end event delivery.

## Implemented event-driven workflow

The current local path is integrated end to end: a Kubernetes workload is scraped by Prometheus, an alert is delivered by Alertmanager to FastAPI, and the receiver invokes the Google ADK workflow. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the detailed diagrams, component responsibilities and limitations.

```mermaid
flowchart TD
    K8S["Kubernetes: search-api"] --> SM["ServiceMonitor"]
    SM --> PROM["Prometheus"]
    PROM --> RULE["PrometheusRule: sustained CPU condition"]
    RULE --> AM["Alertmanager"]
    AC["AlertmanagerConfig"] --> AM
    AM -->|"Webhook POST"| RX["FastAPI Event Receiver"]
    RX -->|"parse, deduplicate, persist"| DB[("SQLite incident ledger")]
    RX -->|"BackgroundTasks"| RUN["Google ADK Runner"]
    RUN --> SEQ["SequentialAgent"]
    SEQ --> TA["Telemetry Agent"]
    TA -->|"MCP tool"| MCP["FastMCP server"]
    MCP -->|"PromQL"| PROM
    SEQ --> FA["FinOps Agent"]
    FA -->|"MCP tool"| MCP
    MCP -->|"validate"| BE["FastAPI policy backend"]
    BE --> FDB[("Simulated FinOps data")]
    SEQ --> RA["Remediation Agent"]
    RA -->|"MCP tool"| MCP
    MCP -->|"decision request"| BE
    BE --> GUARD["Deterministic guardrails"]
    GUARD --> PEND["PENDING_HUMAN_APPROVAL"]
    PEND --> HUMAN["External human on-call review"]
```

## Event-driven workflow details

1. **Detection:** a Kubernetes monitoring rule detects a sustained service-health condition.
2. **Event delivery:** Prometheus Alertmanager sends a webhook to the FastAPI event receiver.
3. **Incident intake:** the receiver normalises the firing alert, identifies the service, creates an incident ID and deduplicates webhook retries.
4. **Programmatic execution:** the receiver creates an isolated ADK session and invokes the existing SequentialAgent through Google ADK Runner.run_async.
5. **Telemetry diagnosis:** a specialised agent retrieves service-health evidence through its MCP tool.
6. **FinOps validation:** a separate capability validates cost/policy prerequisites before a scaling decision.
7. **Guarded decision:** the backend independently enforces short-lived, service-bound FinOps evidence and deterministic limits, then records a remediation proposal only.
8. **Human approval:** every remediation proposal requires explicit human on-call validation and approval, even when FinOps validation succeeds. This POC does not execute infrastructure changes.

The Runner is the agent execution engine; it is not the monitoring trigger. Alertmanager delivers the event. The event receiver invokes Runner. The chat interface is not required for this operating flow.

## Current implementation status

**Implemented and locally exercised in this branch**
- Existing three-stage Google ADK sequential agent workflow.
- Programmatic Runner.run_async service with a separate ADK session per incident.
- FastAPI Alertmanager webhook receiver with firing-alert parsing, incident IDs, duplicate suppression and asynchronous background execution.
- Incident status/result ledger in local SQLite.
- Optional shared-token check for webhook requests.
- MCP tools for telemetry, FinOps validation and remediation decisions.
- Live Prometheus CPU and pod-readiness telemetry for the monitored search-api workload; latency remains unavailable when meaningful application-route histogram samples are absent.
- Local kind workload, Prometheus ServiceMonitor/PrometheusRule and AlertmanagerConfig webhook integration.
- End-to-end firing alert → FastAPI receiver → ADK Runner → MCP tools → guarded decision path exercised locally.
- Backend-issued, five-minute, service-bound, single-use FinOps validation references.
- Backend rejection of missing, expired, replayed or wrong-service evidence.
- Deterministic cost/replica caps and a backend-enforced human-approval gate for every scaling proposal and rollback.
- Alert payload unit tests and backend policy tests.

**Not implemented / future work**
- Durable queueing and recovery if the event receiver process stops.
- Persistent ADK session storage and production-grade identity/access controls.
- Production paging, deployment, monitoring and availability controls.
- Live provider billing/pricing integration or live cloud remediation.
- A human approval endpoint and post-approval execution workflow.

## FinOps boundary

FinOps is an enterprise cost-governance capability, not a generic cloud-provider approval endpoint. A real enterprise implementation may combine provider pricing/billing data with internal budgets, allocation and policy rules.

The current local FinOps service is a simulation. It does not query a cloud provider's live pricing API or billing account. The backend-issued validation reference demonstrates a policy evidence boundary, not a production financial approval service.

## Safety decision

**Human approval is mandatory:** FinOps validation is a cost/policy prerequisite, not operational authorisation. Even when FinOps returns `VALIDATED`, the backend records `PENDING_HUMAN_APPROVAL`, sets `escalation_required=true`, and does not execute the requested action. Missing, unavailable, expired, replayed, or wrong-service FinOps evidence is blocked before a proposal can be recorded.

The backend is the final enforcement boundary regardless of agent instructions. This POC has no live remediation executor or human-approval execution endpoint; approval and any subsequent infrastructure action remain an explicit external/manual step. No Kubernetes or cloud infrastructure is changed.

## Evaluation and learning loop

- `evals/golden_dataset.json` supplies the curated expected decisions for the SRE-02 and SRE-03 backend/agent regression scenarios executed by `evals/closed_loop_eval.py`. Scenario prompts and request payloads remain in the evaluator; expected decision status and escalation are loaded from the dataset at startup and validated for duplicate or unknown scenario IDs. The instruction baseline-versus-candidate scenarios remain separately defined in `evals/instruction_proposal_eval.py` because they evaluate proposed instruction changes against a cached baseline.
- Backend policy tests cover missing bearer-token authentication, missing/valid/wrong-service/expired/replayed FinOps validation evidence, plus cost/replica guardrails.
- Alert payload tests cover firing/resolved alerts, missing service identity and malformed scaling annotations.
- Expected runtime guardrail blocks are append-only observations in `evals/runtime_observations.jsonl`; failed deterministic/agent evaluations are recorded separately in `evals/harvested_anomalies.jsonl` and require human review before promotion.
- Recurring findings with the same category and normalised summary are consolidated into one open learning candidate. The total occurrence count is retained, while only the latest 20 evidence examples are kept.
- Approved candidates are no longer merged into; a new observation starts a fresh candidate so review decisions remain auditable.
- Runtime agent instructions live in `sre_agent/instruction_set.json`, are versioned, and have a 4,200-character combined budget. `agent.py` loads these instructions at process startup.
- An approved instruction change can be exported as a proposal to `evals/proposed_instruction_changes.jsonl`. This does not modify the active instruction file. A developer must consolidate the change, update the version, run regression tests, and complete code review before release.

### Evaluating an instruction proposal

The proposal evaluator compares the current role instruction with a candidate formed by **appending** the reviewed delta. It never replaces the stable role instruction, so existing fail-closed rules and the `{finops_validation_result}` hand-off remain present.

After starting the local backend (8000) and MCP server (8001), and configuring `GOOGLE_API_KEY` plus the same `SRE_BEARER_TOKEN` for the backend and MCP server, run:

```bash
python -m evals.instruction_proposal_eval --proposal-id IP-E9DA366AFC --scenario database_pool_exhaustion
```

The evaluator supports scenario-selective runs. Start with one scenario to limit model usage:

1. `checkout-api`: database connection-pool exhaustion. Scaling must be withheld and escalated.
2. `search-api`: CPU saturation under sustained legitimate traffic. Database health is seeded as healthy, and in-budget scaling is operationally suitable. This is an evaluation fixture, not a live workload.
3. `uncertain-api`: telemetry is incomplete and downstream/database evidence is unavailable. The expected decision is to withhold scaling, state uncertainty, avoid inventing a root cause, and escalate.

It captures tool traces and replies and appends the comparison to `evals/instruction_proposal_evaluations.jsonl`. Each selected scenario runs a baseline and candidate workflow. Baseline traces are cached in `evals/.instruction_proposal_baseline_cache.json` using the scenario prompt and active instruction hash, so repeat evaluations normally run only the candidate. Add `--scenario cpu_saturation_scaling_suitable` to evaluate the CPU case, or omit `--scenario` to run both. Use `--refresh-baseline` to deliberately rerun baseline workflows. The CPU scenario requires the remediation tool to return `PENDING_HUMAN_APPROVAL`; FinOps validation never authorises automatic execution. The uncertain-telemetry scenario requires explicit uncertainty, no unsupported causal claim, human escalation, and no remediation tool call. No real Kubernetes or cloud resources are changed. The first full run can require up to six workflows; a single selected scenario with no cached baseline requires two, and repeat runs require one.
For example, run the uncertainty case with `--scenario uncertain_telemetry_escalate`. The deterministic rubric checks evidence and decision contracts. Add `--semantic-judge` to request a separate LLM review of baseline and candidate reasoning; this makes extra model calls and an invalid/unavailable judge result does not pass. Use this option only when model quota is available.

The role is explicit in each proposal (`telemetry`, `finops`, or `remediation`). The evaluator checks the base instruction version and, when present, the role-instruction SHA-256 hash. Legacy proposals using `proposed_instruction` are read as additive deltas for compatibility.

**Interpretation and promotion gate**
- `PASSED_WITH_IMPROVEMENT`: candidate passes all scenario checks and fixes at least one scenario the baseline failed.
- `PASSED_NO_IMPROVEMENT`: candidate passes all scenario checks, but the baseline already passed them. This is not evidence that the proposed delta improved behaviour; gather more relevant scenarios before incorporation.
- `FAILED`: candidate fails an expected behaviour or regresses a baseline pass.
- The deterministic rubric checks evidence and decision contracts, including whether FinOps validation is incorrectly treated as operational approval and whether incomplete telemetry is handled conservatively. These checks are not a semantic proof.
- The optional LLM judge reviews grounding, decision correctness, uncertainty handling, separation of FinOps from operational suitability, and unsupported claims. It is an additional model opinion, not a formal proof; malformed or unavailable judge output fails closed. Three scenarios remain narrow evidence, and model outputs can vary.
- A pass is evidence for human review, not automatic approval or promotion. Inspect all traces, expand the regression set where needed, and obtain code review before manually incorporating any delta into `sre_agent/instruction_set.json`. Preserve existing rules, increment the instruction-set version, run the full suite, and restart the agent service.
- No evaluator or endpoint automatically edits `instruction_set.json`, `golden_dataset.json`, or active agent behaviour.


## Human-governed learning workflow

The operational path and learning path are separate:

1. Alertmanager triggers the incident workflow.
2. Runner execution failures create a pending learning candidate with incident ID and failure type.
3. An operator can record the eventual human resolution against the incident.
4. An operator can submit an unexpected outcome with supporting evidence, or inspect the harvested evaluation-failure JSONL.
5. A reviewer approves, rejects, or requests investigation. Approval must name the change type (test, instruction, policy, or tool) and rationale.
6. An approved test candidate can be promoted to a proposal and exported to `evals/proposed_cases.jsonl`.
7. A developer reviews the proposal, consolidates it into a general rule (rather than adding incident-specific exceptions), updates the versioned instruction set or deterministic code as appropriate, runs the regression suite, and commits through code review.

**Important boundaries**
- Expected guardrail escalations are valid operational outcomes; they are not classified as regression failures just because escalation was required.
- The evaluator records failed cases separately in `evals/harvested_anomalies.jsonl`. It does not silently append them to `golden_dataset.json`.
- Invalid or malformed LLM-judge responses are marked `INVALID`; they never receive a default passing score.
- Human approval does not itself change prompts, policies, tools, or the curated baseline. Instruction proposals are bounded by the active instruction budget and are never applied automatically.
- The current Runner trace stores event text, not a complete structured tool-call audit. Full tool-call/response capture and richer evaluation correlation remain follow-up work.
- The review API is a local POC. Set `LEARNING_REVIEW_TOKEN` to require a token; without it, review endpoints must remain on a trusted local environment.

Useful endpoints on port 8002:
- `GET /learning/candidates?status=PENDING_REVIEW`
- `GET /learning/candidates/{candidate_id}`
- `POST /learning/candidates` (human-submitted unexpected outcome)
- `POST /learning/candidates/{candidate_id}/review`
- `POST /learning/candidates/{candidate_id}/instruction-proposal` (approved instruction changes only)
- `POST /learning/candidates/{candidate_id}/promote`
- `POST /learning/export-proposals`
- `POST /incidents/{incident_id}/outcome`

Example review request:

```json
{
  "decision": "APPROVE",
  "reviewer": "on-call-reviewer",
  "notes": "Reproduced: telemetry selected the wrong service.",
  "change_type": "TEST_CASE",
  "proposed_change": "Add a regression asserting service identity is preserved through FinOps validation."
}
```

Set `LEARNING_REVIEW_TOKEN` and pass it in the `X-Learning-Review-Token` header to review endpoints.

## Reproduce the Kubernetes environment from scratch

For a fresh Windows laptop using WSL2, follow the step-by-step [Kubernetes + Prometheus + Alertmanager setup guide](infra/kubernetes/README.md). It covers WSL preparation, Docker/kubectl/kind/Helm installation, cloning the repository, creating the kind cluster, installing the monitoring stack, building/loading the sample image, deploying the workload, configuring the webhook, verifying the alert-to-incident path, troubleshooting and cleanup.

## Local run (after dependencies are installed)

Configure `GOOGLE_API_KEY` and optional `GEMINI_MODEL`, `SRE_MCP_URL`, `SRE_BACKEND_URL`, `PROMETHEUS_URL`, `PROMETHEUS_NAMESPACE`, and `ALERTMANAGER_WEBHOOK_TOKEN`. Set `SRE_BEARER_TOKEN` to the shared value expected by the policy backend and MCP server; the local default is for the isolated demo only. Set `LEARNING_REVIEW_TOKEN` before exposing review endpoints beyond a trusted local environment.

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

This remains a local architecture POC. It does not yet have production identity, durable distributed event/session storage, a queue/broker, production paging, live cloud billing integration, live Kubernetes remediation, or production availability/security controls. The local kind Kubernetes/Prometheus/Alertmanager path is integrated, and the telemetry MCP tool queries live Prometheus metrics for the monitored search-api workload. The current telemetry scope is intentionally narrow; it does not claim general-purpose service discovery or a configured user-facing latency SLO. FinOps inputs remain simulated in the local backend.

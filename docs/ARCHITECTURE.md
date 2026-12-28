# Architecture — Event-driven Cloud SRE & FinOps Learning POC

This document describes the implemented local flow and distinguishes live integrations from simulated services and future work.

## 1. End-to-end incident path

```mermaid
flowchart TD
    subgraph CLUSTER["Local kind cluster"]
      APP["search-api Deployment + Service"]
      SM["ServiceMonitor"]
      APP -->|" /metrics "| SM
    end

    subgraph MON["Prometheus monitoring stack"]
      PROM["Prometheus"]
      RULE["PrometheusRule: SearchAPIHighCPU"]
      AM["Alertmanager"]
      AMCFG["AlertmanagerConfig: search-api-webhook"]
      SM --> PROM
      RULE --> PROM
      PROM -->|"Firing alert"| AM
      AMCFG --> AM
    end

    subgraph INTAKE["FastAPI event receiver — port 8002"]
      WH["POST /webhooks/alertmanager"]
      PARSE["Parse + normalise alert"]
      CLAIM["SQLite incident ledger + deduplication"]
      TASK["FastAPI BackgroundTasks"]
      WH --> PARSE --> CLAIM --> TASK
    end

    AM -->|"HTTP webhook"| WH
    subgraph ADK["Google ADK"]
      RUNNER["Runner.run_async + isolated in-memory session"]
      SEQ["SequentialAgent"]
      TEL["Telemetry diagnostics agent"]
      FIN["FinOps validation agent"]
      REM["Guarded remediation decision agent"]
      RUNNER --> SEQ --> TEL --> FIN --> REM
    end
    TASK --> RUNNER

    subgraph MCP["FastMCP server — port 8001"]
      TTOOL["diagnose_service_health"]
      FTOOL["check_finops_and_deploys"]
      RTOOL["execute_safe_remediation"]
    end
    TEL --> TTOOL
    FIN --> FTOOL
    REM --> RTOOL

    TTOOL -->|"PromQL queries"| PROM
    FTOOL -->|"HTTP validation request"| BACKEND
    RTOOL -->|"HTTP decision request"| BACKEND

    subgraph POLICY["FastAPI policy backend — port 8000"]
      BACKEND["Policy API"]
      FINDB[("SQLite seeded service / FinOps data")]
      EVIDENCE[("Short-lived, service-bound,<br/>single-use validation reference")]
      CHECKS["Deterministic evidence + cost/replica checks"]
      ACTION[("Incident action record")]
      BACKEND --> FINDB
      BACKEND --> EVIDENCE
      BACKEND --> CHECKS --> ACTION
    end

    ACTION --> STATUS["PENDING_HUMAN_APPROVAL<br/>escalation_required = true"]
    STATUS --> HUMAN["Human on-call review<br/>outside this POC"]
```

## 2. Execution sequence

1. The search-api workload exposes metrics. A Prometheus ServiceMonitor scrapes the service.
2. A PrometheusRule evaluates the sustained CPU condition. Prometheus sends a firing alert to Alertmanager.
3. The AlertmanagerConfig routes the matching alert to the FastAPI webhook.
4. event_receiver.py parses the payload, claims the incident in SQLite to suppress duplicate deliveries, and schedules processing with FastAPI BackgroundTasks.
5. runner_service.py creates an isolated in-memory ADK session and calls Runner.run_async on the SequentialAgent.
6. The telemetry agent calls the telemetry MCP tool, which queries Prometheus for live CPU and pod-readiness metrics for the monitored search-api workload.
7. The FinOps agent calls the FinOps MCP tool. The local backend reads seeded service/cost data and issues a short-lived validation reference.
8. The remediation agent receives the FinOps result and may request a guarded action. The backend independently checks the validation reference and deterministic limits.
9. If prerequisites pass, the backend records a proposal with PENDING_HUMAN_APPROVAL. It does not change Kubernetes or cloud infrastructure. The receiver stores the workflow result for retrieval through GET /incidents/{incident_id}.

## 3. Component responsibilities and boundaries

| Component | Responsibility | Important boundary |
|---|---|---|
| Kubernetes + sample API | Runs the monitored workload and exposes metrics | Local kind cluster, one sample service |
| Prometheus | Scrapes metrics and evaluates alert rules | CPU and pod readiness are live; latency may be unavailable |
| Alertmanager | Routes firing alerts to the webhook | Webhook delivery may be retried |
| FastAPI event receiver | Parses, deduplicates, tracks and schedules incidents | SQLite + in-process BackgroundTasks, not a durable queue |
| Google ADK Runner | Executes one incident session | Session state is in memory |
| SequentialAgent | Runs telemetry → FinOps → remediation stages | Specialised agents; later stages receive prior context |
| FastMCP server | Exposes narrowly scoped tools to agents | Bridges agents to Prometheus and backend APIs |
| Telemetry MCP tool | Queries Prometheus | Currently supports the monitored search-api workload |
| FinOps backend | Supplies simulated cost/policy data and validation evidence | No live cloud billing integration |
| Remediation backend | Enforces evidence and deterministic guardrails | Records proposals only; no infrastructure executor |
| Human on-call | Reviews the proposed operational action | Approval and post-approval execution are external/manual |

## 4. Decision and safety model

The three decision responsibilities are deliberately separate:

- **Telemetry:** Is there observable evidence of service degradation? The current live telemetry integration reports CPU usage and pod readiness from Prometheus. It does not infer a user-facing latency SLO when meaningful application-route latency samples are unavailable.
- **FinOps:** Are the cost and policy prerequisites satisfied? In this POC, service/cost inputs are seeded simulation data. A successful result issues a short-lived, service-bound, single-use validation reference.
- **Operational authorisation:** Should the proposed change actually be carried out? FinOps validation is not operational approval. Every remediation proposal still stops at PENDING_HUMAN_APPROVAL.

The backend is the final enforcement boundary. Missing, expired, replayed or wrong-service validation evidence is rejected. Cost and replica limits are checked deterministically. Even when all checks pass, the backend records a proposal and returns escalation_required=true. There is no approval endpoint or infrastructure execution path in this POC.

## 5. Separate human-governed learning path

```mermaid
flowchart TD
    INCIDENT["Incident execution / outcome"] --> OBS["Failure or unexpected observation"]
    OBS --> CAND["Learning candidate"]
    CAND --> REVIEW["Human review"]
    REVIEW -->|"Approved test case"| TEST["Proposed regression case"]
    REVIEW -->|"Approved instruction change"| INSTR["Append-only instruction proposal"]
    TEST --> DEV["Developer review + regression + code review"]
    INSTR --> DEV
    DEV --> RELEASE["Manually update versioned code / instructions"]
```

Expected guardrail escalation is a valid operational result, not automatically a learning failure. Runtime observations and proposed test cases remain separate from the curated golden evaluation dataset. No endpoint automatically edits the active instruction set or golden dataset.

## 6. Runtime semantics and limitations

- The webhook returns HTTP 202 after scheduling accepted incidents.
- Duplicate incident deliveries already marked QUEUED, RUNNING or COMPLETED are ignored.
- The receiver persists incident status and result JSON in SQLite.
- FastAPI BackgroundTasks runs inside the API process. A process crash can lose accepted but unfinished work; this is not equivalent to a durable message broker.
- ADK sessions use InMemorySessionService; session state is not durable across process restarts.
- ADK_MAX_CONCURRENT_INCIDENTS bounds concurrent Runner executions.
- The current Runner trace stores event text, not a complete structured tool-call audit.

**Demonstrated locally:** kind workload deployment, Prometheus scraping/rule evaluation, Alertmanager webhook delivery, programmatic ADK Runner invocation, live Prometheus CPU/pod-readiness telemetry, simulated FinOps validation, backend guardrails and the human-approval proposal state.

**Not implemented:** durable distributed queue or incident recovery, persistent ADK sessions, production identity/HA/paging, general service discovery, live cloud billing data, a human approval API, Kubernetes scaling/rollback execution, or a configured user-facing latency/error SLO.

This is an architecture learning POC, not a production-ready autonomous SRE service.

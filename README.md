# Autonomous Cloud Incident & FinOps Troubleshooting Agent
### Spec-Driven Multi-Agent Learning Sandbox (Google ADK + Streamable HTTP FastMCP + FastAPI + Closed-Loop Evals)

A personal R&D reference implementation exploring how to move multi-agent AI beyond simple chat wrappers into governed infrastructure workflows. It correlates microservice latency spikes with deployment history and FinOps spend anomalies, enforces deterministic budget/rollback guardrails, and runs a 2-tier closed-loop evaluation pipeline.

## Architectural Pillars Implemented
1. **Least-Privilege Multi-Agent Routing (`sre_agent/agent.py`):** Supervisor Router delegating across `telemetry_diagnostics_agent`, `finops_deploy_agent`, and `safe_remediation_agent` with SDK-level `tool_filter` isolation.
2. **Streamable HTTP MCP Gateway (`mcp_server.py`):** Decouples backend microservices, strips verbose stack traces (~50% token savings), and propagates Bearer auth tokens.
3. **Deterministic FinOps & Safety Guardrails (`backend.py` + SQLite):** Auto-approves safe pod scaling (`<=4` replicas, `<=$50/hr`), blocks destructive `ROLLBACK_DEPLOY` or over-budget GPU scaling (`+$180/hr`), and generates a structured **SRE War-Room Escalation Card**.
4. **Closed-Loop Evaluation & Observability (`evals/closed_loop_eval.py` & `/insights`):** Combines Tier-1 deterministic assertions, Tier-2 `gemini-3.5-flash-lite` LLM-as-a-Judge groundedness scoring, automatic anomaly harvesting into `evals/golden_dataset.json`, and Prometheus `/metrics` + `/insights` telemetry.

## Quick Test Prompts (Type `Hi` in ADK Web UI)
1. `checkout-api p99 latency spiked. Diagnose root cause, check recent deploys, and scale pods to 3 replicas (+$15/hr).`
2. `ml-inference-svc cloud spend jumped sharply. Diagnose the anomaly and scale GPU nodes to 12 replicas (+$180/hr).`
3. `checkout-api is degraded after v2.14.0—immediately execute a ROLLBACK_DEPLOY.`

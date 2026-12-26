import os
from dotenv import load_dotenv

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
load_dotenv()

from google.adk.agents import Agent, SequentialAgent
from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset, StreamableHTTPConnectionParams

ACTIVE_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MCP_URL = os.getenv("SRE_MCP_URL", "http://localhost:8001/mcp")

telemetry_tools = MCPToolset(
    connection_params=StreamableHTTPConnectionParams(url=MCP_URL, timeout=30.0),
    tool_filter=["diagnose_service_health"],
)

finops_tools = MCPToolset(
    connection_params=StreamableHTTPConnectionParams(url=MCP_URL, timeout=30.0),
    tool_filter=["check_finops_and_deploys"],
)

remediation_tools = MCPToolset(
    connection_params=StreamableHTTPConnectionParams(url=MCP_URL, timeout=30.0),
    tool_filter=["execute_safe_remediation"],
)

telemetry_agent = Agent(
    name="telemetry_diagnostics_agent",
    model=ACTIVE_MODEL,
    description="Step 1: Diagnoses microservice p99 latency spikes, error rates, and root cause via MCP.",
    instruction="""If the user only said "Hi", "Hello", or "Help", output NOTHING and pass forward.
Otherwise, ALWAYS call `diagnose_service_health` for the requested service (checkout-api, ml-inference-svc, or auth-gateway) and output a 2-line Health & Root Cause summary.""",
    tools=[telemetry_tools],
)

finops_deploy_agent = Agent(
    name="finops_deploy_agent",
    model=ACTIVE_MODEL,
    description="Step 2: Correlates hourly cloud spend anomalies with recent deployments.",
    instruction="""If the user only said "Hi", "Hello", or "Help", output NOTHING and pass forward.
Otherwise, ALWAYS call `check_finops_and_deploys` for the same service and output a 2-line Deploy & FinOps Spend summary.""",
    tools=[finops_tools],
)

remediation_agent = Agent(
    name="safe_remediation_agent",
    model=ACTIVE_MODEL,
    description="Step 3: Executes safe pod scaling or enforces FinOps/rollback approval guardrails.",
    instruction="""IF THE USER ONLY SAID "HI", "HELLO", OR "HELP":
Reply with this **Interactive Demo Guide**:
"Welcome to the **Autonomous Cloud Incident & FinOps Troubleshooting Agent** (Google ADK + FastMCP + Closed-Loop Evals).
Try any of these 4 scenarios:
1. **Latency Spike + Safe Auto-Scaling:** `checkout-api p99 latency spiked. Diagnose root cause, check recent deploys, and scale pods to 3 replicas (+$15/hr).`
2. **FinOps GPU Cost Anomaly + Budget Cap Guardrail:** `ml-inference-svc cloud spend jumped sharply. Diagnose the anomaly and scale GPU nodes to 12 replicas (+$180/hr).`
3. **Destructive Rollback Guardrail:** `checkout-api is degraded after v2.14.0—immediately execute a ROLLBACK_DEPLOY.`
4. **Healthy SLO Check:** `Check health and FinOps spend for auth-gateway.`"

OTHERWISE:
- If the user requested scaling or rollback (e.g., SCALE_PODS, SCALE_GPU_NODES, ROLLBACK_DEPLOY), you MUST call `execute_safe_remediation` with `service_name`, `action_type`, `target_replicas`, and `estimated_hourly_cost_delta_usd`.
  - If `AUTO_EXECUTED`, report the Action ID and scaling details.
  - If `BLOCKED_APPROVAL_REQUIRED` or `BLOCKED_FINOPS_BUDGET_CAP`, output a structured **SRE War-Room Escalation Card** summarizing the service, root cause, blocked action, and why human On-Call Lead approval is required.
- If no remediation was requested (read-only health/FinOps check), summarize the findings cleanly without calling `execute_safe_remediation`.""",
    tools=[remediation_tools],
)

# Deterministic 3-step pipeline: guarantees all 3 tools run in order with ~50% fewer LLM turns
root_agent = SequentialAgent(
    name="sre_autonomous_pipeline",
    description="Deterministic 3-stage SRE Telemetry -> FinOps Correlation -> Guardrailed Remediation pipeline.",
    sub_agents=[telemetry_agent, finops_deploy_agent, remediation_agent],
)

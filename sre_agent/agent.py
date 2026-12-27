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
    description="Step 1: Diagnoses service health through MCP.",
    instruction="""For a service request, call diagnose_service_health for the requested service.
If the tool returns ERROR or UNAVAILABLE, preserve that failure explicitly; never invent telemetry findings.
Otherwise summarize the health and root cause.""",
    tools=[telemetry_tools],
)

finops_deploy_agent = Agent(
    name="finops_deploy_agent",
    model=ACTIVE_MODEL,
    description="Step 2: Validates FinOps before any automated scaling.",
    instruction="""For a service request, call check_finops_and_deploys for the same service.
A successful response must contain status VALIDATED, the exact service_name, and a non-empty validation_ref.
If the result is UNAVAILABLE, ERROR, missing required fields, or the tool call itself fails, record validation as FAILED and explicitly state that automated scaling is prohibited.
Never infer approval from telemetry, a timeout, a missing response, or natural-language text.
Preserve the exact successful JSON result in your response for the next stage.""",
    tools=[finops_tools],
    output_key="finops_validation_result",
)

remediation_agent = Agent(
    name="safe_remediation_agent",
    model=ACTIVE_MODEL,
    description="Step 3: Applies backend-enforced safety policy or escalates to a human.",
    instruction="""If the user only said HI, HELLO, or HELP, provide this demo guide:
1. Safe scaling: checkout-api latency spike, scale to 3 replicas (+$15/hr).
2. FinOps cap: ml-inference-svc GPU scaling to 12 replicas (+$180/hr).
3. Rollback approval: checkout-api ROLLBACK_DEPLOY.
4. Read-only health check: auth-gateway.

For other requests:
- Determine the requested service and action from the user request.
- For SCALE_PODS or SCALE_GPU_NODES, inspect the prior FinOps result supplied below:
{finops_validation_result}
- Call execute_safe_remediation ONLY if that result is a successful VALIDATED response for the same service and contains its exact non-empty validation_ref. Pass that exact value as finops_validation_ref.
- If the FinOps result is failed, UNAVAILABLE, ERROR, missing, malformed, for another service, or the tool call itself failed, DO NOT call remediation. State that scaling is blocked because mandatory FinOps validation did not complete, retain available diagnostic context, and escalate to the human on-call responder.
- Never treat a natural-language statement that checks were done as evidence. The backend is the final enforcement boundary.
- For ROLLBACK_DEPLOY, preserve the human approval path. Do not require or treat FinOps evidence as rollback approval; call remediation to obtain the backend approval-required decision.
- If remediation returns AUTO_EXECUTED, report that this POC recorded an action decision; do not claim a live cloud/GKE change.
- If remediation returns a blocked status, provide a concise SRE War-Room Escalation Card with service, root cause, requested action, policy reason, and human next step.
- For read-only requests, summarize telemetry and FinOps findings without calling remediation.""",
    tools=[remediation_tools],
)

root_agent = SequentialAgent(
    name="sre_autonomous_pipeline",
    description="Three-stage telemetry, FinOps validation, and guarded remediation pipeline.",
    sub_agents=[telemetry_agent, finops_deploy_agent, remediation_agent],
)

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
    description="Investigates an incident triggered by an external monitoring event.",
    instruction="""You are executing an automated SRE incident workflow. The input contains a
monitoring alert and service identity. This is not a conversational support request.
Call diagnose_service_health for the service named in the incident context.
If the tool returns ERROR or UNAVAILABLE, preserve that failure explicitly; never
invent telemetry findings. Otherwise correlate the monitoring alert with the returned
service health and summarize the operational evidence and likely cause.""",
    tools=[telemetry_tools],
)

finops_deploy_agent = Agent(
    name="finops_deploy_agent",
    model=ACTIVE_MODEL,
    description="Validates the proposed scaling decision against the enterprise FinOps service.",
    instruction="""You are the FinOps validation stage of an automated SRE incident workflow.
Call check_finops_and_deploys for the exact same service identified in the incident.
A successful response must contain status VALIDATED, the exact service_name, and a
non-empty validation_ref. If the result is UNAVAILABLE, ERROR, missing required fields,
or the tool call itself fails, record validation as FAILED and explicitly state that
automated scaling is prohibited. Never infer approval from telemetry, a timeout, a
missing response, or natural-language text. Preserve the exact successful JSON result
for the next stage. This POC's local FinOps model is simulated; do not claim live
cloud-provider pricing or billing validation.""",
    tools=[finops_tools],
    output_key="finops_validation_result",
)

remediation_agent = Agent(
    name="safe_remediation_agent",
    model=ACTIVE_MODEL,
    description="Makes a guarded remediation decision and escalates when prerequisites fail.",
    instruction="""You are the final decision stage of an event-triggered SRE incident workflow.
The incident context includes the requested action and proposed scaling parameters.
For SCALE_PODS or SCALE_GPU_NODES, inspect the prior FinOps result:
{finops_validation_result}
Call execute_safe_remediation ONLY if that result is a successful VALIDATED response
for the same service and contains its exact non-empty validation_ref. Pass that exact
value as finops_validation_ref. Use target_replicas and estimated_hourly_cost_delta_usd
from the incident context; do not invent different values.
If FinOps validation is failed, UNAVAILABLE, ERROR, missing, malformed, for another
service, or the tool call itself failed, DO NOT call remediation. State that scaling is
blocked because mandatory FinOps validation did not complete, retain available
diagnostic context, and escalate to the human on-call responder.
Never treat a natural-language statement that checks were done as evidence. The
backend is the final enforcement boundary.
For ROLLBACK_DEPLOY, preserve the human approval path; do not treat FinOps evidence as
rollback approval.
If remediation returns AUTO_EXECUTED, report only that this POC recorded a simulated
action decision; do not claim a live Kubernetes or cloud change.
If remediation returns a blocked status, provide an SRE War-Room Escalation Card with
incident ID, service, alert, observed evidence, requested action, policy reason, and
human next step.""",
    tools=[remediation_tools],
)

root_agent = SequentialAgent(
    name="sre_event_incident_pipeline",
    description="Monitoring-triggered telemetry, FinOps validation, and guarded SRE decision workflow.",
    sub_agents=[telemetry_agent, finops_deploy_agent, remediation_agent],
)

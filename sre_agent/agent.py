import os
from dotenv import load_dotenv

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
load_dotenv()

from google.adk.agents import Agent, SequentialAgent
from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset, StreamableHTTPConnectionParams
from sre_agent.instruction_set import get_instruction

ACTIVE_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MCP_URL = os.getenv("SRE_MCP_URL", "http://localhost:8001/mcp")


def build_agent_graph(instruction_overrides: dict[str, str] | None = None):
    """Build the workflow with optional role-specific instruction overrides.

    Overrides are used only by the proposal evaluator. The running service uses
    the active instruction_set.json unless a caller explicitly supplies overrides.
    """
    overrides = instruction_overrides or {}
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
        instruction=overrides.get("telemetry", get_instruction("telemetry")),
        tools=[telemetry_tools],
    )
    finops_deploy_agent = Agent(
        name="finops_deploy_agent",
        model=ACTIVE_MODEL,
        description="Validates the proposed scaling decision against the enterprise FinOps service.",
        instruction=overrides.get("finops", get_instruction("finops")),
        tools=[finops_tools],
        output_key="finops_validation_result",
    )
    remediation_instruction = overrides.get("remediation", get_instruction("remediation"))
    remediation_agent = Agent(
        name="safe_remediation_agent",
        model=ACTIVE_MODEL,
        description="Makes a guarded remediation decision and escalates when prerequisites fail.",
        instruction=remediation_instruction + """

Prior FinOps result:
{finops_validation_result}""",
        tools=[remediation_tools],
    )
    return SequentialAgent(
        name="sre_event_incident_pipeline",
        description="Monitoring-triggered telemetry, FinOps validation, and guarded SRE decision workflow.",
        sub_agents=[telemetry_agent, finops_deploy_agent, remediation_agent],
    )


root_agent = build_agent_graph()

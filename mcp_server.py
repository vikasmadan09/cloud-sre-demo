import logging
import os
import httpx
from fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("sre-fastmcp")

BACKEND_URL = os.getenv("SRE_BACKEND_URL", "http://localhost:8000")
SRE_JWT = os.getenv("SRE_BEARER_TOKEN", "Bearer sre-oncall-verified-jwt")

mcp = FastMCP(name="Cloud-SRE-FinOps-MCP-Gateway")

@mcp.tool()
async def diagnose_service_health(service_name: str) -> dict:
    """Queries GKE microservice health, strips verbose Java/Python stack traces (~50% token reduction), and evaluates p99 latency (>500ms) and error rate (>2%)."""
    clean_svc = service_name.strip().lower()
    logger.info(f"SRE Telemetry Tool: diagnose_service_health({clean_svc})")

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(f"{BACKEND_URL}/api/v1/sre/services/{clean_svc}/health")
        if resp.status_code == 404:
            return {"status": "ERROR", "message": f"Unknown service '{clean_svc}'. Try: checkout-api, ml-inference-svc, auth-gateway."}
        resp.raise_for_status()
        data = resp.json()

    return {
        "service_name": data["service_name"],
        "cluster": data["cluster"],
        "status": data["status"],
        "p99_latency_ms": data["p99_latency_ms"],
        "error_rate_pct": data["error_rate_pct"],
        "root_cause": data["root_cause"],
        "slo_breached": data["p99_latency_ms"] > 500.0 or data["error_rate_pct"] > 2.0,
    }

@mcp.tool()
async def check_finops_and_deploys(service_name: str) -> dict:
    """Checks hourly cloud spend vs FinOps baseline and recent deployment history."""
    clean_svc = service_name.strip().lower()
    logger.info(f"FinOps Tool: check_finops_and_deploys({clean_svc})")

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(f"{BACKEND_URL}/api/v1/finops/services/{clean_svc}")
        if resp.status_code == 404:
            return {"status": "ERROR", "message": f"Unknown service '{clean_svc}'."}
        resp.raise_for_status()
        return resp.json()

@mcp.tool()
async def execute_safe_remediation(
    service_name: str,
    action_type: str,
    target_replicas: int = 3,
    estimated_hourly_cost_delta_usd: float = 15.0,
) -> dict:
    """Executes deterministic SRE remediation (SCALE_PODS, ROLLBACK_DEPLOY, SCALE_GPU_NODES) enforced by FinOps budget ($50/hr) and replica (<=4) guardrails."""
    payload = {
        "service_name": service_name.strip().lower(),
        "action_type": action_type.strip().upper(),
        "target_replicas": target_replicas,
        "estimated_hourly_cost_delta_usd": estimated_hourly_cost_delta_usd,
    }
    logger.info(f"Remediation Tool: execute_safe_remediation({payload})")

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(
            f"{BACKEND_URL}/api/v1/sre/remediate",
            json=payload,
            headers={"Authorization": SRE_JWT},
        )
        resp.raise_for_status()
        return resp.json()

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8001)

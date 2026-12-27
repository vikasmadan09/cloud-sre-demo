import logging
import os
import httpx
from fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("sre-fastmcp")

BACKEND_URL = os.getenv("SRE_BACKEND_URL", "http://localhost:8000")
SRE_JWT = os.getenv("SRE_BEARER_TOKEN", "Bearer sre-oncall-verified-jwt")
mcp = FastMCP(name="Cloud-SRE-FinOps-MCP-Gateway")


def dependency_failure(exc: Exception, dependency: str) -> dict:
    """Normalize dependency failures; never return exception internals to the agent."""
    if isinstance(exc, httpx.TimeoutException):
        code, retryable = f"{dependency}_TIMEOUT", True
    elif isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        code, retryable = f"{dependency}_HTTP_{status_code}", status_code >= 500
    elif isinstance(exc, httpx.RequestError):
        code, retryable = f"{dependency}_UNAVAILABLE", True
    else:
        code, retryable = f"{dependency}_ERROR", False
    logger.warning("%s dependency failure: %s", dependency, code)
    return {
        "status": "UNAVAILABLE",
        "error_code": code,
        "retryable": retryable,
        "message": f"{dependency} validation could not be completed. Automated remediation must not proceed.",
    }


@mcp.tool()
async def diagnose_service_health(service_name: str) -> dict:
    """Queries service health and returns a concise SLO diagnostic."""
    clean_svc = service_name.strip().lower()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{BACKEND_URL}/api/v1/sre/services/{clean_svc}/health")
            if resp.status_code == 404:
                return {"status": "ERROR", "error_code": "UNKNOWN_SERVICE",
                        "message": f"Unknown service '{clean_svc}'."}
            resp.raise_for_status()
            data = resp.json()
    except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError) as exc:
        return dependency_failure(exc, "TELEMETRY")
    return {
        "service_name": data["service_name"], "cluster": data["cluster"],
        "status": data["status"], "p99_latency_ms": data["p99_latency_ms"],
        "error_rate_pct": data["error_rate_pct"], "root_cause": data["root_cause"],
        "slo_breached": data["p99_latency_ms"] > 500.0 or data["error_rate_pct"] > 2.0,
    }


@mcp.tool()
async def check_finops_and_deploys(service_name: str) -> dict:
    """Checks FinOps and issues backend-verifiable, short-lived scaling evidence."""
    clean_svc = service_name.strip().lower()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{BACKEND_URL}/api/v1/finops/validate",
                params={"service_name": clean_svc},
            )
            if resp.status_code == 404:
                return {"status": "ERROR", "error_code": "UNKNOWN_SERVICE",
                        "message": f"Unknown service '{clean_svc}'."}
            resp.raise_for_status()
            return resp.json()
    except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError) as exc:
        return dependency_failure(exc, "FINOPS")


@mcp.tool()
async def execute_safe_remediation(
    service_name: str,
    action_type: str,
    target_replicas: int = 3,
    estimated_hourly_cost_delta_usd: float = 15.0,
    finops_validation_ref: str = "",
) -> dict:
    """Requests remediation; backend requires a valid FinOps reference for scaling."""
    payload = {
        "service_name": service_name.strip().lower(),
        "action_type": action_type.strip().upper(),
        "target_replicas": target_replicas,
        "estimated_hourly_cost_delta_usd": estimated_hourly_cost_delta_usd,
        "finops_validation_ref": finops_validation_ref or None,
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{BACKEND_URL}/api/v1/sre/remediate",
                json=payload,
                headers={"Authorization": SRE_JWT},
            )
            resp.raise_for_status()
            return resp.json()
    except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError) as exc:
        return dependency_failure(exc, "REMEDIATION")


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8001)

import logging
import os
import httpx
from fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("sre-fastmcp")

BACKEND_URL = os.getenv("SRE_BACKEND_URL", "http://localhost:8000")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
PROMETHEUS_NAMESPACE = os.getenv("PROMETHEUS_NAMESPACE", "sre-demo")
SRE_JWT = f"Bearer {os.getenv('SRE_BEARER_TOKEN', 'sre-oncall-verified-jwt')}"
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


async def prometheus_query(client: httpx.AsyncClient, query: str) -> list[dict]:
    response = await client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") != "success":
        raise RuntimeError("Prometheus query did not succeed")
    return payload.get("data", {}).get("result", [])


def sample_value(samples: list[dict]) -> float | None:
    if not samples:
        return None
    try:
        return sum(float(sample["value"][1]) for sample in samples)
    except (KeyError, TypeError, ValueError, IndexError):
        return None


@mcp.tool()
async def diagnose_service_health(service_name: str) -> dict:
    """Diagnose search-api from live Kubernetes workload metrics in Prometheus."""
    clean_svc = service_name.strip().lower()
    if clean_svc != "search-api":
        return {"status": "ERROR", "error_code": "UNKNOWN_MONITORED_SERVICE",
                "service_name": clean_svc,
                "message": "Live Prometheus integration currently monitors search-api only."}

    selector = (f'namespace="{PROMETHEUS_NAMESPACE}",pod=~"{clean_svc}-.*",'
                f'container="{clean_svc}",image!=""')
    queries = {
        "cpu_usage_cores": f"sum(rate(container_cpu_usage_seconds_total{{{selector}}}[1m]))",
        "ready_pods": (f'sum(kube_pod_status_ready{{namespace="{PROMETHEUS_NAMESPACE}",'
                       f'pod=~"{clean_svc}-.*",condition="true"}})'),
        "observed_pods": (f'count(kube_pod_info{{namespace="{PROMETHEUS_NAMESPACE}",'
                          f'pod=~"{clean_svc}-.*"}})'),
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            values = {key: sample_value(await prometheus_query(client, query))
                      for key, query in queries.items()}
            latency = None
            for metric in ("http_request_duration_seconds_bucket",
                           "http_request_duration_highr_seconds_bucket"):
                samples = await prometheus_query(
                    client,
                    f'histogram_quantile(0.99, sum by (le) '
                    f'(rate({metric}{{namespace="{PROMETHEUS_NAMESPACE}",'
                    f'pod=~"{clean_svc}-.*",handler!="/metrics",'
                    f'handler!="/health",handler!="/burn"}}[5m])))',
                )
                if samples:
                    latency = sample_value(samples)
                    break
    except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError, RuntimeError) as exc:
        return {**dependency_failure(exc, "PROMETHEUS"),
                "service_name": clean_svc, "cluster": "local-kind",
                "namespace": PROMETHEUS_NAMESPACE, "telemetry_source": "prometheus"}

    values["p99_latency_seconds"] = latency
    if values["cpu_usage_cores"] is None or values["observed_pods"] is None:
        return {"status": "UNAVAILABLE", "error_code": "PROMETHEUS_SERIES_MISSING",
                "service_name": clean_svc, "cluster": "local-kind",
                "namespace": PROMETHEUS_NAMESPACE, "telemetry_source": "prometheus",
                "metrics": values,
                "message": "Live workload CPU or pod series are missing; diagnosis is incomplete."}

    cpu = values["cpu_usage_cores"]
    ready = values["ready_pods"] or 0.0
    pods = values["observed_pods"]
    cpu_saturated = cpu > 0.4
    readiness_issue = ready < pods
    causes = []
    if cpu_saturated:
        causes.append("container CPU usage exceeds 0.4 cores, matching the SearchAPIHighCPU alert threshold")
    if readiness_issue:
        causes.append(f"{int(ready)} of {int(pods)} observed pods are Ready")
    if not causes:
        causes.append("no CPU saturation or pod readiness issue was observed")
    return {
        "service_name": clean_svc, "cluster": "local-kind",
        "namespace": PROMETHEUS_NAMESPACE, "telemetry_source": "prometheus",
        "status": "DEGRADED" if cpu_saturated or readiness_issue else "HEALTHY",
        "cpu_usage_cores": round(cpu, 4), "ready_pods": int(ready),
        "observed_pods": int(pods),
        "p99_latency_seconds": round(latency, 4) if latency is not None else None,
        "latency_telemetry_available": latency is not None,
        "slo_breached": cpu_saturated or readiness_issue,
        "root_cause": "; ".join(causes),
        "message": "Live Kubernetes workload metrics queried from Prometheus. Missing latency metrics remain unavailable, not inferred.",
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

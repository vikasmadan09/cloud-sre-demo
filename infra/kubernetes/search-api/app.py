from fastapi import FastAPI, Query
from prometheus_fastapi_instrumentator import Instrumentator
from fastapi.responses import JSONResponse
import time

app = FastAPI(
    title="Search API",
    description="Sample Kubernetes workload for Cloud SRE monitoring",
    version="0.1.0"
)

# Expose HTTP request metrics for Prometheus.
Instrumentator().instrument(app).expose(app)


@app.get("/")
def root():
    return {
        "service": "search-api",
        "version": "0.1.0",
        "status": "running"
    }


@app.get("/health")
def health():
    return {"status": "healthy", "service": "search-api"}


@app.get("/burn")
def burn(seconds: int = Query(default=20, ge=1, le=60)):
    """
    Generate controlled CPU load for testing Prometheus alerts.
    Maximum duration: 60 seconds.
    """
    start = time.perf_counter()
    end = start + seconds
    count = 0

    while time.perf_counter() < end:
        count += 1

    return {
        "service": "search-api",
        "cpu_work_seconds": seconds,
        "iterations": count,
        "status": "completed"
    }

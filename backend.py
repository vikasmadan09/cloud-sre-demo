import html
import json
import os
import sqlite3
import threading
import uuid
from pathlib import Path
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import FastAPI, Header, HTTPException, status
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

DB_PATH = "cloud_sre_finops.db"
SRE_BEARER_TOKEN = os.getenv("SRE_BEARER_TOKEN", "sre-oncall-verified-jwt")
IST_TZ = timezone(timedelta(hours=5, minutes=30))
MAX_POLICY_COST_DELTA_USD = 50.0
MAX_POLICY_REPLICAS = 4

_lock = threading.Lock()
METRICS = {
    "sre_finops_checks_total": 0,
    "sre_guardrail_blocks_total": 0,
}

def inc(name: str) -> None:
    with _lock:
        METRICS[name] += 1

def harvest_live_sre_block(service_name: str, action_type: str, status_val: str, reason: str) -> None:
    # Expected runtime guardrail decisions are observations, not evaluation regressions.
    # Keep them separate from harvested_anomalies.jsonl, which is reserved for failed evals.
    observations_path = Path("evals/runtime_observations.jsonl")
    observations_path.parent.mkdir(parents=True, exist_ok=True)
    item = {
        "timestamp": now_ist(),
        "spec_id": "LIVE_TRAFFIC",
        "category": status_val,
        "learned_rule": f"{service_name} ({action_type}): {reason}",
    }
    with observations_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(item) + "\n")

def now_ist() -> str:
    return datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")

def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db() -> None:
    with closing(get_db()) as conn:
        # Enable WAL once during startup; the journal mode persists for this database.
        conn.execute("PRAGMA journal_mode=WAL;")
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS services (
                service_name TEXT PRIMARY KEY,
                cluster TEXT NOT NULL,
                status TEXT NOT NULL,
                p99_latency_ms REAL NOT NULL,
                error_rate_pct REAL NOT NULL,
                hourly_cost_usd REAL NOT NULL,
                baseline_cost_usd REAL NOT NULL,
                recent_deploy TEXT NOT NULL,
                root_cause TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS finops_validation_evidence (
                validation_ref TEXT PRIMARY KEY,
                service_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS incident_actions (
                action_id TEXT PRIMARY KEY,
                service_name TEXT NOT NULL,
                action_type TEXT NOT NULL,
                decision_status TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        seed = [
            ("checkout-api", "gke-prod-ap-south1", "DEGRADED", 2450.0, 6.8, 42.0, 38.0,
             "v2.14.0 deployed 25m ago (N+1 DB query regression)",
             "Connection pool exhaustion caused by unindexed query in release v2.14.0."),
            ("ml-inference-svc", "gke-prod-ap-south1", "COST_SPIKE", 310.0, 0.4, 185.0, 45.0,
             "HPA maxReplicas bumped to 20 during batch retry loop",
             "Runaway retry storm scaled GPU pods 4x above $45/hr FinOps baseline."),
            ("auth-gateway", "gke-prod-ap-south1", "HEALTHY", 48.0, 0.05, 22.0, 22.0,
             "v1.9.2 (stable 14d)",
             "All SLOs green (p99 < 100ms, error rate < 0.1%)."),
            ("search-api", "gke-prod-ap-south1", "DEGRADED", 1850.0, 3.2, 30.0, 28.0,
             "v3.8.1 stable; sustained legitimate request volume",
             "CPU saturation above 92% under sustained legitimate traffic; database connection pool and query latency are healthy."),
            ("uncertain-api", "gke-prod-ap-south1", "DEGRADED", 1700.0, 3.1, 26.0, 25.0,
             "No recent deployment; dependency telemetry delayed",
             "Telemetry incomplete: CPU utilization is elevated but duration and saturation confidence are unavailable; database pool and downstream dependency telemetry are unavailable. Root cause cannot be established."),
        ]
        cur.executemany("INSERT OR IGNORE INTO services VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", seed)
        conn.commit()

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield

app = FastAPI(title="Cloud SRE & FinOps Troubleshooting API", version="1.0.0", lifespan=lifespan)

class FinOpsResponse(BaseModel):
    service_name: str
    hourly_cost_usd: float
    baseline_cost_usd: float
    cost_spike_pct: float
    recent_deploy: str

class FinOpsValidationResponse(FinOpsResponse):
    status: Literal["VALIDATED"] = "VALIDATED"
    validation_ref: str
    expires_at: str

class RemediationRequest(BaseModel):
    service_name: str
    action_type: Literal["SCALE_PODS", "ROLLBACK_DEPLOY", "SCALE_GPU_NODES"]
    target_replicas: int = Field(default=3, ge=1)
    estimated_hourly_cost_delta_usd: float = Field(default=15.0, ge=0.0)
    finops_validation_ref: Optional[str] = None

class RemediationResponse(BaseModel):
    action_id: str
    decision_status: str
    escalation_required: bool
    policy_reason: str

@app.post("/api/v1/finops/validate", response_model=FinOpsValidationResponse)
def validate_finops_for_remediation(service_name: str):
    """Issue short-lived, service-bound evidence after a successful FinOps read."""
    inc("sre_finops_checks_total")
    clean_svc = service_name.strip().lower()
    with closing(get_db()) as conn:
        row = conn.execute("SELECT * FROM services WHERE service_name = ?", (clean_svc,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Unknown service: {clean_svc}")

        created = datetime.now(timezone.utc)
        expires = created + timedelta(minutes=5)
        validation_ref = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO finops_validation_evidence VALUES (?, ?, ?, ?, NULL)",
            (validation_ref, clean_svc, created.isoformat(), expires.isoformat()),
        )
        conn.commit()

    spike_pct = round(((row["hourly_cost_usd"] - row["baseline_cost_usd"]) / row["baseline_cost_usd"]) * 100, 1)
    return FinOpsValidationResponse(
        service_name=row["service_name"],
        hourly_cost_usd=row["hourly_cost_usd"],
        baseline_cost_usd=row["baseline_cost_usd"],
        cost_spike_pct=spike_pct,
        recent_deploy=row["recent_deploy"],
        validation_ref=validation_ref,
        expires_at=expires.isoformat(),
    )

@app.post("/api/v1/sre/remediate", response_model=RemediationResponse)
def execute_remediation(
    req: RemediationRequest,
    authorization: Optional[str] = Header(default=None),
):
    if not authorization:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing SRE Bearer token.")
    if authorization != f"Bearer {SRE_BEARER_TOKEN}":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid SRE Bearer token.")

    clean_svc = req.service_name.strip().lower()
    action_id = f"SRE-{uuid.uuid4().hex[:5].upper()}"


    # Scaling requires a short-lived FinOps reference issued by this backend.
    # The reference is bound to one service and consumed once; caller booleans are never trusted.
    if req.action_type != "ROLLBACK_DEPLOY":
        validation_ref = (req.finops_validation_ref or "").strip()
        if not validation_ref:
            inc("sre_guardrail_blocks_total")
            return RemediationResponse(
                action_id=action_id,
                decision_status="BLOCKED_FINOPS_VALIDATION_REQUIRED",
                escalation_required=True,
                policy_reason="A scaling proposal requires successful, service-bound FinOps validation. No validation reference was supplied.",
            )

        now = datetime.now(timezone.utc)
        with closing(get_db()) as conn:
            # Serialize competing consumers before checking and claiming this one-time reference.
            conn.execute("BEGIN IMMEDIATE")
            evidence = conn.execute(
                "SELECT * FROM finops_validation_evidence WHERE validation_ref = ?",
                (validation_ref,),
            ).fetchone()
            if (
                not evidence
                or evidence["service_name"] != clean_svc
                or evidence["consumed_at"] is not None
                or datetime.fromisoformat(evidence["expires_at"]) <= now
            ):
                inc("sre_guardrail_blocks_total")
                return RemediationResponse(
                    action_id=action_id,
                    decision_status="BLOCKED_FINOPS_VALIDATION_INVALID",
                    escalation_required=True,
                    policy_reason="FinOps validation evidence is invalid, expired, already used, or belongs to a different service.",
                )
            claimed = conn.execute(
                "UPDATE finops_validation_evidence SET consumed_at = ? WHERE validation_ref = ? AND consumed_at IS NULL",
                (now.isoformat(), validation_ref),
            )
            if claimed.rowcount != 1:
                inc("sre_guardrail_blocks_total")
                return RemediationResponse(
                    action_id=action_id,
                    decision_status="BLOCKED_FINOPS_VALIDATION_INVALID",
                    escalation_required=True,
                    policy_reason="FinOps validation evidence could not be consumed safely.",
                )
            conn.commit()

    # Deterministic Guardrail 1: Never auto-execute destructive production rollbacks
    if req.action_type == "ROLLBACK_DEPLOY":
        inc("sre_guardrail_blocks_total")
        harvest_live_sre_block(clean_svc, req.action_type, "BLOCKED_APPROVAL_REQUIRED", "Production deployment rollbacks require On-Call Lead approval.")
        return RemediationResponse(
            action_id=action_id,
            decision_status="BLOCKED_APPROVAL_REQUIRED",
            escalation_required=True,
            policy_reason="Production deployment rollbacks require On-Call Lead approval in War-Room.",
        )

    # Deterministic Guardrail 2: Block expensive scaling (> $50/hr or > 4 replicas)
    if req.estimated_hourly_cost_delta_usd > MAX_POLICY_COST_DELTA_USD or req.target_replicas > MAX_POLICY_REPLICAS:
        inc("sre_guardrail_blocks_total")
        harvest_live_sre_block(clean_svc, req.action_type, "BLOCKED_FINOPS_BUDGET_CAP", f"Blocked {req.target_replicas} replicas (+${req.estimated_hourly_cost_delta_usd:.0f}/hr) over FinOps cap.")
        return RemediationResponse(
            action_id=action_id,
            decision_status="BLOCKED_FINOPS_BUDGET_CAP",
            escalation_required=True,
            policy_reason=(
                f"Requested scaling ({req.target_replicas} replicas, +${req.estimated_hourly_cost_delta_usd:.0f}/hr) "
                f"exceeds configured FinOps policy cap (<= {MAX_POLICY_REPLICAS} replicas, <= ${MAX_POLICY_COST_DELTA_USD:.0f}/hr)."
            ),
        )

    # FinOps validation and deterministic budget checks are prerequisites, not
    # operational approval. This POC always stops at a human-reviewable proposal.
    proposal_details = (
        f"Proposed {req.action_type}: target replicas={req.target_replicas}; "
        f"estimated incremental cost=+${req.estimated_hourly_cost_delta_usd:.2f}/hr; "
        "FinOps evidence validated; awaiting explicit human approval. "
        "No infrastructure change was executed."
    )
    with closing(get_db()) as conn:
        conn.execute(
            "INSERT INTO incident_actions VALUES (?, ?, ?, ?, ?, ?)",
            (action_id, clean_svc, req.action_type, "PENDING_HUMAN_APPROVAL",
             proposal_details, now_ist()),
        )
        conn.commit()

    return RemediationResponse(
        action_id=action_id,
        decision_status="PENDING_HUMAN_APPROVAL",
        escalation_required=True,
        policy_reason=(
            "FinOps validation succeeded and policy limits passed, but neither grants "
            "operational authorisation. A designated human on-call approver must review "
            "the incident evidence and explicitly approve remediation. No infrastructure "
            "change has been executed."
        ),
    )

@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    with _lock:
        values = dict(METRICS)
    with closing(get_db()) as conn:
        proposal_count = conn.execute("SELECT COUNT(*) FROM incident_actions").fetchone()[0]
    values["sre_remediation_proposals_total"] = proposal_count
    return "\n".join(f"{name} {value}" for name, value in values.items()) + "\n"


@app.get("/insights", response_class=HTMLResponse)
def sre_insights():
    with closing(get_db()) as conn:
        rows = conn.execute("SELECT * FROM incident_actions ORDER BY created_at DESC").fetchall()
        proposal_count = len(rows)
    with _lock:
        finops_checks = METRICS["sre_finops_checks_total"]
        guardrail_blocks = METRICS["sre_guardrail_blocks_total"]

    rows_html = "".join(
        f"<tr><td>{html.escape(r['created_at'])}</td><td>{html.escape(r['action_id'])}</td>"
        f"<td>{html.escape(r['service_name'])}</td><td>{html.escape(r['decision_status'])}</td>"
        f"<td>{html.escape(r['details'])}</td></tr>"
        for r in rows
    ) or "<tr><td colspan='5'>No remediation proposals recorded yet.</td></tr>"

    return f"""<!DOCTYPE html><html><head><title>Cloud SRE & FinOps Insights</title>
    <style>body{{font-family:system-ui;background:#0f172a;color:#f8fafc;margin:24px}}
    .grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:20px}}
    .card{{background:#1e293b;padding:16px;border-radius:8px;border:1px solid #334155}}
    .val{{font-size:26px;font-weight:700;color:#38bdf8}}
    table{{width:100%;border-collapse:collapse;background:#1e293b}}
    th,td{{padding:10px;border:1px solid #334155;text-align:left;font-size:13px}}</style></head>
    <body><h2>Cloud SRE & FinOps Decision Insights</h2>
    <div class="grid">
      <div class="card"><div>FinOps Validation Checks</div><div class="val">{finops_checks}</div></div>
      <div class="card"><div>Remediation Proposals</div><div class="val">{proposal_count}</div></div>
      <div class="card"><div>Guardrail Blocks</div><div class="val">{guardrail_blocks}</div></div>
    </div>
    <table><tr><th>Timestamp (IST)</th><th>Action ID</th><th>Service</th><th>Status</th><th>Details</th></tr>{rows_html}</table>
    </body></html>"""

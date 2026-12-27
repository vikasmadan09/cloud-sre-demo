"""Alertmanager webhook entry point for event-driven ADK SRE workflows.

The webhook acknowledges quickly and runs the ADK workflow as a background task.
Local POC only: protect this endpoint before exposing it outside a trusted network.
"""
import json
import os
import sqlite3
from contextlib import closing, asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse

from sre_agent.alert_payload import parse_alertmanager_payload
from sre_agent.runner_service import close_runner, run_incident
from sre_agent.learning_loop import (\n    REVIEW_TOKEN, export_approved_cases, get_candidate, init_learning_db,\n    list_candidates, promote_to_test_case, record_incident_outcome,\n    record_workflow_failure, review_candidate,\n)\n
EVENT_DB = os.getenv("SRE_EVENT_DB", "sre_incidents.db")
EXPECTED_TOKEN = os.getenv("ALERTMANAGER_WEBHOOK_TOKEN", "")


def init_event_db() -> None:
    with closing(sqlite3.connect(EVENT_DB)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_incidents (
                incident_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                service_name TEXT NOT NULL,
                alert_name TEXT NOT NULL,
                status TEXT NOT NULL,
                received_at TEXT NOT NULL,
                result_json TEXT
            )
            """
        )
        conn.commit()


def claim_incident(incident: Any) -> bool:
    """Atomically claim an incident so Alertmanager retries do not rerun it."""
    with closing(sqlite3.connect(EVENT_DB, timeout=10.0)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status FROM alert_incidents WHERE incident_id = ?",
            (incident.incident_id,),
        ).fetchone()
        if row and row[0] in {"QUEUED", "RUNNING", "COMPLETED"}:
            conn.commit()
            return False
        conn.execute(
            """
            INSERT INTO alert_incidents
              (incident_id, fingerprint, service_name, alert_name, status, received_at)
            VALUES (?, ?, ?, ?, 'QUEUED', ?)
            ON CONFLICT(incident_id) DO UPDATE SET
              status='QUEUED', received_at=excluded.received_at, result_json=NULL
            """,
            (
                incident.incident_id,
                incident.fingerprint,
                incident.service_name,
                incident.alert_name,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
        return True


def update_status(incident_id: str, status: str, result: dict[str, Any] | None = None) -> None:
    with closing(sqlite3.connect(EVENT_DB, timeout=10.0)) as conn:
        conn.execute(
            "UPDATE alert_incidents SET status = ?, result_json = ? WHERE incident_id = ?",
            (status, json.dumps(result) if result is not None else None, incident_id),
        )
        conn.commit()


def get_incident(incident_id: str) -> dict[str, Any] | None:
    with closing(sqlite3.connect(EVENT_DB, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM alert_incidents WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["result"] = json.loads(result.pop("result_json")) if result.get("result_json") else None
    return result


async def process_incident(incident: Any) -> None:
    """Execute one claimed incident and persist the Runner result."""
    update_status(incident.incident_id, "RUNNING")
    try:
        result = await run_incident(
            prompt=incident.to_prompt(),
            incident_id=incident.incident_id,
        )
        update_status(incident.incident_id, "COMPLETED", result)
    except Exception as exc:
        # Keep internals out of the webhook response and incident record.
        update_status(
            incident.incident_id,
            "FAILED",
            {"incident_id": incident.incident_id, "status": "FAILED", "error": type(exc).__name__},
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_event_db()
    yield
    await close_runner()


app = FastAPI(
    title="Cloud SRE Event Receiver",
    description="Receives Kubernetes Alertmanager events and invokes Google ADK Runner.",
    version="0.2.0",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "sre-event-receiver"}


@app.get("/incidents/{incident_id}")
def incident_status(incident_id: str):
    result = get_incident(incident_id)
    if not result:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return result


@app.post("/webhooks/alertmanager")
async def alertmanager_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_alertmanager_token: str | None = Header(default=None),
):
    if EXPECTED_TOKEN and x_alertmanager_token != EXPECTED_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid Alertmanager webhook token.")

    try:
        payload = await request.json()
        incidents = parse_alertmanager_payload(payload)
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    accepted: list[dict[str, str]] = []
    for incident in incidents:
        if not claim_incident(incident):
            accepted.append({
                "incident_id": incident.incident_id,
                "status": "DUPLICATE_IGNORED",
            })
            continue
        background_tasks.add_task(process_incident, incident)
        accepted.append({
            "incident_id": incident.incident_id,
            "status": "QUEUED",
        })

    return JSONResponse(
        status_code=202,
        content={"received": len(incidents), "accepted": accepted},
    )


class ReviewRequest(BaseModel):
    decision: str
    reviewer: str = Field(min_length=1, max_length=120)
    notes: str = ""
    change_type: str | None = None
    proposed_change: str | None = None


class IncidentOutcomeRequest(BaseModel):
    outcome: str = Field(min_length=1, max_length=120)
    recorded_by: str = Field(min_length=1, max_length=120)
    notes: str = ""


def require_learning_reviewer(token: str | None) -> None:
    # If no token is configured, this remains a local-only demo endpoint.
    if REVIEW_TOKEN and token != REVIEW_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid learning review token.")


@app.get("/learning/candidates")
def learning_candidates(status: str | None = None):
    return {"candidates": list_candidates(status)}


@app.get("/learning/candidates/{candidate_id}")
def learning_candidate(candidate_id: str):
    candidate = get_candidate(candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return candidate


@app.post("/learning/candidates/{candidate_id}/review")
def review_learning_candidate(
    candidate_id: str,
    body: ReviewRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    try:
        candidate = review_candidate(
            candidate_id,
            decision=body.decision,
            reviewer=body.reviewer,
            notes=body.notes,
            change_type=body.change_type,
            proposed_change=body.proposed_change,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not candidate:
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return candidate


@app.post("/learning/candidates/{candidate_id}/promote")
def promote_learning_candidate(
    candidate_id: str,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    try:
        case = promote_to_test_case(candidate_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if case is None:
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return {
        "status": "PROMOTED_FOR_REGRESSION",
        "case": case,
        "note": "Proposal only. Review and commit it to the version-controlled evaluation suite; the golden baseline was not modified.",
    }


@app.post("/learning/export-proposals")
def export_learning_proposals(
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    count = export_approved_cases()
    return {
        "exported": count,
        "path": "evals/proposed_cases.jsonl",
        "note": "Human-reviewed proposals only. Add to the curated golden dataset through a normal code review after regression evaluation.",
    }


@app.post("/incidents/{incident_id}/outcome")
def submit_incident_outcome(
    incident_id: str,
    body: IncidentOutcomeRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    incident = get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return record_incident_outcome(
        incident_id=incident_id,
        outcome=body.outcome,
        recorded_by=body.recorded_by,
        notes=body.notes,
    )

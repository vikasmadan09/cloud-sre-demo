"""Alertmanager webhook entry point for event-driven ADK SRE workflows.

Local POC: BackgroundTasks and SQLite are not a durable distributed queue.
Protect review endpoints with LEARNING_REVIEW_TOKEN before network exposure.
"""
import json
import logging
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sre_agent.alert_payload import parse_alertmanager_payload
from sre_agent.runner_service import run_incident
from sre_agent.learning_loop import (
    REVIEW_TOKEN, create_candidate, export_approved_cases, get_candidate, init_learning_db, list_review_history,
    list_candidates, promote_to_test_case, propose_instruction_change, record_incident_outcome,
    record_workflow_failure, review_candidate,
)

EVENT_DB = os.getenv("SRE_EVENT_DB", "sre_incidents.db")
EXPECTED_TOKEN = os.getenv("ALERTMANAGER_WEBHOOK_TOKEN", "")
logger = logging.getLogger(__name__)


def init_event_db() -> None:
    with closing(sqlite3.connect(EVENT_DB)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alert_incidents (
                incident_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                service_name TEXT NOT NULL,
                alert_name TEXT NOT NULL,
                status TEXT NOT NULL,
                received_at TEXT NOT NULL,
                result_json TEXT
            )
        """)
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
        conn.execute("""
            INSERT INTO alert_incidents
              (incident_id, fingerprint, service_name, alert_name, status, received_at)
            VALUES (?, ?, ?, ?, 'QUEUED', ?)
            ON CONFLICT(incident_id) DO UPDATE SET
              status='QUEUED', received_at=excluded.received_at, result_json=NULL
        """, (
            incident.incident_id, incident.fingerprint, incident.service_name,
            incident.alert_name, datetime.now(timezone.utc).isoformat(),
        ))
        conn.commit()
        return True


def update_status(incident_id: str, status: str,
                  result: dict[str, Any] | None = None) -> None:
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
            "SELECT * FROM alert_incidents WHERE incident_id = ?", (incident_id,)
        ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["result"] = json.loads(result.pop("result_json")) if result.get("result_json") else None
    return result


async def process_incident(incident: Any) -> None:
    update_status(incident.incident_id, "RUNNING")
    try:
        result = await run_incident(
            prompt=incident.to_prompt(), incident_id=incident.incident_id
        )
        update_status(incident.incident_id, "COMPLETED", result)
    except Exception as exc:
        # Preserve the traceback in the event-receiver logs; the incident API
        # intentionally stores only the exception class, not sensitive details.
        logger.exception("ADK incident workflow failed for incident_id=%s", incident.incident_id)
        update_status(incident.incident_id, "FAILED", {
            "incident_id": incident.incident_id,
            "status": "FAILED",
            "error": type(exc).__name__,
        })
        record_workflow_failure(
            incident.incident_id, type(exc).__name__,
            failure_source="ADK_WORKFLOW",
            affected_component=getattr(incident, "service_name", None),
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_event_db()
    init_learning_db()
    yield


app = FastAPI(
    title="Cloud SRE Event Receiver",
    description="Receives Kubernetes Alertmanager events and invokes Google ADK Runner.",
    version="0.3.0",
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

    accepted = []
    for incident in incidents:
        if not claim_incident(incident):
            accepted.append({"incident_id": incident.incident_id, "status": "DUPLICATE_IGNORED"})
            continue
        background_tasks.add_task(process_incident, incident)
        accepted.append({"incident_id": incident.incident_id, "status": "QUEUED"})
    return JSONResponse(status_code=202, content={"received": len(incidents), "accepted": accepted})


class ReviewRequest(BaseModel):
    decision: str
    reviewer: str = Field(min_length=1, max_length=120)
    notes: str = ""
    change_type: str | None = None
    proposed_change: str | None = None


class InstructionProposalRequest(BaseModel):
    role: str
    instruction_text: str = Field(min_length=1, max_length=6000)
    reviewer: str = Field(min_length=1, max_length=120)
    rationale: str = Field(default="", max_length=1000)


class LearningCandidateRequest(BaseModel):
    summary: str = Field(min_length=1, max_length=500)
    category: str = Field(default="HUMAN_REPORTED_UNEXPECTED_OUTCOME", max_length=100)
    incident_id: str | None = None
    evidence: dict[str, Any]


class IncidentOutcomeRequest(BaseModel):
    outcome: str = Field(min_length=1, max_length=120)
    recorded_by: str = Field(min_length=1, max_length=120)
    notes: str = ""


def require_learning_reviewer(token: str | None) -> None:
    if REVIEW_TOKEN and token != REVIEW_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid learning review token.")


@app.post("/learning/candidates")
def submit_learning_candidate(
    body: LearningCandidateRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    return create_candidate(
        summary=body.summary, category=body.category,
        incident_id=body.incident_id, evidence=body.evidence,
    )


@app.get("/learning/candidates")
def learning_candidates(
    status: str | None = None,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    return {"candidates": list_candidates(status)}


@app.get("/learning/candidates/{candidate_id}")
def learning_candidate(
    candidate_id: str,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    candidate = get_candidate(candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return candidate


@app.get("/learning/candidates/{candidate_id}/history")
def learning_candidate_history(
    candidate_id: str,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    if not get_candidate(candidate_id):
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return {"history": list_review_history(candidate_id)}


@app.post("/learning/candidates/{candidate_id}/review")
def review_learning_candidate(
    candidate_id: str,
    body: ReviewRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    try:
        candidate = review_candidate(
            candidate_id, decision=body.decision, reviewer=body.reviewer,
            notes=body.notes, change_type=body.change_type,
            proposed_change=body.proposed_change,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not candidate:
        raise HTTPException(status_code=404, detail="Learning candidate not found.")
    return candidate


@app.post("/learning/candidates/{candidate_id}/instruction-proposal")
def create_instruction_proposal(
    candidate_id: str,
    body: InstructionProposalRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    try:
        return propose_instruction_change(
            candidate_id, role=body.role, instruction_text=body.instruction_text,
            reviewer=body.reviewer, rationale=body.rationale,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
        "note": "Proposal only. Review and commit through code review; the curated golden baseline was not modified.",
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
        "note": "Human-reviewed proposals only; run regression evaluation and commit via code review.",
    }


@app.post("/incidents/{incident_id}/outcome")
def submit_incident_outcome(
    incident_id: str,
    body: IncidentOutcomeRequest,
    x_learning_review_token: str | None = Header(default=None),
):
    require_learning_reviewer(x_learning_review_token)
    if not get_incident(incident_id):
        raise HTTPException(status_code=404, detail="Incident not found.")
    return record_incident_outcome(
        incident_id=incident_id, outcome=body.outcome,
        recorded_by=body.recorded_by, notes=body.notes,
    )

"""Human-governed learning candidates for the Cloud SRE POC.

Operational guardrail escalations are valid outcomes, not learning failures.
Candidates require an observed workflow/evaluation failure or an explicit human report.
No endpoint mutates agent instructions or the curated golden dataset.
"""
import hashlib
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LEARNING_DB = os.getenv("SRE_LEARNING_DB", os.getenv("SRE_EVENT_DB", "sre_incidents.db"))
REVIEW_TOKEN = os.getenv("LEARNING_REVIEW_TOKEN", "")

VALID_DECISIONS = {"APPROVE", "REJECT", "NEEDS_INVESTIGATION"}
VALID_CHANGE_TYPES = {"TEST_CASE", "INSTRUCTION_CHANGE", "POLICY_CHANGE", "TOOL_FIX"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect():
    conn = sqlite3.connect(LEARNING_DB, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _fingerprint(category: str, summary: str,
                 dedupe_identity: dict[str, Any] | None = None) -> str:
    """Fingerprint stable failure identity when available, never generated prose."""
    if dedupe_identity:
        identity = {
            str(key): re.sub(r"\s+", " ", str(value).casefold()).strip()
            for key, value in dedupe_identity.items()
            if value is not None and str(value).strip()
        }
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        source = f"{category.upper()}::IDENTITY::{canonical}"
    else:
        normalised = re.sub(r"\s+", " ", summary.casefold()).strip()
        source = f"{category.upper()}::SUMMARY::{normalised}"
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def init_learning_db() -> None:
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS learning_candidates (
                candidate_id TEXT PRIMARY KEY,
                incident_id TEXT,
                category TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                reviewer TEXT,
                review_decision TEXT,
                review_notes TEXT,
                change_type TEXT,
                proposed_change TEXT,
                approved_case_json TEXT,
                fingerprint TEXT,
                first_seen_at TEXT,
                last_seen_at TEXT
            )
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(learning_candidates)")}
        if "fingerprint" not in columns:
            conn.execute("ALTER TABLE learning_candidates ADD COLUMN fingerprint TEXT")
        if "first_seen_at" not in columns:
            conn.execute("ALTER TABLE learning_candidates ADD COLUMN first_seen_at TEXT")
        if "last_seen_at" not in columns:
            conn.execute("ALTER TABLE learning_candidates ADD COLUMN last_seen_at TEXT")
        conn.execute("""
            UPDATE learning_candidates
            SET first_seen_at = COALESCE(first_seen_at, created_at),
                last_seen_at = COALESCE(last_seen_at, updated_at)
            WHERE first_seen_at IS NULL OR last_seen_at IS NULL
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_learning_candidate_fingerprint
            ON learning_candidates(fingerprint, status)
        """)
        # Backfill existing records so deduplication also works after upgrading an old DB.
        rows = conn.execute(
            "SELECT candidate_id, category, summary FROM learning_candidates WHERE fingerprint IS NULL"
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE learning_candidates SET fingerprint=? WHERE candidate_id=?",
                (_fingerprint(row["category"], row["summary"]), row["candidate_id"]),
            )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS learning_review_audit (
                audit_id TEXT PRIMARY KEY,
                candidate_id TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                decision TEXT NOT NULL,
                notes TEXT NOT NULL,
                change_type TEXT,
                proposed_change TEXT,
                reviewed_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_outcomes (
                outcome_id TEXT PRIMARY KEY,
                incident_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                notes TEXT,
                recorded_by TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )
        """)


def _candidate(row) -> dict[str, Any]:
    item = dict(row)
    item["evidence"] = json.loads(item.pop("evidence_json"))
    item["approved_case"] = (
        json.loads(item.pop("approved_case_json"))
        if item.get("approved_case_json") else None
    )
    return item


def create_candidate(*, summary: str, evidence: dict[str, Any],
                     category: str = "WORKFLOW_FAILURE",
                     incident_id: str | None = None,
                     dedupe_identity: dict[str, Any] | None = None) -> dict[str, Any]:
    """Persist a finding and merge repeats by stable identity while it remains open."""
    candidate_id = f"LC-{uuid.uuid4().hex[:10].upper()}"
    now = _now()
    fingerprint = _fingerprint(category, summary, dedupe_identity)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("""
            SELECT * FROM learning_candidates
            WHERE fingerprint = ? AND status IN ('PENDING_REVIEW', 'NEEDS_INVESTIGATION')
            ORDER BY created_at LIMIT 1
        """, (fingerprint,)).fetchone()
        if existing:
            merged = json.loads(existing["evidence_json"])
            merged["occurrence_count"] = int(merged.get("occurrence_count", 1)) + 1
            observations = merged.setdefault("repeat_observations", [])
            observations.append({
                "incident_id": incident_id,
                "evidence": evidence,
                "observed_at": now,
            })
            # Keep the latest 20 examples; retain the total count for trend analysis.
            merged["repeat_observations"] = observations[-20:]
            conn.execute("""
                UPDATE learning_candidates
            SET evidence_json=?, updated_at=?, last_seen_at=?
            WHERE candidate_id=?
            """, (json.dumps(merged, default=str), now, now, existing["candidate_id"]))
            row = conn.execute(
                "SELECT * FROM learning_candidates WHERE candidate_id=?",
                (existing["candidate_id"],),
            ).fetchone()
            return _candidate(row)

        initial_evidence = dict(evidence)
        initial_evidence.setdefault("occurrence_count", 1)
        initial_evidence.setdefault("repeat_observations", [])
        conn.execute("""
            INSERT INTO learning_candidates
            (candidate_id, incident_id, category, status, summary, evidence_json,
             created_at, updated_at, fingerprint, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, 'PENDING_REVIEW', ?, ?, ?, ?, ?, ?, ?)
        """, (candidate_id, incident_id, category, summary,
              json.dumps(initial_evidence, default=str), now, now, fingerprint, now, now))
        row = conn.execute(
            "SELECT * FROM learning_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
    return _candidate(row)


def record_workflow_failure(incident_id: str, error_type: str, *,
                            failure_source: str = "ADK_WORKFLOW",
                            affected_component: str | None = None) -> dict[str, Any]:
    """Record a failure using source, error type and component—not variable error text."""
    identity = {
        "failure_source": failure_source,
        "error_type": error_type,
        "affected_component": affected_component,
    }
    return create_candidate(
        incident_id=incident_id,
        category="WORKFLOW_EXECUTION_FAILURE",
        summary="The incident workflow terminated before producing a completed result.",
        evidence={
            "incident_id": incident_id,
            **identity,
            "classification_note": "Execution failure; human review required.",
        },
        dedupe_identity=identity,
    )


def list_candidates(status: str | None = None) -> list[dict[str, Any]]:
    with _connect() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM learning_candidates WHERE status = ? ORDER BY created_at",
                (status.upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM learning_candidates ORDER BY created_at DESC"
            ).fetchall()
    return [_candidate(row) for row in rows]


def get_candidate(candidate_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM learning_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
    return _candidate(row) if row else None


def review_candidate(candidate_id: str, *, decision: str, reviewer: str,
                     notes: str = "", change_type: str | None = None,
                     proposed_change: str | None = None) -> dict[str, Any] | None:
    decision = decision.upper()
    if decision not in VALID_DECISIONS:
        raise ValueError(f"decision must be one of {sorted(VALID_DECISIONS)}")
    if decision == "APPROVE":
        if change_type not in VALID_CHANGE_TYPES:
            raise ValueError(f"change_type must be one of {sorted(VALID_CHANGE_TYPES)}")
        if not proposed_change or not proposed_change.strip():
            raise ValueError("An approved candidate requires a proposed_change.")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status FROM learning_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if not row:
            return None
        if row["status"] not in {"PENDING_REVIEW", "NEEDS_INVESTIGATION"}:
            raise ValueError("Candidate has already reached a terminal review state.")
        status = {
            "APPROVE": "APPROVED_FOR_CHANGE_REVIEW",
            "REJECT": "REJECTED",
            "NEEDS_INVESTIGATION": "NEEDS_INVESTIGATION",
        }[decision]
        reviewed_at = _now()
        conn.execute("""
            UPDATE learning_candidates
            SET status=?, updated_at=?, reviewer=?, review_decision=?,
                review_notes=?, change_type=?, proposed_change=?
            WHERE candidate_id=?
        """, (status, reviewed_at, reviewer, decision, notes, change_type,
              proposed_change, candidate_id))
        conn.execute("""
            INSERT INTO learning_review_audit
            (audit_id, candidate_id, reviewer, decision, notes, change_type,
             proposed_change, reviewed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (f"REV-{uuid.uuid4().hex[:10].upper()}", candidate_id,
              reviewer, decision, notes, change_type, proposed_change, reviewed_at))
        updated = conn.execute(
            "SELECT * FROM learning_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
    return _candidate(updated)


def promote_to_test_case(candidate_id: str) -> dict[str, Any] | None:
    """Create an exportable test-case proposal; never edits golden_dataset.json."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM learning_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if not row:
            return None
        if row["status"] != "APPROVED_FOR_CHANGE_REVIEW":
            raise ValueError("Only human-approved candidates can be promoted.")
        if row["change_type"] != "TEST_CASE":
            raise ValueError("Only TEST_CASE approvals can be promoted as test cases.")
        evidence = json.loads(row["evidence_json"])
        case = {
            "spec_id": f"REVIEW-{row['candidate_id']}",
            "category": "HUMAN_APPROVED_REGRESSION_CASE",
            "description": row["summary"],
            "human_rationale": row["proposed_change"],
            "source_candidate_id": row["candidate_id"],
            "source_incident_id": row["incident_id"],
            "evidence": evidence,
            "requires_regression_evaluation": True,
        }
        conn.execute("""
            UPDATE learning_candidates
            SET status='PROMOTED_FOR_REGRESSION', updated_at=?, approved_case_json=?
            WHERE candidate_id=?
        """, (_now(), json.dumps(case, default=str), candidate_id))
    return case


def record_incident_outcome(*, incident_id: str, outcome: str,
                            recorded_by: str, notes: str = "") -> dict[str, Any]:
    outcome_id = f"OUT-{uuid.uuid4().hex[:10].upper()}"
    with _connect() as conn:
        conn.execute("""
            INSERT INTO incident_outcomes
            (outcome_id, incident_id, outcome, notes, recorded_by, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (outcome_id, incident_id, outcome, notes, recorded_by, _now()))
    return {"outcome_id": outcome_id, "incident_id": incident_id,
            "outcome": outcome, "notes": notes, "recorded_by": recorded_by}


def export_approved_cases(path: str = "evals/proposed_cases.jsonl") -> int:
    """Export promoted proposals for human-authored, version-controlled review."""
    proposals = [
        item["approved_case"] for item in list_candidates("PROMOTED_FOR_REGRESSION")
        if item.get("approved_case")
    ]
    if not proposals:
        return 0
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    known = {json.loads(line).get("source_candidate_id") for line in existing if line.strip()}
    new_items = [p for p in proposals if p["source_candidate_id"] not in known]
    with target.open("a", encoding="utf-8") as stream:
        for item in new_items:
            stream.write(json.dumps(item, sort_keys=True) + "\n")
    return len(new_items)


def list_review_history(candidate_id: str) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM learning_review_audit WHERE candidate_id = ? ORDER BY reviewed_at",
            (candidate_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def propose_instruction_change(candidate_id: str, *, role: str,
                               instruction_text: str, reviewer: str,
                               rationale: str = "",
                               output_path: str = "evals/proposed_instruction_changes.jsonl") -> dict[str, Any]:
    """Export a human-authored instruction proposal; never changes the active instruction set."""
    from sre_agent.instruction_set import load_instruction_set

    if role not in {"telemetry", "finops", "remediation"}:
        raise ValueError("role must be telemetry, finops, or remediation")
    if not instruction_text.strip():
        raise ValueError("instruction_text cannot be empty")
    active = load_instruction_set()
    # Proposals are additive deltas. Budget the composed instruction, not
    # the delta as though it replaced the stable role policy.
    composed_role_instruction = (
        active["instructions"][role].rstrip()
        + "\n\nReviewed learning delta:\n"
        + instruction_text.strip()
    )
    total = sum(
        len(composed_role_instruction if key == role else value)
        for key, value in active["instructions"].items()
    )
    if total > active["max_total_chars"]:
        raise ValueError(
            f"Proposed instruction exceeds context budget: {total} characters; "
            f"limit is {active['max_total_chars']}."
        )
    candidate = get_candidate(candidate_id)
    if not candidate:
        raise LookupError("Learning candidate not found.")
    if candidate["status"] != "APPROVED_FOR_CHANGE_REVIEW" or candidate["change_type"] != "INSTRUCTION_CHANGE":
        raise ValueError("An approved INSTRUCTION_CHANGE candidate is required.")
    proposal = {
        "proposal_id": f"IP-{uuid.uuid4().hex[:10].upper()}",
        "candidate_id": candidate_id,
        "role": role,
        "base_instruction_version": active["version"],
        "base_instruction_sha256": hashlib.sha256(active["instructions"][role].encode("utf-8")).hexdigest(),
        "change_mode": "APPEND_AS_REVIEWED_DELTA",
        "instruction_delta": instruction_text.strip(),
        "rationale": rationale,
        "prepared_by": reviewer,
        "status": "PROPOSAL_ONLY_REQUIRES_REGRESSION_AND_CODE_REVIEW",
        "created_at": _now(),
        "active_instruction_changed": False,
    }
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    if any(json.loads(line).get("candidate_id") == candidate_id for line in existing if line.strip()):
        raise ValueError("An instruction proposal already exists for this candidate.")
    with target.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(proposal, sort_keys=True) + "\n")
    return proposal

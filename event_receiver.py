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
from sre_agent.learning_loop import (
    REVIEW_TOKEN, export_approved_cases, get_candidate, init_learning_db,
    list_candidates, promote_to_test_case, record_incident_outcome,
    record_workflow_failure, review_candidate,
)

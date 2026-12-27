"""Programmatic Google ADK execution for event-triggered SRE incidents.

This module deliberately exposes a Runner-based entry point rather than a chat UI.
Each incoming incident receives an isolated ADK session.
"""
import asyncio
import os
import uuid
from typing import Any

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from sre_agent.agent import root_agent

APP_NAME = "cloud_sre_incident_workflow"
USER_ID = "alertmanager"

# A shared Runner can serve concurrent incident invocations. Session IDs isolate
# each incident; the local POC keeps ADK session state in memory.
_session_service = InMemorySessionService()
_runner = Runner(
    agent=root_agent,
    app_name=APP_NAME,
    session_service=_session_service,
)
_run_limit = asyncio.Semaphore(int(os.getenv("ADK_MAX_CONCURRENT_INCIDENTS", "3")))


async def run_incident(prompt: str, incident_id: str) -> dict[str, Any]:
    """Execute the root ADK workflow for one externally-triggered incident."""
    session_id = f"incident-{incident_id}-{uuid.uuid4().hex[:8]}"
    await _session_service.create_session(
        app_name=APP_NAME,
        user_id=USER_ID,
        session_id=session_id,
    )

    message = types.Content(
        role="user",
        parts=[types.Part.from_text(text=prompt)],
    )
    final_text: list[str] = []
    event_trace: list[dict[str, str]] = []

    async with _run_limit:
        async for event in _runner.run_async(
            user_id=USER_ID,
            session_id=session_id,
            new_message=message,
        ):
            author = getattr(event, "author", "unknown")
            content = getattr(event, "content", None)
            parts = getattr(content, "parts", None) if content else None
            event_text = " ".join(
                part.text for part in (parts or [])
                if getattr(part, "text", None)
            )
            if event_text:
                event_trace.append({"author": author, "text": event_text[:2000]})
            if event.is_final_response() and event_text:
                final_text.append(event_text)

    return {
        "incident_id": incident_id,
        "session_id": session_id,
        "status": "COMPLETED",
        "final_response": "\n".join(final_text) or "ADK completed without a final text response.",
        "event_trace": event_trace,
    }


async def close_runner() -> None:
    """Lifecycle hook reserved for future persistent tool/session resources.

    The current ADK Runner API does not require an explicit close operation here.
    """
    return None

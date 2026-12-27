#!/usr/bin/env bash
set -euo pipefail

uvicorn backend:app --host 0.0.0.0 --port 8000 &
BACKEND_PID=$!
python3 mcp_server.py &
MCP_PID=$!
uvicorn event_receiver:app --host 0.0.0.0 --port 8002 &
EVENT_PID=$!

cleanup() {
  kill "$EVENT_PID" "$MCP_PID" "$BACKEND_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

wait -n "$BACKEND_PID" "$MCP_PID" "$EVENT_PID"

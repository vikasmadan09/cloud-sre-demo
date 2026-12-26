#!/usr/bin/env bash
set -e
uvicorn backend:app --host 0.0.0.0 --port 8000 &
python3 mcp_server.py &
sleep 3
exec adk web --host 0.0.0.0 --port ${PORT:-7860}

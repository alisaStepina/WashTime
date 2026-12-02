#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install -r requirements.txt
if [ ! -f .env ]; then export WASHTIME_EMAIL_MODE="${WASHTIME_EMAIL_MODE:-console}"; fi
printf '\nOpen http://127.0.0.1:8000 in your browser\n'
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000

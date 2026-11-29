#!/bin/bash

# Pull latest code, sync Python deps to uv.lock, then restart the app via Supervisor

cd /home/niall/SimplyTransport
git pull

echo "Syncing Python dependencies..."
# Supervisor runs the app from venv/, not uv's default .venv/
UV_PROJECT_ENVIRONMENT=venv uv sync --locked --no-dev

echo "Restarting Supervisor..."
supervisorctl restart simplytransport

#!/bin/bash

# Pull latest code, sync Python deps to uv.lock, then restart the app via Supervisor

# A failed step must stop the deploy, so the running app is never restarted onto code its venv can't run
set -euo pipefail

cd /home/niall/SimplyTransport

# Bash keeps executing the copy of this script it started with, even after git pull replaces it.
# Re-run the pulled version so changes to these steps apply on the deploy that brings them in.
if [ "${DEPLOY_PULLED:-}" != 1 ]; then
    git pull
    DEPLOY_PULLED=1 exec bash deployment_linux/deploy.sh
fi

echo "Syncing Python dependencies..."
# Supervisor runs the app from venv/, not uv's default .venv/
UV_PROJECT_ENVIRONMENT=venv uv sync --locked --no-dev

echo "Restarting Supervisor..."
supervisorctl restart simplytransport

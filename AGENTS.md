# AGENTS.md

## Cursor Cloud specific instructions

### Overview

SimplyTransport is a Litestar (Python 3.15.2) ASGI web app for Irish public transport data (GTFS & GTFS-R). It uses PostgreSQL, TimescaleDB, and Redis as backing services.

### Required services (Docker)

Start the three required services before running the app or tests:

```bash
sudo dockerd &>/dev/null &  # if not already running
sudo docker compose -f docker-compose.dev.yaml up -d postgres redis timescale
```

The optional OTel collector and Aspire dashboard are not needed for dev/test.

### Python virtual environment

The project requires **Python 3.15.2**. Do not use pre-release CPython builds for local dev: native extensions (e.g. in the Litestar stack) can **segfault** on Windows with alphas/betas. Install with `uv python install 3.15.2`. Dependencies live in `pyproject.toml` and are pinned in `uv.lock`; there are no requirements files. `uv sync` creates `.venv` and makes it match the lock exactly, dev group included:

```bash
uv sync
source /workspace/.venv/bin/activate
```

Change dependencies with `uv add` / `uv lock --upgrade-package <name>` and commit `uv.lock` with `pyproject.toml`.

### Running the app

```bash
litestar run --host 0.0.0.0 --port 8000        # dev mode
litestar run --host 0.0.0.0 --port 8000 --reload  # with hot-reload
```

### Seeding test data

Import GTFS test fixtures and seed realtime data (pipe `y` to skip the interactive prompt):

```bash
echo "y" | litestar importgtfs -dir ./tests/gtfs_test_data/TFI/
litestar seedrealtimefromfile --file ./tests/gtfs_test_data/TFI/realtime_e2e_trip_updates.json --set-time-to-now
```

Use `--set-time-to-now` so stop times align with the current clock. The `GTFS_TFI_DATASET` env var must be `TFI` (already set in `.env`).

### Lint / format / type-check

See `README.md` for full details. Quick reference:

- `ruff check .` — lint
- `ruff format --check .` — format check
- `pyright` — type check (pre-existing errors in test mocks; not enforced in CI)

**After finishing code changes** (including for automated agents): run the same hooks CI uses locally:

```bash
pre-commit run --all-files
```

Fix any reported issues before considering the task done. If `pre-commit` is not installed, use the individual commands above from an activated venv.

### Testing

```bash
python -m pytest
```

4 pre-existing test failures exist (statistics endpoints not seeded, one e2e realtime timing issue). All other ~285 tests pass.

### Non-obvious gotchas

- `litestar importgtfs` prompts interactively for confirmation — pipe `echo "y"` to automate.
- The `ENVIRONMENT=DEV` setting causes OTel export attempts to `localhost:4318`. Harmless "connection refused" warnings appear in logs/test output if the collector is not running. Set `ENVIRONMENT=PR-TEST-CI` to suppress.
- The `.env` file must exist — settings are loaded from it via `pydantic-settings`. Copy from `.env.example` if missing.
- Database tables are created via `litestar create_tables`, not Alembic migrations (Alembic is for incremental schema changes after initial setup).

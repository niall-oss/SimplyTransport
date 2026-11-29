This folder contains sample configuration files for deploying the application on Linux.
This includes a config file for Nginx and Supervisor.

## Python version (3.15.2)

The canonical runtime is **Python 3.15.2**; [`pyproject.toml`](../pyproject.toml) allows **>=3.15.2,<3.16** (any security patch in the 3.15 line from 3.15.2 upward). Avoid pre-release alphas/betas in production. On the Ubuntu server:

1. Install Python (for example with [uv](https://github.com/astral-sh/uv): `uv python install 3.15.2`, or your preferred method such as the [deadsnakes](https://launchpad.net/~deadsnakes/+archive/ubuntu/ppa) PPA if it provides 3.15.2).
2. From the project root, **recreate** the virtualenv used by Supervisor (see `supervisor_config.txt`, typically `venv` or `.venv`):

   ```bash
   rm -rf venv
   UV_PROJECT_ENVIRONMENT=venv uv sync --locked --no-dev
   ```

3. If a dependency has no wheel and compiles a C extension, install build tools first: `sudo apt install -y build-essential python3-dev`.
4. Reload the app: `supervisorctl restart simplytransport` (or your equivalent).

`deploy.sh` runs `git pull`, re-runs the freshly pulled script, then `uv sync --locked --no-dev` into `venv`, then restarts Supervisor. It stops at the first failed step without restarting the app. If uv is older than `required-version` in `pyproject.toml`, run `uv self update` first. `uv sync` makes `venv` match [`uv.lock`](../uv.lock) exactly: it upgrades, downgrades and removes packages as needed, so the server runs the same versions CI tested. If the Python version in the lock no longer matches `venv`, uv recreates it.

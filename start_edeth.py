"""One-command launcher: starts Docker backend (Postgres, Airflow, API) and opens native EDETH window."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parent


def main() -> int:
    print("Starting EDETH Docker backend (Postgres, Airflow, FastAPI)...")
    res = subprocess.run(["docker", "compose", "up", "-d"], cwd=ROOT_DIR, check=False)
    if res.returncode != 0:
        print("Warning: docker compose up returned non-zero; launching EDETH desktop window anyway.")

    print("Launching EDETH Desktop Studio window...")
    return subprocess.call([sys.executable, str(ROOT_DIR / "frontend" / "main.py")], cwd=ROOT_DIR)


if __name__ == "__main__":
    raise SystemExit(main())

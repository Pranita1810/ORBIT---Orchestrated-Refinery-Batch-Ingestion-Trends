"""One-command launcher: prepares runtime dirs, starts FastAPI, and opens native EDETH window."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ROOT_DIR = Path(__file__).resolve().parent

RUNTIME_REL_DIRS = (
    Path("engines/transformer/extractors/raw_parquets"),
    Path("engines/transformer/extractors/etl_loaded"),
    Path("engines/pipeline/ariflow_services/dags"),
    Path("engines/pipeline/ariflow_services/logs"),
    Path("engines/pipeline/ariflow_services/plugins"),
    Path("pipeline/config"),
    Path("user/deliverables/reports"),
    Path("user/deliverables/exports"),
    Path("user/inputs/metadata"),
    Path("user/inputs/staging"),
)


def prepare_runtime_env(root_dir: Path = ROOT_DIR) -> None:
    """Create required runtime directories and seed core/.env from core/.env.example if missing."""
    for rel in RUNTIME_REL_DIRS:
        (root_dir / rel).mkdir(parents=True, exist_ok=True)

    env_file = root_dir / "core" / ".env"
    example_file = root_dir / "core" / ".env.example"
    if not env_file.exists() and example_file.exists():
        shutil.copy2(example_file, env_file)


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _start_api_server(host: str = "127.0.0.1", port: int = 8000) -> subprocess.Popen | None:
    if _port_in_use(host, port):
        print(f"EDETH API already listening on http://{host}:{port}")
        return None

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{ROOT_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(ROOT_DIR)

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "services.api.main:app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT_DIR, env=env)
        time.sleep(0.6)
        if proc.poll() is not None:
            print("Warning: FastAPI server exited early; launching EDETH desktop window anyway.")
            return None
        print(f"EDETH FastAPI Docs: http://{host}:{port}/docs")
        return proc
    except OSError as exc:
        print(f"Warning: Could not start FastAPI server ({exc}); launching EDETH desktop window anyway.")
        return None


def main() -> int:
    prepare_runtime_env(ROOT_DIR)
    api_proc = _start_api_server()
    try:
        print("Launching EDETH Desktop Studio window...")
        return subprocess.call([sys.executable, str(ROOT_DIR / "frontend" / "main.py")], cwd=ROOT_DIR)
    finally:
        if api_proc is not None and api_proc.poll() is None:
            api_proc.terminate()
            try:
                api_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                api_proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())

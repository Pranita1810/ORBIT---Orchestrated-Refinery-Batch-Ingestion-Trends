"""Simple Apache Airflow REST API & Docker Compose client for EDETH."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from dotenv import dotenv_values
import requests

ROOT_DIR = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT_DIR / "engines" / "pipeline" / "ariflow_services" / "docker-compose.yaml"
DAGS_DIR = ROOT_DIR / "engines" / "pipeline" / "ariflow_services" / "dags"
CONFIG_DIR = ROOT_DIR / "pipeline" / "config"


def get_airflow_config() -> tuple[str, str, str]:
    """Return (base_url, username, password) from env files or defaults."""
    env = {}
    for p in (ROOT_DIR / "engines" / "pipeline" / "ariflow_services" / ".env", ROOT_DIR / "core" / ".env"):
        if p.exists():
            env.update({k: v for k, v in dotenv_values(p).items() if v is not None})
    url = (os.getenv("AIRFLOW_BASE_URL") or env.get("AIRFLOW_BASE_URL") or "http://localhost:8080").rstrip("/")
    user = os.getenv("AIRFLOW_USERNAME") or env.get("AIRFLOW_USERNAME") or env.get("AIRFLOW_ADMIN_USERNAME") or "airflow"
    pwd = os.getenv("AIRFLOW_PASSWORD") or env.get("AIRFLOW_PASSWORD") or env.get("AIRFLOW_ADMIN_PASSWORD") or "temp123"
    return url, user, pwd


def _fmt_time(ts: str | None) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ts


def _fmt_duration(start_ts: str | None, end_ts: str | None, state: str) -> str:
    if not start_ts:
        return "—"
    if not end_ts:
        return "running…" if state in ("running", "queued") else "—"
    try:
        s = datetime.fromisoformat(start_ts.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end_ts.replace("Z", "+00:00"))
        secs = max(0, int((e - s).total_seconds()))
        return f"{secs}s" if secs < 60 else f"{secs // 60}m {secs % 60}s"
    except ValueError:
        return "—"


class AirflowClient:
    """Minimal client for Apache Airflow 2.x REST API."""

    def __init__(self, base_url: str | None = None, username: str | None = None, password: str | None = None):
        url, user, pwd = get_airflow_config()
        self.base_url = (base_url or url).rstrip("/")
        self.auth = (username or user, password or pwd)

    def _api(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", 10)
        kwargs.setdefault("auth", self.auth)
        resp = requests.request(method, f"{self.base_url}/api/v1{path}", **kwargs)
        resp.raise_for_status()
        return resp

    def health(self) -> tuple[bool, str]:
        try:
            data = requests.get(f"{self.base_url}/health", timeout=4).json()
            meta = (data.get("metadatabase") or {}).get("status")
            sched = (data.get("scheduler") or {}).get("status")
            if meta != "healthy" or sched != "healthy":
                return False, f"Metadatabase: {meta}, Scheduler: {sched}"
            self._api("GET", "/dags", params={"limit": 1})
            return True, "Connected · Scheduler healthy"
        except Exception as exc:
            return False, str(exc).splitlines()[0] or "Airflow unreachable"

    @staticmethod
    def is_docker_running() -> bool:
        try:
            proc = subprocess.run(
                ["docker", "info"],
                capture_output=True, text=True, timeout=6, check=False,
            )
            return proc.returncode == 0
        except OSError:
            return False

    @staticmethod
    def _ensure_airflow_env() -> None:
        for d in (
            COMPOSE_FILE.parent / "data",
            COMPOSE_FILE.parent / "dags",
            COMPOSE_FILE.parent / "logs",
            COMPOSE_FILE.parent / "plugins",
            ROOT_DIR / "pipeline" / "config",
            ROOT_DIR / "user" / "inputs" / "metadata",
        ):
            d.mkdir(parents=True, exist_ok=True)
        env_file = COMPOSE_FILE.parent / ".env"
        if env_file.exists():
            return
        env_file.write_text(
            "POSTGRES_USER=airflow\n"
            "POSTGRES_PASSWORD=temp123\n"
            "POSTGRES_DB=airflow\n\n"
            "AIRFLOW_ADMIN_USERNAME=airflow\n"
            "AIRFLOW_ADMIN_PASSWORD=temp123\n"
            "AIRFLOW_ADMIN_EMAIL=admin@example.com\n\n"
            "AIRFLOW__CORE__FERNET_KEY=cDie1VV7scaWGP1va4UTAwIUeDK8ycOiDhdPYs86VUE=\n"
            "AIRFLOW__WEBSERVER__SECRET_KEY=edeth-airflow-webserver-secret-key-2026\n",
            encoding="utf-8",
        )

    def start_docker(
        self,
        wait_seconds: int = 180,
        progress_cb=None,
        cancel_event=None,
    ) -> tuple[bool, str]:
        if not COMPOSE_FILE.exists():
            return False, f"Missing {COMPOSE_FILE}"

        # Activate Docker Desktop / daemon if currently inactive
        if not self.is_docker_running():
            try:
                if sys.platform == "win32":
                    exe = Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe")
                    if exe.exists():
                        subprocess.Popen([str(exe)])
                    else:
                        subprocess.Popen(["cmd", "/c", "start", "", "Docker Desktop"])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-a", "Docker"])
                else:
                    subprocess.run(["systemctl", "start", "docker"], check=False)
            except OSError as exc:
                return False, f"Could not start Docker: {exc}"

            total_wait = max(1, int(wait_seconds))
            deadline = time.monotonic() + total_wait
            for step in range(total_wait):
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Docker activation cancelled."
                if self.is_docker_running():
                    break
                remaining = max(1, int(round(deadline - time.monotonic())))
                if callable(progress_cb):
                    progress_cb(
                        min(total_wait, total_wait - remaining),
                        total_wait,
                        f"Starting Docker Desktop... ({remaining}s remaining)",
                    )
                if time.monotonic() >= deadline:
                    return False, "Docker Desktop did not respond within timeout; please retry."
                time.sleep(1)
            else:
                if not self.is_docker_running():
                    return False, "Docker Desktop did not respond within timeout; please retry."

        if callable(progress_cb):
            progress_cb(1, 1, "Starting Airflow containers...")
        self._ensure_airflow_env()
        proc = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "up", "-d"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if proc.returncode != 0:
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            return False, lines[-1] if lines else f"docker compose failed ({proc.returncode})"
        return True, "Airflow started."

    def get_dag(self, dag_id: str) -> dict[str, Any] | None:
        try:
            return self._api("GET", f"/dags/{dag_id}").json()
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return None
            raise

    def set_paused(self, dag_id: str, is_paused: bool):
        self._api("PATCH", f"/dags/{dag_id}", json={"is_paused": is_paused})

    def trigger(self, dag_id: str) -> dict[str, Any]:
        return self._api("POST", f"/dags/{dag_id}/dagRuns", json={}).json()

    def delete_dag(self, dag_id: str):
        files = {f"{dag_id}_dag.py"}
        try:
            info = self.get_dag(dag_id)
            if info and info.get("fileloc"):
                files.add(Path(str(info["fileloc"])).name)
        except Exception:
            pass
        for name in files:
            (DAGS_DIR / name).unlink(missing_ok=True)
        (CONFIG_DIR / f"{dag_id}.json").unlink(missing_ok=True)
        try:
            self._api("DELETE", f"/dags/{dag_id}")
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise

    def list_dags_and_runs(self, limit: int = 40) -> tuple[list[dict], list[dict]]:
        raw_dags = self._api("GET", "/dags", params={"limit": 100}).json().get("dags") or []
        raw_runs = self._api(
            "GET", "/dags/~/dagRuns", params={"order_by": "-execution_date", "limit": limit}
        ).json().get("dag_runs") or []

        pipelines = []
        for d in sorted(raw_dags, key=lambda x: x.get("dag_id", "")):
            dag_id = d["dag_id"]
            cfg_file = CONFIG_DIR / f"{dag_id}.json"
            cfg = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
            sched = (d.get("schedule_interval") or {}).get("value") or "Manual"
            paused = bool(d.get("is_paused", False))
            pipelines.append({
                "dag_id": dag_id,
                "source": str(cfg.get("source_type") or "system").upper(),
                "schedule": sched,
                "state": "Paused" if paused else "Active",
                "is_paused": paused,
            })

        runs = []
        for r in raw_runs:
            state = (r.get("state") or "unknown").lower()
            start = r.get("start_date") or r.get("execution_date")
            runs.append({
                "start_time": _fmt_time(start),
                "name": r.get("dag_id", "—"),
                "type": (r.get("run_type") or "manual").capitalize(),
                "duration": _fmt_duration(start, r.get("end_date"), state),
                "status": state,
                "dag_id": r.get("dag_id", ""),
                "dag_run_id": r.get("dag_run_id", ""),
            })
        return pipelines, runs

    def get_logs(self, dag_id: str, dag_run_id: str) -> str:
        tis = self._api("GET", f"/dags/{dag_id}/dagRuns/{dag_run_id}/taskInstances").json().get("task_instances") or []
        if not tis:
            return "No task instances recorded yet."
        parts = []
        for ti in tis:
            tid = ti.get("task_id", "")
            try_no = max(1, int(ti.get("try_number") or 1))
            try:
                txt = self._api(
                    "GET",
                    f"/dags/{dag_id}/dagRuns/{dag_run_id}/taskInstances/{tid}/logs/{try_no}",
                    headers={"Accept": "text/plain"},
                ).text
            except Exception as exc:
                txt = f"(Could not fetch log: {exc})"
            parts.append(f"=== {tid} [{ti.get('state', 'unknown')}] ===\n{txt}")
        return "\n\n".join(parts)

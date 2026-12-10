"""Tests for simple start_edeth.py launcher, requirements.txt, and Airflow compose."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from unittest.mock import patch

import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import start_edeth


def test_requirements_utf8_and_airflow_compose():
    req_path = ROOT_DIR / "requirements.txt"
    raw = req_path.read_bytes()
    assert raw and not raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf"))
    req_text = raw.decode("utf-8")
    assert "PySide6" in req_text
    assert "fastapi" not in req_text.lower()

    af_compose = ROOT_DIR / "engines" / "pipeline" / "ariflow_services" / "docker-compose.yaml"
    compose = yaml.safe_load(af_compose.read_text(encoding="utf-8"))
    services = compose.get("services") or {}
    for svc in ("postgres", "airflow-init", "airflow-webserver", "airflow-scheduler"):
        assert svc in services


def test_start_edeth_creates_venv_installs_requirements_and_runs_app(tmp_path: Path, monkeypatch):
    venv_dir = tmp_path / ".venv"
    req_file = tmp_path / "requirements.txt"
    app_file = tmp_path / "frontend" / "main.py"
    req_file.write_text("polars>=1.20.0\n", encoding="utf-8")
    app_file.parent.mkdir(parents=True)
    app_file.write_text("# app\n", encoding="utf-8")

    monkeypatch.setattr(start_edeth, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(start_edeth, "VENV_DIR", venv_dir)
    monkeypatch.setattr(start_edeth, "REQ_FILE", req_file)
    monkeypatch.setattr(start_edeth, "APP_FILE", app_file)

    expected_py = start_edeth.get_venv_python(venv_dir)
    run_calls = []

    def _fake_run(cmd, **kwargs):
        run_calls.append((cmd, kwargs))

    with (
        patch.object(start_edeth.subprocess, "run", side_effect=_fake_run),
        patch.object(start_edeth.subprocess, "call", return_value=0) as mock_call,
    ):
        rc = start_edeth.main()

    assert rc == 0
    assert run_calls[0][0] == [sys.executable, "-m", "venv", str(venv_dir)]
    assert run_calls[1][0] == [str(expected_py), "-m", "pip", "install", "-r", str(req_file)]
    assert run_calls[1][1]["env"]["VIRTUAL_ENV"] == str(venv_dir)
    assert str(expected_py.parent) in run_calls[1][1]["env"]["PATH"].split(os.pathsep)[0]
    mock_call.assert_called_once()
    assert mock_call.call_args[0][0] == [str(expected_py), str(app_file)]

"""Tests for simplified orbit Apache Airflow pipeline & ETL UI."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.pipeline import airflow_client as ac
from engines.pipeline import main as pm
from engines.pipeline.airflow_client import AirflowClient


def test_sanitize_dag_id():
    assert pm.sanitize_dag_id("Orders Daily ETL!") == "orders_daily_etl"
    assert pm.sanitize_dag_id("123_sales") == "orbit_123_sales"
    assert pm.sanitize_dag_id("   ") == "orbit_pipeline"


@pytest.mark.parametrize("source_type", ["parquet", "csv", "postgres", "mssql"])
def test_generate_dag_produces_valid_python(tmp_path: Path, monkeypatch, source_type: str):
    cfg_dir, dags_dir = tmp_path / "config", tmp_path / "dags"
    monkeypatch.setattr(pm, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(pm, "DAGS_DIR", dags_dir)

    spec = pm.PipelineSpec(
        name=f"test_{source_type}_etl",
        source_type=source_type,
        source_path="user/inputs/raw/sample_sales.csv" if source_type in ("parquet", "csv") else "",
        sql_query="SELECT 1 AS id" if source_type in ("postgres", "mssql") else "",
        target_db="raw_parquets",
        schedule="@daily",
    )
    out = pm.generate_dag(spec)
    assert out.exists()
    assert (cfg_dir / f"{spec.dag_id}.json").exists()
    src = out.read_text(encoding="utf-8")
    compile(src, str(out), "exec")
    assert "tzinfo=timezone.utc" in src
    assert "engines.transformer.trans_pipeline" in src
    assert "transform_lazy" in src


def test_pipeline_spec_defaults_target_db_to_etl_loaded():
    spec = pm.PipelineSpec(name="orders_etl")
    assert spec.target_db == "etl_loaded"


def test_airflow_client_list_dags_and_runs():
    client = AirflowClient(base_url="http://localhost:8080", username="u", password="p")

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def _fake_api(method, path, **kwargs):
        if path == "/dags":
            return _Resp({"dags": [{"dag_id": "sales_etl", "is_paused": False, "schedule_interval": {"value": "@daily"}}]})
        return _Resp({
            "dag_runs": [{
                "dag_id": "sales_etl",
                "dag_run_id": "manual__1",
                "run_type": "manual",
                "state": "success",
                "start_date": "2026-12-09T05:00:00+00:00",
                "end_date": "2026-12-09T05:00:12+00:00",
            }]
        })

    with patch.object(client, "_api", side_effect=_fake_api):
        pipelines, runs = client.list_dags_and_runs()

    assert pipelines[0]["dag_id"] == "sales_etl"
    assert pipelines[0]["state"] == "Active"
    assert runs[0]["status"] == "success"
    assert runs[0]["duration"] == "12s"


def test_airflow_client_delete_dag(tmp_path: Path, monkeypatch):
    dags_dir, cfg_dir = tmp_path / "dags", tmp_path / "config"
    dags_dir.mkdir()
    cfg_dir.mkdir()
    monkeypatch.setattr(ac, "DAGS_DIR", dags_dir)
    monkeypatch.setattr(ac, "CONFIG_DIR", cfg_dir)

    dag_file = dags_dir / "my_job_dag.py"
    cfg_file = cfg_dir / "my_job.json"
    dag_file.write_text("# dag", encoding="utf-8")
    cfg_file.write_text("{}", encoding="utf-8")

    client = AirflowClient(base_url="http://localhost:8080", username="u", password="p")
    calls = []
    with patch.object(client, "get_dag", return_value={"fileloc": "/opt/airflow/dags/my_job_dag.py"}), patch.object(
        client, "_api", side_effect=lambda m, p, **kw: calls.append((m, p))
    ):
        client.delete_dag("my_job")

    assert not dag_file.exists()
    assert not cfg_file.exists()
    assert ("DELETE", "/dags/my_job") in calls


def test_etl_page_and_dialog_offscreen():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton
    from frontend.pages.etl import CreateETLPipelineDialog, ETLPage

    QApplication.instance() or QApplication([])
    page = ETLPage()
    page.set_pipelines([{"dag_id": "orders_daily", "source": "PARQUET", "schedule": "@daily", "state": "Active", "is_paused": False}])
    assert page.pipelines_model.rowCount() == 1
    cell = page.pipelines_table.indexWidget(page.pipelines_model.index(0, 4))
    assert any("Run" in b.text() for b in cell.findChildren(QPushButton))
    assert any("Delete" in b.text() for b in cell.findChildren(QPushButton))

    page.set_runs([{"start_time": "2026-12-09 11:00:00", "name": "orders_daily", "type": "Manual", "duration": "4s", "status": "success"}])
    assert page.model.rowCount() == 1

    with patch.object(CreateETLPipelineDialog, "_test_airflow", lambda self: None):
        dlg = CreateETLPipelineDialog(page)
        dlg.in_name.setText("Sample Sales ETL")
        assert "sample_sales_etl" in dlg.lbl_dag.text()
        assert dlg.combo_target.currentText() == "etl_loaded"
        dlg.close()
        dlg.deleteLater()
    assert "ACTIVATE DOCKER" in page.btn_start_docker.text()
    page._cancel_workers()
    page.close()


def test_airflow_client_start_docker_activates_when_inactive(tmp_path: Path, monkeypatch):
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setattr(ac, "COMPOSE_FILE", compose)

    client = AirflowClient(base_url="http://localhost:8080", username="u", password="p")
    states = iter([False, True])
    with (
        patch.object(AirflowClient, "is_docker_running", side_effect=lambda: next(states, True)),
        patch.object(ac.subprocess, "Popen") as mock_popen,
        patch.object(ac.subprocess, "run") as mock_run,
        patch.object(ac.time, "sleep"),
    ):
        mock_run.return_value.returncode = 0
        ok, msg = client.start_docker()

    assert ok is True
    assert "started" in msg.lower()
    assert (tmp_path / ".env").is_file()
    mock_popen.assert_called_once()
    mock_run.assert_called_once_with(
        ["docker", "compose", "-f", str(compose), "up", "-d"],
        capture_output=True, text=True, timeout=180, check=False,
    )


def test_airflow_client_start_docker_reports_countdown(tmp_path: Path, monkeypatch):
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setattr(ac, "COMPOSE_FILE", compose)

    client = AirflowClient(base_url="http://localhost:8080", username="u", password="p")
    states = iter([False, False, False, True])
    updates: list[str] = []
    with (
        patch.object(AirflowClient, "is_docker_running", side_effect=lambda: next(states, True)),
        patch.object(ac.subprocess, "Popen"),
        patch.object(ac.subprocess, "run") as mock_run,
        patch.object(ac.time, "sleep"),
    ):
        mock_run.return_value.returncode = 0
        ok, _ = client.start_docker(wait_seconds=120, progress_cb=lambda _d, _t, st: updates.append(st))

    assert ok is True
    assert any("remaining" in u for u in updates)


def test_etl_page_activate_docker_countdown_without_popup():
    from PySide6.QtWidgets import QApplication, QMessageBox
    from frontend.pages.etl import ETLPage

    QApplication.instance() or QApplication([])
    page = ETLPage()
    with (
        patch.object(page._client, "start_docker", return_value=(False, "Docker unavailable")),
        patch.object(QMessageBox, "warning") as mock_warn,
    ):
        page._activate_docker()
        if page._action_worker is not None:
            page._action_worker.wait(2000)
        for _ in range(50):
            QApplication.processEvents()
            if page._action_worker is None:
                break
        mock_warn.assert_not_called()
        assert "Docker unavailable" in page.lbl_airflow_status.text()
    page._cancel_workers()
    page.close()

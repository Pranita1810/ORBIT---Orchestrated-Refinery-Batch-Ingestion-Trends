"""Tests for FastAPI backend endpoints and main Docker / Compose configuration."""
from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
import polars as pl
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from services.api import main as api_main


def test_docker_files_and_compose_yaml_valid():
    df_path = ROOT_DIR / "Dockerfile"
    dc_path = ROOT_DIR / "docker-compose.yaml"
    ep_path = ROOT_DIR / "docker-entrypoint.sh"
    req_path = ROOT_DIR / "requirements-docker.txt"

    assert df_path.is_file() and df_path.stat().st_size > 0
    assert dc_path.is_file() and dc_path.stat().st_size > 0
    assert ep_path.is_file() and ep_path.stat().st_size > 0
    assert req_path.is_file() and req_path.stat().st_size > 0

    compose = yaml.safe_load(dc_path.read_text(encoding="utf-8"))
    services = compose.get("services") or {}
    for svc in ("postgres", "airflow-init", "airflow-webserver", "airflow-scheduler", "edeth-api", "edeth-app"):
        assert svc in services

    assert services["edeth-api"]["ports"] == ["8000:8000"]
    assert "gui" in (services["edeth-app"].get("profiles") or [])
    assert "6080:6080" not in (services["edeth-app"].get("ports") or [])


def test_fastapi_health_databases_transform_and_analytics(tmp_path: Path, monkeypatch):
    raw_dir = tmp_path / "raw_parquets"
    raw_dir.mkdir(parents=True)
    pl.DataFrame({
        "Order ID": [1, 1, 2, 3, 4],
        "Region": ["North", "North", "South", "North", "East"],
        "Sales": ["$100.00", "$100.00", "N/A", "$250.00", "$180.00"],
        "Order Date": ["2026-01-01", "2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"],
    }).write_parquet(raw_dir / "orders.parquet")

    monkeypatch.setattr(api_main, "get_extractors_root", lambda: tmp_path)
    client = TestClient(api_main.app)

    with patch.object(api_main.AirflowClient, "health", return_value=(True, "Connected")):
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        assert h.json()["airflow"]["ok"] is True

    dbs = client.get("/databases")
    assert dbs.status_code == 200
    assert any(d["database"] == "raw_parquets" for d in dbs.json()["databases"])

    tr = client.post("/transform", json={"database": "raw_parquets", "table_name": "orders.parquet", "output_name": "clean_orders"})
    assert tr.status_code == 200
    body = tr.json()
    assert body["database"] == "transformed_data"
    assert body["rows"] == 4

    an = client.post("/analytics/summary", json={"database": "transformed_data", "table_name": body["output_file"]})
    assert an.status_code == 200
    assert an.json()["target_col"] == "sales"
    assert len(an.json()["dashboard"]["charts"]) >= 3

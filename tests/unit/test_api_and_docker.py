"""Tests for FastAPI backend endpoints, local launcher, and runtime config."""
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
import start_edeth


def test_local_launcher_requirements_and_airflow_compose(tmp_path: Path):
    req_path = ROOT_DIR / "requirements.txt"
    raw = req_path.read_bytes()
    assert raw and not raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf"))
    assert "PySide6" in raw.decode("utf-8")

    # Verify start_edeth prepares runtime dirs and seeds core/.env from .env.example
    (tmp_path / "core").mkdir(parents=True)
    (tmp_path / "core" / ".env.example").write_text("LLM_API_KEY=\n", encoding="utf-8")
    start_edeth.prepare_runtime_env(tmp_path)
    assert (tmp_path / "core" / ".env").is_file()
    assert (tmp_path / "engines" / "transformer" / "extractors" / "raw_parquets").is_dir()
    assert (tmp_path / "user" / "deliverables" / "reports").is_dir()

    # Optional Airflow compose remains valid YAML
    af_compose = ROOT_DIR / "engines" / "pipeline" / "ariflow_services" / "docker-compose.yaml"
    compose = yaml.safe_load(af_compose.read_text(encoding="utf-8"))
    services = compose.get("services") or {}
    for svc in ("postgres", "airflow-init", "airflow-webserver", "airflow-scheduler"):
        assert svc in services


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

"""EDETH FastAPI Backend Service
=============================
Lightweight REST API for health checks, lakehouse database inspection,
tabular transformation, and AI analytics summaries.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.analytics.analyzer import load_analysis_frame
from engines.analytics.dashboard_planner import plan_and_build_dashboard
from engines.pipeline.airflow_client import AirflowClient
from engines.transformer.extractors.main import (
    TRANSFORMED_DATABASE,
    get_extractors_root,
    list_database_folders,
    sanitize_db_name,
)
from engines.transformer.trans_pipeline import TransformConfig, run_pipeline

app = FastAPI(title="EDETH Platform API", version="1.0.0")


class TransformRequest(BaseModel):
    database: str = "raw_parquets"
    table_name: str
    output_name: str | None = None
    outlier_method: str = "iqr"
    outlier_action: str = "clip"


class AnalyticsRequest(BaseModel):
    database: str = "raw_parquets"
    table_name: str
    target_col: str | None = None
    horizon: int = 6
    use_llm: bool = False


def _resolve_table_path(database: str, table_name: str) -> Path:
    base = get_extractors_root()
    db_dir = (base / sanitize_db_name(database)).resolve()
    target = (db_dir / Path(table_name).name).resolve()
    if db_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Table '{database}/{table_name}' not found.")
    return target


@app.get("/health")
def health() -> dict[str, Any]:
    af_ok, af_msg = AirflowClient().health()
    return {
        "status": "ok",
        "databases": list_database_folders(),
        "airflow": {"ok": af_ok, "message": af_msg},
    }


@app.get("/databases")
def list_databases() -> dict[str, list[dict[str, Any]]]:
    root = get_extractors_root()
    catalog: list[dict[str, Any]] = []
    for db in list_database_folders(root):
        db_dir = root / db
        tables = sorted(db_dir.glob("*.parquet"), key=lambda p: p.stat().st_mtime, reverse=True)
        catalog.append({
            "database": db,
            "tables": [{"name": t.name, "size_bytes": t.stat().st_size} for t in tables],
        })
    return {"databases": catalog}


@app.post("/transform")
def run_transform(req: TransformRequest) -> dict[str, Any]:
    src_path = _resolve_table_path(req.database, req.table_name)
    out_dir = get_extractors_root() / TRANSFORMED_DATABASE
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = sanitize_db_name((req.output_name or f"{src_path.stem}_transformed").removesuffix(".parquet"))
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"{stem}_{ts}.parquet"

    cfg = TransformConfig(outlier_method=req.outlier_method, outlier_action=req.outlier_action)
    cleaned = run_pipeline(src_path, output_path=out_path, extract_path=None, config=cfg).collect()
    return {
        "database": TRANSFORMED_DATABASE,
        "output_file": out_path.name,
        "rows": cleaned.height,
        "columns": cleaned.width,
        "schema": {k: str(v) for k, v in cleaned.schema.items()},
    }


@app.post("/analytics/summary")
def run_analytics(req: AnalyticsRequest) -> dict[str, Any]:
    src_path = _resolve_table_path(req.database, req.table_name)
    df, exact_stats = load_analysis_frame(src_path, target_col=req.target_col)
    res = plan_and_build_dashboard(
        df,
        dataset_name=src_path.stem,
        file_path=src_path,
        target_col=req.target_col,
        horizon=req.horizon,
        exact_stats=exact_stats,
        use_llm=req.use_llm,
    )
    return {
        "dataset": res["dataset_name"],
        "target_col": res["target_col"],
        "overview": res["summary"]["overview"],
        "business_problems": res["business_problems"],
        "predictive": {
            "trend_label": res["predictive"]["trend_label"],
            "growth_pct": res["predictive"]["growth_pct"],
            "r2": res["predictive"]["r2"],
            "forecast": res["predictive"]["forecast"],
        },
        "dashboard": res["dashboard"],
    }

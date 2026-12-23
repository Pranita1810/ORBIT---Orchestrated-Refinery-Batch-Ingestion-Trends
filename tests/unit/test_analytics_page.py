"""Tests for the static Analytical Dashboard (AnalyticsPage)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import polars as pl

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from frontend.pages.analytics import AnalyticsPage, build_static_dashboard


def test_dashboard_uses_line_chart_when_date_exists(tmp_path: Path):
    pq = tmp_path / "with_date.parquet"
    pl.DataFrame({
        "order_id": [1, 2, 3, 4],
        "order_date": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"],
        "category": ["Tech", "Home", "Tech", "Food"],
        "revenue": [100.0, 200.0, 150.0, 50.0],
    }).with_columns(pl.col("order_date").str.to_date("%Y-%m-%d")).write_parquet(pq)

    d = build_static_dashboard(pq)
    assert d["date_col"] == "order_date"
    assert d["metric_col"] == "revenue"
    assert d["primary_chart"]["kind"] == "line"
    assert len(d["primary_chart"]["values"]) == 4
    assert len(d["numeric_metrics"]) == 1
    assert d["numeric_metrics"][0][0] == "revenue"


def test_dashboard_falls_back_to_bar_when_no_date(tmp_path: Path):
    pq = tmp_path / "no_date.parquet"
    pl.DataFrame({
        "id": [1, 2, 3, 4],
        "region": ["North", "South", "North", "East"],
        "amount": [10.0, 20.0, 30.0, 40.0],
    }).write_parquet(pq)

    d = build_static_dashboard(pq)
    assert d["date_col"] is None
    assert d["primary_chart"]["kind"] == "bar"
    assert d["primary_chart"]["labels"][0] in {"North", "East"}


def test_analytics_page_loads_offscreen_fast(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    db_dir = tmp_path / "raw_parquets"
    db_dir.mkdir()
    pl.DataFrame({
        "order_id": list(range(100)),
        "order_date": [f"2026-01-{(i % 20) + 1:02d}" for i in range(100)],
        "category": ["A", "B", "C", "D"] * 25,
        "sales": [float(i * 2.5) for i in range(100)],
    }).with_columns(pl.col("order_date").str.to_date("%Y-%m-%d")).write_parquet(db_dir / "t.parquet")

    app = QApplication.instance() or QApplication([])
    pg = AnalyticsPage(extractors_dir=tmp_path)
    pg.load_dashboard()

    deadline = time.monotonic() + 5.0
    while pg._worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert pg.last_dashboard is not None
    assert pg.last_dashboard["primary_chart"]["kind"] == "line"
    assert pg.metrics_model.rowCount() == 1
    pg._cancel_workers()
    pg.close()

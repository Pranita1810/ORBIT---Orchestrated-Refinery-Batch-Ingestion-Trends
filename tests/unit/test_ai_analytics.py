"""Tests for orbit AI Analytics (Summary, Root Cause, Predictive, Default Template, HTML Report & UI)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import polars as pl

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.analytics.analyzer import run_full_analysis
from engines.analytics.report_builder import build_cool_html_report
from services.AI_.llm.client import enhance_with_llm


def _sample_df() -> pl.DataFrame:
    return pl.read_csv(ROOT_DIR / "user" / "inputs" / "raw" / "sample_sales.csv")


def test_run_full_analysis_summary_root_cause_predictive():
    df = _sample_df()
    res = run_full_analysis(df, dataset_name="sample_sales")

    assert res["target_col"] == "revenue"
    assert res["summary"]["overview"]["total_rows"] == 10
    assert len(res["root_cause"]["numeric_drivers"]) >= 1
    assert len(res["root_cause"]["segment_drivers"]) >= 1
    assert len(res["predictive"]["history"]) >= 4
    assert len(res["predictive"]["forecast"]) == 6
    assert res["ai_narrative"]["used_llm"] is False
    assert "Default Template" in res["ai_narrative"]["mode"]
    assert len(res["ai_narrative"]["recommendations"]) >= 1


def test_enhance_with_llm_default_and_mocked_key():
    df = _sample_df()
    base = run_full_analysis(df, dataset_name="sample_sales")

    # 1. No API key -> Default Template
    no_key = enhance_with_llm(dict(base), api_key="", use_llm=True)
    assert no_key["ai_narrative"]["used_llm"] is False
    assert "Default Template" in no_key["ai_narrative"]["mode"]

    # 2. Valid mocked API response -> LLM Enhanced
    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "executive_summary": "AI Executive Summary",
                            "root_cause_narrative": "AI Root Cause",
                            "predictive_narrative": "AI Forecast",
                            "recommendations": [{"priority": "HIGH", "title": "Scale Electronics", "detail": "Top lift"}],
                        })
                    }
                }]
            }

    with patch("services.AI_.llm.client.requests.post", return_value=_FakeResp()):
        with_key = enhance_with_llm(dict(base), api_key="sk-test", model="gpt-4o-mini")
    assert with_key["ai_narrative"]["used_llm"] is True
    assert with_key["ai_narrative"]["executive_summary"] == "AI Executive Summary"

    # 3. Network failure -> Graceful fallback to Default Template
    with patch("services.AI_.llm.client.requests.post", side_effect=RuntimeError("offline")):
        fb = enhance_with_llm(dict(base), api_key="sk-test", model="gpt-4o-mini")
    assert fb["ai_narrative"]["used_llm"] is False
    assert "fallback" in fb["ai_narrative"]["mode"].lower()


def test_build_cool_html_report_writes_self_contained_html(tmp_path: Path):
    res = run_full_analysis(_sample_df(), dataset_name="sample_sales")
    out_file = tmp_path / "sample_sales_ai_report.html"
    html = build_cool_html_report(res, output_path=out_file)

    assert out_file.exists()
    assert "<!DOCTYPE html>" in html
    assert "<svg" in html
    assert "Root Cause Analysis" in html
    assert "Predictive Forecast" in html
    assert "Summary Analysis" in html


def test_ai_analytics_page_offscreen(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.ai_analytics import AIAnalyticsPage

    app = QApplication.instance() or QApplication([])
    db_dir = tmp_path / "raw_parquets"
    db_dir.mkdir()
    pq_path = db_dir / "sales.parquet"
    _sample_df().write_parquet(pq_path)

    pg = AIAnalyticsPage(extractors_dir=tmp_path)
    pg.in_api_key.setText("")  # Ensure Action Summary stays unavailable until API key
    pg.btn_run.click()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        app.processEvents()
        if pg.last_analysis is not None and pg._worker is None:
            break
        time.sleep(0.02)

    assert pg.last_analysis is not None
    assert pg.btn_download_html.isEnabled()
    assert "<svg" in pg.last_html
    assert pg.stack.count() == 2
    assert len(pg._dashboard_cards) >= 4
    types = {c.spec.chart_type for c in pg._dashboard_cards}
    assert {"pie", "bar", "line"}.issubset(types)
    assert pg.last_analysis["ai_action_summary"]["available"] is False
    assert "UNAVAILABLE" in pg.lbl_action_badge.text()

    pg._cancel_workers()
    pg.close()

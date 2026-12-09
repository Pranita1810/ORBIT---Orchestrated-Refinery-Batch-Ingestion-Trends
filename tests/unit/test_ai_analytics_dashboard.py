"""Tests for reusable chart templates, AI dashboard planner, HTML report, and AIAnalyticsPage UI."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import polars as pl

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.analytics.dashboard_planner import plan_and_build_dashboard
from engines.analytics.report_builder import build_cool_html_report


def _sample_df() -> pl.DataFrame:
    return pl.DataFrame({
        "order_date": [f"2026-01-{i:02d}" for i in range(1, 13)],
        "region": ["North", "South", "East", "West"] * 3,
        "segment": ["Enterprise", "SMB", "Enterprise", "Consumer"] * 3,
        "units": [10, 15, 12, 8, 18, 22, 16, 14, 24, 28, 21, 19],
        "revenue": [100.0, 145.0, 125.0, 82.0, 185.0, 220.0, 160.0, 142.0, 245.0, 290.0, 210.0, 195.0],
    }).with_columns(pl.col("order_date").str.to_date("%Y-%m-%d"))


def test_offline_ai_dashboard_planner_selects_multiple_chart_templates():
    df = _sample_df()
    analysis = plan_and_build_dashboard(df, dataset_name="sales", use_llm=False)

    plan = analysis["dashboard_plan"]
    assert plan.used_llm is False
    assert len(plan.charts) >= 4
    types = {c.chart_type for c in plan.charts}
    assert "line" in types
    assert "bar" in types
    assert "scatter" in types
    assert all(c.reason for c in plan.charts)
    assert plan.strategy_summary
    assert plan.output_recommendation


def test_llm_dashboard_planner_materializes_llm_blueprint():
    df = _sample_df()
    fake_blueprint = {
        "_model": "gpt-4o-mini",
        "strategy_summary": "Focus on revenue growth over time and unit drivers.",
        "output_recommendation": "Deliver executive dashboard plus HTML5 summary.",
        "charts": [
            {
                "chart_type": "line",
                "title": "Daily Revenue Trajectory",
                "subtitle": "Time series + forecast",
                "x_col": "order_date",
                "y_col": "revenue",
                "agg": "mean",
                "reason": "Tracks revenue momentum across dates.",
            },
            {
                "chart_type": "donut",
                "title": "Regional Revenue Mix",
                "subtitle": "Share by region",
                "x_col": "region",
                "y_col": "revenue",
                "agg": "sum",
                "reason": "4 regions fit a donut composition view cleanly.",
            },
        ],
    }

    with (
        patch("engines.analytics.dashboard_planner.enhance_with_llm", side_effect=lambda a, **kw: a),
        patch("engines.analytics.dashboard_planner.plan_dashboard_with_llm", return_value=fake_blueprint),
    ):
        analysis = plan_and_build_dashboard(df, dataset_name="sales", user_goal="Revenue mix", use_llm=True)

    plan = analysis["dashboard_plan"]
    assert plan.used_llm is True
    assert "gpt-4o-mini" in plan.mode
    assert [c.chart_type for c in plan.charts] == ["line", "donut"]
    assert plan.charts[0].title == "Daily Revenue Trajectory"


def test_html_report_renders_ai_planned_charts(tmp_path: Path):
    df = _sample_df()
    analysis = plan_and_build_dashboard(df, dataset_name="sales", use_llm=False)
    out_html = tmp_path / "dashboard.html"
    html = build_cool_html_report(analysis, output_path=out_html)

    assert out_html.exists()
    assert "AI-Built Analytics Dashboard" in html
    assert "<svg" in html
    assert "AI Choice:" in html


def test_business_problems_and_api_gated_action_summary():
    from services.AI_.llm.client import generate_action_summary_with_llm

    skewed = pl.DataFrame({
        "order_date": [f"2026-01-{i:02d}" for i in range(1, 9)],
        "region": ["North", "North", "North", "North", "North", "North", "South", "East"],
        "discount": [0.0, 0.05, 0.05, 0.1, 0.15, 0.2, 0.45, 0.5],
        "revenue": [500.0, 480.0, 460.0, 420.0, 390.0, 350.0, 80.0, 60.0],
    }).with_columns(pl.col("order_date").str.to_date("%Y-%m-%d"))

    analysis = plan_and_build_dashboard(skewed, dataset_name="skewed_sales", use_llm=False)
    categories = {p["category"] for p in analysis["business_problems"]}
    assert "Concentration Risk" in categories or "Segment Underperformance" in categories

    # Without API key: strictly unavailable
    gated = generate_action_summary_with_llm(analysis, api_key="")
    assert gated["available"] is False
    assert gated["actions"] == []

    # With mocked API key: returns business logic, solutions, and actions
    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            import json
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "executive_summary": "North drives majority of revenue while heavy discounting erodes South/East.",
                            "business_logic": "Higher discount tiers correlate with steep revenue decline.",
                            "diagnostic_narrative": "Over-concentration in North and discount drag in South/East.",
                            "predictive_narrative": "Downward slope unless discount policy is tightened.",
                            "solutions": [{"problem": "Discount erosion", "solution": "Cap discount at 15%", "expected_impact": "+18% margin"}],
                            "actions": [{"priority": "HIGH", "title": "Enforce discount cap", "owner": "RevOps", "detail": "Limit >20% promos"}],
                        })
                    }
                }]
            }

    with patch("services.AI_.llm.client.requests.post", return_value=_FakeResp()):
        unlocked = generate_action_summary_with_llm(analysis, api_key="sk-test", model="gpt-4o-mini")
    assert unlocked["available"] is True
    assert "discount" in unlocked["business_logic"].lower()
    assert len(unlocked["solutions"]) == 1
    assert len(unlocked["actions"]) == 1


def test_ai_analytics_page_3_parts_filters_and_api_unlock(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.ai_analytics import AIAnalyticsPage

    db_dir = tmp_path / "transformed_data"
    db_dir.mkdir(parents=True)
    pq_path = db_dir / "sales_clean.parquet"
    _sample_df().write_parquet(pq_path)

    app = QApplication.instance() or QApplication([])
    page = AIAnalyticsPage(extractors_dir=tmp_path)
    page.refresh_databases(select_db="transformed_data")
    assert page.selected_parquet_path == pq_path

    # Apply a category filter (region = North) and run without API key
    idx_col = page.combo_filter_col.findData("region")
    assert idx_col >= 0
    page.combo_filter_col.setCurrentIndex(idx_col)
    idx_val = page.combo_filter_val.findData("North")
    assert idx_val >= 0
    page.combo_filter_val.setCurrentIndex(idx_val)
    page.in_api_key.setText("")

    page._on_run_analytics()
    deadline = time.monotonic() + 10.0
    while page._worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()

    assert page.last_analysis is not None
    assert page.last_analysis["summary"]["overview"]["total_rows"] == 3
    assert page.last_analysis["ai_action_summary"]["available"] is False
    assert "UNAVAILABLE" in page.lbl_action_badge.text()
    assert page.stack.count() == 2
    assert len(page._dashboard_cards) >= 4

    for card in page._dashboard_cards:
        card.canvas.resize(400, 240)
        card.canvas.repaint()

    page._cancel_workers()
    page.close()


def test_unnamed_index_multivalue_pipe_and_234mb_parquet_if_present():
    from engines.analytics.analyzer import load_analysis_frame

    synthetic = pl.DataFrame({
        "": list(range(40)),
        "User_Id": [100 + i for i in range(40)],
        "Movie_Name": [f"Film A ({1990 + (i % 10)})" for i in range(40)],
        "Genre": ["Drama|Crime" if i % 2 == 0 else "Comedy|Horror" for i in range(40)],
        "Rating": [4.5 if i % 2 == 0 else 2.0 for i in range(40)],
    })
    res = plan_and_build_dashboard(synthetic, dataset_name="movies_syn", use_llm=False)
    assert res["target_col"] == "Rating"
    assert any(c.chart_type == "pie" for c in res["section_charts"]["executive"])
    assert any(d["dimension"] == "Genre" for d in res["root_cause"]["segment_drivers"])

    big_pq = ROOT_DIR / "engines" / "transformer" / "extractors" / "raw_parquets" / "raw_20261209_135215.parquet"
    if big_pq.exists():
        df, stats = load_analysis_frame(big_pq)
        big_res = plan_and_build_dashboard(df, dataset_name=big_pq.stem, file_path=big_pq, exact_stats=stats, use_llm=False)
        assert big_res["target_col"] == "Rating"
        assert big_res["summary"]["overview"]["total_rows"] == 25_000_095
        assert len(big_res["business_problems"]) >= 1
        assert len(big_res["section_charts"]["executive"]) == 3


def test_raw_string_parquet_populates_diagnostic_and_predictive_tabs(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.ai_analytics import AIAnalyticsPage

    db_dir = tmp_path / "raw_parquets"
    db_dir.mkdir(parents=True)
    pq = db_dir / "dirty_sales.parquet"
    pl.DataFrame({
        "Transaction ID": [f"TXN_{i}" for i in range(12)],
        "Item": ["Coffee", "Cake", "Salad", "Cookie"] * 3,
        "Quantity": ["2", "4", "ERROR", "1", "3", "2", "5", "2", "1", "4", "2", "3"],
        "Total Spent": ["4", "12", "ERROR", "1", "6", "4", "25", "10", "2", "12", "4", "6"],
        "Transaction Date": [f"{10 + i:02d}-05-2023" for i in range(12)],
    }).write_parquet(pq)

    app = QApplication.instance() or QApplication([])
    pg = AIAnalyticsPage(extractors_dir=tmp_path)
    pg.in_api_key.setText("")
    pg._on_run_analytics()

    deadline = time.monotonic() + 10.0
    while pg._worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()

    assert pg.last_analysis is not None
    assert pg.last_analysis["target_col"] == "Total Spent"
    assert pg.stack.count() == 2
    assert len(pg._dashboard_cards) >= 5
    types = {c.spec.chart_type for c in pg._dashboard_cards}
    assert {"pie", "bar", "line", "scatter", "histogram", "heatmap"}.issubset(types)

    pg._switch_section(1)
    app.processEvents()
    assert pg.stack.currentIndex() == 1

    pg._cancel_workers()
    pg.close()

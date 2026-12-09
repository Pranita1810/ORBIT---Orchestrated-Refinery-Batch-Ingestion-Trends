"""AI Dashboard Planner: chooses which charts to use where, builds them, and guides output."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

import polars as pl

from engines.analytics.analyzer import coerce_dataframe_for_analytics, is_multivalue_pipe_col, run_full_analysis
from engines.analytics.chart_templates import (
    SUPPORTED_CHART_TYPES,
    ChartSpec,
    DashboardPlan,
    build_bar_payload,
    build_heatmap_payload,
    build_histogram_payload,
    build_line_payload,
    build_scatter_payload,
)
from services.AI_.llm.client import enhance_with_llm, plan_dashboard_with_llm


def _schema_digest(df: pl.DataFrame, summary: dict[str, Any]) -> list[dict[str, Any]]:
    profiles = summary.get("column_profiles") or {}
    digest: list[dict[str, Any]] = []
    for col, dtype in df.schema.items():
        prof = profiles.get(col) or {}
        digest.append({
            "name": col,
            "dtype": str(dtype),
            "is_numeric": dtype.is_numeric(),
            "is_temporal": dtype in (pl.Date, pl.Datetime),
            "unique_count": int(prof.get("unique_count") or df.get_column(col).n_unique()),
            "null_pct": round(float(prof.get("null_percentage") or 0.0), 1),
        })
    return digest


def _materialize_chart(
    df: pl.DataFrame,
    analysis: dict[str, Any],
    raw_spec: dict[str, Any],
    idx: int,
) -> ChartSpec | None:
    """Turn a declarative chart choice into a populated ChartSpec ready for rendering."""
    ctype = str(raw_spec.get("chart_type", "")).lower().strip()
    if ctype not in SUPPORTED_CHART_TYPES:
        return None

    x_col = raw_spec.get("x_col")
    y_col = raw_spec.get("y_col") or analysis.get("target_col")
    agg = str(raw_spec.get("agg") or "mean").lower()
    title = str(raw_spec.get("title") or f"{ctype.title()} View")
    subtitle = str(raw_spec.get("subtitle") or "")
    reason = str(raw_spec.get("reason") or "")

    summary = analysis["summary"]
    pred = analysis["predictive"]

    if ctype == "line":
        payload = build_line_payload(pred, df=df, x_col=x_col, y_col=y_col)
        if len(payload.get("values") or []) < 2:
            return None
        return ChartSpec(
            chart_id=f"chart_{idx}",
            chart_type="line",
            title=title,
            subtitle=subtitle,
            reason=reason,
            x_label=str(x_col or pred.get("time_column") or "Sequence"),
            y_label=str(y_col or "Value"),
            data=payload,
        )

    if ctype in ("bar", "pie", "donut"):
        if not x_col or x_col not in df.columns:
            return None
        top_n = 6 if ctype in ("pie", "donut") else 8
        payload = build_bar_payload(df, x_col, y_col, agg=agg, top_n=top_n)
        if not payload.get("labels"):
            return None
        if ctype in ("pie", "donut") and any(v < 0 for v in payload["values"]):
            payload = build_bar_payload(df, x_col, None, agg="count", top_n=top_n)
            agg = "count"
        return ChartSpec(
            chart_id=f"chart_{idx}",
            chart_type=ctype,
            title=title,
            subtitle=subtitle,
            reason=reason,
            x_label=str(x_col),
            y_label="Count" if agg == "count" or not y_col else f"{agg.title()}({y_col})",
            data=payload,
        )

    if ctype == "scatter":
        if not x_col or not y_col or x_col not in df.columns or y_col not in df.columns or x_col == y_col:
            return None
        if not (df.schema[x_col].is_numeric() and df.schema[y_col].is_numeric()):
            return None
        payload = build_scatter_payload(df, x_col, y_col)
        if len(payload.get("points") or []) < 2:
            return None
        return ChartSpec(
            chart_id=f"chart_{idx}",
            chart_type="scatter",
            title=title,
            subtitle=subtitle,
            reason=reason,
            x_label=str(x_col),
            y_label=str(y_col),
            data=payload,
        )

    if ctype == "histogram":
        col = x_col if (x_col and x_col in df.columns and df.schema[x_col].is_numeric()) else analysis.get("target_col")
        if not col or col not in df.columns:
            return None
        payload = build_histogram_payload(df, col)
        if not payload.get("labels"):
            return None
        return ChartSpec(
            chart_id=f"chart_{idx}",
            chart_type="histogram",
            title=title,
            subtitle=subtitle,
            reason=reason,
            x_label=str(col),
            y_label="Frequency",
            data=payload,
        )

    if ctype == "heatmap":
        payload = build_heatmap_payload(
            summary.get("overview") or {},
            allowed_cols=set(summary.get("numeric_cols") or []),
        )
        if len(payload.get("columns") or []) < 2:
            return None
        return ChartSpec(
            chart_id=f"chart_{idx}",
            chart_type="heatmap",
            title=title,
            subtitle=subtitle,
            reason=reason,
            x_label="Features",
            y_label="Features",
            data=payload,
        )

    return None


def _heuristic_chart_specs(df: pl.DataFrame, analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """Smart deterministic chart selection rules based on schema, cardinality, and drivers."""
    specs: list[dict[str, Any]] = []
    target = analysis.get("target_col")
    summary = analysis["summary"]
    rc = analysis["root_cause"]
    pred = analysis["predictive"]

    numeric_cols = summary.get("numeric_cols") or []
    all_cats = summary.get("categorical_cols") or []
    cat_cols = sorted(
        [c for c in all_cats if df.get_column(c).n_unique() >= 2],
        key=lambda c: (0 if is_multivalue_pipe_col(df, c) or df.get_column(c).n_unique() <= 25 else 1, df.get_column(c).n_unique()),
    )

    # 1. Line chart for temporal or sequential forecast
    if len(pred.get("history") or []) >= 2 and target:
        time_col = pred.get("time_column")
        horizon_n = len(pred.get("forecast") or [])
        specs.append({
            "chart_type": "line",
            "title": f"{target} Trend & {horizon_n}-Step Forecast",
            "subtitle": f"{pred.get('trend_label')} · Growth {pred.get('growth_pct', 0):+.1f}% (R² = {pred.get('r2', 0):.2f})",
            "x_col": time_col,
            "y_col": target,
            "agg": "mean",
            "reason": (
                f"Detected temporal axis '{time_col}' — line chart shows trend & forecast band."
                if time_col
                else f"Sequential trend + confidence band plotted across '{target}'."
            ),
        })

    # 2. Pie chart for category composition share
    pie_candidates = [
        c for c in cat_cols
        if is_multivalue_pipe_col(df, c) or 2 <= df.get_column(c).n_unique() <= 15
    ]
    if not pie_candidates and cat_cols:
        pie_candidates = [cat_cols[0]]
    pie_col = pie_candidates[0] if pie_candidates else None
    if pie_col:
        specs.append({
            "chart_type": "pie",
            "title": f"Share by {pie_col}",
            "subtitle": f"Proportional breakdown across top {pie_col} segments",
            "x_col": pie_col,
            "y_col": target,
            "agg": "sum" if target else "count",
            "reason": f"Pie chart highlights relative share across primary '{pie_col}' groups.",
        })

    # 3. Bar graph chart for top categorical comparison
    seg_drivers = rc.get("segment_drivers") or []
    bar_cat = next((c for c in cat_cols if c != pie_col), None) or (
        seg_drivers[0]["dimension"] if seg_drivers else pie_col
    )
    if bar_cat:
        specs.append({
            "chart_type": "bar",
            "title": f"Top {bar_cat} ({'Avg ' + target if target else 'Count'})",
            "subtitle": f"Comparison across leading '{bar_cat}' segments",
            "x_col": bar_cat,
            "y_col": target,
            "agg": "mean" if target else "count",
            "reason": f"Bar graph compares magnitude side-by-side across '{bar_cat}'.",
        })

    # 4. Scatter plot for strongest numeric correlation pair
    num_drivers = rc.get("numeric_drivers") or []
    if num_drivers and target:
        top_drv = num_drivers[0]
        specs.append({
            "chart_type": "scatter",
            "title": f"{top_drv['feature']} vs {target}",
            "subtitle": f"Correlation r = {top_drv['correlation']:+.2f} ({top_drv['direction']})",
            "x_col": top_drv["feature"],
            "y_col": target,
            "reason": f"Strongest numeric relationship (|r|={abs(top_drv['correlation']):.2f}) — scatter reveals linear fit.",
        })
    elif len(numeric_cols) >= 2 and target:
        other = next((c for c in numeric_cols if c != target), None)
        if other:
            specs.append({
                "chart_type": "scatter",
                "title": f"{other} vs {target}",
                "subtitle": "Bivariate numeric relationship",
                "x_col": other,
                "y_col": target,
                "reason": "Paired numeric columns plotted to inspect correlation and clusters.",
            })

    # 5. Histogram for KPI distribution
    if target:
        specs.append({
            "chart_type": "histogram",
            "title": f"{target} Distribution",
            "subtitle": "Value spread, concentration, and tail behavior",
            "x_col": target,
            "y_col": None,
            "reason": f"Histogram exposes skew, concentration, and outlier tails in '{target}'.",
        })

    # 6. Correlation Heatmap when 2+ numeric columns exist
    if len(numeric_cols) >= 2:
        specs.append({
            "chart_type": "heatmap",
            "title": "Numeric Correlation Matrix",
            "subtitle": f"Pairwise relationships across {min(6, len(numeric_cols))} numeric columns",
            "x_col": None,
            "y_col": None,
            "reason": "Multiple numeric features present — heatmap summarizes cross-column dependencies.",
        })

    return specs[:6]


def plan_and_build_dashboard(
    df: pl.DataFrame,
    *,
    dataset_name: str = "dataset",
    file_path: Path | None = None,
    target_col: str | None = None,
    horizon: int = 6,
    exact_stats: dict[str, Any] | None = None,
    user_goal: str = "",
    use_llm: bool = True,
    progress_cb=None,
) -> dict[str, Any]:
    """Run full analytics + AI dashboard planner and populate reusable ChartSpecs."""
    df = coerce_dataframe_for_analytics(df)
    analysis = run_full_analysis(
        df,
        dataset_name=dataset_name,
        file_path=file_path,
        target_col=target_col,
        horizon=horizon,
        exact_stats=exact_stats,
        progress_cb=progress_cb,
    )
    if use_llm:
        analysis = enhance_with_llm(analysis, use_llm=True)

    if progress_cb:
        progress_cb(94, 100, "AI selecting charts & building dashboard layout")

    digest = _schema_digest(df, analysis["summary"])
    llm_blueprint = plan_dashboard_with_llm(
        digest,
        analysis,
        user_goal=user_goal,
        use_llm=use_llm,
    )

    charts: list[ChartSpec] = []
    if llm_blueprint:
        for i, raw in enumerate(llm_blueprint.get("charts") or []):
            spec = _materialize_chart(df, analysis, raw, i)
            if spec is not None:
                charts.append(spec)

    if charts:
        used_llm = True
        mode = f"AI Dashboard Planner ({llm_blueprint.get('_model', 'LLM')})"
        strategy = str(llm_blueprint.get("strategy_summary") or analysis["ai_narrative"]["executive_summary"])
        output_rec = str(
            llm_blueprint.get("output_recommendation")
            or "Interactive PySide6 dashboard grid + self-contained HTML5 executive report."
        )
    else:
        used_llm = False
        mode = "Smart AI Template Planner"
        for i, raw in enumerate(_heuristic_chart_specs(df, analysis)):
            spec = _materialize_chart(df, analysis, raw, i)
            if spec is not None:
                charts.append(spec)
        chart_names = ", ".join(c.chart_type for c in charts) or "summary cards"
        strategy = (
            f"Selected {len(charts)} tailored visualizations ({chart_names}) for '{dataset_name}' "
            f"based on column types, cardinalities, and top drivers of '{analysis.get('target_col') or 'records'}'."
        )
        output_rec = "Rendered as a live multi-chart dashboard and exportable as a standalone HTML5 report."

    plan = DashboardPlan(
        dataset_name=dataset_name,
        target_col=analysis.get("target_col"),
        mode=mode,
        used_llm=used_llm,
        strategy_summary=strategy,
        output_recommendation=output_rec,
        charts=charts,
    )
    analysis["dashboard"] = asdict(plan)
    analysis["dashboard_plan"] = plan
    analysis["section_charts"] = build_section_charts(df, analysis)
    return analysis


def build_section_charts(df: pl.DataFrame, analysis: dict[str, Any]) -> dict[str, list[ChartSpec]]:
    """Build dedicated Pie, Bar/Graph, and Line charts for Executive, Diagnostic, and Predictive tabs."""
    target = analysis.get("target_col")
    summary = analysis["summary"]
    rc = analysis["root_cause"]
    pred = analysis["predictive"]

    numeric_cols = summary.get("numeric_cols") or []
    all_cats = summary.get("categorical_cols") or []
    cat_cols = sorted(
        [c for c in all_cats if df.get_column(c).n_unique() >= 2],
        key=lambda c: (0 if is_multivalue_pipe_col(df, c) or df.get_column(c).n_unique() <= 25 else 1, df.get_column(c).n_unique()),
    )

    # ── 1. Executive Summary Charts (Pie + Bar Graph + Line Trend) ────────────
    exec_charts: list[ChartSpec] = []
    pie_cat = next(
        (c for c in cat_cols if is_multivalue_pipe_col(df, c) or df.get_column(c).n_unique() <= 15),
        cat_cols[0] if cat_cols else None,
    )
    if pie_cat:
        s = _materialize_chart(df, analysis, {
            "chart_type": "pie",
            "title": f"Share by {pie_cat}",
            "subtitle": f"Top categories in {pie_cat}",
            "x_col": pie_cat,
            "y_col": target,
            "agg": "count" if not target else "sum",
            "reason": "Pie chart shows proportional contribution across primary business segments.",
        }, 101)
        if s:
            exec_charts.append(s)

    bar_cat = next((c for c in cat_cols if c != pie_cat), pie_cat)
    if bar_cat:
        s = _materialize_chart(df, analysis, {
            "chart_type": "bar",
            "title": f"Top {bar_cat} ({'Avg ' + target if target else 'Volume'})",
            "subtitle": f"Most active {bar_cat} entries",
            "x_col": bar_cat,
            "y_col": target,
            "agg": "mean" if target else "count",
            "reason": "Bar graph compares performance magnitude across leading segments.",
        }, 102)
        if s:
            exec_charts.append(s)

    if len(pred.get("history") or []) >= 2 and target:
        s = _materialize_chart(df, analysis, {
            "chart_type": "line",
            "title": f"{target} Overall Trend",
            "subtitle": f"{pred.get('trend_label')} ({pred.get('time_column') or 'sequence'})",
            "x_col": None,
            "y_col": target,
            "reason": "Line chart tracks overall trajectory across time/ordered records.",
        }, 103)
        if s:
            exec_charts.append(s)

    if len(exec_charts) < 3 and target:
        s = _materialize_chart(df, analysis, {
            "chart_type": "histogram",
            "title": f"{target} Distribution",
            "subtitle": "Overall spread across records",
            "x_col": target,
            "reason": "Histogram highlights overall distribution and concentration of values.",
        }, 104)
        if s:
            exec_charts.append(s)

    # ── 2. Diagnostic Analysis Charts (Segment Lift Bar + Driver/Hist + Heatmap)
    diag_charts: list[ChartSpec] = []
    seg_drivers = rc.get("segment_drivers") or []
    if seg_drivers:
        diag_charts.append(ChartSpec(
            chart_id="diag_seg_lift",
            chart_type="bar",
            title="Segment Lift vs Business Baseline (%)",
            subtitle="Over-performing vs under-performing business segments",
            x_label="Segment",
            y_label="Lift %",
            reason="Highlights exact segments dragging down or lifting the target KPI.",
            data={
                "labels": [f"{s['dimension']}={s['segment']}" for s in seg_drivers[:7]],
                "values": [float(s["lift_pct"]) for s in seg_drivers[:7]],
            },
        ))

    num_drivers = rc.get("numeric_drivers") or []
    if num_drivers and target:
        top_drv = num_drivers[0]
        s = _materialize_chart(df, analysis, {
            "chart_type": "scatter",
            "title": f"Driver Impact: {top_drv['feature']} vs {target}",
            "subtitle": f"r = {top_drv['correlation']:+.2f} ({top_drv['direction']})",
            "x_col": top_drv["feature"],
            "y_col": target,
            "reason": "Scatter plot visualizes how the top numeric driver pushes or drags the KPI.",
        }, 202)
        if s:
            diag_charts.append(s)

    if len(numeric_cols) >= 2:
        s = _materialize_chart(df, analysis, {
            "chart_type": "heatmap",
            "title": "Cross-Driver Correlation Matrix",
            "subtitle": "Pairwise numeric driver dependencies",
            "reason": "Identifies compounding or inverse business driver pairs.",
        }, 203)
        if s:
            diag_charts.append(s)

    if len(diag_charts) < 2 and target:
        s = _materialize_chart(df, analysis, {
            "chart_type": "histogram",
            "title": f"{target} Risk & Tail Distribution",
            "subtitle": "Low-tier vs high-tier outcome spread",
            "x_col": target,
            "reason": "Shows low-tier concentration and skew behind business friction.",
        }, 204)
        if s:
            diag_charts.append(s)

    # ── 3. Predictive Analysis Charts (Forecast Line + Feature/Segment Leverage)
    pred_charts: list[ChartSpec] = []
    if len(pred.get("history") or []) >= 2 and target:
        pred_charts.append(ChartSpec(
            chart_id="pred_forecast_line",
            chart_type="line",
            title=f"{target} Predictive Forecast ({len(pred.get('forecast') or [])}-Step)",
            subtitle=f"{pred.get('trend_label')} · Growth {pred.get('growth_pct', 0):+.1f}% · R²={pred.get('r2', 0):.2f}",
            x_label=str(pred.get("time_column") or "Step"),
            y_label=str(target),
            reason="Historical series + linear projection with 95% confidence interval.",
            data=build_line_payload(pred),
        ))

    fi = pred.get("feature_importance") or []
    if fi:
        pred_charts.append(ChartSpec(
            chart_id="pred_feature_imp",
            chart_type="bar",
            title="Predictive Feature Importance (%)",
            subtitle="Standardized weights driving future KPI movement",
            x_label="Feature",
            y_label="Weight %",
            reason="Ranks which variables have the strongest predictive leverage.",
            data={
                "labels": [str(f["feature"]) for f in fi[:7]],
                "values": [float(f["weight_pct"]) for f in fi[:7]],
            },
        ))
    elif seg_drivers:
        pred_charts.append(ChartSpec(
            chart_id="pred_seg_leverage",
            chart_type="bar",
            title="Top Segment KPI Leverage",
            subtitle=f"Expected {target} across leading segments",
            x_label="Segment",
            y_label=f"Mean {target}",
            reason="When no secondary numeric predictors exist, segment averages indicate KPI leverage.",
            data={
                "labels": [str(s["segment"]) for s in seg_drivers[:7]],
                "values": [float(s["segment_mean"]) for s in seg_drivers[:7]],
            },
        ))

    return {
        "executive": exec_charts,
        "diagnostic": diag_charts,
        "predictive": pred_charts,
    }

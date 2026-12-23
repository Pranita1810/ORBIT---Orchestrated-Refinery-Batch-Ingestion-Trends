"""Reusable chart template specs and Polars data extractors for orbit dashboards."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

import numpy as np
import polars as pl

SUPPORTED_CHART_TYPES = ("line", "bar", "pie", "donut", "scatter", "histogram", "heatmap")


@dataclass
class ChartSpec:
    """Declarative chart template rendered by both PySide6 UI and HTML reports."""

    chart_id: str
    chart_type: str
    title: str
    subtitle: str = ""
    reason: str = ""
    x_label: str = ""
    y_label: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class DashboardPlan:
    """Complete AI-planned dashboard specification and output guidance."""

    dataset_name: str
    target_col: str | None
    mode: str
    used_llm: bool
    strategy_summary: str
    output_recommendation: str
    charts: list[ChartSpec] = field(default_factory=list)


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def build_bar_payload(
    df: pl.DataFrame,
    x_col: str,
    y_col: str | None = None,
    *,
    agg: str = "mean",
    top_n: int = 8,
) -> dict[str, Any]:
    """Aggregate a categorical column (expanding pipe-delimited tags) for bar/pie/donut templates."""
    if x_col not in df.columns:
        return {"labels": [], "values": []}

    from engines.analytics.analyzer import expand_categorical_frame

    sub = expand_categorical_frame(df, x_col, y_col if agg != "count" else None)
    if sub.is_empty():
        return {"labels": [], "values": []}

    if y_col and y_col in sub.columns and agg != "count":
        y_expr = pl.col(y_col).cast(pl.Float64)
        metric = y_expr.sum() if agg == "sum" else y_expr.mean()
        # Require sensible support on large tables so 1-row anomalies don't dominate mean bars
        min_rows = max(3, int(sub.height * 0.001)) if (agg == "mean" and sub.height >= 200) else 1
        grouped = (
            sub.group_by(pl.col(x_col).cast(pl.String).alias("label"))
            .agg([metric.alias("value"), pl.len().alias("_cnt")])
            .filter(pl.col("_cnt") >= min_rows)
            .sort("value" if agg == "sum" else "_cnt", descending=True)
            .head(top_n)
        )
    else:
        grouped = (
            sub.group_by(pl.col(x_col).cast(pl.String).alias("label"))
            .agg(pl.len().cast(pl.Float64).alias("value"))
            .sort("value", descending=True)
            .head(top_n)
        )

    labels, values = [], []
    for row in grouped.to_dicts():
        val = _clean_float(row["value"])
        if val is not None:
            labels.append(str(row["label"]))
            values.append(round(val, 2))
    return {"labels": labels, "values": values}


def build_histogram_payload(df: pl.DataFrame, col: str, *, bins: int = 10) -> dict[str, Any]:
    """Compute binned frequency counts for a numeric column."""
    if col not in df.columns:
        return {"labels": [], "values": []}
    arr = df.get_column(col).cast(pl.Float64).drop_nulls().to_numpy()
    arr = arr[np.isfinite(arr)]
    if len(arr) < 2:
        return {"labels": [], "values": []}

    lo, hi = float(np.min(arr)), float(np.max(arr))
    if hi <= lo:
        return {"labels": [f"{lo:,.1f}"], "values": [float(len(arr))]}

    counts, edges = np.histogram(arr, bins=min(bins, max(4, len(np.unique(arr)))))
    labels = [f"{edges[i]:,.1f}–{edges[i + 1]:,.1f}" for i in range(len(counts))]
    return {"labels": labels, "values": [float(c) for c in counts]}


def build_scatter_payload(
    df: pl.DataFrame,
    x_col: str,
    y_col: str,
    *,
    max_points: int = 250,
) -> dict[str, Any]:
    """Sample paired numeric coordinates and linear trendline."""
    if x_col not in df.columns or y_col not in df.columns:
        return {"points": [], "slope": None, "intercept": None}
    pair = df.select([
        pl.col(x_col).cast(pl.Float64).alias("x"),
        pl.col(y_col).cast(pl.Float64).alias("y"),
    ]).drop_nulls()
    if pair.height < 2:
        return {"points": [], "slope": None, "intercept": None}

    if pair.height > max_points:
        pair = pair.sample(n=max_points, seed=42)

    xs = pair["x"].to_numpy()
    ys = pair["y"].to_numpy()
    mask = np.isfinite(xs) & np.isfinite(ys)
    xs, ys = xs[mask], ys[mask]
    if len(xs) < 2:
        return {"points": [], "slope": None, "intercept": None}

    slope, intercept = (None, None)
    if np.std(xs) > 0:
        m, b = np.polyfit(xs, ys, 1)
        slope, intercept = _clean_float(m), _clean_float(b)

    points = [[round(float(x), 3), round(float(y), 3)] for x, y in zip(xs, ys)]
    return {"points": points, "slope": slope, "intercept": intercept}


def build_line_payload(
    predictive: dict[str, Any],
    *,
    df: pl.DataFrame | None = None,
    x_col: str | None = None,
    y_col: str | None = None,
) -> dict[str, Any]:
    """Build line+forecast payload from predictive result or explicit date/numeric columns."""
    if df is not None and x_col and y_col and x_col in df.columns and y_col in df.columns:
        dt_type = df.schema[x_col]
        if dt_type in (pl.Date, pl.Datetime):
            ts = (
                df.select([pl.col(x_col).cast(pl.Date).alias("_x"), pl.col(y_col).cast(pl.Float64).alias("_y")])
                .drop_nulls()
                .group_by("_x")
                .agg(pl.col("_y").mean())
                .sort("_x")
                .head(40)
            )
            if ts.height >= 2:
                return {
                    "labels": [str(r["_x"]) for r in ts.to_dicts()],
                    "values": [round(float(r["_y"]), 2) for r in ts.to_dicts()],
                    "forecast_labels": [],
                    "forecast_values": [],
                    "lower": [],
                    "upper": [],
                }

    hist = predictive.get("history") or []
    fc = predictive.get("forecast") or []
    return {
        "labels": [str(p["label"]) for p in hist],
        "values": [float(p["value"]) for p in hist],
        "forecast_labels": [str(p["label"]) for p in fc],
        "forecast_values": [float(p["value"]) for p in fc],
        "lower": [float(p.get("lower", p["value"])) for p in fc],
        "upper": [float(p.get("upper", p["value"])) for p in fc],
    }


def build_heatmap_payload(
    overview: dict[str, Any],
    max_cols: int = 6,
    allowed_cols: set[str] | None = None,
) -> dict[str, Any]:
    """Build correlation matrix payload from profiler overview."""
    relations = overview.get("column_relations") or {}
    cols = [
        c for c in relations.keys()
        if c.strip() and not c.lower().endswith("_id") and c.lower() != "id"
        and (allowed_cols is None or c in allowed_cols)
    ][:max_cols]
    matrix = [[_clean_float((relations.get(r) or {}).get(c)) for c in cols] for r in cols]
    return {"columns": cols, "matrix": matrix}

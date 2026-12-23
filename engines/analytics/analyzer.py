"""orbit Analytics Engine — Summary, Root Cause, Predictive & Default AI Templates.

Computes descriptive summaries, diagnostic root-cause drivers, linear trend
forecasts with feature importance, and a deterministic executive narrative
template (requiring zero external LLM API keys).
"""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from engines.transformer.format.formatter import clean_strings, infer_and_cast_types
from engines.transformer.profiling.profiling_main import DataProfiler


def coerce_dataframe_for_analytics(df: pl.DataFrame) -> pl.DataFrame:
    """Safely parse numeric/date string columns on raw uncleaned tables without mutating disk."""
    if df.height == 0 or df.width == 0:
        return df
    str_cols = [c for c, dt in df.schema.items() if dt == pl.String]
    if not str_cols:
        return df

    # Treat raw error/unknown tokens as null on candidate numeric/date columns during inference
    raw_bad = ["", "null", "none", "nan", "na", "n/a", "#n/a", "nil", "-", "--", "?", "missing", "undefined", "error", "unknown"]
    lf = clean_strings(df.lazy())
    lf = lf.with_columns([
        pl.when(pl.col(c).str.to_lowercase().is_in(raw_bad))
        .then(pl.lit(None, dtype=pl.String))
        .otherwise(pl.col(c))
        .alias(c)
        for c in str_cols
    ])
    # Preserve original string labels like "UNKNOWN" for true categoricals if they don't infer as numeric/date
    coerced = infer_and_cast_types(lf, threshold=0.70).collect()
    restore_exprs = [
        pl.Series(c, df.get_column(c))
        for c in str_cols
        if coerced.schema.get(c) == pl.String
    ]
    return coerced.with_columns(restore_exprs) if restore_exprs else coerced


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def _is_id_or_index_col(df: pl.DataFrame, col: str) -> bool:
    """Return True for unnamed index columns, ID columns, or strictly sequential integer indices."""
    norm = col.strip().lower()
    if not norm or norm.startswith("unnamed") or norm in {"id", "index", "idx", "row_id", "row_num", "seq"}:
        return True
    if norm.endswith("_id") or norm.endswith("id") and norm != "valid":
        if df.schema.get(col) and df.schema[col].is_integer():
            return True
    dtype = df.schema.get(col)
    if dtype and dtype.is_integer() and df.height >= 10:
        s = df.get_column(col).drop_nulls().head(200)
        if len(s) >= 10 and bool((s.diff().drop_nulls() == 1).all()):
            return True
    return False


def is_multivalue_pipe_col(df: pl.DataFrame, col: str) -> bool:
    """Detect pipe-delimited multi-tag columns (e.g. 'Comedy|Drama|Thriller')."""
    if df.schema.get(col) != pl.String or df.height == 0:
        return False
    sample = df.get_column(col).drop_nulls().head(300)
    if sample.is_empty():
        return False
    hits = int(sample.str.contains(r"\|").sum())
    return (hits / len(sample)) >= 0.15


def expand_categorical_frame(df: pl.DataFrame, col: str, target_col: str | None = None) -> pl.DataFrame:
    """Return a clean (col[, target_col]) DataFrame, exploding pipe-delimited tags if applicable."""
    cols = [col, target_col] if (target_col and target_col in df.columns) else [col]
    sub = df.select(cols).filter(pl.col(col).is_not_null())
    if target_col and target_col in sub.columns:
        sub = sub.filter(pl.col(target_col).is_not_null())
    if is_multivalue_pipe_col(df, col):
        sub = (
            sub.with_columns(pl.col(col).str.split("|"))
            .explode(col)
            .with_columns(pl.col(col).str.strip_chars())
            .filter((pl.col(col) != "") & (~pl.col(col).str.to_lowercase().str.starts_with("(no ")))
        )
    return sub


def load_analysis_frame(
    source: Path | str | pl.LazyFrame | pl.DataFrame,
    *,
    filter_col: str | None = None,
    filter_val: Any = None,
    target_col: str | None = None,
    max_rows: int = 150_000,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Load any dataset (including 200MB+ Parquets) quickly via lazy filtering & uniform stride sampling."""
    if isinstance(source, pl.DataFrame):
        lf = source.lazy()
    elif isinstance(source, pl.LazyFrame):
        lf = source
    else:
        lf = pl.scan_parquet(Path(source))

    schema = lf.collect_schema()
    if filter_col and filter_val is not None and filter_col in schema:
        lf = lf.filter(pl.col(filter_col).cast(pl.String) == str(filter_val))

    total_rows = int(lf.select(pl.len()).collect()[0, 0])
    if total_rows > max_rows:
        step = max(1, total_rows // max_rows)
        sample_df = lf.gather_every(step).head(max_rows).collect()
    else:
        sample_df = lf.collect()

    sample_df = coerce_dataframe_for_analytics(sample_df)
    resolved_target = _pick_target_column(sample_df, target_col)
    exact_stats: dict[str, Any] = {"exact_rows": total_rows}
    if resolved_target and resolved_target in schema and schema[resolved_target].is_numeric() and total_rows > 0:
        agg = lf.select([
            pl.col(resolved_target).cast(pl.Float64).sum().alias("_sum"),
            pl.col(resolved_target).cast(pl.Float64).mean().alias("_mean"),
        ]).collect()
        exact_stats["exact_target_sum"] = _safe_float(agg["_sum"][0])
        exact_stats["exact_target_mean"] = _safe_float(agg["_mean"][0])
    return sample_df, exact_stats


def _pick_target_column(df: pl.DataFrame, requested: str | None = None) -> str | None:
    numeric_cols = [c for c, dt in df.schema.items() if dt.is_numeric()]
    if not numeric_cols:
        return None
    if requested and requested in numeric_cols:
        return requested

    candidates = [c for c in numeric_cols if not _is_id_or_index_col(df, c)] or numeric_cols
    preferred = ("revenue", "sales", "profit", "amount", "rating", "score", "total", "price", "value", "units", "qty")
    for kw in preferred:
        for col in candidates:
            if kw in col.lower():
                return col

    for col in candidates:
        std = _safe_float(df.get_column(col).std())
        if std and std > 0:
            return col
    return candidates[0]


def _detect_date_column(df: pl.DataFrame) -> str | None:
    for col, dt in df.schema.items():
        if dt in (pl.Date, pl.Datetime):
            return col
    for col, dt in df.schema.items():
        if dt == pl.String and any(k in col.lower() for k in ("date", "time", "day", "month", "created")):
            sample = df.get_column(col).drop_nulls().head(20)
            if sample.is_empty():
                continue
            parsed = sample.str.to_date(strict=False)
            if parsed.null_count() < len(sample) * 0.5:
                return col
    return None


def _detect_embedded_year_series(df: pl.DataFrame, target_col: str) -> tuple[str | None, list[dict[str, Any]]]:
    """Fallback temporal extraction from titles/strings containing '(YYYY)' when no Date col exists."""
    max_yr = datetime.now().year + 1
    for col, dt in df.schema.items():
        if dt != pl.String:
            continue
        sample = df.get_column(col).drop_nulls().head(200)
        if sample.is_empty():
            continue
        if int(sample.str.contains(r"\(\d{4}\)").sum()) < len(sample) * 0.25:
            continue
        ts_df = (
            df.select([
                pl.col(col).str.extract(r"\((\d{4})\)", 1).cast(pl.Int32, strict=False).alias("_yr"),
                pl.col(target_col).cast(pl.Float64).alias("_val"),
            ])
            .drop_nulls()
            .filter((pl.col("_yr") >= 1950) & (pl.col("_yr") <= max_yr))
            .group_by("_yr")
            .agg([pl.len().alias("_cnt"), pl.col("_val").mean().alias("_val")])
            .filter(pl.col("_cnt") >= (5 if df.height >= 200 else 1))
            .sort("_yr")
        )
        if ts_df.height >= 5:
            if ts_df.height > 40:
                ts_df = ts_df.tail(40)
            hist = [{"label": str(r["_yr"]), "value": round(float(r["_val"]), 2)} for r in ts_df.to_dicts()]
            return f"{col} (Year)", hist
    return None, []


def _compute_summary(
    df: pl.DataFrame,
    target_col: str | None,
    file_path: Path | None,
    exact_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profiler = DataProfiler(df, file_path=file_path)
    overview = profiler.overview()
    exact_stats = exact_stats or {}
    if exact_stats.get("exact_rows"):
        overview["sampled_rows"] = overview["total_rows"]
        overview["total_rows"] = int(exact_stats["exact_rows"])
    col_profiles = profiler.column_profile(top_n=5)
    issues = profiler.detect_issues()

    numeric_cols = [c for c, dt in df.schema.items() if dt.is_numeric() and not _is_id_or_index_col(df, c)]
    cat_cols = [c for c, dt in df.schema.items() if dt == pl.String]

    t_sum = exact_stats.get("exact_target_sum")
    if t_sum is None and target_col:
        t_sum = _safe_float(df.get_column(target_col).sum())
    t_mean = exact_stats.get("exact_target_mean")
    if t_mean is None and target_col:
        t_mean = _safe_float(df.get_column(target_col).mean())

    highlights: list[str] = [
        f"Dataset contains {overview['total_rows']:,} rows and {overview['total_columns']} columns "
        f"({len(numeric_cols)} measure, {len(cat_cols)} categorical).",
        f"Overall data quality score is {overview['data_quality']:.1f}% "
        f"with {overview['missing_percentage']:.2f}% missing cells and {overview['duplicated_rows']:,} duplicate rows.",
    ]
    if target_col and target_col in col_profiles:
        tp = col_profiles[target_col]
        highlights.append(
            f"Primary KPI '{target_col}': total = {t_sum:,.2f}, mean = {t_mean or 0:,.2f}, "
            f"range [{_safe_float(tp.get('min')) or 0:,.2f} .. {_safe_float(tp.get('max')) or 0:,.2f}]."
            if t_sum is not None else f"Primary KPI column: '{target_col}'."
        )
    if issues:
        top_iss = sorted(issues, key=lambda x: x.get("count", 0), reverse=True)[0]
        highlights.append(
            f"Top anomaly alert: '{top_iss['column']}' has {top_iss['count']:,} {top_iss['issue']} "
            f"(IQR bounds [{_safe_float(top_iss.get('lower_bound')) or 0:,.2f}, {_safe_float(top_iss.get('upper_bound')) or 0:,.2f}])."
        )

    top_categories: list[dict[str, Any]] = []
    for c in cat_cols[:4]:
        exp_df = expand_categorical_frame(df, c)
        top_g = exp_df.group_by(c).len().sort("len", descending=True).head(1)
        if not top_g.is_empty():
            top_val = top_g[c][0]
            cnt = int(top_g["len"][0])
            pct = (cnt / max(1, df.height)) * 100.0
            top_categories.append({"column": c, "top_value": str(top_val), "count": cnt, "share_pct": round(pct, 1)})

    return {
        "overview": overview,
        "target_col": target_col,
        "target_sum": t_sum,
        "target_mean": t_mean,
        "numeric_cols": numeric_cols,
        "categorical_cols": cat_cols,
        "column_profiles": col_profiles,
        "issues": issues,
        "top_categories": top_categories,
        "highlights": highlights,
    }


def _compute_root_cause(df: pl.DataFrame, target_col: str | None) -> dict[str, Any]:
    if not target_col or df.height < 3:
        # Purely categorical/text dataset fallback: diagnose category volume distribution
        cat_cols = [c for c, dt in df.schema.items() if dt == pl.String]
        segment_drivers: list[dict[str, Any]] = []
        findings: list[str] = []
        for col in cat_cols[:3]:
            exp_df = expand_categorical_frame(df, col)
            if exp_df.is_empty():
                continue
            grp = exp_df.group_by(col).len().sort("len", descending=True).head(10)
            avg_cnt = max(1.0, float(grp["len"].mean()))
            for row in grp.to_dicts():
                cnt = int(row["len"])
                lift = ((cnt - avg_cnt) / avg_cnt) * 100.0
                segment_drivers.append({
                    "dimension": col,
                    "segment": str(row[col]),
                    "rows": cnt,
                    "segment_mean": float(cnt),
                    "global_mean": round(avg_cnt, 2),
                    "lift_pct": round(lift, 1),
                    "direction": "High Volume" if lift >= 0 else "Low Volume",
                })
        if segment_drivers:
            top = segment_drivers[0]
            findings.append(f"Top volume segment: {top['dimension']} = '{top['segment']}' ({top['rows']:,} rows).")
        else:
            findings.append("No numeric KPI or categorical drivers available.")
        return {
            "target_col": target_col,
            "global_mean": 0.0,
            "numeric_drivers": [],
            "segment_drivers": segment_drivers[:10],
            "findings": findings,
        }

    # 1. Numeric correlation drivers (excluding ID & index columns)
    numeric_cols = [
        c for c, dt in df.schema.items()
        if dt.is_numeric() and c != target_col and not _is_id_or_index_col(df, c)
    ]
    numeric_drivers: list[dict[str, Any]] = []
    target_s = df.get_column(target_col).cast(pl.Float64)

    for col in numeric_cols:
        pair = df.select([target_s.alias("_y"), pl.col(col).cast(pl.Float64).alias("_x")]).drop_nulls()
        if pair.height < 3:
            continue
        x = pair.get_column("_x").to_numpy()
        y = pair.get_column("_y").to_numpy()
        if np.std(x) == 0 or np.std(y) == 0:
            continue
        r = _safe_float(np.corrcoef(x, y)[0, 1])
        if r is None:
            continue
        numeric_drivers.append({
            "feature": col,
            "kind": "Numeric Correlation",
            "correlation": round(r, 3),
            "impact_score": round(abs(r) * 100.0, 1),
            "direction": "Positive Driver" if r >= 0 else "Inverse Driver",
        })
    numeric_drivers.sort(key=lambda d: abs(d["correlation"]), reverse=True)

    # 2. Categorical segment lift drivers (handles multi-value '|' tags & top frequent groups)
    global_mean = _safe_float(target_s.mean()) or 0.0
    segment_drivers: list[dict[str, Any]] = []
    cat_cols = [c for c, dt in df.schema.items() if dt == pl.String]
    min_support = max(5, int(df.height * 0.002)) if df.height >= 100 else 1

    if global_mean != 0:
        for col in cat_cols:
            exp_df = expand_categorical_frame(df, col, target_col)
            if exp_df.is_empty():
                continue
            grp = (
                exp_df.group_by(col)
                .agg([
                    pl.len().alias("rows"),
                    pl.col(target_col).cast(pl.Float64).mean().alias("seg_mean"),
                    pl.col(target_col).cast(pl.Float64).sum().alias("seg_sum"),
                ])
                .filter(pl.col("rows") >= min_support)
                .sort("rows", descending=True)
                .head(50)
            )
            col_drivers: list[dict[str, Any]] = []
            for row in grp.to_dicts():
                seg_mean = _safe_float(row["seg_mean"])
                if seg_mean is None:
                    continue
                lift_pct = ((seg_mean - global_mean) / abs(global_mean)) * 100.0
                col_drivers.append({
                    "dimension": col,
                    "segment": str(row[col]),
                    "rows": int(row["rows"]),
                    "segment_mean": round(seg_mean, 2),
                    "global_mean": round(global_mean, 2),
                    "lift_pct": round(lift_pct, 1),
                    "direction": "Over-performing" if lift_pct >= 0 else "Under-performing",
                })
            pos_c = sorted((d for d in col_drivers if d["lift_pct"] >= 0), key=lambda d: d["lift_pct"], reverse=True)[:4]
            neg_c = sorted((d for d in col_drivers if d["lift_pct"] < 0), key=lambda d: d["lift_pct"])[:4]
            segment_drivers.extend(pos_c + neg_c)
    pos_all = sorted((d for d in segment_drivers if d["lift_pct"] >= 0), key=lambda d: d["lift_pct"], reverse=True)[:6]
    neg_all = sorted((d for d in segment_drivers if d["lift_pct"] < 0), key=lambda d: d["lift_pct"])[:6]
    segment_drivers = sorted(pos_all + neg_all, key=lambda d: abs(d["lift_pct"]), reverse=True)

    findings: list[str] = []
    if numeric_drivers:
        top_n = numeric_drivers[0]
        findings.append(
            f"Strongest numeric driver of '{target_col}' is '{top_n['feature']}' "
            f"(r = {top_n['correlation']:+.2f}, {top_n['direction']})."
        )
    if segment_drivers:
        pos = [s for s in segment_drivers if s["lift_pct"] > 0]
        neg = [s for s in segment_drivers if s["lift_pct"] < 0]
        if pos:
            p = pos[0]
            findings.append(
                f"Top positive segment: {p['dimension']} = '{p['segment']}' averages {p['segment_mean']:,.2f} "
                f"({p['lift_pct']:+.1f}% vs overall mean {p['global_mean']:,.2f})."
            )
        if neg:
            n = neg[0]
            findings.append(
                f"Biggest drag segment: {n['dimension']} = '{n['segment']}' averages {n['segment_mean']:,.2f} "
                f"({n['lift_pct']:+.1f}% vs overall mean {n['global_mean']:,.2f})."
            )
    if not findings:
        findings.append(f"No strong linear correlations or segment variance spikes detected for '{target_col}'.")

    return {
        "target_col": target_col,
        "global_mean": round(global_mean, 2),
        "numeric_drivers": numeric_drivers[:8],
        "segment_drivers": segment_drivers[:10],
        "findings": findings,
    }


def _compute_predictive(df: pl.DataFrame, target_col: str | None, horizon: int = 6) -> dict[str, Any]:
    if df.height < 4:
        return {
            "target_col": target_col,
            "time_column": None,
            "history": [],
            "forecast": [],
            "r2": 0.0,
            "slope": 0.0,
            "growth_pct": 0.0,
            "trend_label": "Insufficient Data",
            "feature_importance": [],
            "insights": ["Predictive forecasting requires at least 4 rows."],
        }

    if not target_col:
        # Volume-count predictive trend when no numeric KPI column exists
        date_col = _detect_date_column(df)
        history: list[dict[str, Any]] = []
        if date_col:
            dt_type = df.schema[date_col]
            d_expr = pl.col(date_col).cast(pl.Date) if dt_type in (pl.Date, pl.Datetime) else pl.col(date_col).str.to_date(strict=False)
            ts = df.select(d_expr.alias("_dt")).drop_nulls().group_by("_dt").len().sort("_dt").head(40)
            history = [{"label": str(r["_dt"]), "value": float(r["len"])} for r in ts.to_dicts()]
        if len(history) < 3:
            return {
                "target_col": "Record Volume",
                "time_column": date_col,
                "history": [],
                "forecast": [],
                "r2": 0.0,
                "slope": 0.0,
                "growth_pct": 0.0,
                "trend_label": "No Numeric KPI",
                "feature_importance": [],
                "insights": ["Select a numeric Target KPI column to fit predictive trend & forecast."],
            }
        target_col = "Record Volume"
        df = df.with_columns(pl.lit(1.0).alias("_vol_unit"))
        # Fall through using _vol_unit mean or direct history below
        y = np.array([h["value"] for h in history], dtype=float)
        x = np.arange(len(y), dtype=float)
        slope, intercept = np.polyfit(x, y, 1)
        y_hat = slope * x + intercept
        ss_res = float(np.sum((y - y_hat) ** 2))
        ss_tot = float(np.sum((y - np.mean(y)) ** 2))
        r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot)) if ss_tot > 0 else 0.0
        resid_std = float(np.std(y - y_hat)) if len(y) > 2 else 0.0
        forecast = [
            {
                "label": f"F+{k}",
                "value": round(float(slope * (len(y) - 1 + k) + intercept), 2),
                "lower": round(float(slope * (len(y) - 1 + k) + intercept) - 1.96 * resid_std, 2),
                "upper": round(float(slope * (len(y) - 1 + k) + intercept) + 1.96 * resid_std, 2),
            }
            for k in range(1, max(2, int(horizon)) + 1)
        ]
        base_ref = float(y_hat[-1]) if len(y_hat) else float(y[-1])
        growth_pct = ((forecast[-1]["value"] - base_ref) / abs(base_ref) * 100.0) if base_ref else 0.0
        return {
            "target_col": target_col,
            "time_column": date_col,
            "history": history,
            "forecast": forecast,
            "r2": round(r2, 3),
            "slope": round(float(slope), 3),
            "growth_pct": round(float(growth_pct), 1),
            "trend_label": "Upward Trend" if slope > 1e-6 else ("Downward Trend" if slope < -1e-6 else "Stable / Flat"),
            "feature_importance": [],
            "insights": [f"Daily volume forecast ({date_col}): {len(forecast)}-step projection."],
        }

    date_col = _detect_date_column(df)
    history: list[dict[str, Any]] = []

    if date_col:
        dt_type = df.schema[date_col]
        date_expr = (
            pl.col(date_col).cast(pl.Date)
            if dt_type in (pl.Date, pl.Datetime)
            else pl.col(date_col).str.to_date(strict=False)
        )
        ts_df = (
            df.select([date_expr.alias("_dt"), pl.col(target_col).cast(pl.Float64).alias("_val")])
            .drop_nulls()
            .group_by("_dt")
            .agg(pl.col("_val").mean().alias("_val"))
            .sort("_dt")
        )
        if ts_df.height >= 3:
            # Cap to at most 40 chronological points by bucketing if huge
            if ts_df.height > 40:
                step = math.ceil(ts_df.height / 40)
                ts_df = (
                    ts_df.with_row_index("_idx")
                    .with_columns((pl.col("_idx") // step).alias("_grp"))
                    .group_by("_grp")
                    .agg([pl.col("_dt").last(), pl.col("_val").mean()])
                    .sort("_grp")
                )
            for row in ts_df.to_dicts():
                v = _safe_float(row["_val"])
                if v is not None:
                    history.append({"label": str(row["_dt"]), "value": round(v, 2)})

    if len(history) < 3:
        year_col, year_hist = _detect_embedded_year_series(df, target_col)
        if len(year_hist) >= 3:
            date_col = year_col
            history = year_hist

    if len(history) < 3:
        date_col = None
        vals = df.get_column(target_col).cast(pl.Float64).drop_nulls().to_numpy()
        n_bins = min(20, max(4, len(vals)))
        chunks = np.array_split(vals, n_bins)
        for idx, ch in enumerate(chunks):
            if len(ch):
                history.append({"label": f"B{idx + 1}", "value": round(float(np.mean(ch)), 2)})

    y = np.array([h["value"] for h in history], dtype=float)
    x = np.arange(len(y), dtype=float)

    slope, intercept = np.polyfit(x, y, 1)
    y_hat = slope * x + intercept
    ss_res = float(np.sum((y - y_hat) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot)) if ss_tot > 0 else 0.0
    resid_std = float(np.std(y - y_hat)) if len(y) > 2 else 0.0

    horizon = max(2, int(horizon))
    forecast: list[dict[str, Any]] = []
    for k in range(1, horizon + 1):
        xf = len(y) - 1 + k
        pred = float(slope * xf + intercept)
        band = 1.96 * resid_std * math.sqrt(1.0 + k / max(1, len(y)))
        forecast.append({
            "label": f"F+{k}",
            "value": round(pred, 2),
            "lower": round(pred - band, 2),
            "upper": round(pred + band, 2),
        })

    end_pred = forecast[-1]["value"] if forecast else float(y_hat[-1])
    base_ref = float(y_hat[-1]) if len(y_hat) else float(y[-1])
    growth_pct = ((end_pred - base_ref) / abs(base_ref) * 100.0) if base_ref != 0 else 0.0
    if r2 < 0.05 and abs(growth_pct) < 2.0:
        trend_label = "Stable / Flat"
    else:
        trend_label = "Upward Trend" if slope > 1e-6 else ("Downward Trend" if slope < -1e-6 else "Stable / Flat")

    # Multi-feature standardized linear importance (excluding ID/index columns)
    feature_importance: list[dict[str, Any]] = []
    pred_cols = [
        c for c, dt in df.schema.items()
        if dt.is_numeric() and c != target_col and not _is_id_or_index_col(df, c)
    ]
    if pred_cols and df.height >= 5:
        sub = df.select([target_col] + pred_cols[:10]).drop_nulls()
        if sub.height >= 5:
            ym = sub.get_column(target_col).cast(pl.Float64).to_numpy()
            y_std = np.std(ym)
            if y_std > 0:
                yn = (ym - np.mean(ym)) / y_std
                valid_cols = []
                xm_list = []
                for col in pred_cols[:10]:
                    arr = sub.get_column(col).cast(pl.Float64).to_numpy()
                    s = np.std(arr)
                    if s > 0:
                        xm_list.append((arr - np.mean(arr)) / s)
                        valid_cols.append(col)
                if valid_cols:
                    X = np.column_stack(xm_list)
                    betas, *_ = np.linalg.lstsq(X, yn, rcond=None)
                    abs_sum = float(np.sum(np.abs(betas))) or 1.0
                    for col, b in zip(valid_cols, betas):
                        feature_importance.append({
                            "feature": col,
                            "weight_pct": round(abs(float(b)) / abs_sum * 100.0, 1),
                            "effect": "Increases KPI" if b >= 0 else "Decreases KPI",
                        })
                    feature_importance.sort(key=lambda d: d["weight_pct"], reverse=True)

    insights = [
        f"Linear trend for '{target_col}' ({'by ' + date_col if date_col else 'across row sequence'}): "
        f"{trend_label} (slope {slope:+.2f}/step, fit R² = {r2:.2f}).",
        f"Next 6-step projection moves from {y[-1]:,.2f} to {end_pred:,.2f} ({growth_pct:+.1f}%).",
    ]
    if feature_importance:
        top_f = feature_importance[0]
        insights.append(
            f"Top predictive feature: '{top_f['feature']}' carries {top_f['weight_pct']:.1f}% model weight ({top_f['effect']})."
        )

    return {
        "target_col": target_col,
        "time_column": date_col,
        "history": history,
        "forecast": forecast,
        "r2": round(r2, 3),
        "slope": round(float(slope), 3),
        "growth_pct": round(float(growth_pct), 1),
        "trend_label": trend_label,
        "feature_importance": feature_importance[:8],
        "insights": insights,
    }


def build_default_ai_narrative(
    dataset_name: str,
    summary: dict[str, Any],
    root_cause: dict[str, Any],
    predictive: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic executive narrative template used whenever no LLM API key is configured."""
    ov = summary["overview"]
    target = summary.get("target_col") or "primary metric"
    quality = ov.get("data_quality", 0.0)
    rows = ov.get("total_rows", 0)
    cols = ov.get("total_columns", 0)

    exec_summary = (
        f"Analyzed '{dataset_name}' ({rows:,} records across {cols} fields) focusing on '{target}'. "
        f"Dataset completeness & uniqueness yield a {quality:.1f}% quality score. "
        + (" ".join(summary["highlights"][2:3]))
    ).strip()

    rc_text = " ".join(root_cause.get("findings") or [])
    pred_text = " ".join(predictive.get("insights") or [])

    recs: list[dict[str, str]] = []
    if ov.get("missing_percentage", 0) > 2.0 or ov.get("duplicated_rows", 0) > 0:
        recs.append({
            "priority": "HIGH",
            "title": "Resolve Data Hygiene Gaps",
            "detail": (
                f"Clean {ov.get('duplicated_rows', 0):,} duplicate rows and impute {ov.get('missing_values', 0):,} "
                f"missing cells via ETL before downstream modeling."
            ),
        })
    if root_cause.get("segment_drivers"):
        top_seg = root_cause["segment_drivers"][0]
        recs.append({
            "priority": "HIGH",
            "title": f"Capitalize on '{top_seg['segment']}' Segment Performance",
            "detail": (
                f"'{top_seg['dimension']} = {top_seg['segment']}' shows a {top_seg['lift_pct']:+.1f}% lift "
                f"on '{target}' compared to baseline ({top_seg['global_mean']:,.2f})."
            ),
        })
    if summary.get("issues"):
        iss = summary["issues"][0]
        recs.append({
            "priority": "MEDIUM",
            "title": f"Audit Outliers in '{iss['column']}'",
            "detail": f"Inspect {iss['count']:,} IQR outlier records in '{iss['column']}' to separate true spikes from sensor/entry errors.",
        })
    if predictive.get("forecast"):
        recs.append({
            "priority": "MEDIUM",
            "title": f"Plan Capacity for {predictive.get('trend_label', 'Projected Trend')}",
            "detail": (
                f"Projected 6-step shift of {predictive.get('growth_pct', 0.0):+.1f}% "
                f"(ending near {predictive['forecast'][-1]['value']:,.2f}) — monitor leading drivers weekly."
            ),
        })
    if not recs:
        recs.append({
            "priority": "LOW",
            "title": "Schedule Automated Monitoring",
            "detail": "Deploy a recurring Apache Airflow ETL & profiling run to track drift on incoming batches.",
        })

    return {
        "mode": "Default Template (No API Key)",
        "used_llm": False,
        "executive_summary": exec_summary,
        "root_cause_narrative": rc_text,
        "predictive_narrative": pred_text,
        "recommendations": recs,
    }


def _compute_business_problems(
    df: pl.DataFrame,
    target_col: str | None,
    summary: dict[str, Any],
    root_cause: dict[str, Any],
    predictive: dict[str, Any],
) -> list[dict[str, str]]:
    """Detect business performance & operational risks (not data-hygiene issues)."""
    problems: list[dict[str, str]] = []
    if not target_col or df.height < 3:
        return problems

    # 1. Segment dependency / concentration risk
    cat_cols = summary.get("categorical_cols") or []
    total_target = _safe_float(df.get_column(target_col).cast(pl.Float64).sum()) or 0.0
    if total_target > 0 and cat_cols:
        for col in cat_cols[:2]:
            exp_df = expand_categorical_frame(df, col, target_col)
            grp = (
                exp_df.group_by(col)
                .agg(pl.col(target_col).cast(pl.Float64).sum().alias("seg_sum"))
                .sort("seg_sum", descending=True)
            )
            exp_total = float(grp["seg_sum"].sum()) if not grp.is_empty() else 0.0
            if grp.height >= 2 and exp_total > 0:
                top_val = grp[col][0]
                top_share = (float(grp["seg_sum"][0]) / exp_total) * 100.0
                if top_share >= 55.0:
                    problems.append({
                        "severity": "HIGH",
                        "category": "Concentration Risk",
                        "title": f"Over-reliance on {col} = '{top_val}'",
                        "detail": (
                            f"'{top_val}' drives {top_share:.1f}% of total '{target_col}' volume, creating exposure "
                            f"if engagement or supply in this segment drops."
                        ),
                    })
                    break

    # 2. Under-performing business segments (relative lift or standardized drop)
    prof = (summary.get("column_profiles") or {}).get(target_col) or {}
    std_v = _safe_float(prof.get("std")) or 0.0
    neg_segs = [
        s for s in (root_cause.get("segment_drivers") or [])
        if s.get("lift_pct", 0) <= -10.0
        or (std_v > 0 and (s.get("segment_mean", 0) - s.get("global_mean", 0)) <= -0.18 * std_v)
    ]
    if neg_segs:
        worst = sorted(neg_segs, key=lambda s: s["lift_pct"])[0]
        problems.append({
            "severity": "HIGH" if worst["lift_pct"] <= -25.0 else "MEDIUM",
            "category": "Segment Underperformance",
            "title": f"Drag in {worst['dimension']} = '{worst['segment']}'",
            "detail": (
                f"Averages {worst['segment_mean']:,.2f} on '{target_col}' ({worst['lift_pct']:+.1f}% vs "
                f"baseline {worst['global_mean']:,.2f}) across {worst['rows']:,} sampled records."
            ),
        })

    # 3. Low-tier dissatisfaction / bottom-band volume on bounded KPIs
    min_v = _safe_float(prof.get("min"))
    max_v = _safe_float(prof.get("max"))
    if min_v is not None and max_v is not None and 0 < (max_v - min_v) <= 10.0:
        cutoff = min_v + 0.35 * (max_v - min_v)
        s_num = df.get_column(target_col).cast(pl.Float64).drop_nulls()
        low_share = (float((s_num <= cutoff).sum()) / max(1, len(s_num))) * 100.0
        if low_share >= 10.0:
            problems.append({
                "severity": "MEDIUM" if low_share < 20.0 else "HIGH",
                "category": "Low-Score / Friction Volume",
                "title": f"{low_share:.1f}% of records fall in bottom '{target_col}' tier (≤ {cutoff:.1f})",
                "detail": (
                    f"Significant share of low outcomes indicates quality, fit, or experience friction "
                    f"weighing down overall '{target_col}'."
                ),
            })

    # 4. Inverse numeric business driver
    inv_drivers = [d for d in (root_cause.get("numeric_drivers") or []) if d.get("correlation", 0) <= -0.3]
    if inv_drivers:
        drv = inv_drivers[0]
        problems.append({
            "severity": "MEDIUM",
            "category": "Negative Driver Pressure",
            "title": f"Higher '{drv['feature']}' suppresses '{target_col}'",
            "detail": (
                f"Strong inverse relationship (r = {drv['correlation']:+.2f}): increases in '{drv['feature']}' "
                f"correspond with lower '{target_col}'."
            ),
        })

    # 5. Declining forecast trajectory
    growth_pct = float(predictive.get("growth_pct") or 0.0)
    if growth_pct <= -4.0:
        problems.append({
            "severity": "HIGH",
            "category": "Demand / KPI Contraction",
            "title": f"Projected {growth_pct:+.1f}% decline in '{target_col}'",
            "detail": (
                f"Trend trajectory indicates downward momentum "
                f"(slope {predictive.get('slope', 0):+.3f}/step)."
            ),
        })

    # 6. Skew / volatility
    mean_v = _safe_float(prof.get("mean"))
    median_v = _safe_float(prof.get("median"))
    if mean_v and median_v and median_v > 0 and (mean_v / median_v) >= 1.5:
        problems.append({
            "severity": "MEDIUM",
            "category": "Value Skew / Long Tail",
            "title": f"Typical '{target_col}' lags behind average",
            "detail": (
                f"Median ({median_v:,.2f}) is significantly below mean ({mean_v:,.2f}), showing dependence on "
                f"a small number of high-value outliers."
            ),
        })

    if not problems:
        problems.append({
            "severity": "LOW",
            "category": "Business Health",
            "title": "Balanced Segment & Trend Performance",
            "detail": f"No acute concentration, contraction, or severe segment drag detected for '{target_col}'.",
        })
    return problems


def run_full_analysis(
    df: pl.DataFrame,
    *,
    dataset_name: str = "dataset",
    file_path: Path | None = None,
    target_col: str | None = None,
    horizon: int = 6,
    exact_stats: dict[str, Any] | None = None,
    progress_cb=None,
) -> dict[str, Any]:
    """Run Summary, Root Cause, Business Diagnostics, Predictive, and Default AI Narrative analyses."""
    if progress_cb:
        progress_cb(15, 100, "Computing summary statistics")
    df = coerce_dataframe_for_analytics(df)
    resolved_target = _pick_target_column(df, target_col)
    summary = _compute_summary(df, resolved_target, file_path, exact_stats=exact_stats)

    if progress_cb:
        progress_cb(45, 100, "Running diagnostic & business problem analysis")
    root_cause = _compute_root_cause(df, resolved_target)

    if progress_cb:
        progress_cb(75, 100, "Fitting predictive trend & forecast")
    predictive = _compute_predictive(df, resolved_target, horizon=horizon)

    business_problems = _compute_business_problems(df, resolved_target, summary, root_cause, predictive)
    root_cause["business_problems"] = business_problems

    default_ai = build_default_ai_narrative(dataset_name, summary, root_cause, predictive)
    if progress_cb:
        progress_cb(90, 100, "Assembling AI analytics narrative")

    return {
        "dataset_name": dataset_name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "target_col": resolved_target,
        "summary": summary,
        "root_cause": root_cause,
        "business_problems": business_problems,
        "predictive": predictive,
        "ai_narrative": default_ai,
    }

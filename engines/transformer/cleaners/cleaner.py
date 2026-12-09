"""Cleaning operations for messy tabular data: deduplication, nulls, outliers."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import polars as pl


def _to_lazy(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    return data if isinstance(data, pl.LazyFrame) else data.lazy()


def sanitize_non_finite(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    """Convert NaN, +inf, and -inf in float columns to null."""
    lf = _to_lazy(data)
    schema = lf.collect_schema()
    float_cols = [c for c, dt in schema.items() if dt in (pl.Float32, pl.Float64)]
    if not float_cols:
        return lf

    exprs = [
        pl.when(pl.col(c).is_finite())
        .then(pl.col(c))
        .otherwise(pl.lit(None, dtype=schema[c]))
        .alias(c)
        for c in float_cols
    ]
    return lf.with_columns(exprs)


def deduplicate(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    subset: Sequence[str] | None = None,
) -> pl.LazyFrame:
    """Remove duplicate rows while preserving first-seen row order."""
    lf = _to_lazy(data)
    if subset:
        existing = [c for c in subset if c in lf.collect_schema().names()]
        if existing:
            return lf.unique(subset=existing, maintain_order=True)
    return lf.unique(maintain_order=True)


def _auto_strategy(series: pl.Series) -> str:
    dtype = series.dtype
    if dtype.is_numeric():
        return "median"
    if dtype == pl.Boolean:
        return "mode"
    if dtype in (pl.Date, pl.Datetime, pl.Time):
        return "ffill"
    if dtype in (pl.String, pl.Categorical):
        non_null = series.drop_nulls()
        if len(non_null) > 0 and (non_null.n_unique() / len(non_null)) < 0.3:
            return "mode"
        return "unknown"
    return "none"


def _auto_strategy_from_dtype(dtype: pl.DataType, non_null_ratio_unique: float | None = None) -> str:
    if dtype.is_numeric():
        return "median"
    if dtype == pl.Boolean:
        return "mode"
    if dtype in (pl.Date, pl.Datetime, pl.Time):
        return "ffill"
    if dtype in (pl.String, pl.Categorical):
        if non_null_ratio_unique is not None and non_null_ratio_unique < 0.3:
            return "mode"
        return "unknown"
    return "none"


def handle_nulls(
    data: pl.LazyFrame | pl.DataFrame,
    null_plan: Mapping[str, Any] | None = None,
    *,
    default_strategy: str = "auto",
    drop_col_null_ratio: float | None = 0.95,
    drop_row_null_ratio: float | None = None,
) -> pl.LazyFrame:
    """Drop overly sparse axes and impute remaining nulls cleanly."""
    df = data if isinstance(data, pl.DataFrame) else data.collect()
    if df.height == 0 or df.width == 0:
        return df.lazy()

    if drop_col_null_ratio is not None:
        keep_cols = [
            col for col in df.columns
            if (df.get_column(col).null_count() / df.height) <= drop_col_null_ratio
        ]
        if keep_cols:
            df = df.select(keep_cols)

    if drop_row_null_ratio is not None and df.width > 0:
        max_nulls = int(df.width * drop_row_null_ratio)
        df = df.filter(pl.sum_horizontal(pl.all().is_null()) <= max_nulls)

    if df.height == 0:
        return df.lazy()

    plan = dict(null_plan or {})

    # Apply explicit row-drop rules first so subsequent aggregates reflect kept rows.
    drop_mask: pl.Expr | None = None
    for col in df.columns:
        if df.get_column(col).null_count() == 0:
            continue
        if plan.get(col, default_strategy) == "drop":
            cond = pl.col(col).is_not_null()
            drop_mask = cond if drop_mask is None else (drop_mask & cond)
    if drop_mask is not None:
        df = df.filter(drop_mask)
        if df.height == 0:
            return df.lazy()

    null_cols = [col for col in df.columns if df.get_column(col).null_count() > 0]
    if not null_cols:
        return df.lazy()

    # Batch n_unique lookups for auto-strategy String/Categorical columns in one parallel pass.
    auto_str_cols = [
        col for col in null_cols
        if plan.get(col, default_strategy) == "auto"
        and df.schema[col] in (pl.String, pl.Categorical)
        and df.get_column(col).null_count() < df.height
    ]
    nunique_map: dict[str, int] = {}
    if auto_str_cols:
        nuq_row = df.select([
            pl.col(c).drop_nulls().n_unique().alias(f"__nuq_{i}")
            for i, c in enumerate(auto_str_cols)
        ]).row(0)
        nunique_map = {col: int(nuq_row[i]) for i, col in enumerate(auto_str_cols)}

    resolved: list[tuple[str, str, int]] = []
    agg_exprs: list[pl.Expr] = []
    agg_aliases: dict[str, str] = {}

    for i, col in enumerate(null_cols):
        series = df.get_column(col)
        dtype = series.dtype
        non_null_len = df.height - series.null_count()
        strategy = plan.get(col, default_strategy)
        if strategy == "auto":
            ratio = (nunique_map[col] / non_null_len) if col in nunique_map and non_null_len > 0 else None
            strategy = _auto_strategy_from_dtype(dtype, ratio)

        if strategy in ("none", "drop"):
            continue
        resolved.append((col, strategy, non_null_len))
        alias = f"__agg_{i}"
        if strategy == "mean" and dtype.is_numeric() and non_null_len > 0:
            agg_exprs.append(pl.col(col).mean().alias(alias))
            agg_aliases[col] = alias
        elif strategy == "median" and dtype.is_numeric() and non_null_len > 0:
            agg_exprs.append(pl.col(col).median().alias(alias))
            agg_aliases[col] = alias
        elif strategy == "mode" and non_null_len > 0:
            agg_exprs.append(pl.col(col).drop_nulls().mode().first().alias(alias))
            agg_aliases[col] = alias

    agg_values: dict[str, Any] = {}
    if agg_exprs:
        agg_df = df.select(agg_exprs)
        for col, alias in agg_aliases.items():
            agg_values[col] = agg_df[alias][0]

    fill_exprs: list[pl.Expr] = []
    for col, strategy, non_null_len in resolved:
        dtype = df.schema[col]
        if strategy == "mean" and dtype.is_numeric():
            val = agg_values.get(col)
            fill_exprs.append(pl.col(col).fill_null(val if val is not None else 0).alias(col))
        elif strategy == "median" and dtype.is_numeric():
            val = agg_values.get(col)
            if val is not None and dtype.is_integer():
                val = int(round(float(val)))
            fill_exprs.append(pl.col(col).fill_null(val if val is not None else 0).alias(col))
        elif strategy == "mode":
            val = agg_values.get(col) if non_null_len > 0 else None
            if val is not None:
                fill_exprs.append(pl.col(col).fill_null(val).alias(col))
            elif dtype == pl.String:
                fill_exprs.append(pl.col(col).fill_null("Unknown").alias(col))
        elif strategy == "zero" and dtype.is_numeric():
            fill_exprs.append(pl.col(col).fill_null(0).alias(col))
        elif strategy == "ffill":
            fill_exprs.append(pl.col(col).forward_fill().backward_fill().alias(col))
        elif strategy == "bfill":
            fill_exprs.append(pl.col(col).backward_fill().forward_fill().alias(col))
        elif strategy == "unknown" and dtype in (pl.String, pl.Categorical):
            fill_exprs.append(pl.col(col).cast(pl.String).fill_null("Unknown").alias(col))
        else:
            fill_exprs.append(pl.col(col).fill_null(strategy).alias(col))

    if fill_exprs:
        df = df.with_columns(fill_exprs)
    return df.lazy()


def _is_id_like(col_name: str, series: pl.Series) -> bool:
    lowered = col_name.lower()
    if lowered == "id" or lowered.endswith("_id"):
        non_null = series.drop_nulls()
        return len(non_null) > 0 and non_null.n_unique() == len(non_null)
    return False


def handle_outliers(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    method: str = "iqr",
    action: str = "clip",
    iqr_factor: float = 1.5,
    z_threshold: float = 3.0,
) -> pl.LazyFrame:
    """Detect and clip, drop, or null numeric outliers using IQR or Z-score."""
    if method == "none" or action == "none":
        return _to_lazy(data)

    df = data if isinstance(data, pl.DataFrame) else data.collect()
    if df.height < 4:
        return df.lazy()

    candidates: list[tuple[int, str, pl.DataType, int, bool]] = []
    stat_exprs: list[pl.Expr] = []

    for i, (col, dtype) in enumerate(df.schema.items()):
        if not dtype.is_numeric() or dtype == pl.Boolean:
            continue
        non_null_len = df.height - df.get_column(col).null_count()
        if non_null_len == 0:
            continue

        lowered = col.lower()
        check_id = lowered == "id" or lowered.endswith("_id")
        candidates.append((i, col, dtype, non_null_len, check_id))
        if check_id:
            stat_exprs.append(pl.col(col).drop_nulls().n_unique().alias(f"__nuq_{i}"))
        if method == "zscore":
            stat_exprs.append(pl.col(col).mean().alias(f"__a_{i}"))
            stat_exprs.append(pl.col(col).std().alias(f"__b_{i}"))
        else:
            stat_exprs.append(pl.col(col).quantile(0.25).alias(f"__a_{i}"))
            stat_exprs.append(pl.col(col).quantile(0.75).alias(f"__b_{i}"))

    if not stat_exprs:
        return df.lazy()

    # Compute all column outlier stats and ID uniqueness checks in a single parallel Polars query.
    stats_df = df.select(stat_exprs)
    exprs: list[pl.Expr] = []
    drop_mask: pl.Expr | None = None

    for i, col, dtype, non_null_len, check_id in candidates:
        if check_id and int(stats_df[f"__nuq_{i}"][0]) == non_null_len:
            continue

        a = stats_df[f"__a_{i}"][0]
        b = stats_df[f"__b_{i}"][0]
        if a is None or b is None:
            continue

        if method == "zscore":
            mean, std = float(a), float(b)
            if std == 0:
                continue
            lower = mean - z_threshold * std
            upper = mean + z_threshold * std
        else:
            q1, q3 = float(a), float(b)
            iqr = q3 - q1
            if iqr == 0:
                continue
            lower = q1 - iqr_factor * iqr
            upper = q3 + iqr_factor * iqr

        if dtype.is_integer():
            lower_bound: int | float = int(round(lower))
            upper_bound: int | float = int(round(upper))
        else:
            lower_bound = lower
            upper_bound = upper

        if action == "clip":
            exprs.append(pl.col(col).clip(lower_bound, upper_bound).alias(col))
        elif action == "null":
            exprs.append(
                pl.when((pl.col(col) < lower_bound) | (pl.col(col) > upper_bound))
                .then(pl.lit(None, dtype=dtype))
                .otherwise(pl.col(col))
                .alias(col)
            )
        elif action == "drop":
            in_range = (pl.col(col).is_null()) | (
                (pl.col(col) >= lower_bound) & (pl.col(col) <= upper_bound)
            )
            drop_mask = in_range if drop_mask is None else (drop_mask & in_range)

    if exprs:
        df = df.with_columns(exprs)
    if drop_mask is not None:
        df = df.filter(drop_mask)
    return df.lazy()


def clean_data(
    data: pl.LazyFrame | pl.DataFrame,
    null_plan: Mapping[str, Any] | None = None,
    *,
    deduplicate_rows: bool = True,
    dedup_subset: Sequence[str] | None = None,
    drop_col_null_ratio: float | None = 0.95,
    drop_row_null_ratio: float | None = None,
    default_null_strategy: str = "auto",
    outlier_method: str = "iqr",
    outlier_action: str = "clip",
) -> pl.LazyFrame:
    """Clean tabular data: non-finite sanitization, deduplication, outliers, and nulls."""
    lf = sanitize_non_finite(_to_lazy(data))
    if deduplicate_rows:
        lf = deduplicate(lf, subset=dedup_subset)
    lf = handle_outliers(lf, method=outlier_method, action=outlier_action)
    lf = handle_nulls(
        lf,
        null_plan=null_plan,
        default_strategy=default_null_strategy,
        drop_col_null_ratio=drop_col_null_ratio,
        drop_row_null_ratio=drop_row_null_ratio,
    )
    return lf

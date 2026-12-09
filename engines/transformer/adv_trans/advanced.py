"""Advanced tabular transformations: business rules, datetime/scaling features, and PCA."""
from __future__ import annotations

from typing import Any, Mapping

import polars as pl


def _to_lazy(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    return data if isinstance(data, pl.LazyFrame) else data.lazy()


def apply_business_rules(
    data: pl.LazyFrame | pl.DataFrame,
    rules: Mapping[str, Any] | None = None,
) -> pl.LazyFrame:
    """Apply declarative rules (drop_columns, clamp, filter_min, filter_max, rename)."""
    lf = _to_lazy(data)
    if not rules:
        return lf

    schema = lf.collect_schema()

    drop_cols = [c for c in rules.get("drop_columns", ()) if c in schema]
    if drop_cols:
        lf = lf.drop(drop_cols)
        schema = lf.collect_schema()

    clamp_rules = rules.get("clamp", {})
    clamp_exprs = []
    for col, bounds in clamp_rules.items():
        if col in schema and schema[col].is_numeric():
            lo = bounds.get("min")
            hi = bounds.get("max")
            expr = pl.col(col)
            if lo is not None:
                expr = pl.max_horizontal(expr, pl.lit(lo))
            if hi is not None:
                expr = pl.min_horizontal(expr, pl.lit(hi))
            clamp_exprs.append(expr.alias(col))
    if clamp_exprs:
        lf = lf.with_columns(clamp_exprs)

    for col, lo in rules.get("filter_min", {}).items():
        if col in schema:
            lf = lf.filter(pl.col(col) >= lo)
    for col, hi in rules.get("filter_max", {}).items():
        if col in schema:
            lf = lf.filter(pl.col(col) <= hi)

    rename_map = {k: v for k, v in rules.get("rename", {}).items() if k in schema and v}
    if rename_map:
        lf = lf.rename(rename_map)

    return lf


def engineer_features(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    extract_datetime_parts: bool = True,
    scale_numeric: bool = False,
) -> pl.LazyFrame:
    """Optionally extract calendar parts from dates and z-score scale numeric columns."""
    lf = _to_lazy(data)
    schema = lf.collect_schema()
    new_exprs: list[pl.Expr] = []

    if extract_datetime_parts:
        for col, dtype in schema.items():
            if dtype in (pl.Date, pl.Datetime):
                for suffix, fn in (
                    ("year", lambda c: pl.col(c).dt.year()),
                    ("month", lambda c: pl.col(c).dt.month()),
                    ("day", lambda c: pl.col(c).dt.day()),
                ):
                    target = f"{col}_{suffix}"
                    if target not in schema:
                        new_exprs.append(fn(col).alias(target))

    if scale_numeric:
        num_cols = [
            c for c, dt in schema.items()
            if dt.is_numeric() and dt != pl.Boolean and c.lower() != "id" and not c.lower().endswith("_id")
        ]
        if num_cols:
            stats = lf.select([
                *[pl.col(c).mean().alias(f"{c}__mean") for c in num_cols],
                *[pl.col(c).std().alias(f"{c}__std") for c in num_cols],
            ]).collect()
            for col in num_cols:
                mean = stats[f"{col}__mean"][0]
                std = stats[f"{col}__std"][0]
                if mean is not None and std is not None and std > 0:
                    target = f"{col}_z"
                    if target not in schema:
                        new_exprs.append(((pl.col(col) - mean) / std).alias(target))

    return lf.with_columns(new_exprs) if new_exprs else lf


def apply_pca(
    data: pl.LazyFrame | pl.DataFrame,
    n_components: int = 2,
) -> pl.LazyFrame:
    """Append principal components (`pca_1`..`pca_k`) computed via NumPy SVD."""
    lf = _to_lazy(data)
    if n_components <= 0:
        return lf

    import numpy as np

    df = lf.collect()
    num_cols = [
        c for c, dt in df.schema.items()
        if dt.is_numeric() and dt != pl.Boolean and c.lower() != "id" and not c.lower().endswith("_id")
    ]
    if len(num_cols) < 2 or df.height < 2:
        return df.lazy()

    mat = df.select(num_cols).to_numpy().astype(np.float64, copy=False)
    if np.isnan(mat).any():
        col_means = np.nanmean(mat, axis=0)
        col_means = np.where(np.isnan(col_means), 0.0, col_means)
        nan_rows, nan_cols = np.where(np.isnan(mat))
        mat = mat.copy()
        mat[nan_rows, nan_cols] = col_means[nan_cols]

    stds = mat.std(axis=0)
    keep = stds > 0
    if int(keep.sum()) < 2:
        return df.lazy()

    mat = mat[:, keep]
    standardized = (mat - mat.mean(axis=0)) / mat.std(axis=0)
    _, _, vt = np.linalg.svd(standardized, full_matrices=False)
    k = min(n_components, standardized.shape[1], standardized.shape[0])
    projected = standardized @ vt[:k].T

    pca_cols = [pl.Series(f"pca_{i + 1}", projected[:, i]) for i in range(k)]
    return df.with_columns(pca_cols).lazy()

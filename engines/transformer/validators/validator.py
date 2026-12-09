"""Validation and quality checks for transformed tabular data."""
from __future__ import annotations

from typing import Any, Mapping

import polars as pl


def validate_data(
    data: pl.LazyFrame | pl.DataFrame,
    rules: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate transformed tabular data and return a structured quality report."""
    df = data.collect() if isinstance(data, pl.LazyFrame) else data
    issues: list[dict[str, Any]] = []

    if df.height == 0:
        issues.append({"column": None, "issue": "empty_table", "count": 0})
    if df.width == 0:
        issues.append({"column": None, "issue": "no_columns", "count": 0})

    total_nulls = int(sum(df.null_count().row(0))) if df.width > 0 else 0
    duplicate_rows = int(df.is_duplicated().sum()) if df.height > 0 else 0

    float_cols = [col for col, dtype in df.schema.items() if dtype in (pl.Float32, pl.Float64)]
    if float_cols and df.height > 0:
        nf_row = df.select([
            ((~pl.col(col).is_finite()) & pl.col(col).is_not_null()).sum().alias(f"__nf_{i}")
            for i, col in enumerate(float_cols)
        ]).row(0)
        for col, non_finite in zip(float_cols, nf_row):
            if int(non_finite):
                issues.append({"column": col, "issue": "non_finite", "count": int(non_finite)})

    for col, rule in (rules or {}).items():
        if col not in df.columns:
            issues.append({"column": col, "issue": "missing_column", "count": df.height})
            continue

        series = df.get_column(col)
        if rule.get("not_null") and series.null_count() > 0:
            issues.append({"column": col, "issue": "null_values", "count": int(series.null_count())})
        if rule.get("unique") and series.drop_nulls().n_unique() < len(series.drop_nulls()):
            dups = len(series.drop_nulls()) - series.drop_nulls().n_unique()
            issues.append({"column": col, "issue": "duplicate_values", "count": int(dups)})
        if "allowed" in rule:
            bad = int((~series.is_in(rule["allowed"])).fill_null(False).sum())
            if bad:
                issues.append({"column": col, "issue": "disallowed_values", "count": bad})
        if "regex" in rule:
            bad = int((~series.cast(pl.String).str.contains(rule["regex"])).fill_null(False).sum())
            if bad:
                issues.append({"column": col, "issue": "regex_mismatch", "count": bad})
        if "min" in rule:
            bad = int((series < rule["min"]).fill_null(False).sum())
            if bad:
                issues.append({"column": col, "issue": "below_min", "count": bad})
        if "max" in rule:
            bad = int((series > rule["max"]).fill_null(False).sum())
            if bad:
                issues.append({"column": col, "issue": "above_max", "count": bad})

    return {
        "valid": len(issues) == 0,
        "rows": df.height,
        "columns": df.width,
        "null_count": total_nulls,
        "duplicate_rows": duplicate_rows,
        "issues": issues,
    }

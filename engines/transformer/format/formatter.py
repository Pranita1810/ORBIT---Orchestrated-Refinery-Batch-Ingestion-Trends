"""Formatting and structural normalization for messy tabular data."""
from __future__ import annotations

import re
from typing import Mapping

import polars as pl

NULL_SENTINELS = frozenset({
    "", "null", "none", "nan", "na", "n/a", "#n/a", "nil",
    "-", "--", "?", "missing", "undefined",
})
_MAX_SENTINEL_BYTES = max(len(s.encode("utf-8")) for s in NULL_SENTINELS)

_TRUE_STRINGS = frozenset({"true", "yes", "y", "t"})
_FALSE_STRINGS = frozenset({"false", "no", "n", "f"})

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%m-%d-%Y",
    "%m/%d/%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
)

_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S%.f",
    "%Y-%m-%dT%H:%M:%S%.f",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
)


def _to_lazy(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    return data if isinstance(data, pl.LazyFrame) else data.lazy()


def normalize_column_names(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    """Convert column names to clean unique snake_case identifiers."""
    lf = _to_lazy(data)
    cols = lf.collect_schema().names()
    seen: dict[str, int] = {}
    rename_map: dict[str, str] = {}

    for idx, col in enumerate(cols):
        step1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(col).strip())
        base = re.sub(r"[^a-zA-Z0-9]+", "_", step1).strip("_").lower() or f"col_{idx}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        new_name = base if count == 0 else f"{base}_{count}"
        while new_name in seen and count > 0:
            count += 1
            new_name = f"{base}_{count}"
        seen[new_name] = 1
        rename_map[col] = new_name

    return lf.rename(rename_map)


def clean_strings(data: pl.LazyFrame | pl.DataFrame) -> pl.LazyFrame:
    """Trim whitespace, remove control characters, and normalize null sentinels."""
    lf = _to_lazy(data)
    schema = lf.collect_schema()
    str_cols = [c for c, dt in schema.items() if dt in (pl.String, pl.Categorical)]
    if not str_cols:
        return lf

    exprs = []
    sentinels = list(NULL_SENTINELS)
    for col in str_cols:
        base = pl.col(col) if schema[col] == pl.String else pl.col(col).cast(pl.String)
        # Single regex pass collapses both control/zero-width chars and whitespace runs.
        cleaned = (
            base
            .str.replace_all(r"(?:[\x00-\x1f\x7f\u200b-\u200d\ufeff]|\s)+", " ")
            .str.strip_chars()
        )
        is_sentinel = (
            pl.when(cleaned.str.len_bytes() <= _MAX_SENTINEL_BYTES)
            .then(cleaned.str.to_lowercase().is_in(sentinels))
            .otherwise(False)
        )
        expr = (
            pl.when(is_sentinel)
            .then(pl.lit(None, dtype=pl.String))
            .otherwise(cleaned)
            .alias(col)
        )
        exprs.append(expr)

    return lf.with_columns(exprs)


def drop_empty_axes(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    drop_empty_rows: bool = True,
    drop_empty_cols: bool = True,
) -> pl.LazyFrame:
    """Remove all-null rows and optionally all-null columns."""
    if isinstance(data, pl.DataFrame):
        df = data
        if df.width == 0:
            return df.lazy()
        if drop_empty_rows and df.height > 0:
            df = df.filter(~pl.all_horizontal(pl.all().is_null()))
        if drop_empty_cols and df.width > 0:
            # DataFrame null_count() is an O(1) metadata lookup vs scanning LazyFrame.
            keep_cols = [c for c in df.columns if df.get_column(c).null_count() < df.height]
            if keep_cols:
                df = df.select(keep_cols)
        return df.lazy()

    lf = data
    cols = lf.collect_schema().names()
    if not cols:
        return lf

    if drop_empty_rows:
        lf = lf.filter(~pl.all_horizontal(pl.all().is_null()))

    if drop_empty_cols:
        any_non_null = lf.select([pl.col(c).is_not_null().any().alias(c) for c in cols]).collect()
        keep_cols = [c for c in cols if bool(any_non_null[c][0])]
        if keep_cols:
            lf = lf.select(keep_cols)

    return lf


def _try_infer_string_column(series: pl.Series, threshold: float) -> pl.Expr | None:
    """Infer Boolean, Int64, Float64, Date, or Datetime expression for a String column."""
    non_null = series.drop_nulls()
    total = len(non_null)
    if total == 0:
        return None

    col_name = series.name
    lowered = non_null.str.to_lowercase()

    # 1. Boolean detection
    bool_hits = int(lowered.is_in(list(_TRUE_STRINGS | _FALSE_STRINGS)).sum())
    if bool_hits / total >= threshold:
        s_lower = pl.col(col_name).str.to_lowercase()
        return (
            pl.when(s_lower.is_in(list(_TRUE_STRINGS)))
            .then(pl.lit(True))
            .when(s_lower.is_in(list(_FALSE_STRINGS)))
            .then(pl.lit(False))
            .otherwise(pl.lit(None, dtype=pl.Boolean))
            .alias(col_name)
        )

    # Fast pre-check: numeric, datetime, and date formats all require digits.
    digit_hits = int(non_null.str.contains(r"\d").sum())
    if digit_hits / total < threshold:
        return None

    # 2. Numeric detection (handles currency symbols, commas, accounting negatives)
    num_str_expr = (
        pl.col(col_name)
        .str.replace_all(r"^\((.+)\)$", "-$1")
        .str.replace_all(r"[$€£¥₹,\s]", "")
    )
    cleaned_num_str = non_null.to_frame().select(num_str_expr.alias("v"))["v"]
    # Preserve identifier-like values with leading zeros (e.g., ZIP codes "00123")
    if bool(cleaned_num_str.str.contains(r"^-?0\d+$").any()):
        return None
    parsed_float = cleaned_num_str.cast(pl.Float64, strict=False)
    valid_float = parsed_float.drop_nulls()
    if len(valid_float) / total >= threshold and valid_float.is_finite().all():
        has_decimal = bool(cleaned_num_str.str.contains(r"\.").any())
        if not has_decimal:
            parsed_int = cleaned_num_str.cast(pl.Int64, strict=False)
            if parsed_int.null_count() <= parsed_float.null_count():
                return num_str_expr.cast(pl.Int64, strict=False).alias(col_name)
        return num_str_expr.cast(pl.Float64, strict=False).alias(col_name)

    # 3. Datetime detection (check before Date so timestamps don't lose time)
    if int(non_null.str.contains(":").sum()) / total >= threshold:
        best_dt_fmt = None
        best_dt_hits = 0
        for fmt in _DATETIME_FORMATS:
            hits = total - non_null.str.to_datetime(fmt, strict=False).null_count()
            if hits > best_dt_hits:
                best_dt_hits = hits
                best_dt_fmt = fmt
                if best_dt_hits == total:
                    break
        if best_dt_fmt and best_dt_hits / total >= threshold:
            return pl.col(col_name).str.to_datetime(best_dt_fmt, strict=False).alias(col_name)

    # 4. Date detection
    best_d_fmt = None
    best_d_hits = 0
    for fmt in _DATE_FORMATS:
        hits = total - non_null.str.to_date(fmt, strict=False).null_count()
        if hits > best_d_hits:
            best_d_hits = hits
            best_d_fmt = fmt
            if best_d_hits == total:
                break
    if best_d_fmt and best_d_hits / total >= threshold:
        return pl.col(col_name).str.to_date(best_d_fmt, strict=False).alias(col_name)

    return None


def infer_and_cast_types(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    threshold: float = 0.9,
    sample_size: int = 10_000,
) -> pl.LazyFrame:
    """Infer and cast String columns to Boolean, Int64, Float64, Date, or Datetime."""
    if isinstance(data, pl.DataFrame):
        str_cols = [c for c, dt in data.schema.items() if dt == pl.String]
        if not str_cols:
            return data.lazy()
        sample_df = data.select(str_cols).head(sample_size)
        lf = data.lazy()
    else:
        lf = data
        schema = lf.collect_schema()
        str_cols = [c for c, dt in schema.items() if dt == pl.String]
        if not str_cols:
            return lf
        # Sample first N rows instead of materializing all string columns across millions of rows.
        sample_df = lf.select(str_cols).head(sample_size).collect()

    cast_exprs = []
    for col in str_cols:
        expr = _try_infer_string_column(sample_df.get_column(col), threshold=threshold)
        if expr is not None:
            cast_exprs.append(expr)

    return lf.with_columns(cast_exprs) if cast_exprs else lf


def resolve_inconsistencies(
    data: pl.LazyFrame | pl.DataFrame,
    label_map: Mapping[str, Mapping[str, str]] | None = None,
) -> pl.LazyFrame:
    """Standardize inconsistent category labels per column (case-insensitive keys)."""
    lf = _to_lazy(data)
    if not label_map:
        return lf

    schema = lf.collect_schema()
    exprs = []
    for col, mapping in label_map.items():
        if col not in schema or not mapping:
            continue
        norm_map = {str(k).strip().lower(): v for k, v in mapping.items()}
        col_expr = pl.col(col).cast(pl.String)
        replaced = (
            col_expr.str.strip_chars()
            .str.to_lowercase()
            .replace_strict(norm_map, default=col_expr, return_dtype=pl.String)
        )
        exprs.append(replaced.alias(col))

    return lf.with_columns(exprs) if exprs else lf


def format_data(
    data: pl.LazyFrame | pl.DataFrame,
    *,
    normalize_columns: bool = True,
    infer_types: bool = True,
    type_threshold: float = 0.9,
    drop_empty_rows: bool = True,
    drop_empty_cols: bool = True,
) -> pl.LazyFrame:
    """Run full formatting pipeline: column names, string cleanup, empty axes, type casting."""
    lf = _to_lazy(data)
    if normalize_columns:
        lf = normalize_column_names(lf)
    lf = clean_strings(lf)
    if drop_empty_rows:
        cols = lf.collect_schema().names()
        if cols:
            lf = lf.filter(~pl.all_horizontal(pl.all().is_null()))

    # Materialize once before empty-column pruning and type inference so Parquet/regexes run only once.
    if drop_empty_cols or infer_types:
        df = lf.collect()
        lf = drop_empty_axes(df, drop_empty_rows=False, drop_empty_cols=drop_empty_cols)
        if infer_types:
            df = lf.collect()
            lf = infer_and_cast_types(df, threshold=type_threshold)
        return lf

    return lf

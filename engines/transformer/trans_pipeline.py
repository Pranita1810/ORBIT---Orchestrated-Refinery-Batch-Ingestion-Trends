"""orbit TRANSFORMATION PIPELINE
=============================
Simple, end-to-end tabular transformer:
Extract -> Format & Infer Types -> Plan -> Resolve Labels -> Clean -> Validate -> Adv Transform -> Parquet.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any, Mapping, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import polars as pl

if TYPE_CHECKING:
    import pyarrow.dataset as ds

from engines.transformer.adv_trans.advanced import (
    apply_business_rules,
    apply_pca,
    engineer_features,
)
from engines.transformer.cleaners.cleaner import clean_data
from engines.transformer.extractors.main import DEFAULT_PARQUET_PATH, extract_to_parquet
from engines.transformer.format.formatter import format_data, resolve_inconsistencies
from engines.transformer.validators.validator import validate_data
from services.agents.transform_agent.agent import TransformPlan, get_ai_transform_plan

DEFAULT_CLEANED_PATH = ROOT_DIR / "user" / "deliverables" / "exports" / "cleaned.parquet"

cleaned_parquet_path: Path | None = None
cleaned_lf: pl.LazyFrame | None = None
cleaned_arrow: ds.Dataset | None = None
last_plan: TransformPlan | None = None
last_validation: dict[str, Any] | None = None


@dataclass
class TransformConfig:
    """Configuration options for the tabular transformer."""

    normalize_columns: bool = True
    infer_types: bool = True
    type_threshold: float = 0.9
    drop_empty_rows: bool = True
    drop_empty_cols: bool = True
    deduplicate_rows: bool = True
    dedup_subset: Sequence[str] | None = None
    drop_col_null_ratio: float | None = 0.95
    drop_row_null_ratio: float | None = None
    default_null_strategy: str = "auto"
    outlier_method: str = "iqr"
    outlier_action: str = "clip"
    extract_datetime_parts: bool = False
    scale_numeric: bool = False
    n_components: int = 0
    use_ai: bool = True
    validation_rules: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


def transform_lazy(
    source: Any,
    *,
    config: TransformConfig | None = None,
    plan: TransformPlan | None = None,
) -> tuple[pl.LazyFrame, TransformPlan, dict[str, Any]]:
    """Transform any tabular source lazily and return `(lazy_frame, plan, validation)`."""
    cfg = config or TransformConfig()
    lf = extract_to_parquet(source=source, output_path=None)

    lf = format_data(
        lf,
        normalize_columns=cfg.normalize_columns,
        infer_types=cfg.infer_types,
        type_threshold=cfg.type_threshold,
        drop_empty_rows=cfg.drop_empty_rows,
        drop_empty_cols=cfg.drop_empty_cols,
    )

    active_plan = plan or (get_ai_transform_plan(lf) if cfg.use_ai else TransformPlan())

    lf = resolve_inconsistencies(lf, active_plan.labels)
    lf = clean_data(
        lf,
        active_plan.nulls,
        deduplicate_rows=cfg.deduplicate_rows,
        dedup_subset=cfg.dedup_subset,
        drop_col_null_ratio=cfg.drop_col_null_ratio,
        drop_row_null_ratio=cfg.drop_row_null_ratio,
        default_null_strategy=cfg.default_null_strategy,
        outlier_method=cfg.outlier_method,
        outlier_action=cfg.outlier_action,
    )
    lf = apply_business_rules(lf, active_plan.rules)

    if cfg.extract_datetime_parts or cfg.scale_numeric:
        lf = engineer_features(
            lf,
            extract_datetime_parts=cfg.extract_datetime_parts,
            scale_numeric=cfg.scale_numeric,
        )
    if cfg.n_components > 0:
        lf = apply_pca(lf, n_components=cfg.n_components)

    # Collect once before validation so downstream transform_table / sink_parquet reuse the result.
    df = lf.collect()
    report = validate_data(df, rules=cfg.validation_rules)
    return df.lazy(), active_plan, report


def transform_table(
    source: Any,
    *,
    config: TransformConfig | None = None,
    plan: TransformPlan | None = None,
) -> pl.DataFrame:
    """One-call helper: clean and normalize any tabular input into a neat Polars DataFrame."""
    global last_plan, last_validation
    lf, active_plan, report = transform_lazy(source, config=config, plan=plan)
    last_plan = active_plan
    last_validation = report
    return lf.collect()


def run_pipeline(
    source: Any = None,
    *,
    output_path: str | Path = DEFAULT_CLEANED_PATH,
    extract_path: str | Path | None = DEFAULT_PARQUET_PATH,
    n_components: int = 0,
    outlier_method: str = "iqr",
    outlier_action: str = "clip",
    compression: str = "zstd",
    use_ai: bool = True,
    add_features: bool = False,
    validation_rules: Mapping[str, Mapping[str, Any]] | None = None,
    config: TransformConfig | None = None,
) -> pl.LazyFrame:
    """Run full transformation pipeline, save clean Parquet to `output_path`, and return LazyFrame."""
    global cleaned_parquet_path, cleaned_lf, cleaned_arrow, last_plan, last_validation

    extracted_lf = extract_to_parquet(source=source, output_path=extract_path)
    cfg = config or TransformConfig(
        n_components=n_components,
        outlier_method=outlier_method,
        outlier_action=outlier_action,
        use_ai=use_ai,
        extract_datetime_parts=add_features,
        validation_rules=validation_rules or {},
    )
    lf, active_plan, report = transform_lazy(extracted_lf, config=cfg)
    last_plan = active_plan
    last_validation = report

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    try:
        lf.sink_parquet(tmp, compression=compression, row_group_size=100_000)
        os.replace(tmp, out)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    cleaned_parquet_path = out
    cleaned_lf = pl.scan_parquet(out)
    try:
        import pyarrow.dataset as ds
        cleaned_arrow = ds.dataset(out, format="parquet")
    except ImportError:
        cleaned_arrow = None
    return cleaned_lf


if __name__ == "__main__":
    result = run_pipeline()
    print(f"Cleaned Parquet saved: {cleaned_parquet_path}")
    print(f"Validation: {last_validation}")
    print(result.head(5).collect())

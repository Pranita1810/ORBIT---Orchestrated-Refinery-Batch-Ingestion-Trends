"""Unit and end-to-end tests for the orbit tabular transformer."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import polars as pl
import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.transformer import TransformConfig, run_pipeline, transform_table
from engines.transformer.adv_trans import apply_business_rules, apply_pca, engineer_features
from engines.transformer.cleaners import clean_data
from engines.transformer.format import format_data
from engines.transformer.validators import validate_data


def test_format_normalizes_columns_strings_types_and_preserves_zip():
    raw = pl.DataFrame({
        " Customer Name ": ["  Alice   Smith ", "Bob", "N/A", "Alice   Smith", None],
        "Total Sales ($)": ["$1,200.50", "(45.00)", "null", "$1,200.50", None],
        "OrderCount": ["10", "20", "-", "10", None],
        "ZipCode": ["00123", "00456", "00789", "00123", None],
        "IsActive": ["Yes", "no", "TRUE", "Yes", None],
        "OrderDate": ["2026-01-10", "2026-01-11", "missing", "2026-01-10", None],
        "EmptyCol": [None, "", "na", None, None],
    })

    formatted = format_data(raw).collect()

    assert formatted.columns == [
        "customer_name",
        "total_sales",
        "order_count",
        "zip_code",
        "is_active",
        "order_date",
    ]
    assert formatted.height == 4  # all-null 5th row dropped, EmptyCol dropped
    assert formatted.schema["total_sales"] == pl.Float64
    assert formatted.schema["order_count"] == pl.Int64
    assert formatted.schema["zip_code"] == pl.String
    assert formatted.schema["is_active"] == pl.Boolean
    assert formatted.schema["order_date"] == pl.Date
    assert formatted["total_sales"].to_list()[:2] == [1200.5, -45.0]
    assert formatted["zip_code"][0] == "00123"


def test_transform_table_cleans_duplicates_nulls_nan_outliers_and_labels():
    messy = pl.DataFrame({
        "user_id": [1, 2, 3, 4, 5, 5, 6, 7],
        "Country": ["usa", "USA", "  Usa ", "Canada", "Canada", "Canada", "N/A", "USA"],
        "Score": [10.0, 12.0, 11.0, float("nan"), 13.0, 13.0, float("inf"), 9999.0],
        "Plan": ["pro", "pro", "free", "pro", None, None, "pro", "free"],
    })

    cleaned = transform_table(messy)

    assert cleaned.columns == ["user_id", "country", "score", "plan"]
    # Exact duplicate row (user_id=5) removed
    assert cleaned.height == 7
    # Zero nulls remaining anywhere
    assert sum(cleaned.null_count().row(0)) == 0
    # Outlier 9999.0 clipped cleanly while user_id stayed untouched
    assert max(cleaned["score"].to_list()) < 100.0
    assert cleaned["user_id"].to_list() == [1, 2, 3, 4, 5, 6, 7]
    # Case variants collapsed to canonical label
    assert "usa" not in cleaned["country"].to_list()
    assert "USA" in cleaned["country"].to_list()


def test_clean_data_custom_null_plan_and_zscore_drop():
    df = pl.DataFrame({
        "id": [1, 2, 3, 4, 5, 6],
        "amount": [10.0, 11.0, 10.5, 10.2, None, 10.8],
        "notes": ["ok", None, "ok", "ok", "ok", "ok"],
    })

    cleaned = clean_data(
        df,
        null_plan={"amount": "mean", "notes": "none_provided"},
        outlier_method="zscore",
        outlier_action="clip",
    ).collect()

    assert cleaned["amount"].null_count() == 0
    assert cleaned["notes"][1] == "none_provided"


def test_validator_catches_rule_violations_and_passes_clean_data():
    df = pl.DataFrame({
        "age": [25, -5, 40],
        "status": ["active", "pending", "active"],
    })

    bad = validate_data(df, rules={"age": {"min": 0}, "status": {"allowed": ["active", "inactive"]}})
    assert bad["valid"] is False
    issues = {i["issue"] for i in bad["issues"]}
    assert "below_min" in issues
    assert "disallowed_values" in issues

    ok = validate_data(
        df.filter(pl.col("age") >= 0).with_columns(pl.lit("active").alias("status")),
        rules={"age": {"min": 0}, "status": {"allowed": ["active", "inactive"]}},
    )
    assert ok["valid"] is True


def test_advanced_rules_features_and_pca():
    df = pl.DataFrame({
        "id": [1, 2, 3, 4],
        "created_at": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"],
        "x": [1.0, 2.0, 3.0, 4.0],
        "y": [10.0, 20.0, 30.0, 40.0],
        "temp": ["a", "b", "c", "d"],
    }).with_columns(pl.col("created_at").str.to_date("%Y-%m-%d"))

    lf = apply_business_rules(df, {"drop_columns": ["temp"], "clamp": {"y": {"max": 35.0}}})
    lf = engineer_features(lf, extract_datetime_parts=True, scale_numeric=True)
    lf = apply_pca(lf, n_components=2)
    out = lf.collect()

    assert "temp" not in out.columns
    assert out["y"].max() == 35.0
    assert {"created_at_year", "created_at_month", "created_at_day", "x_z", "pca_1", "pca_2"}.issubset(out.columns)


def test_run_pipeline_end_to_end_csv_to_parquet(tmp_path: Path):
    csv_path = tmp_path / "messy.csv"
    csv_path.write_text(
        "Order ID, Customer , Amount ($), Order Date, Region\n"
        "101,  Jane Doe ,\"$1,000.00\",2026-03-01,north\n"
        "101,  Jane Doe ,\"$1,000.00\",2026-03-01,north\n"
        "102, John Roe ,N/A,2026-03-02,NORTH\n"
        "103, -, 50.00, 2026-03-03, South\n",
        encoding="utf-8",
    )
    extract_out = tmp_path / "extracted.parquet"
    cleaned_out = tmp_path / "cleaned.parquet"

    lf = run_pipeline(
        csv_path,
        output_path=cleaned_out,
        extract_path=extract_out,
        config=TransformConfig(),
    )
    result = lf.collect()

    assert cleaned_out.exists()
    assert extract_out.exists()
    assert result.height == 3
    assert result.columns == ["order_id", "customer", "amount", "order_date", "region"]
    assert sum(result.null_count().row(0)) == 0
    assert result.schema["amount"] == pl.Float64
    assert result.schema["order_date"] == pl.Date


def test_run_pipeline_on_repo_sample_sales(tmp_path: Path):
    sample = ROOT_DIR / "user" / "inputs" / "raw" / "sample_sales.csv"
    if not sample.exists():
        pytest.skip("sample_sales.csv not present")

    out_pq = tmp_path / "sales_cleaned.parquet"
    result = run_pipeline(sample, output_path=out_pq, extract_path=None).collect()
    assert out_pq.exists()
    assert result.height > 0
    assert sum(result.null_count().row(0)) == 0


def test_transformation_page_ui_creates_transformed_data_db(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.transformation import TransformationPage

    raw_dir = tmp_path / "raw_parquets"
    raw_dir.mkdir(parents=True)
    src_pq = raw_dir / "orders.parquet"
    pl.DataFrame({
        "Order ID": [1, 1, 2],
        "Amount ($)": ["$10.00", "$10.00", "N/A"],
        "Region": ["west", "west", "WEST"],
    }).write_parquet(src_pq)

    app = QApplication.instance() or QApplication([])
    page = TransformationPage(extractors_dir=tmp_path)
    assert not (tmp_path / "transformed_data").exists()
    assert page.selected_parquet_path == src_pq

    emitted: list[dict] = []
    page.transformation_completed.connect(emitted.append)
    page._on_run_transform()

    deadline = time.monotonic() + 10.0
    while page._worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()

    transformed_dir = tmp_path / "transformed_data"
    assert transformed_dir.is_dir()
    saved_files = list(transformed_dir.glob("*.parquet"))
    assert len(saved_files) == 1
    assert emitted and emitted[0]["database"] == "transformed_data"

    saved_df = pl.read_parquet(saved_files[0])
    assert saved_df.columns == ["order_id", "amount", "region"]
    assert saved_df.height == 2
    assert sum(saved_df.null_count().row(0)) == 0
    assert page.preview_model.rowCount() == 2

    page._cancel_workers()
    page.close()

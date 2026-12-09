"""Heuristic + optional AI transformation planner for EDETH."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import polars as pl


@dataclass
class TransformPlan:
    """Declarative plan consumed by the EDETH tabular transformer."""

    labels: dict[str, dict[str, str]] = field(default_factory=dict)
    nulls: dict[str, Any] = field(default_factory=dict)
    rules: dict[str, Any] = field(default_factory=dict)


def _suggest_label_canonicalization(df: pl.DataFrame) -> dict[str, dict[str, str]]:
    """Collapse case/whitespace duplicates in low-cardinality string columns to most common form."""
    labels: dict[str, dict[str, str]] = {}
    if df.height == 0:
        return labels

    for col, dtype in df.schema.items():
        if dtype != pl.String:
            continue
        non_null = df.get_column(col).drop_nulls()
        if non_null.is_empty() or non_null.n_unique() > 50:
            continue

        counts = (
            non_null.to_frame("val")
            .group_by("val")
            .len()
            .sort("len", descending=True)
        )
        groups: dict[str, list[str]] = {}
        for val in counts["val"].to_list():
            key = " ".join(str(val).strip().lower().split())
            groups.setdefault(key, []).append(str(val))

        col_map: dict[str, str] = {}
        for key, variants in groups.items():
            if len(variants) > 1:
                canonical = variants[0]
                for variant in variants[1:]:
                    col_map[variant] = canonical
        if col_map:
            labels[col] = col_map

    return labels


def get_ai_transform_plan(data: pl.LazyFrame | pl.DataFrame) -> TransformPlan:
    """Inspect tabular data and produce a deterministic TransformPlan."""
    lf = data if isinstance(data, pl.LazyFrame) else data.lazy()
    sample = lf.head(5_000).collect()
    return TransformPlan(
        labels=_suggest_label_canonicalization(sample),
        nulls={},
        rules={},
    )

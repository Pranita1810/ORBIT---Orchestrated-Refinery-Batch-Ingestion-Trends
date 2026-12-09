from pathlib import Path
import polars as pl


class DataProfiler:

    def __init__(self, df: pl.DataFrame, file_path=None):
        self.df = df
        self.file_path = Path(file_path) if file_path else None

        if not isinstance(df, pl.DataFrame):
            raise TypeError("Expected a Polars DataFrame")

    @staticmethod
    def clean(value):
        if value is None:
            return None
        if hasattr(value, "item"):
            try:
                return value.item()
            except (ValueError, TypeError):
                pass
        return value

    # ---------------- OVERVIEW ----------------

    def overview(self):

        rows, columns = self.df.shape

        null_counts = self.df.null_count().row(0)
        total_cells = rows * columns
        missing = sum(null_counts)

        duplicated = int(self.df.is_duplicated().sum())

        completeness = (
            1 - missing / total_cells
            if total_cells else 1
        )

        uniqueness = (
            1 - duplicated / rows
            if rows else 1
        )

        quality = (
            (completeness * 0.7 + uniqueness * 0.3) * 100
        )

        return {
            "total_rows": rows,
            "total_columns": columns,
            "missing_values": missing,
            "missing_percentage": (
                missing / total_cells * 100
                if total_cells else 0
            ),
            "duplicated_rows": duplicated,
            "data_quality": round(quality, 2),
            "memory_usage_bytes": self.df.estimated_size(),
            "file_size_bytes": (
                self.file_path.stat().st_size
                if self.file_path and self.file_path.is_file()
                else None
            ),
            "column_relations": self.column_relations()
        }

    # ---------------- COLUMN PROFILING ----------------

    def column_profile(self, top_n=10):

        results = {}

        for name, dtype in self.df.schema.items():

            series = self.df.get_column(name)

            profile = {
                "data_type": str(dtype),
                "null_count": series.null_count(),
                "unique_count": series.n_unique(),
                "null_percentage": (
                    series.null_count() / len(series) * 100
                    if len(series) else 0
                )
            }

            if dtype.is_numeric():

                profile.update({
                    "mean": self.clean(series.mean()),
                    "median": self.clean(series.median()),
                    "mode": [
                        self.clean(v)
                        for v in series.mode().head(top_n).to_list()
                    ],
                    "min": self.clean(series.min()),
                    "max": self.clean(series.max()),
                    "std": self.clean(series.std()),
                    "quantiles": {
                        "25%": self.clean(series.quantile(0.25)),
                        "50%": self.clean(series.quantile(0.50)),
                        "75%": self.clean(series.quantile(0.75))
                    }
                })

            elif dtype == pl.String:

                profile.update({
                    "min_length": self.clean(
                        series.str.len_chars().min()
                    ),
                    "max_length": self.clean(
                        series.str.len_chars().max()
                    ),
                    "categories": (
                        self.df.group_by(name)
                        .len()
                        .sort("len", descending=True)
                        .head(top_n)
                        .to_dicts()
                    )
                })

            results[name] = profile

        return results

    # ---------------- COLUMN RELATIONS ----------------

    def column_relations(self):

        numeric_columns = [
            name
            for name, dtype in self.df.schema.items()
            if dtype.is_numeric()
        ]

        if len(numeric_columns) < 2:
            return {}

        matrix = self.df.select(numeric_columns).corr()

        return {
            column: {
                other: self.clean(value)
                for other, value in zip(
                    numeric_columns,
                    matrix.row(index)
                )
            }
            for index, column in enumerate(numeric_columns)
        }

    # ---------------- ISSUE DETECTION ----------------

    def detect_issues(self, rules=None):

        rules = rules or {}
        issues = []

        # IQR OUTLIERS
        for name, dtype in self.df.schema.items():

            if not dtype.is_numeric():
                continue

            series = self.df.get_column(name).drop_nulls()

            if series.is_empty():
                continue

            q1 = series.quantile(0.25)
            q3 = series.quantile(0.75)

            if q1 is None or q3 is None:
                continue

            iqr = q3 - q1
            lower = q1 - 1.5 * iqr
            upper = q3 + 1.5 * iqr

            count = int(
                ((series < lower) | (series > upper)).sum()
            )

            if count:
                issues.append({
                    "column": name,
                    "issue": "outliers",
                    "method": "IQR",
                    "count": count,
                    "lower_bound": lower,
                    "upper_bound": upper
                })

        # CONFIGURABLE VALIDATION RULES
        for name, rule in rules.items():

            if name not in self.df.columns:
                continue

            series = self.df.get_column(name)

            if "allowed" in rule:
                invalid = ~series.is_in(rule["allowed"])

            elif "regex" in rule:
                invalid = ~series.cast(pl.String).str.contains(
                    rule["regex"]
                )

            elif "min" in rule or "max" in rule:
                invalid = pl.lit(False)

                if "min" in rule:
                    invalid = invalid | (series < rule["min"])

                if "max" in rule:
                    invalid = invalid | (series > rule["max"])

            else:
                continue

            invalid = invalid.fill_null(False)
            count = int(invalid.sum())

            if count:
                issues.append({
                    "column": name,
                    "issue": "invalid_format_or_value",
                    "count": count
                })

        return issues

    # ---------------- YDATA PROFILING REPORT ----------------

    def generate_report(
        self,
        output_path="data_profile.html",
        sample_size=100_000
    ):

        from ydata_profiling import ProfileReport

        sample = (
            self.df.sample(n=min(sample_size, len(self.df)), seed=42)
            if len(self.df) > sample_size
            else self.df
        )

        report = ProfileReport(
            sample.to_pandas(),
            title="EDETH Data Profiling Report",
            explorative=True
        )

        report.to_file(output_path)

        return output_path

"""orbit Analytics Page (Analytics -> Dashboard)
================================================
Simple, static, zero-AI analytical dashboard template:
- Pick a Database & Parquet table and click Analyze
- Shows 4 KPI summary cards + numeric column metrics table
- If a Date column exists → builds a Line Chart trend over time
- If NO Date column exists → falls back to a Bar Chart / Histogram of another column
"""
from __future__ import annotations

import math
from pathlib import Path
import sys
from typing import Any

import polars as pl
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.transformer.extractors.main import DEFAULT_DATABASE, list_database_folders
from frontend.pages.data_ingestion import LoadingBanner, _AsyncTaskWorker
from frontend.theme import (
    F,
    LIGHT,
    NORMAL,
    QSS,
    T,
    Card,
    GhostButton,
    PrimaryButton,
    badge,
    label,
    page_header,
    qc,
    scrollable,
)

EXTRACTORS_DIR = ROOT_DIR / "engines" / "transformer" / "extractors"
CYAN = "#5ec2f2"

TABLE_QSS = (
    f"QTableView {{ background: {T.INSET_TOP}; border: 1px solid {T.LINE}; border-radius: 12px;"
    f" color: {T.TEXT}; selection-background-color: {T.ACCENT_LIGHT}; selection-color: {T.TEXT}; font-size: 12px; }}"
    f"QTableView::item {{ padding: 6px 10px; border-bottom: 1px solid {T.LINE}; }}"
    f"QHeaderView::section {{ background: {T.SURFACE2}; color: {T.ACCENT_HI}; font-weight: 600; font-size: 11px;"
    f" border: none; border-bottom: 1px solid {T.LINE2}; padding: 8px 10px; }}"
)


def _fmt_num(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return "—"
    try:
        v = float(val)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(v) or math.isinf(v):
        return "—"
    av = abs(v)
    if av >= 1_000_000_000:
        return f"{v / 1_000_000_000:.2f}B"
    if av >= 1_000_000:
        return f"{v / 1_000_000:.2f}M"
    if av >= 10_000:
        return f"{v:,.0f}"
    if av >= 100:
        return f"{v:,.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"


def _is_id_col(name: str) -> bool:
    norm = name.strip().lower()
    return norm in {"id", "index", "idx", "row_id", "row_num", "seq"} or norm.endswith("_id")


def _is_num_dtype(dt: pl.DataType) -> bool:
    return bool(dt.is_numeric()) and dt != pl.Boolean


def _detect_date_col(lf: pl.LazyFrame, schema: dict[str, pl.DataType]) -> str | None:
    for col, dt in schema.items():
        if dt in (pl.Date, pl.Datetime):
            return col
    # Also check string columns whose name hints at a date
    for col, dt in schema.items():
        if dt == pl.String and any(k in col.lower() for k in ("date", "time", "created", "timestamp")):
            sample = lf.select(pl.col(col)).drop_nulls().head(30).collect()[col]
            if not sample.is_empty():
                parsed = sample.str.to_date(strict=False)
                if parsed.null_count() < len(sample) * 0.5:
                    return col
    return None


def _pick_metric_col(num_cols: list[str]) -> str | None:
    candidates = [c for c in num_cols if not _is_id_col(c)]
    if not candidates:
        return None
    for kw in ("revenue", "sales", "amount", "total", "profit", "price", "value", "score", "rating", "qty", "units"):
        for c in candidates:
            if kw in c.lower():
                return c
    return candidates[0]


def _build_bar_chart(
    lf: pl.LazyFrame,
    cat_col: str,
    metric_col: str | None,
    *,
    title: str,
    top_n: int = 8,
) -> dict[str, Any]:
    if metric_col:
        q = (
            lf.select([
                pl.col(cat_col).cast(pl.String, strict=False).fill_null("(null)").alias("_c"),
                pl.col(metric_col).cast(pl.Float64, strict=False).alias("_v"),
            ])
            .drop_nulls(subset=["_v"])
            .filter(pl.col("_v").is_finite())
            .group_by("_c")
            .agg(pl.col("_v").sum().alias("_y"))
            .sort("_y", descending=True)
            .head(top_n)
            .collect()
        )
        subtitle = f"Sum({metric_col}) by {cat_col} (Top {top_n})"
    else:
        q = (
            lf.select(pl.col(cat_col).cast(pl.String, strict=False).fill_null("(null)").alias("_c"))
            .group_by("_c")
            .agg(pl.len().cast(pl.Float64).alias("_y"))
            .sort("_y", descending=True)
            .head(top_n)
            .collect()
        )
        subtitle = f"Row count by {cat_col} (Top {top_n})"

    return {
        "kind": "bar",
        "title": title,
        "subtitle": subtitle,
        "labels": [str(r[0]) for r in q.iter_rows()],
        "values": [float(r[1]) for r in q.iter_rows()],
    }


def _build_histogram(lf: pl.LazyFrame, col: str, *, title: str, bins: int = 10) -> dict[str, Any]:
    s = (
        lf.select(pl.col(col).cast(pl.Float64, strict=False).alias("_x"))
        .drop_nulls()
        .filter(pl.col("_x").is_finite())
        .collect()["_x"]
    )
    if s.is_empty():
        return {"kind": "bar", "title": title, "subtitle": f"No numeric values in {col}", "labels": [], "values": []}
    lo, hi = float(s.min()), float(s.max())
    if hi <= lo:
        return {
            "kind": "bar",
            "title": title,
            "subtitle": f"All values equal {_fmt_num(lo)}",
            "labels": [_fmt_num(lo)],
            "values": [float(len(s))],
        }
    width = (hi - lo) / bins
    b_df = (
        s.to_frame("_x")
        .with_columns(((pl.col("_x") - lo) / width).floor().cast(pl.Int32).clip(0, bins - 1).alias("_b"))
        .group_by("_b")
        .len()
    )
    counts = [0.0] * bins
    for b_idx, cnt in b_df.iter_rows():
        counts[int(b_idx)] = float(cnt)
    labels = [f"{_fmt_num(lo + i * width)}–{_fmt_num(lo + (i + 1) * width)}" for i in range(bins)]
    return {
        "kind": "bar",
        "title": title,
        "subtitle": f"{len(s):,} values across {bins} bins",
        "labels": labels,
        "values": counts,
    }


# ════════════════════════════════════════════════════════════════════════════
#  STATIC DASHBOARD DATA BUILDER
# ════════════════════════════════════════════════════════════════════════════
def build_static_dashboard(parquet_path: Path) -> dict[str, Any]:
    """Compute a static analytical dashboard directly from a Parquet file via Polars."""
    lf = pl.scan_parquet(parquet_path)
    schema = dict(lf.collect_schema())
    total_rows = int(lf.select(pl.len()).collect().item())
    total_cols = len(schema)

    num_cols = [c for c, dt in schema.items() if _is_num_dtype(dt)]
    cat_cols = [c for c, dt in schema.items() if dt == pl.String and not _is_id_col(c)]
    date_col = _detect_date_col(lf, schema)
    metric_col = _pick_metric_col(num_cols)

    # 1. Numeric metrics table (exact stats over full dataset)
    numeric_metrics: list[list[str]] = []
    metric_stats: dict[str, Any] = {}
    for col in [c for c in num_cols if not _is_id_col(c)][:15]:
        s = lf.select(pl.col(col).cast(pl.Float64, strict=False).alias("_v")).drop_nulls().filter(pl.col("_v").is_finite())
        cnt, s_sum, s_mean, s_min, s_med, s_max = s.select([
            pl.len().alias("cnt"),
            pl.col("_v").sum().alias("sum"),
            pl.col("_v").mean().alias("mean"),
            pl.col("_v").min().alias("min"),
            pl.col("_v").median().alias("med"),
            pl.col("_v").max().alias("max"),
        ]).collect().row(0)
        numeric_metrics.append([
            col,
            f"{int(cnt):,}",
            _fmt_num(s_sum),
            _fmt_num(s_mean),
            _fmt_num(s_min),
            _fmt_num(s_med),
            _fmt_num(s_max),
        ])
        if col == metric_col:
            metric_stats = {"sum": s_sum, "mean": s_mean, "min": s_min, "max": s_max, "count": cnt}

    # 2. Primary chart: Line Chart IF date column exists; else Bar/Histogram of another column
    if date_col:
        dt_type = schema[date_col]
        d_expr = (
            pl.col(date_col).cast(pl.Date)
            if dt_type in (pl.Date, pl.Datetime)
            else pl.col(date_col).str.to_date(strict=False)
        )
        if metric_col:
            ts = (
                lf.select([d_expr.alias("_dt"), pl.col(metric_col).cast(pl.Float64, strict=False).alias("_v")])
                .drop_nulls()
                .filter(pl.col("_v").is_finite())
                .group_by("_dt")
                .agg(pl.col("_v").sum().alias("_y"))
                .sort("_dt")
                .collect()
            )
            sub = f"Sum({metric_col}) over {date_col}"
        else:
            ts = (
                lf.select(d_expr.alias("_dt"))
                .drop_nulls()
                .group_by("_dt")
                .agg(pl.len().cast(pl.Float64).alias("_y"))
                .sort("_dt")
                .collect()
            )
            sub = f"Record count over {date_col}"

        if ts.height > 40:
            step = max(1, math.ceil(ts.height / 40))
            ts = (
                ts.with_row_index("_idx")
                .with_columns((pl.col("_idx") // step).alias("_g"))
                .group_by("_g")
                .agg([pl.col("_dt").last().alias("_dt"), pl.col("_y").mean().alias("_y")])
                .sort("_g")
            )
        primary_chart = {
            "kind": "line",
            "title": f"Trend Over Time ({date_col})",
            "subtitle": f"{sub} · {ts.height} points",
            "labels": [str(r[0]) for r in ts.select(["_dt", "_y"]).iter_rows()],
            "values": [float(r[1]) for r in ts.select(["_dt", "_y"]).iter_rows()],
        }
    elif cat_cols:
        primary_chart = _build_bar_chart(lf, cat_cols[0], metric_col, title=f"Top {cat_cols[0]}")
    elif metric_col:
        primary_chart = _build_histogram(lf, metric_col, title=f"{metric_col} Distribution")
    else:
        primary_chart = {
            "kind": "bar",
            "title": "Overview",
            "subtitle": "No date, category, or numeric columns found",
            "labels": [],
            "values": [],
        }

    # 3. Secondary chart: Category breakdown (avoid repeating primary column)
    other_cats = [c for c in cat_cols if c != date_col and f"Top {c}" != primary_chart["title"]]
    if other_cats:
        secondary_chart = _build_bar_chart(lf, other_cats[0], metric_col, title=f"Top {other_cats[0]}")
    elif len([c for c in num_cols if not _is_id_col(c)]) >= 2:
        sec_num = [c for c in num_cols if not _is_id_col(c) and c != metric_col][0]
        secondary_chart = _build_histogram(lf, sec_num, title=f"{sec_num} Distribution")
    elif metric_col:
        secondary_chart = _build_histogram(lf, metric_col, title=f"{metric_col} Distribution")
    else:
        secondary_chart = {"kind": "bar", "title": "Breakdown", "subtitle": "No extra columns", "labels": [], "values": []}

    # 4. Third chart: Numeric distribution histogram
    if metric_col:
        dist_chart = _build_histogram(lf, metric_col, title=f"{metric_col} Distribution")
    else:
        dist_chart = {"kind": "bar", "title": "Distribution", "subtitle": "No numeric columns", "labels": [], "values": []}

    return {
        "dataset": parquet_path.stem,
        "rows": total_rows,
        "cols": total_cols,
        "date_col": date_col,
        "metric_col": metric_col,
        "metric_stats": metric_stats,
        "primary_chart": primary_chart,
        "secondary_chart": secondary_chart,
        "dist_chart": dist_chart,
        "numeric_metrics": numeric_metrics,
    }


# ════════════════════════════════════════════════════════════════════════════
#  STATIC CHART WIDGET (LINE OR BAR)
# ════════════════════════════════════════════════════════════════════════════
class StaticChartCard(Card):
    """Minimal static card rendering either a clean Line Chart or Bar Chart."""

    def __init__(self, parent=None):
        super().__init__(radius=18)
        if parent is not None:
            self.setParent(parent)
        self._chart: dict[str, Any] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)

        head = QHBoxLayout()
        self.lbl_title = label("—", 11.2, T.TEXT, QFont.Weight.DemiBold)
        self.lbl_badge = badge("CHART", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.0)
        head.addWidget(self.lbl_title)
        head.addStretch()
        head.addWidget(self.lbl_badge)
        lay.addLayout(head)

        self.lbl_sub = label("", 7.8, T.MUTED, LIGHT)
        lay.addWidget(self.lbl_sub)

        self._canvas = _ChartPlot(self)
        lay.addWidget(self._canvas, 1)

    def set_chart(self, chart: dict[str, Any]):
        self._chart = chart or {}
        kind = str(self._chart.get("kind") or "bar").upper()
        self.lbl_title.setText(str(self._chart.get("title") or "Chart"))
        self.lbl_sub.setText(str(self._chart.get("subtitle") or ""))
        self.lbl_badge.setText(kind)
        self._canvas.set_chart(self._chart)


class _ChartPlot(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._chart: dict[str, Any] = {}

    def set_chart(self, chart: dict[str, Any]):
        self._chart = chart or {}
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        labels = [str(x) for x in (self._chart.get("labels") or [])]
        values = [float(v) for v in (self._chart.get("values") or [])]

        if not labels or not values:
            p.setFont(F(8.6, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(10, 10, w - 20, h - 20), Qt.AlignCenter, "No data available")
            return

        if self._chart.get("kind") == "line" and len(values) >= 2:
            self._draw_line(p, w, h, labels, values)
        else:
            self._draw_bars(p, w, h, labels, values)

    def _draw_line(self, p: QPainter, w: float, h: float, labels: list[str], values: list[float]):
        pad_l, pad_r, pad_t, pad_b = 54.0, 16.0, 16.0, 30.0
        pw, ph = max(40.0, w - pad_l - pad_r), max(40.0, h - pad_t - pad_b)
        lo, hi = min(values), max(values)
        if hi <= lo:
            lo -= 1.0
            hi += 1.0
        else:
            span = (hi - lo) * 0.1
            lo -= span
            hi += span

        for step in range(4):
            gy = pad_t + (step / 3.0) * ph
            gv = hi - (step / 3.0) * (hi - lo)
            p.setPen(QPen(qc(T.LINE, 0.7), 1))
            p.drawLine(QPointF(pad_l, gy), QPointF(pad_l + pw, gy))
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, _fmt_num(gv))

        pts = [
            QPointF(pad_l + (i / max(1, len(values) - 1)) * pw, pad_t + ph - ((v - lo) / (hi - lo)) * ph)
            for i, v in enumerate(values)
        ]
        area = QPainterPath(pts[0])
        for pt in pts[1:]:
            area.lineTo(pt)
        area.lineTo(QPointF(pts[-1].x(), pad_t + ph))
        area.lineTo(QPointF(pts[0].x(), pad_t + ph))
        area.closeSubpath()
        grad = QLinearGradient(0, pad_t, 0, pad_t + ph)
        grad.setColorAt(0.0, qc(CYAN, 0.28))
        grad.setColorAt(1.0, qc(CYAN, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawPath(area)

        path = QPainterPath(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        p.setPen(QPen(QColor(CYAN), 2.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

        p.setFont(F(7.2, LIGHT))
        p.setPen(QColor(T.MUTED))
        for idx in (0, len(labels) // 2, len(labels) - 1):
            p.drawText(QRectF(pts[idx].x() - 40, pad_t + ph + 6, 80, 16), Qt.AlignCenter, labels[idx][:12])

    def _draw_bars(self, p: QPainter, w: float, h: float, labels: list[str], values: list[float]):
        pad_l, pad_r, pad_t, pad_b = 54.0, 14.0, 18.0, 34.0
        pw, ph = max(40.0, w - pad_l - pad_r), max(40.0, h - pad_t - pad_b)
        hi = max(values)
        lo = min(0.0, min(values))
        if hi <= lo:
            hi = lo + 1.0

        for step in range(4):
            gy = pad_t + (step / 3.0) * ph
            gv = hi - (step / 3.0) * (hi - lo)
            p.setPen(QPen(qc(T.LINE, 0.7), 1))
            p.drawLine(QPointF(pad_l, gy), QPointF(pad_l + pw, gy))
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, _fmt_num(gv))

        zero_y = pad_t + ph - ((0.0 - lo) / (hi - lo)) * ph
        slot_w = pw / max(1, len(values))
        bar_w = max(8.0, slot_w * 0.68)
        for i, (lbl, val) in enumerate(zip(labels, values)):
            vy = pad_t + ph - ((val - lo) / (hi - lo)) * ph
            ty, bh = min(vy, zero_y), max(2.0, abs(zero_y - vy))
            bx = pad_l + i * slot_w + (slot_w - bar_w) / 2.0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.PALETTE[i % len(T.PALETTE)]))
            p.drawRoundedRect(QRectF(bx, ty, bar_w, bh), 4.0, 4.0)

            p.setFont(F(6.9, NORMAL))
            p.setPen(QColor(T.TEXT))
            p.drawText(QRectF(bx - 6, max(2.0, ty - 14), bar_w + 12, 13), Qt.AlignCenter, _fmt_num(val))

            p.setFont(F(7.0, LIGHT))
            p.setPen(QColor(T.MUTED))
            short = p.fontMetrics().elidedText(lbl, Qt.ElideRight, int(slot_w + 2))
            p.drawText(QRectF(pad_l + i * slot_w, pad_t + ph + 6, slot_w, 20), Qt.AlignHCenter | Qt.AlignTop, short)


# ════════════════════════════════════════════════════════════════════════════
#  NUMERIC METRICS TABLE MODEL
# ════════════════════════════════════════════════════════════════════════════
class _MetricsTableModel(QAbstractTableModel):
    HEADERS = ["COLUMN", "COUNT", "SUM", "MEAN", "MIN", "MEDIAN", "MAX"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[list[str]] = []

    def set_rows(self, rows: list[list[str]]):
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        return self.HEADERS[section] if orientation == Qt.Horizontal else str(section + 1)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.DisplayRole:
            return self._rows[index.row()][index.column()]
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.INSET_TOP if index.row() % 2 == 0 else T.INSET_BOT))
        if role == Qt.ForegroundRole:
            return QBrush(qc(T.TEXT if index.column() == 0 else T.MUTED))
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        return None


# ════════════════════════════════════════════════════════════════════════════
#  ANALYTICS PAGE (STATIC TEMPLATE DASHBOARD)
# ════════════════════════════════════════════════════════════════════════════
class AnalyticsPage(QWidget):
    """Simple static analytical dashboard template."""

    def __init__(self, extractors_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.extractors_dir = Path(extractors_dir) if extractors_dir else EXTRACTORS_DIR
        self._worker: _AsyncTaskWorker | None = None
        self._gen = 0
        self.selected_database = DEFAULT_DATABASE
        self.selected_parquet_path: Path | None = None
        self._loaded_sig: tuple[str, int] | None = None
        self.last_dashboard: dict[str, Any] | None = None

        self._init_ui()
        self.refresh_databases()

        self.destroyed.connect(self._cancel_workers)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cancel_workers)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(16)

        self.btn_refresh = GhostButton("↻  REFRESH")
        self.btn_refresh.setFixedHeight(38)
        self.btn_refresh.clicked.connect(lambda: self.refresh_databases())

        self.btn_analyze = PrimaryButton("▶  LOAD DASHBOARD")
        self.btn_analyze.setFixedHeight(38)
        self.btn_analyze.clicked.connect(self.load_dashboard)

        act_w = QWidget()
        act_lay = QHBoxLayout(act_w)
        act_lay.setContentsMargins(0, 0, 0, 0)
        act_lay.setSpacing(10)
        act_lay.addWidget(self.btn_refresh)
        act_lay.addWidget(self.btn_analyze)

        root.addWidget(
            page_header(
                "ANALYTICS · DASHBOARD",
                "Analytical Dashboard",
                "Static overview: Line chart when a Date column exists, otherwise category bar chart + numeric metrics.",
                right=act_w,
            )
        )

        # Dataset selector strip
        sel_card = Card(radius=16)
        sl = QHBoxLayout(sel_card)
        sl.setContentsMargins(18, 12, 18, 12)
        sl.setSpacing(12)

        self.combo_db = QComboBox()
        self.combo_db.setFixedHeight(34)
        self.combo_db.currentTextChanged.connect(self._on_db_changed)

        self.combo_file = QComboBox()
        self.combo_file.setFixedHeight(34)
        self.combo_file.currentIndexChanged.connect(self._on_file_changed)

        self.lbl_status = badge("READY", bg=T.SURFACE2, fg=T.DIM, size=7.2)

        sl.addWidget(label("DATABASE", 7.6, T.DIM, NORMAL, 1.0))
        sl.addWidget(self.combo_db, 1)
        sl.addWidget(label("TABLE", 7.6, T.DIM, NORMAL, 1.0))
        sl.addWidget(self.combo_file, 2)
        sl.addWidget(self.lbl_status)
        root.addWidget(sel_card)

        self.loading_banner = LoadingBanner(self)
        root.addWidget(self.loading_banner)

        # KPI Cards Row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self._kpis: dict[str, Any] = {}
        self._kpi_subs: dict[str, Any] = {}
        for key, title in (
            ("shape", "DATASET SHAPE"),
            ("total", "PRIMARY METRIC TOTAL"),
            ("mean", "PRIMARY METRIC MEAN"),
            ("range", "PRIMARY METRIC RANGE"),
        ):
            kc = Card(radius=16)
            kl = QVBoxLayout(kc)
            kl.setContentsMargins(16, 12, 16, 12)
            kl.setSpacing(3)
            kl.addWidget(label(title, 7.2, T.DIM, NORMAL, 0.9))
            v = label("—", 14.5, T.TEXT, QFont.Weight.Bold)
            s = label("Click Load Dashboard", 7.6, T.MUTED, LIGHT)
            kl.addWidget(v)
            kl.addWidget(s)
            self._kpis[key] = v
            self._kpi_subs[key] = s
            kpi_row.addWidget(kc, 1)
        root.addLayout(kpi_row)

        # 2x2 Static Dashboard Grid
        grid = QGridLayout()
        grid.setSpacing(14)

        self.card_primary = StaticChartCard(self)
        self.card_secondary = StaticChartCard(self)
        self.card_dist = StaticChartCard(self)

        # Card 4: Numeric Column Metrics Table
        metrics_card = Card(radius=18)
        ml = QVBoxLayout(metrics_card)
        ml.setContentsMargins(18, 14, 18, 14)
        ml.setSpacing(8)
        m_head = QHBoxLayout()
        m_head.addWidget(label("Numeric Column Metrics", 11.2, T.TEXT, QFont.Weight.DemiBold))
        m_head.addStretch()
        m_head.addWidget(badge("EXACT STATS", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.0))
        ml.addLayout(m_head)

        self.metrics_model = _MetricsTableModel(self)
        self.metrics_table = QTableView()
        self.metrics_table.setModel(self.metrics_model)
        self.metrics_table.setStyleSheet(TABLE_QSS)
        self.metrics_table.setMinimumHeight(210)
        self.metrics_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.metrics_table.verticalHeader().setVisible(False)
        ml.addWidget(self.metrics_table, 1)

        grid.addWidget(self.card_primary, 0, 0)
        grid.addWidget(self.card_secondary, 0, 1)
        grid.addWidget(self.card_dist, 1, 0)
        grid.addWidget(metrics_card, 1, 1)
        root.addLayout(grid, 1)

    # ── Databases ────────────────────────────────────────────────────────────
    def refresh_databases(self, select_db: str | None = None):
        dbs = list_database_folders(self.extractors_dir)
        target = select_db or self.selected_database
        if target not in dbs:
            target = dbs[0] if dbs else DEFAULT_DATABASE
        self.selected_database = target

        self.combo_db.blockSignals(True)
        self.combo_db.clear()
        self.combo_db.addItems(dbs)
        idx = self.combo_db.findText(target)
        if idx >= 0:
            self.combo_db.setCurrentIndex(idx)
        self.combo_db.blockSignals(False)
        self._load_files_for_db(self.selected_database)

    def _load_files_for_db(self, db_name: str):
        prev = self.selected_parquet_path
        db_dir = self.extractors_dir / db_name
        files = sorted(db_dir.glob("*.parquet"), key=lambda p: p.stat().st_mtime, reverse=True) if db_dir.exists() else []

        self.combo_file.blockSignals(True)
        self.combo_file.clear()
        if files:
            for p in files:
                self.combo_file.addItem(p.name, str(p))
            self.combo_file.setCurrentIndex(files.index(prev) if (prev and prev in files) else 0)
            self.combo_file.setEnabled(True)
        else:
            self.combo_file.addItem("No Parquet tables", "")
            self.combo_file.setEnabled(False)
        self.combo_file.blockSignals(False)
        self._on_file_changed(self.combo_file.currentIndex())

    def _on_db_changed(self, db_name: str):
        if db_name:
            self.selected_database = db_name
            self.selected_parquet_path = None
            self._loaded_sig = None
            self._load_files_for_db(db_name)

    def _on_file_changed(self, idx: int):
        data = self.combo_file.itemData(idx) if idx >= 0 else None
        if not data:
            self.selected_parquet_path = None
            self._loaded_sig = None
            self.btn_analyze.setEnabled(False)
            self.lbl_status.setText("NO TABLE")
            return
        path = Path(str(data))
        self.selected_parquet_path = path
        self.btn_analyze.setEnabled(True)
        sig = (str(path), path.stat().st_mtime_ns) if path.exists() else None
        if sig is not None and sig == self._loaded_sig and self.last_dashboard is not None:
            return
        self.lbl_status.setText("READY")

    # ── Execution ────────────────────────────────────────────────────────────
    def _cancel_workers(self):
        self._gen += 1
        self.loading_banner.stop()
        w, self._worker = self._worker, None
        if w is not None:
            w.cancel()
            if w.isRunning():
                w.wait(2000)
            w.deleteLater()

    def load_dashboard(self):
        if self.selected_parquet_path is None or not self.selected_parquet_path.exists():
            return
        path = self.selected_parquet_path
        sig = (str(path), path.stat().st_mtime_ns)

        self._cancel_workers()
        gen = self._gen
        self.btn_analyze.setEnabled(False)
        self.lbl_status.setText("LOADING")
        self.loading_banner.start(f"Building dashboard for {path.name}...")

        def _done(g, data, exc):
            if self._worker is not None and self._worker.generation == g:
                w, self._worker = self._worker, None
                if w.isRunning():
                    w.wait(2000)
                w.deleteLater()
            if g != self._gen:
                return

            self.loading_banner.stop()
            self.btn_analyze.setEnabled(True)
            if exc is not None:
                self.lbl_status.setText("ERROR")
                return

            self._loaded_sig = sig
            self.last_dashboard = data
            self._render(data)

        worker = _AsyncTaskWorker(lambda _p, _c: build_static_dashboard(path), gen, self)
        worker.finished_task.connect(_done)
        self._worker = worker
        worker.start()

    def _render(self, d: dict[str, Any]):
        self.lbl_status.setText(f"{d['rows']:,} × {d['cols']}")
        metric = d.get("metric_col")
        ms = d.get("metric_stats") or {}

        self._kpis["shape"].setText(f"{d['rows']:,} × {d['cols']}")
        self._kpi_subs["shape"].setText(f"Date col: {d['date_col'] or 'None (using bar)'}")

        self._kpis["total"].setText(_fmt_num(ms.get("sum")) if metric else "—")
        self._kpi_subs["total"].setText(f"Metric: {metric or 'No numeric column'}")

        self._kpis["mean"].setText(_fmt_num(ms.get("mean")) if metric else "—")
        self._kpi_subs["mean"].setText(f"Count: {int(ms['count']):,}" if ms.get("count") is not None else "—")

        self._kpis["range"].setText(
            f"{_fmt_num(ms.get('min'))} – {_fmt_num(ms.get('max'))}" if metric else "—"
        )
        self._kpi_subs["range"].setText("Min – Max")

        self.card_primary.set_chart(d["primary_chart"])
        self.card_secondary.set_chart(d["secondary_chart"])
        self.card_dist.set_chart(d["dist_chart"])
        self.metrics_model.set_rows(d["numeric_metrics"])


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    win = QWidget()
    win.setWindowTitle("ORBIT — Analytical Dashboard")
    win.resize(1240, 820)
    win.setStyleSheet(f"background-color: {T.BG};")
    lay = QVBoxLayout(win)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(scrollable(AnalyticsPage()))
    win.show()
    sys.exit(app.exec())

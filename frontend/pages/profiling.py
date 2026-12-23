"""orbit Profiling Page (MyWarehouse -> Profiling)
=================================================
Select a Parquet file across databases and run profiling powered by
`engines/transformer/profiling/profiling_main.py` (`DataProfiler`):
- Runs `DataProfiler` off the GUI thread via `_AsyncTaskWorker` + `LoadingBanner`
- Displays overview KPI cards, max 2 custom QPainter diagrams, column stats table,
  and detected IQR outlier / validation issues
- Supports HTML report extraction via `DataProfiler.generate_report(...)`
"""
from __future__ import annotations

import math
import sys
from datetime import datetime
from pathlib import Path

import polars as pl
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog,
                               QHBoxLayout, QHeaderView, QLabel,
                               QPlainTextEdit, QSizePolicy, QStackedWidget,
                               QTableView, QVBoxLayout, QWidget)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from frontend.pages.data_ingestion import LoadingBanner, _AsyncTaskWorker
from frontend.theme import (F, LIGHT, NORMAL, QSS, T, Card, GhostButton,
                            PrimaryButton, RetroButton, badge, clamp, inset,
                            label, mix, page_header, qc, raised, scrollable)

DEFAULT_DATABASE = "raw_parquets"
EXTRACTORS_DIR = ROOT_DIR / "engines" / "transformer" / "extractors"
REPORTS_DIR = ROOT_DIR / "user" / "deliverables" / "reports"


def _fmt_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "—"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _fmt_num(val) -> str:
    if val is None:
        return "—"
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return "—"
        if abs(val) >= 1000:
            return f"{val:,.2f}"
        return f"{val:.3f}".rstrip("0").rstrip(".") or "0"
    if isinstance(val, int):
        return f"{val:,}"
    return str(val)


def _list_database_folders(root: Path) -> list[str]:
    root.mkdir(parents=True, exist_ok=True)
    (root / DEFAULT_DATABASE).mkdir(parents=True, exist_ok=True)
    folders = sorted(
        p.name for p in root.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_"))
    )
    if DEFAULT_DATABASE in folders:
        folders.remove(DEFAULT_DATABASE)
        folders.insert(0, DEFAULT_DATABASE)
    return folders


# ════════════════════════════════════════════════════════════════════════════
#  DIAGRAM 1: DATA QUALITY GAUGE & COLUMN COMPLETENESS BARS
# ════════════════════════════════════════════════════════════════════════════
class QualityCompletenessDiagram(QWidget):
    """Diagram 1: Overall quality radial gauge + per-column completeness bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._quality: float = 0.0
        self._missing_pct: float = 0.0
        self._bars: list[tuple[str, float]] = []  # (col_name, completeness_pct)

    def set_data(self, overview: dict, columns: dict):
        self._quality = float(overview.get("data_quality") or 0.0)
        self._missing_pct = float(overview.get("missing_percentage") or 0.0)
        bars: list[tuple[str, float]] = []
        for col_name, info in columns.items():
            null_pct = float(info.get("null_percentage") or 0.0)
            bars.append((str(col_name), clamp(100.0 - null_pct, 0.0, 100.0)))
        # Prioritize columns with lowest completeness first so issues stand out
        bars.sort(key=lambda item: item[1])
        self._bars = bars[:7]
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # Left side: Radial Quality Gauge
        gauge_w = min(175.0, w * 0.38)
        cx = gauge_w * 0.5
        cy = h * 0.52
        rad = min(gauge_w * 0.36, h * 0.33)
        ring_rect = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)

        p.setPen(QPen(qc(T.INSET_TOP), 11, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring_rect, 0, 360 * 16)

        q_col = T.POS if self._quality >= 85 else (T.WARN if self._quality >= 60 else T.NEG)
        p.setPen(QPen(qc(q_col), 11, Qt.SolidLine, Qt.RoundCap))
        span_deg = int(round(clamp(self._quality / 100.0, 0.0, 1.0) * 360.0))
        p.drawArc(ring_rect, 90 * 16, -span_deg * 16)

        p.setFont(F(15.0, QFont.Weight.Bold))
        p.setPen(QColor(T.TEXT))
        p.drawText(ring_rect, Qt.AlignCenter, f"{self._quality:.1f}%")

        p.setFont(F(7.4, NORMAL, 1.0))
        p.setPen(QColor(T.DIM))
        p.drawText(QRectF(4, cy + rad + 10, gauge_w - 8, 18), Qt.AlignCenter, "QUALITY SCORE")

        # Right side: Column Completeness Bars
        bx = gauge_w + 14.0
        bw = max(60.0, w - bx - 10.0)
        p.setFont(F(7.6, NORMAL, 1.0))
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(bx, 6, bw, 18), Qt.AlignLeft | Qt.AlignVCenter, "COLUMN COMPLETENESS (LOWEST FIRST)")

        if not self._bars:
            p.setFont(F(8.5, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(bx, 34, bw, h - 44), Qt.AlignCenter, "No columns to display")
            return

        top_y = 32.0
        row_h = min(29.0, (h - top_y - 8.0) / max(1, len(self._bars)))
        label_w = min(115.0, bw * 0.36)
        pct_w = 46.0
        track_x = bx + label_w + 8.0
        track_w = max(30.0, bw - label_w - pct_w - 14.0)

        for idx, (col, comp) in enumerate(self._bars):
            ry = top_y + idx * row_h
            p.setFont(F(8.0, LIGHT))
            p.setPen(QColor(T.TEXT))
            elided = p.fontMetrics().elidedText(col, Qt.ElideRight, int(label_w))
            p.drawText(QRectF(bx, ry, label_w, row_h), Qt.AlignLeft | Qt.AlignVCenter, elided)

            track = QRectF(track_x, ry + (row_h - 8.0) / 2.0, track_w, 8.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.INSET_TOP))
            p.drawRoundedRect(track, 4.0, 4.0)

            fill_w = track_w * clamp(comp / 100.0, 0.0, 1.0)
            if fill_w > 0.5:
                bar_col = T.POS if comp >= 95 else (T.ACCENT_HI if comp >= 75 else T.WARN)
                p.setBrush(QColor(bar_col))
                p.drawRoundedRect(QRectF(track.left(), track.top(), fill_w, 8.0), 4.0, 4.0)

            p.setFont(F(7.6, NORMAL))
            p.setPen(QColor(T.MUTED))
            p.drawText(QRectF(track.right() + 6.0, ry, pct_w, row_h), Qt.AlignRight | Qt.AlignVCenter, f"{comp:.0f}%")


# ════════════════════════════════════════════════════════════════════════════
#  DIAGRAM 2: SCATTER RELATION CHART (NUMERIC) OR CARDINALITY BARS
# ════════════════════════════════════════════════════════════════════════════
class RelationsOrCardinalityDiagram(QWidget):
    """Diagram 2: Easy-to-read scatter plot with trendline & correlation label, or cardinality bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(250)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._mode: str = "cardinality"  # "scatter" | "cardinality"
        self._df: pl.DataFrame | None = None
        self._num_cols: list[str] = []
        self._x_col: str = ""
        self._y_col: str = ""
        self._points: list[tuple[float, float]] = []
        self._total_pairs: int = 0
        self._r: float | None = None
        self._slope: float | None = None
        self._intercept: float | None = None
        self._empty_msg: str = "Not enough numeric pairs to display"
        self._card_bars: list[tuple[str, int, float]] = []  # (col_name, unique_count, ratio_pct)

    @staticmethod
    def _is_id_like(name: str) -> bool:
        norm = name.strip().lower()
        return norm in {"id", "index", "idx", "row_id"} or norm.endswith("_id")

    @staticmethod
    def _corr_summary(r: float | None) -> tuple[str, str]:
        if r is None or math.isnan(r) or math.isinf(r):
            return "No linear relation", T.DIM
        ar = abs(r)
        direction = "positive" if r >= 0 else "negative"
        if ar >= 0.7:
            return f"Strong {direction} (r = {r:+.2f})", (T.POS if r >= 0 else T.NEG)
        if ar >= 0.4:
            return f"Moderate {direction} (r = {r:+.2f})", (T.ACCENT_HI if r >= 0 else T.WARN)
        if ar >= 0.15:
            return f"Weak {direction} (r = {r:+.2f})", "#5ec2f2"
        return f"No clear relation (r = {r:+.2f})", T.MUTED

    def pick_best_pair(self, num_cols: list[str], overview: dict) -> tuple[str, str]:
        """Pick the most informative (x, y) numeric column pair by highest pairwise |r|."""
        if len(num_cols) < 2:
            return ("", "")
        preferred = [c for c in num_cols if not self._is_id_like(c)]
        pool = (preferred if len(preferred) >= 2 else num_cols)[:12]
        relations = overview.get("column_relations") or {}

        best_pair = (pool[0], pool[1])
        best_abs_r = -1.0
        for i, c1 in enumerate(pool):
            row_map = relations.get(c1) or {}
            for c2 in pool[i + 1:]:
                fv: float | None = None
                val = row_map.get(c2)
                if val is not None and not isinstance(val, bool):
                    try:
                        cand = float(val)
                        if not (math.isnan(cand) or math.isinf(cand)):
                            fv = cand
                    except (TypeError, ValueError):
                        pass
                if fv is None and self._df is not None:
                    pair_df = (
                        self._df.select([
                            pl.col(c1).cast(pl.Float64, strict=False).alias("_x"),
                            pl.col(c2).cast(pl.Float64, strict=False).alias("_y"),
                        ])
                        .drop_nulls()
                        .filter(pl.col("_x").is_finite() & pl.col("_y").is_finite())
                    )
                    if pair_df.height >= 2:
                        r_val = pair_df.select(pl.corr("_x", "_y")).item()
                        if r_val is not None and not (math.isnan(float(r_val)) or math.isinf(float(r_val))):
                            fv = float(r_val)
                if fv is not None and abs(fv) > best_abs_r:
                    best_abs_r = abs(fv)
                    best_pair = (c1, c2)
        return best_pair

    def set_data(self, overview: dict, columns: dict, df: pl.DataFrame | None = None) -> list[str]:
        """Configure scatter plot from DataFrame (falls back to cardinality if <2 numeric cols)."""
        num_cols = (
            [c for c, dt in df.schema.items() if dt.is_numeric() and dt != pl.Boolean]
            if df is not None
            else list((overview.get("column_relations") or {}).keys())
        )
        if df is not None and len(num_cols) >= 2:
            self._mode = "scatter"
            self._df = df.select(num_cols)
            self._num_cols = num_cols
            x_col, y_col = self.pick_best_pair(num_cols, overview)
            self.set_axes(x_col, y_col)
            return num_cols

        self._df = None
        self._num_cols = []
        total_rows = max(1, int(overview.get("total_rows") or 1))
        bars: list[tuple[str, int, float]] = []
        for col_name, info in columns.items():
            uniq = int(info.get("unique_count") or 0)
            ratio = clamp(uniq / total_rows * 100.0, 0.0, 100.0)
            bars.append((str(col_name), uniq, ratio))
        bars.sort(key=lambda item: item[2], reverse=True)
        self._mode = "cardinality"
        self._card_bars = bars[:7]
        self.update()
        return []

    def set_axes(self, x_col: str, y_col: str):
        """Recompute scatter points, exact pairwise Pearson r, and trendline for (x_col, y_col)."""
        self._x_col = x_col
        self._y_col = y_col
        self._points = []
        self._total_pairs = 0
        self._r = None
        self._slope = None
        self._intercept = None

        if self._df is None or not x_col or not y_col:
            self._empty_msg = "Select two numeric columns"
            self.update()
            return
        if x_col not in self._df.columns or y_col not in self._df.columns:
            self._empty_msg = "Column not found"
            self.update()
            return

        clean = (
            self._df.select([
                pl.col(x_col).cast(pl.Float64, strict=False).alias("_x"),
                pl.col(y_col).cast(pl.Float64, strict=False).alias("_y"),
            ])
            .drop_nulls()
            .filter(pl.col("_x").is_finite() & pl.col("_y").is_finite())
        )
        self._total_pairs = clean.height
        if clean.height < 2:
            self._empty_msg = f"Not enough valid pairs (found {clean.height})"
            self.update()
            return

        mx, my, sx, sy, r_val = clean.select([
            pl.col("_x").mean().alias("mx"),
            pl.col("_y").mean().alias("my"),
            pl.col("_x").std().alias("sx"),
            pl.col("_y").std().alias("sy"),
            pl.corr("_x", "_y").alias("r"),
        ]).row(0)

        if r_val is not None and not math.isnan(float(r_val)) and not math.isinf(float(r_val)):
            self._r = float(r_val)
            if sx and sy and float(sx) > 0:
                self._slope = self._r * (float(sy) / float(sx))
                self._intercept = float(my) - self._slope * float(mx)

        plot_df = clean.sample(n=300, seed=42) if clean.height > 300 else clean
        self._points = [(float(x), float(y)) for x, y in plot_df.iter_rows()]
        self.update()

    @property
    def selected_axes(self) -> tuple[str, str]:
        return self._x_col, self._y_col

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())

        if self._mode == "scatter":
            self._paint_scatter(p, w, h)
        else:
            self._paint_cardinality(p, w, h)

    def _paint_scatter(self, p: QPainter, w: float, h: float):
        # Top status line: plain-English correlation summary + sample count
        summary_txt, summary_col = self._corr_summary(self._r)
        p.setFont(F(7.8, NORMAL))
        p.setPen(QColor(summary_col))
        p.drawText(QRectF(4, 2, w * 0.68, 18), Qt.AlignLeft | Qt.AlignVCenter, summary_txt)

        if self._total_pairs > 0:
            shown_txt = (
                f"{len(self._points)} / {self._total_pairs:,} pts"
                if self._total_pairs > len(self._points)
                else f"{self._total_pairs:,} pts"
            )
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(w * 0.65, 2, w * 0.35 - 6, 18), Qt.AlignRight | Qt.AlignVCenter, shown_txt)

        if len(self._points) < 2:
            p.setFont(F(8.5, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(8, 28, w - 16, h - 36), Qt.AlignCenter, self._empty_msg)
            return

        xs = [pt[0] for pt in self._points]
        ys = [pt[1] for pt in self._points]
        x_lo, x_hi = min(xs), max(xs)
        y_lo, y_hi = min(ys), max(ys)

        if x_hi <= x_lo:
            x_lo -= 1.0
            x_hi += 1.0
        else:
            x_pad = (x_hi - x_lo) * 0.05
            x_lo -= x_pad
            x_hi += x_pad
        if y_hi <= y_lo:
            y_lo -= 1.0
            y_hi += 1.0
        else:
            y_pad = (y_hi - y_lo) * 0.06
            y_lo -= y_pad
            y_hi += y_pad

        pad_l, pad_r, pad_t, pad_b = 54.0, 14.0, 26.0, 38.0
        plot_w = max(40.0, w - pad_l - pad_r)
        plot_h = max(40.0, h - pad_t - pad_b)

        def _px(v: float) -> float:
            return pad_l + ((v - x_lo) / (x_hi - x_lo)) * plot_w

        def _py(v: float) -> float:
            return pad_t + plot_h - ((v - y_lo) / (y_hi - y_lo)) * plot_h

        # Plot frame
        plot_rect = QRectF(pad_l, pad_t, plot_w, plot_h)
        p.setPen(QPen(qc(T.LINE, 0.8), 1))
        p.setBrush(qc(T.INSET_TOP, 0.65))
        p.drawRoundedRect(plot_rect, 6.0, 6.0)

        # Gridlines with min/mid/max tick labels
        for i in range(3):
            frac = i / 2.0
            gy = pad_t + frac * plot_h
            gv = y_hi - frac * (y_hi - y_lo)
            if i == 1:
                p.setPen(QPen(qc(T.LINE, 0.7), 1))
                p.drawLine(QPointF(pad_l, gy), QPointF(pad_l + plot_w, gy))
            p.setFont(F(7.0, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, _fmt_num(gv))

            gx = pad_l + frac * plot_w
            gx_val = x_lo + frac * (x_hi - x_lo)
            if i == 1:
                p.setPen(QPen(qc(T.LINE, 0.45), 1))
                p.drawLine(QPointF(gx, pad_t), QPointF(gx, pad_t + plot_h))
            align = Qt.AlignLeft if i == 0 else (Qt.AlignRight if i == 2 else Qt.AlignCenter)
            tx = gx if i == 0 else (gx - 56 if i == 2 else gx - 28)
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(tx, pad_t + plot_h + 3, 56, 14), align | Qt.AlignVCenter, _fmt_num(gx_val))

        # Scatter points
        p.setPen(Qt.NoPen)
        p.setBrush(qc("#5ec2f2", 0.68))
        for x, y in self._points:
            p.drawEllipse(QPointF(_px(x), _py(y)), 3.4, 3.4)

        # Best-fit dashed trendline
        if self._slope is not None and self._intercept is not None:
            y1 = self._slope * x_lo + self._intercept
            y2 = self._slope * x_hi + self._intercept
            p.save()
            p.setClipRect(QRectF(pad_l, pad_t, plot_w, plot_h))
            p.setPen(QPen(QColor(T.ACCENT_HI), 2.0, Qt.DashLine))
            p.drawLine(QPointF(_px(x_lo), _py(y1)), QPointF(_px(x_hi), _py(y2)))
            p.restore()

        # X axis label
        p.setFont(F(7.4, NORMAL))
        p.setPen(QColor(T.MUTED))
        axis_lbl = p.fontMetrics().elidedText(
            f"X: {self._x_col}  ·  Y: {self._y_col}", Qt.ElideRight, int(plot_w)
        )
        p.drawText(QRectF(pad_l, h - 16, plot_w, 15), Qt.AlignCenter, axis_lbl)

    def _paint_cardinality(self, p: QPainter, w: float, h: float):
        p.setFont(F(7.6, NORMAL, 1.0))
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(4, 6, w - 8, 18), Qt.AlignLeft | Qt.AlignVCenter, "COLUMN CARDINALITY (UNIQUE RATIO)")

        if not self._card_bars:
            p.setFont(F(8.5, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(4, 34, w - 8, h - 44), Qt.AlignCenter, "No columns to display")
            return

        top_y = 32.0
        row_h = min(29.0, (h - top_y - 8.0) / max(1, len(self._card_bars)))
        label_w = min(120.0, w * 0.30)
        stat_w = 88.0
        track_x = label_w + 10.0
        track_w = max(30.0, w - track_x - stat_w - 10.0)

        for idx, (col, uniq, ratio) in enumerate(self._card_bars):
            ry = top_y + idx * row_h
            p.setFont(F(8.0, LIGHT))
            p.setPen(QColor(T.TEXT))
            elided = p.fontMetrics().elidedText(col, Qt.ElideRight, int(label_w - 4))
            p.drawText(QRectF(4, ry, label_w - 4, row_h), Qt.AlignLeft | Qt.AlignVCenter, elided)

            track = QRectF(track_x, ry + (row_h - 8.0) / 2.0, track_w, 8.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.INSET_TOP))
            p.drawRoundedRect(track, 4.0, 4.0)

            fill_w = track_w * clamp(ratio / 100.0, 0.0, 1.0)
            if fill_w > 0.5:
                p.setBrush(QColor(T.PALETTE[idx % len(T.PALETTE)]))
                p.drawRoundedRect(QRectF(track.left(), track.top(), fill_w, 8.0), 4.0, 4.0)

            p.setFont(F(7.4, NORMAL))
            p.setPen(QColor(T.MUTED))
            p.drawText(
                QRectF(track.right() + 6.0, ry, stat_w, row_h),
                Qt.AlignRight | Qt.AlignVCenter,
                f"{uniq:,} ({ratio:.0f}%)",
            )


# ════════════════════════════════════════════════════════════════════════════
#  COLUMN PROFILE TABLE MODEL
# ════════════════════════════════════════════════════════════════════════════
class _ColumnProfileModel(QAbstractTableModel):
    HEADERS = [
        "COLUMN", "TYPE", "NULLS", "UNIQUE",
        "MEAN / MIN LEN", "MEDIAN / MAX LEN", "MIN", "MAX", "STD / TOP CATEGORY", "OUTLIERS",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[list[str]] = []

    def set_profile(self, columns: dict, issues: list[dict]):
        outlier_map: dict[str, int] = {}
        for issue in issues:
            if issue.get("issue") == "outliers":
                col = str(issue.get("column", ""))
                outlier_map[col] = int(issue.get("count") or 0)

        rows: list[list[str]] = []
        for col_name, info in columns.items():
            dtype = str(info.get("data_type", "—"))
            nulls = f"{int(info.get('null_count') or 0):,} ({float(info.get('null_percentage') or 0.0):.1f}%)"
            uniq = f"{int(info.get('unique_count') or 0):,}"

            if "mean" in info:
                col5 = _fmt_num(info.get("mean"))
                col6 = _fmt_num(info.get("median"))
                col7 = _fmt_num(info.get("min"))
                col8 = _fmt_num(info.get("max"))
                col9 = _fmt_num(info.get("std"))
            elif "categories" in info:
                col5 = f"len {_fmt_num(info.get('min_length'))}"
                col6 = f"len {_fmt_num(info.get('max_length'))}"
                col7 = "—"
                col8 = "—"
                cats = info.get("categories") or []
                if cats:
                    top = cats[0]
                    top_val = top.get(col_name, "—")
                    top_cnt = top.get("len", 0)
                    col9 = f"{top_val} ({top_cnt:,})"
                else:
                    col9 = "—"
            else:
                col5 = col6 = col7 = col8 = col9 = "—"

            out_cnt = outlier_map.get(str(col_name), 0)
            out_str = f"{out_cnt:,}" if out_cnt > 0 else "0"
            rows.append([str(col_name), dtype, nulls, uniq, col5, col6, col7, col8, col9, out_str])

        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def clear(self):
        self.beginResetModel()
        self._rows = []
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        if parent is not None and parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        if parent is not None and parent.isValid():
            return 0
        return len(self.HEADERS)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if r >= len(self._rows) or c >= len(self.HEADERS):
            return None
        if role == Qt.DisplayRole:
            return self._rows[r][c]
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            if c == 9 and self._rows[r][c] != "0":
                return QBrush(qc(T.WARN))
            return QBrush(qc(T.TEXT))
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.INSET_TOP if r % 2 == 0 else T.INSET_BOT))
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            if orientation == Qt.Horizontal and 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
            if orientation == Qt.Vertical:
                return str(section + 1)
        if role == Qt.ForegroundRole:
            return QBrush(qc(T.ACCENT_HI if orientation == Qt.Horizontal else T.DIM))
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.SURFACE2))
        return None


# ════════════════════════════════════════════════════════════════════════════
#  PROFILING PAGE COMPONENT
# ════════════════════════════════════════════════════════════════════════════
class ProfilingPage(QWidget):
    """Profiling workspace powered by `engines/transformer/profiling/profiling_main.py` (`DataProfiler`)."""

    profiling_requested = Signal(dict)   # {"database": str, "table_name": str, "parquet_path": str}
    ai_report_requested = Signal(dict)   # {"database": str, "table_name": str, "parquet_path": str}

    def __init__(self, extractors_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.extractors_dir: Path = Path(extractors_dir) if extractors_dir else EXTRACTORS_DIR
        self._databases: list[str] = []
        self._files: list[Path] = []
        self.selected_database: str = DEFAULT_DATABASE
        self.selected_parquet_path: Path | None = None
        self.last_profile: dict | None = None

        self._worker: _AsyncTaskWorker | None = None
        self._report_worker: _AsyncTaskWorker | None = None
        self._run_gen: int = 0
        self._report_gen: int = 0

        self._init_ui()
        self.refresh_databases()

        self.destroyed.connect(self._cancel_workers)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cancel_workers)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(18)

        # Header + Refresh button
        self.btn_refresh = GhostButton("↻ REFRESH")
        self.btn_refresh.setFixedHeight(40)
        self.btn_refresh.clicked.connect(lambda: self.refresh_databases())

        root.addWidget(
            page_header(
                "MYWAREHOUSE · PROFILING",
                "Profiling",
                "Select a Parquet file from any database to compute DataProfiler stats or export an HTML report.",
                right=self.btn_refresh,
            )
        )

        # 1. Database & Parquet File Selection Card + Action Buttons
        sel_card = Card(radius=20)
        sel_lay = QVBoxLayout(sel_card)
        sel_lay.setContentsMargins(24, 20, 24, 20)
        sel_lay.setSpacing(14)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        top_row.addWidget(label("TARGET DATASET", 11.5, T.TEXT, QFont.Weight.DemiBold, 0.5))
        top_row.addStretch()
        self.lbl_status = badge("READY", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.2)
        top_row.addWidget(self.lbl_status)
        sel_lay.addLayout(top_row)

        pick_row = QHBoxLayout()
        pick_row.setSpacing(16)

        db_col = QVBoxLayout()
        db_col.setSpacing(6)
        db_col.addWidget(label("DATABASE", 7.8, T.DIM, NORMAL, 1.2))
        self.combo_databases = QComboBox()
        self.combo_databases.setFixedHeight(40)
        self.combo_databases.setMinimumWidth(140)
        self.combo_databases.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_databases.setMinimumContentsLength(12)
        self.combo_databases.currentTextChanged.connect(self._on_database_changed)
        db_col.addWidget(self.combo_databases)
        pick_row.addLayout(db_col, 1)

        file_col = QVBoxLayout()
        file_col.setSpacing(6)
        file_col.addWidget(label("PARQUET FILE", 7.8, T.DIM, NORMAL, 1.2))
        self.combo_files = QComboBox()
        self.combo_files.setFixedHeight(40)
        self.combo_files.setMinimumWidth(180)
        self.combo_files.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_files.setMinimumContentsLength(16)
        self.combo_files.currentIndexChanged.connect(self._on_file_changed)
        file_col.addWidget(self.combo_files)
        pick_row.addLayout(file_col, 2)

        sel_lay.addLayout(pick_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)

        self.lbl_meta_db = badge("DB: —", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        act_row.addWidget(self.lbl_meta_db)
        self.lbl_meta_size = badge("SIZE: —", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        act_row.addWidget(self.lbl_meta_size)
        self.lbl_meta_time = badge("MODIFIED: —", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        act_row.addWidget(self.lbl_meta_time)

        act_row.addStretch()

        self.btn_start_profiling = PrimaryButton("▶  START PROFILING")
        self.btn_start_profiling.setFixedHeight(42)
        self.btn_start_profiling.clicked.connect(self.start_profiling)
        act_row.addWidget(self.btn_start_profiling)

        self.btn_extract_ai_report = RetroButton(
            "✧  EXTRACT REPORT",
            bg=T.SURFACE,
            hover_bg=T.SURFACE_TOP,
            fg=T.ACCENT_HI,
            height=42,
            font_size=9.5,
        )
        self.btn_extract_ai_report.clicked.connect(self._on_extract_ai_report_clicked)
        act_row.addWidget(self.btn_extract_ai_report)

        sel_lay.addLayout(act_row)

        self.loading_banner = LoadingBanner(self)
        sel_lay.addWidget(self.loading_banner)

        root.addWidget(sel_card)

        # 2. Output Stack: Placeholder vs Stats Results (Max 2 Diagrams) vs Text Hook
        self.output_stack = QStackedWidget()
        root.addWidget(self.output_stack, 1)

        # Page 0: Placeholder
        self.placeholder_view = Card(radius=20)
        ph_lay = QVBoxLayout(self.placeholder_view)
        ph_lay.setContentsMargins(24, 36, 24, 36)
        ph_lay.setSpacing(8)
        ph_lay.addStretch(1)
        ph_lay.addWidget(badge("DATAPROFILER READY", bg=T.SURFACE2, fg=T.ACCENT_HI, size=7.5), 0, Qt.AlignCenter)
        ph_lay.addWidget(label("Ready to Profile Parquet Dataset", 14.5, T.TEXT, QFont.Weight.DemiBold), 0, Qt.AlignCenter)
        ph_lay.addWidget(
            label(
                "Choose a database and Parquet file above, then click Start Profiling to view overview stats, 2 diagnostic diagrams, and column profiles.",
                9.0,
                T.DIM,
                LIGHT,
                wrap=True,
            ),
            0,
            Qt.AlignCenter,
        )
        ph_lay.addStretch(1)
        self.output_stack.addWidget(self.placeholder_view)

        # Page 1: Profiling Results View (KPIs + MAX 2 Diagrams + Column Table + Issues)
        self.results_view = QWidget()
        res_lay = QVBoxLayout(self.results_view)
        res_lay.setContentsMargins(0, 0, 0, 0)
        res_lay.setSpacing(16)

        # KPI Summary Row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(14)
        self._kpi_vals: dict[str, QLabel] = {}
        self._kpi_subs: dict[str, QLabel] = {}
        for key, tag, default_val in [
            ("shape", "DATASET SHAPE", "—"),
            ("quality", "DATA QUALITY", "—"),
            ("missing", "MISSING CELLS", "—"),
            ("dups", "DUPLICATES & SIZE", "—"),
        ]:
            c = Card(radius=18)
            clay = QVBoxLayout(c)
            clay.setContentsMargins(18, 14, 18, 14)
            clay.setSpacing(6)
            clay.addWidget(badge(tag, bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.0), 0, Qt.AlignLeft)
            val_lbl = label(default_val, 16, T.TEXT, QFont.Weight.Bold)
            clay.addWidget(val_lbl)
            sub_lbl = label("—", 8.2, T.DIM, LIGHT)
            clay.addWidget(sub_lbl)
            self._kpi_vals[key] = val_lbl
            self._kpi_subs[key] = sub_lbl
            kpi_row.addWidget(c, 1)
        res_lay.addLayout(kpi_row)

        # MAX 2 DIAGRAMS ROW
        diag_row = QHBoxLayout()
        diag_row.setSpacing(14)

        d1_card = Card(radius=20)
        d1_lay = QVBoxLayout(d1_card)
        d1_lay.setContentsMargins(20, 16, 20, 16)
        d1_lay.setSpacing(8)
        d1_lay.addWidget(label("01 · QUALITY & COMPLETENESS", 8.2, T.ACCENT_HI, NORMAL, 1.2))
        self.diagram_quality = QualityCompletenessDiagram()
        self.diagram_quality.setMinimumHeight(200)
        d1_lay.addWidget(self.diagram_quality, 1)
        diag_row.addWidget(d1_card, 1)

        d2_card = Card(radius=20)
        d2_lay = QVBoxLayout(d2_card)
        d2_lay.setContentsMargins(20, 16, 20, 16)
        d2_lay.setSpacing(8)
        d2_head = QHBoxLayout()
        d2_head.setSpacing(8)
        self.lbl_diag2_title = label("02 · SCATTER RELATION", 8.2, T.ACCENT_HI, NORMAL, 1.2)
        d2_head.addWidget(self.lbl_diag2_title)
        d2_head.addStretch()

        self.combo_rel_x = QComboBox()
        self.combo_rel_x.setFixedHeight(26)
        self.combo_rel_x.setMinimumWidth(80)
        self.combo_rel_x.setMaximumWidth(140)
        self.combo_rel_x.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rel_x.setMinimumContentsLength(6)
        self.combo_rel_x.setToolTip("X-axis numeric column")
        self.combo_rel_x.currentTextChanged.connect(self._on_relation_axes_changed)
        self.combo_rel_x.setVisible(False)
        d2_head.addWidget(self.combo_rel_x)

        self.lbl_rel_vs = label("vs", 7.6, T.DIM, NORMAL)
        self.lbl_rel_vs.setVisible(False)
        d2_head.addWidget(self.lbl_rel_vs)

        self.combo_rel_y = QComboBox()
        self.combo_rel_y.setFixedHeight(26)
        self.combo_rel_y.setMinimumWidth(80)
        self.combo_rel_y.setMaximumWidth(140)
        self.combo_rel_y.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_rel_y.setMinimumContentsLength(6)
        self.combo_rel_y.setToolTip("Y-axis numeric column")
        self.combo_rel_y.currentTextChanged.connect(self._on_relation_axes_changed)
        self.combo_rel_y.setVisible(False)
        d2_head.addWidget(self.combo_rel_y)

        d2_lay.addLayout(d2_head)
        self.diagram_relations = RelationsOrCardinalityDiagram()
        self.diagram_relations.setMinimumHeight(200)
        d2_lay.addWidget(self.diagram_relations, 1)
        diag_row.addWidget(d2_card, 1)

        res_lay.addLayout(diag_row)

        # Column Profile Table Card
        tbl_card = Card(radius=20)
        tbl_lay = QVBoxLayout(tbl_card)
        tbl_lay.setContentsMargins(20, 16, 20, 16)
        tbl_lay.setSpacing(10)

        tbl_top = QHBoxLayout()
        tbl_top.addWidget(label("COLUMN PROFILE STATISTICS", 11, T.TEXT, QFont.Weight.DemiBold))
        tbl_top.addStretch()
        self.lbl_issues_badge = badge("0 ISSUES", bg=T.SURFACE2, fg=T.POS, size=7.2)
        tbl_top.addWidget(self.lbl_issues_badge)
        tbl_lay.addLayout(tbl_top)

        self.col_table = QTableView()
        self.col_table.setMinimumHeight(200)
        self.col_model = _ColumnProfileModel(self)
        self.col_table.setModel(self.col_model)
        self.col_table.setShowGrid(True)
        self.col_table.setWordWrap(False)
        self.col_table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.col_table.horizontalHeader().setStretchLastSection(True)
        self.col_table.verticalHeader().setDefaultSectionSize(28)
        self.col_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.col_table.setStyleSheet(
            f"QTableView {{"
            f"  background-color: {T.INSET_TOP};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 12px;"
            f"  color: {T.TEXT};"
            f"  gridline-color: {T.LINE};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  font-size: 12.5px;"
            f"}}"
            f"QTableView::item {{ padding: 5px 10px; border-bottom: 1px solid {T.LINE}; }}"
            f"QHeaderView::section {{"
            f"  background-color: {T.SURFACE2};"
            f"  color: {T.ACCENT_HI};"
            f"  font-weight: bold;"
            f"  font-size: 10.5px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 7px 10px;"
            f"}}"
        )
        tbl_lay.addWidget(self.col_table, 1)

        self.lbl_issues_summary = label("No anomalies detected.", 8.5, T.DIM, LIGHT, wrap=True)
        tbl_lay.addWidget(self.lbl_issues_summary)

        res_lay.addWidget(tbl_card, 1)
        self.output_stack.addWidget(self.results_view)

        # Page 2: Optional plain-text output view for report messages
        self.text_card = Card(radius=20)
        t_lay = QVBoxLayout(self.text_card)
        t_lay.setContentsMargins(20, 18, 20, 18)
        t_lay.setSpacing(10)
        self.lbl_output_title = label("Report Output", 12, T.TEXT, QFont.Weight.DemiBold)
        t_lay.addWidget(self.lbl_output_title)
        self.output_text = QPlainTextEdit()
        self.output_text.setReadOnly(True)
        self.output_text.setStyleSheet(
            f"QPlainTextEdit {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2};"
            f" border-radius:12px; padding:12px; font-family:Consolas, monospace; font-size:12.5px; }}"
        )
        t_lay.addWidget(self.output_text, 1)
        self.output_stack.addWidget(self.text_card)

        self.output_stack.setCurrentWidget(self.placeholder_view)

    def _cancel_workers(self):
        self._run_gen += 1
        self._report_gen += 1
        for attr in ("_worker", "_report_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                w.cancel()
                w.wait(2000)
                w.deleteLater()
                setattr(self, attr, None)

    def refresh_databases(self, select_db: str | None = None):
        """Scan database folders under engines/transformer/extractors/."""
        self._databases = _list_database_folders(self.extractors_dir)
        target = select_db or self.selected_database
        if target not in self._databases:
            target = self._databases[0] if self._databases else DEFAULT_DATABASE
        self.selected_database = target

        self.combo_databases.blockSignals(True)
        self.combo_databases.clear()
        for db in self._databases:
            self.combo_databases.addItem(db)
        idx = self.combo_databases.findText(target)
        if idx >= 0:
            self.combo_databases.setCurrentIndex(idx)
        self.combo_databases.blockSignals(False)

        self.refresh_files()

    def refresh_files(self):
        """Populate Parquet files dropdown for the currently selected database."""
        prev_selected = self.selected_parquet_path
        db_dir = self.extractors_dir / self.selected_database
        files: list[Path] = []
        if db_dir.exists():
            files = sorted(
                db_dir.glob("*.parquet"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        self._files = files

        self.combo_files.blockSignals(True)
        self.combo_files.clear()
        if files:
            for p in files:
                st = p.stat()
                self.combo_files.addItem(f"{p.name}   ({_fmt_size(st.st_size)})", str(p))
            if prev_selected is not None and prev_selected in files:
                self.combo_files.setCurrentIndex(files.index(prev_selected))
            else:
                self.combo_files.setCurrentIndex(0)
            self.combo_files.setEnabled(True)
        else:
            self.combo_files.addItem("No Parquet files in this database", None)
            self.combo_files.setEnabled(False)
        self.combo_files.blockSignals(False)

        self._on_file_changed(self.combo_files.currentIndex())

    def _on_database_changed(self, db_name: str):
        if not db_name:
            return
        self.selected_database = db_name
        self.selected_parquet_path = None
        self.refresh_files()

    def _on_file_changed(self, index: int):
        data = self.combo_files.itemData(index) if index >= 0 else None
        if not data:
            self.selected_parquet_path = None
            self.lbl_meta_db.setText(f"DB: {self.selected_database}")
            self.lbl_meta_size.setText("SIZE: —")
            self.lbl_meta_time.setText("MODIFIED: —")
            self.btn_start_profiling.setEnabled(False)
            self.btn_extract_ai_report.setEnabled(False)
            self.lbl_status.setText("NO FILE")
            return

        path = Path(data)
        self.selected_parquet_path = path
        if path.exists():
            st = path.stat()
            ts = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            self.lbl_meta_size.setText(f"SIZE: {_fmt_size(st.st_size)}")
            self.lbl_meta_time.setText(f"MODIFIED: {ts}")
        self.lbl_meta_db.setText(f"DB: {self.selected_database}")
        self.btn_start_profiling.setEnabled(True)
        self.btn_extract_ai_report.setEnabled(True)
        self.lbl_status.setText("READY")

    def _build_payload(self) -> dict | None:
        if self.selected_parquet_path is None:
            self.lbl_status.setText("SELECT A PARQUET FILE")
            return None
        return {
            "database": self.selected_database,
            "table_name": self.selected_parquet_path.stem,
            "parquet_path": str(self.selected_parquet_path),
        }

    def start_profiling(self):
        """Run DataProfiler off the GUI thread and update KPI cards, 2 diagrams, and column table."""
        payload = self._build_payload()
        if payload is None or not self.selected_parquet_path.exists():
            return

        self.profiling_requested.emit(payload)
        target_path = self.selected_parquet_path

        prev = self._worker
        if prev is not None:
            prev.cancel()
            prev.wait(2000)
            prev.deleteLater()
            self._worker = None

        self._run_gen += 1
        gen = self._run_gen
        self.btn_start_profiling.setEnabled(False)
        self.btn_start_profiling.setText("⏳ PROFILING...")
        self.lbl_status.setText(f"PROFILING · {target_path.name}")
        self.loading_banner.start(f"Profiling {target_path.name} with DataProfiler...")

        def _task(_prog, _cancel):
            from engines.transformer.profiling.profiling_main import DataProfiler

            df = pl.read_parquet(target_path)
            profiler = DataProfiler(df, file_path=target_path)
            num_cols = [c for c, dt in df.schema.items() if dt.is_numeric() and dt != pl.Boolean]
            scatter_df = df.select(num_cols) if len(num_cols) >= 2 else None
            if scatter_df is not None and scatter_df.height > 50_000:
                step = max(1, scatter_df.height // 50_000)
                scatter_df = scatter_df.gather_every(step).head(50_000)
            return {
                "overview": profiler.overview(),
                "columns": profiler.column_profile(top_n=10),
                "issues": profiler.detect_issues(),
                "scatter_df": scatter_df,
            }

        def _on_done(g, result, exc):
            w = self._worker
            if w is not None and w.generation == g:
                w.wait(2000)
                w.deleteLater()
                self._worker = None
            if g != self._run_gen:
                return
            self.loading_banner.stop()
            self.btn_start_profiling.setEnabled(True)
            self.btn_start_profiling.setText("▶  START PROFILING")
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                err_msg = str(exc).splitlines()[0] if str(exc) else "Profiling failed"
                self.lbl_status.setText(f"ERROR: {err_msg}")
                return
            self._render_profile_result(target_path, result)

        worker = _AsyncTaskWorker(_task, gen, self)
        worker.finished_task.connect(_on_done)
        self._worker = worker
        worker.start()

    def _render_profile_result(self, path: Path, result: dict):
        self.last_profile = result
        overview = result.get("overview") or {}
        columns = result.get("columns") or {}
        issues = result.get("issues") or []

        rows = int(overview.get("total_rows") or 0)
        cols = int(overview.get("total_columns") or 0)
        qual = float(overview.get("data_quality") or 0.0)
        missing = int(overview.get("missing_values") or 0)
        missing_pct = float(overview.get("missing_percentage") or 0.0)
        dups = int(overview.get("duplicated_rows") or 0)
        mem_b = overview.get("memory_usage_bytes")
        file_b = overview.get("file_size_bytes")

        self._kpi_vals["shape"].setText(f"{rows:,} × {cols}")
        self._kpi_subs["shape"].setText(f"{path.name}")

        q_col = T.POS if qual >= 85 else (T.WARN if qual >= 60 else T.NEG)
        self._kpi_vals["quality"].setText(f"{qual:.1f}%")
        self._kpi_vals["quality"].setStyleSheet(f"color:{q_col};background:transparent;")
        self._kpi_subs["quality"].setText("Completeness (70%) + Uniqueness (30%)")

        self._kpi_vals["missing"].setText(f"{missing:,}")
        self._kpi_subs["missing"].setText(f"{missing_pct:.2f}% of all cells")

        self._kpi_vals["dups"].setText(f"{dups:,} dupes")
        self._kpi_subs["dups"].setText(f"RAM {_fmt_size(mem_b)} · Disk {_fmt_size(file_b)}")

        # Update MAX 2 Diagrams
        self.diagram_quality.set_data(overview, columns)
        num_cols = self.diagram_relations.set_data(overview, columns, df=result.get("scatter_df"))
        has_scatter = len(num_cols) >= 2
        self.lbl_diag2_title.setText(
            "02 · SCATTER RELATION" if has_scatter else "02 · COLUMN CARDINALITY"
        )
        self.combo_rel_x.blockSignals(True)
        self.combo_rel_y.blockSignals(True)
        self.combo_rel_x.clear()
        self.combo_rel_y.clear()
        if has_scatter:
            self.combo_rel_x.addItems(num_cols)
            self.combo_rel_y.addItems(num_cols)
            sel_x, sel_y = self.diagram_relations.selected_axes
            if sel_x in num_cols:
                self.combo_rel_x.setCurrentText(sel_x)
            if sel_y in num_cols:
                self.combo_rel_y.setCurrentText(sel_y)
        self.combo_rel_x.blockSignals(False)
        self.combo_rel_y.blockSignals(False)
        self.combo_rel_x.setVisible(has_scatter)
        self.lbl_rel_vs.setVisible(has_scatter)
        self.combo_rel_y.setVisible(has_scatter)

        # Update Column Table & Issues
        self.col_table.setUpdatesEnabled(False)
        try:
            self.col_model.set_profile(columns, issues)
            self.col_table.resizeColumnsToContents()
        finally:
            self.col_table.setUpdatesEnabled(True)

        if issues:
            self.lbl_issues_badge.setText(f"{len(issues)} ISSUE{'S' if len(issues) != 1 else ''}")
            self.lbl_issues_badge.setStyleSheet(
                f"color:{T.WARN};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
            )
            parts = [
                f"{it.get('column')}: {it.get('count', 0):,} {it.get('issue')}"
                + (f" [{_fmt_num(it.get('lower_bound'))} .. {_fmt_num(it.get('upper_bound'))}]"
                   if "lower_bound" in it else "")
                for it in issues[:6]
            ]
            self.lbl_issues_summary.setText(" · ".join(parts))
        else:
            self.lbl_issues_badge.setText("0 ISSUES")
            self.lbl_issues_badge.setStyleSheet(
                f"color:{T.POS};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
            )
            self.lbl_issues_summary.setText("✓ No IQR outliers or validation issues detected.")

        self.output_stack.setCurrentWidget(self.results_view)
        self.lbl_status.setText(f"PROFILED · {rows:,} ROWS × {cols} COLS")

    def _on_relation_axes_changed(self):
        x_col = self.combo_rel_x.currentText()
        y_col = self.combo_rel_y.currentText()
        if x_col and y_col:
            self.diagram_relations.set_axes(x_col, y_col)

    def _on_extract_ai_report_clicked(self):
        payload = self._build_payload()
        if payload is None or not self.selected_parquet_path.exists():
            return
        self.ai_report_requested.emit(payload)

        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        default_out = REPORTS_DIR / f"{self.selected_parquet_path.stem}_profile.html"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Profiling HTML Report",
            str(default_out),
            "HTML Report (*.html);;All Files (*)",
        )
        if not save_path:
            return

        target_path = self.selected_parquet_path
        prev = self._report_worker
        if prev is not None:
            prev.cancel()
            prev.wait(2000)
            prev.deleteLater()
            self._report_worker = None

        self._report_gen += 1
        gen = self._report_gen
        self.btn_extract_ai_report.setEnabled(False)
        self.btn_extract_ai_report.setText("⏳ EXPORTING...")
        self.lbl_status.setText(f"EXPORTING REPORT · {target_path.name}")
        self.loading_banner.start("Generating DataProfiler HTML report, please wait...")

        def _task(_prog, _cancel):
            from engines.transformer.profiling.profiling_main import DataProfiler

            df = pl.read_parquet(target_path)
            profiler = DataProfiler(df, file_path=target_path)
            return str(profiler.generate_report(output_path=save_path))

        def _on_done(g, out_file, exc):
            w = self._report_worker
            if w is not None and w.generation == g:
                w.wait(2000)
                w.deleteLater()
                self._report_worker = None
            if g != self._report_gen:
                return
            self.loading_banner.stop()
            self.btn_extract_ai_report.setEnabled(True)
            self.btn_extract_ai_report.setText("✧  EXTRACT REPORT")
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                err_msg = str(exc).splitlines()[0] if str(exc) else "Report export failed"
                self.lbl_status.setText(f"REPORT ERROR: {err_msg}")
                return
            self.lbl_status.setText(f"✓ REPORT SAVED: {Path(out_file).name}")

        worker = _AsyncTaskWorker(_task, gen, self)
        worker.finished_task.connect(_on_done)
        self._report_worker = worker
        worker.start()

    def set_profiling_output(self, text: str | None):
        """Public frontend hook for external callers to display text output."""
        self._set_output("Profiling Output", text)

    def set_ai_report_output(self, text: str | None):
        """Public frontend hook for external callers to display AI report text."""
        self._set_output("AI Report", text)

    def _set_output(self, title: str, text: str | None):
        if not text:
            self.output_text.clear()
            self.output_stack.setCurrentWidget(self.placeholder_view)
            return
        self.lbl_output_title.setText(title)
        self.output_text.setPlainText(text)
        self.output_stack.setCurrentWidget(self.text_card)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    win = QWidget()
    win.setWindowTitle("orbit — Profiling Preview")
    win.resize(1200, 840)
    win.setStyleSheet(f"background-color: {T.BG};")

    lay = QVBoxLayout(win)
    pg = ProfilingPage()
    lay.addWidget(scrollable(pg))

    win.show()
    sys.exit(app.exec())

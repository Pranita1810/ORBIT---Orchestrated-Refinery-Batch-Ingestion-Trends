"""orbit Data Ingestion Page
=========================
Neo-brutalist data ingestion interface supporting:
1. File Ingestion (CSV, Excel)
2. PostgreSQL Database Connection
3. MSSQL Database Connection
4. REST API Endpoint Ingestion

NOTE FOR BACKEND DEVELOPER:
===========================
All collected user variables are exposed directly on this widget and dispatched via
the `ingest_requested` Signal(dict). You can import and connect your backend scripts
(e.g., user/inputs/xyz.py) directly to these variables or the signal.
"""
from __future__ import annotations

import gc
import importlib
import math
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv, set_key
import polars as pl

_BACKEND_LOCK = threading.RLock()

# Ensure project root is in sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtCore import (QAbstractTableModel, QEasingCurve, QElapsedTimer,
                            QModelIndex, QPointF, QRectF, QSize, Qt, QThread,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame,
                               QGraphicsOpacityEffect, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QStackedWidget,
                               QTableView, QVBoxLayout, QWidget)

from frontend.theme import (DISPLAY, F, LIGHT, NORMAL, QSS, T, Card, GhostButton,
                            PrimaryButton, RetroButton, badge, label, page_header,
                            panel, qc, scrollable)


# ════════════════════════════════════════════════════════════════════════════
#  PAGINATED POLARS TABLE MODEL (PREVENTS LARGE DATASET FREEZES / CRASHES)
# ════════════════════════════════════════════════════════════════════════════
class PaginatedPolarsTableModel(QAbstractTableModel):
    """Memory-efficient paginated table model for Polars DataFrames and disk-backed CSV sources.

    Only loads and formats rows for the active page slice into Python strings,
    ensuring butter-smooth 60fps performance without GUI crashes or RAM bloat on multi-GB files.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self._full_df: pl.DataFrame | None = None
        self._filtered_df: pl.DataFrame | None = None
        self._disk_source = None
        self._filtered_row_indices = None
        self._page_rows: list[list[str]] = []
        self._headers: list[str] = []

        self.page_size: int = 50
        self.current_page: int = 1
        self.total_pages: int = 1
        self.filter_query: str = ""
        self.filter_column: str = "All Columns"

    @property
    def columns(self) -> list[str]:
        return self._headers

    @property
    def total_row_count(self) -> int:
        if self._disk_source is not None:
            return self._disk_source.total_rows
        return self._full_df.height if self._full_df is not None else 0

    @property
    def filtered_row_count(self) -> int:
        if self._disk_source is not None:
            if self._filtered_row_indices is not None:
                return len(self._filtered_row_indices)
            return self._disk_source.total_rows
        return self._filtered_df.height if self._filtered_df is not None else 0

    def _release_sources(self):
        if self._disk_source is not None:
            try:
                self._disk_source.close()
            except Exception:
                pass
        self._disk_source = None
        self._filtered_row_indices = None
        self._full_df = None
        self._filtered_df = None

    def clear(self):
        """Release all DataFrame/disk-source references and reset the table model."""
        self.beginResetModel()
        self._release_sources()
        self._page_rows = []
        self._headers = []
        self.filter_query = ""
        self.filter_column = "All Columns"
        self.current_page = 1
        self.total_pages = 1
        self.endResetModel()

    def set_dataframe(self, df: pl.DataFrame | None):
        if df is None:
            self.clear()
            return
        self._release_sources()
        self._full_df = df
        self._headers = [str(c) for c in df.columns]
        self.current_page = 1
        self._apply_filter_and_page()

    def set_source(self, source, initial_rows: list[list[str]] | None = None):
        """Attach a disk-backed paginated source (e.g., CsvDiskSource) without loading all rows into RAM."""
        if source is None:
            self.clear()
            return
        self._release_sources()
        self._disk_source = source
        self._headers = [str(c) for c in getattr(source, "headers", [])]
        self.current_page = 1
        if initial_rows is not None:
            self.beginResetModel()
            self._page_rows = initial_rows
            total_rows = getattr(source, "total_rows", 0) if getattr(source, "index_ready", True) else 0
            self.total_pages = max(1, math.ceil(total_rows / self.page_size)) if total_rows else 1
            self.endResetModel()
            return
        if not getattr(source, "index_ready", True):
            self.beginResetModel()
            self._page_rows = source.read_head_slice(self.page_size)
            self.total_pages = 1
            self.endResetModel()
            return
        self._apply_filter_and_page()

    def refresh_index(self):
        """Recompute total pages once background disk indexing finishes (keeping page 1 intact)."""
        if self._disk_source is None:
            return
        total_rows = self.filtered_row_count
        self.total_pages = max(1, math.ceil(total_rows / self.page_size))
        self.current_page = max(1, min(self.current_page, self.total_pages))
        self._slice_current_page()

    def apply_precomputed_filter(self, query: str, column: str, matched_indices):
        """Apply filter row indices computed by a background worker thread."""
        if self._disk_source is None:
            return
        self.filter_query = query.strip()
        self.filter_column = column
        self._filtered_row_indices = matched_indices
        self.current_page = 1
        total_rows = self.filtered_row_count
        self.total_pages = max(1, math.ceil(total_rows / self.page_size))
        self._slice_current_page()

    def set_filter(self, query: str, column: str = "All Columns"):
        self.filter_query = query.strip()
        self.filter_column = column
        self.current_page = 1
        self._apply_filter_and_page()

    def set_page(self, page_num: int):
        self.current_page = max(1, min(page_num, self.total_pages))
        self._slice_current_page()

    def apply_precomputed_page(self, page_num: int, page_rows: list[list[str]]):
        """Apply a page slice fetched off the GUI thread without blocking."""
        self.beginResetModel()
        self.current_page = max(1, min(page_num, self.total_pages))
        self._page_rows = page_rows
        self.endResetModel()

    def page_fetch_params(self, page_num: int) -> tuple[int, int, int, object, object]:
        """Return (clamped_page, offset, limit, disk_source, filtered_indices)."""
        clamped = max(1, min(page_num, self.total_pages))
        offset = (clamped - 1) * self.page_size
        return clamped, offset, self.page_size, self._disk_source, self._filtered_row_indices

    def set_page_size(self, size: int):
        self.page_size = max(1, size)
        self.current_page = 1
        self._apply_filter_and_page()

    def _apply_filter_and_page(self):
        if self._disk_source is not None:
            if self.filter_query:
                self._filtered_row_indices = self._disk_source.filter_rows(
                    self.filter_query, self.filter_column
                )
            else:
                self._filtered_row_indices = None
            total_rows = self.filtered_row_count
            self.total_pages = max(1, math.ceil(total_rows / self.page_size))
            self.current_page = max(1, min(self.current_page, self.total_pages))
            self._slice_current_page()
            return

        if self._full_df is None or self._full_df.height == 0:
            self._filtered_df = None
            self.total_pages = 1
            self.current_page = 1
            self._slice_current_page()
            return

        if self.filter_query:
            try:
                pattern = f"(?i){re.escape(self.filter_query)}"
                if self.filter_column != "All Columns" and self.filter_column in self._full_df.columns:
                    self._filtered_df = self._full_df.filter(
                        pl.col(self.filter_column).cast(pl.Utf8).fill_null("").str.contains(pattern)
                    )
                else:
                    pred = pl.any_horizontal([
                        pl.col(c).cast(pl.Utf8).fill_null("").str.contains(pattern)
                        for c in self._full_df.columns
                    ])
                    self._filtered_df = self._full_df.filter(pred)
            except Exception as e:
                print("Filter evaluation error:", e)
                self._filtered_df = self._full_df
        else:
            self._filtered_df = self._full_df

        total_rows = self._filtered_df.height if self._filtered_df is not None else 0
        self.total_pages = max(1, math.ceil(total_rows / self.page_size))
        self.current_page = max(1, min(self.current_page, self.total_pages))
        self._slice_current_page()

    def _slice_current_page(self):
        self.beginResetModel()
        offset = (self.current_page - 1) * self.page_size
        if self._disk_source is not None:
            if self._filtered_row_indices is not None:
                self._page_rows = self._disk_source.read_filtered_slice(
                    self._filtered_row_indices, offset, self.page_size
                )
            else:
                self._page_rows = self._disk_source.read_slice(offset, self.page_size)
        elif self._filtered_df is None or self._filtered_df.height == 0:
            self._page_rows = []
        else:
            page_slice = self._filtered_df.slice(offset, self.page_size)
            self._page_rows = [
                [str(v) if v is not None else "" for v in row]
                for row in page_slice.iter_rows()
            ]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        if parent is not None and parent.isValid():
            return 0
        return len(self._page_rows)

    def columnCount(self, parent=QModelIndex()):
        if parent is not None and parent.isValid():
            return 0
        return len(self._headers)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if r >= len(self._page_rows) or c >= len(self._headers):
            return None

        if role == Qt.DisplayRole:
            return self._page_rows[r][c]
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            return QBrush(qc(T.TEXT))
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.INSET_TOP))
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            if orientation == Qt.Horizontal:
                if 0 <= section < len(self._headers):
                    return self._headers[section].upper()
            elif orientation == Qt.Vertical:
                offset = (self.current_page - 1) * self.page_size
                return str(offset + section + 1)
        if role == Qt.ForegroundRole:
            return QBrush(qc(T.TEXT))
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.SURFACE2))
        return None


# ════════════════════════════════════════════════════════════════════════════
#  BACKGROUND CSV WORKERS (KEEP GUI RESPONSIVE AT 60FPS ON MULTI-GB FILES)
# ════════════════════════════════════════════════════════════════════════════
class _CsvIndexWorker(QThread):
    progress = Signal(int, object, object, object)  # (generation, bytes_read, total_bytes, rows)
    finished_source = Signal(int, object, str)      # (generation, source_or_none, err_msg)

    def __init__(self, source, generation: int, parent=None):
        super().__init__(parent)
        self.source = source
        self.generation = generation
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            ok = self.source.build_index(
                progress_cb=lambda b, tot, r: self.progress.emit(self.generation, b, tot, r),
                cancel_event=self._cancel,
            )
            if ok and not self._cancel.is_set():
                self.finished_source.emit(self.generation, self.source, "")
            else:
                self.finished_source.emit(self.generation, None, "cancelled")
        except Exception as exc:
            self.finished_source.emit(self.generation, None, str(exc))


class _CsvFilterWorker(QThread):
    finished_filter = Signal(int, str, str, object, str)  # (gen, query, col, matched, err)

    def __init__(self, source, query: str, column: str, generation: int, parent=None):
        super().__init__(parent)
        self.source = source
        self.query = query
        self.column = column
        self.generation = generation
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            matched = self.source.filter_rows(self.query, self.column, cancel_event=self._cancel)
            if self._cancel.is_set():
                return
            self.finished_filter.emit(self.generation, self.query, self.column, matched, "")
        except Exception as exc:
            self.finished_filter.emit(self.generation, self.query, self.column, None, str(exc))


class _AsyncTaskWorker(QThread):
    """Generic background loader for Excel, PostgreSQL, MSSQL, and REST API."""

    progress = Signal(int, object, object, str)     # (generation, done, total, stage)
    finished_task = Signal(int, object, object)     # (generation, result, exception_or_none)

    def __init__(self, fn, generation: int, parent=None):
        super().__init__(parent)
        self._fn = fn
        self.generation = generation
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            res = self._fn(
                lambda d, tot, stage="Loading": self.progress.emit(self.generation, d, tot, stage),
                self._cancel,
            )
            if self._cancel.is_set():
                self.finished_task.emit(self.generation, None, InterruptedError("cancelled"))
                return
            self.finished_task.emit(self.generation, res, None)
        except Exception as exc:
            self.finished_task.emit(self.generation, None, exc)


class _SpinnerWidget(QWidget):
    """Lightweight animated neo-brutalist circular spinner."""

    def __init__(self, size: int = 24, parent=None):
        super().__init__(parent)
        self._angle = 0.0
        self._active = False
        self.setFixedSize(size, size)
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._active = True
        self._elapsed.restart()
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def stop(self):
        self._active = False
        self._timer.stop()

    def showEvent(self, e):
        if self._active and not self._timer.isActive():
            self._elapsed.restart()
            self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self):
        dt = max(0.2, min(3.0, self._elapsed.restart() / 16.0))
        self._angle = (self._angle + 7.2 * dt) % 360.0
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(3, 3, self.width() - 6, self.height() - 6)
        p.setPen(QPen(qc(T.LINE), 3.0, Qt.SolidLine, Qt.RoundCap))
        p.drawEllipse(r)
        p.setPen(QPen(qc(T.ACCENT), 3.2, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(r, int(-self._angle * 16), -110 * 16)


class LoadingBanner(QFrame):
    """Animated loading indicator shown while data is loading or filtering."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVisible(False)
        self.setStyleSheet(
            f"LoadingBanner {{"
            f"  background: {T.ACCENT_LIGHT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 8px;"
            f"}}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.spinner = _SpinnerWidget(22, self)
        top.addWidget(self.spinner)

        self.lbl_msg = QLabel("Loading data, please wait...")
        self.lbl_msg.setFont(F(9.5, NORMAL))
        self.lbl_msg.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        top.addWidget(self.lbl_msg, 1)

        self.lbl_pct = badge("LOADING", bg=T.YELLOW, size=7)
        top.addWidget(self.lbl_pct)
        lay.addLayout(top)

        self.bar = QProgressBar(self)
        self.bar.setFixedHeight(10)
        self.bar.setTextVisible(False)
        self.bar.setStyleSheet(
            f"QProgressBar {{"
            f"  background: {T.INSET_TOP};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 5px;"
            f"}}"
            f"QProgressBar::chunk {{"
            f"  background: {T.ACCENT};"
            f"  border-radius: 3px;"
            f"}}"
        )
        lay.addWidget(self.bar)

    def start(self, message: str = "Loading data, please wait..."):
        self.lbl_msg.setText(message)
        if self.bar.maximum() != 0:
            self.lbl_pct.setText("PLEASE WAIT")
            self.bar.setRange(0, 0)  # Indeterminate pulsing bar
        if not self.isVisible():
            self.setVisible(True)
        self.spinner.start()

    def set_progress(self, pct: int, message: str):
        if self.bar.maximum() != 100:
            self.bar.setRange(0, 100)
        val = max(0, min(100, pct))
        self.bar.setValue(val)
        self.lbl_msg.setText(message)
        self.lbl_pct.setText(f"{val}%")
        if not self.isVisible():
            self.setVisible(True)
        self.spinner.start()

    def stop(self):
        self.spinner.stop()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.setVisible(False)


# ════════════════════════════════════════════════════════════════════════════
#  STRICT READ-ONLY QUERY VALIDATOR (DELEGATED TO all_data_inputs.py)
# ════════════════════════════════════════════════════════════════════════════
def validate_readonly_query(query: str) -> tuple[bool, str]:
    """Validates query by delegating to backend user/inputs/raw/all_data_inputs.py."""
    import user.inputs.raw.all_data_inputs as adi
    return adi.validate_readonly_query(query)


# ════════════════════════════════════════════════════════════════════════════
#  SOURCE TAB BUTTON
# ════════════════════════════════════════════════════════════════════════════
class SourceTabButton(QPushButton):
    """Neo-brutalist tab selector button."""

    def __init__(self, text: str, is_active: bool = False, parent=None):
        super().__init__(text, parent)
        self.is_active = is_active
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(42)
        self.setFont(F(8.5, NORMAL, 1.2))
        self.update_style()

    def set_active(self, active: bool):
        self.is_active = active
        self.update_style()

    def update_style(self):
        if self.is_active:
            self.setStyleSheet(
                f"QPushButton {{"
                f"  color: #FFFFFF;"
                f"  background-color: {T.ACCENT};"
                f"  border: 1px solid {T.ACCENT_HI};"
                f"  border-radius: 12px;"
                f"  padding: 0 16px;"
                f"  font-weight: bold;"
                f"}}"
            )
        else:
            self.setStyleSheet(
                f"QPushButton {{"
                f"  color: {T.TEXT};"
                f"  background-color: {T.SURFACE2};"
                f"  border: 1px solid {T.LINE2};"
                f"  border-radius: 12px;"
                f"  padding: 0 16px;"
                f"}}"
                f"QPushButton:hover {{"
                f"  background-color: {T.SURFACE_TOP};"
                f"}}"
            )


class DynamicStackedWidget(QStackedWidget):
    """QStackedWidget that resizes dynamically to fit the currently active page."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda idx: self.updateGeometry())

    def sizeHint(self) -> QSize:
        curr = self.currentWidget()
        if curr:
            return curr.sizeHint()
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        curr = self.currentWidget()
        if curr:
            return curr.minimumSizeHint()
        return super().minimumSizeHint()


# Module-level variable reference for user scripts:
class IngestionState:
    def __init__(self):
        self.var_file_path: str = ""
        self.var_file_type: str = "csv"     # 'csv' | 'excel'
        self.var_csv_delimiter: str = ","
        self.var_excel_sheet: str = ""
        self.var_postgres_host: str = ""
        self.var_postgres_port: str = "5432"
        self.var_postgres_database: str = ""
        self.var_postgres_username: str = ""
        self.var_postgres_password: str = ""
        self.var_postgres_query: str = ""
        self.var_mssql_server: str = ""
        self.var_mssql_port: str = "1433"
        self.var_mssql_database: str = ""
        self.var_mssql_username: str = ""
        self.var_mssql_password: str = ""
        self.var_mssql_query: str = ""
        self.var_api_url: str = ""
        self.var_api_method: str = "GET"
        self.var_api_headers: str = ""
        self.var_api_payload: str = ""
        self.raw_data = None
        self.last_parquet_path: str | None = None

page = IngestionState()


# ════════════════════════════════════════════════════════════════════════════
#  DATA INGESTION PAGE COMPONENT
# ════════════════════════════════════════════════════════════════════════════
class DataIngestionPage(QWidget):
    """Data Ingestion component.

    Emits `ingest_requested(dict)` with all variables ready for your backend scripts.
    """
    ingest_requested = Signal(dict)

    @property
    def var_file_path(self) -> str:
        return page.var_file_path

    @var_file_path.setter
    def var_file_path(self, val: str):
        page.var_file_path = val

    @property
    def raw_data(self):
        return page.raw_data

    @raw_data.setter
    def raw_data(self, val):
        page.raw_data = val

    def __init__(self, parent=None):
        super().__init__(parent)

        # ═════════════════════════════════════════════════════════════════════
        #  BACKEND VARIABLE REGISTRY (ACCESS THESE IN YOUR BACKEND SCRIPTS):
        # ═════════════════════════════════════════════════════════════════════
        # 1. File Upload Variables:
        self.var_file_type: str = "csv"     # 'csv' | 'excel'
        self.var_csv_delimiter: str = ","   # Separator: ',', ';', '\t', '|'
        self.var_excel_sheet: str = ""      # Optional specific sheet name

        # 2. PostgreSQL Variables:
        self.var_postgres_host: str = ""
        self.var_postgres_port: str = "5432"
        self.var_postgres_database: str = ""
        self.var_postgres_username: str = ""
        self.var_postgres_password: str = ""
        self.var_postgres_query: str = ""

        # 3. MSSQL Variables:
        self.var_mssql_server: str = ""
        self.var_mssql_port: str = "1433"
        self.var_mssql_database: str = ""
        self.var_mssql_username: str = ""
        self.var_mssql_password: str = ""
        self.var_mssql_query: str = ""

        # 4. REST API Variables:
        self.var_api_url: str = ""
        self.var_api_method: str = "GET"    # 'GET' | 'POST'
        self.var_api_headers: str = ""      # JSON or raw string of headers
        self.var_api_payload: str = ""      # Request body or query parameters

        # 5. Resulting Loaded Data Storage (Put your backend returned DataFrame/Dataset here):
        self.raw_data = None                # <-- STORE PROCESSED DATA HERE (DataFrame / Dataset)
        self.last_parquet_path: str | None = None
        self._loading_file = False
        self._index_worker: _CsvIndexWorker | None = None
        self._filter_worker: _CsvFilterWorker | None = None
        self._index_gen: int = 0
        self._filter_gen: int = 0
        self._panel_workers: dict[str, _AsyncTaskWorker | None] = {}
        self._panel_filter_workers: dict[str, _CsvFilterWorker | None] = {}
        self._panel_gens: dict[str, int] = {}
        self._panel_filter_gens: dict[str, int] = {}
        self._panel_filter_timers: dict[str, QTimer] = {}
        self._process_workers: dict[str, _AsyncTaskWorker | None] = {}
        self._process_gens: dict[str, int] = {}
        self._conn_workers: dict[str, _AsyncTaskWorker | None] = {}
        self._conn_gens: dict[str, int] = {}
        self._page_workers: dict[str, _AsyncTaskWorker | None] = {}
        self._page_gens: dict[str, int] = {}
        self._retired_workers: set[QThread] = set()
        self._banner_owners: dict[str, set[str]] = {}
        self._tab_fade_anim: QVariantAnimation | None = None
        self._tab_fade_target: QWidget | None = None
        self._file_filter_timer = QTimer(self)
        self._file_filter_timer.setSingleShot(True)
        self._file_filter_timer.setInterval(200)
        self._file_filter_timer.timeout.connect(self._apply_file_filter_now)

        # Auto-ingestion scheduler state
        self._auto_ingest_active: bool = False
        self._auto_ingest_source_key: str = "file"
        self._auto_run_count: int = 0
        self._auto_next_run_at: float | None = None
        self._auto_last_run_text: str = "Never"
        self._auto_ingest_timer = QTimer(self)
        self._auto_ingest_timer.timeout.connect(self._on_auto_ingest_tick)
        self._auto_tick_timer = QTimer(self)
        self._auto_tick_timer.setInterval(1000)
        self._auto_tick_timer.timeout.connect(self._update_auto_countdown)
        # ═════════════════════════════════════════════════════════════════════

        self._init_ui()
        self.ingest_requested.connect(self._on_auto_ingest_completed)
        self.destroyed.connect(self._cancel_background_workers)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cancel_background_workers)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 36)
        root.setSpacing(20)

        # Small top-right notification pill (strictly small message for success/fail)
        self.top_toast = QLabel("")
        self.top_toast.setFont(F(8.5, NORMAL))
        self.top_toast.setFixedHeight(32)
        self.top_toast.setAlignment(Qt.AlignCenter)
        self.top_toast.setVisible(False)
        self.top_toast.setStyleSheet(
            f"color:#FFFFFF; background:{T.POS}; border:1px solid {T.LINE2}; "
            f"border-radius:6px; padding:2px 14px; font-weight:bold;"
        )

        # 1. Page Header (with top-right notification)
        header = page_header(
            "INGESTION ENGINE", "Data Ingestion",
            "Choose a source to ingest raw data into ORBIT: File upload, Relational Database, or REST API.",
            right=self.top_toast
        )
        root.addWidget(header)

        # 2. Source Selector Tabs
        tabs_box = QHBoxLayout()
        tabs_box.setSpacing(12)

        self.tab_file = SourceTabButton("📁 CSV / EXCEL", is_active=True)
        self.tab_postgres = SourceTabButton("🐘 POSTGRESQL")
        self.tab_mssql = SourceTabButton("🗄️ MSSQL SERVER")
        self.tab_api = SourceTabButton("🌐 REST API")

        self.tab_buttons = [self.tab_file, self.tab_postgres, self.tab_mssql, self.tab_api]

        for idx, btn in enumerate(self.tab_buttons):
            btn.clicked.connect(lambda checked=False, i=idx: self._switch_tab(i))
            tabs_box.addWidget(btn)

        tabs_box.addStretch()
        root.addLayout(tabs_box)

        # 3. Panels Stack
        self.panels_stack = DynamicStackedWidget()

        self.panel_file = self._build_file_panel()
        self.panel_postgres = self._build_postgres_panel()
        self.panel_mssql = self._build_mssql_panel()
        self.panel_api = self._build_api_panel()

        self.panels_stack.addWidget(self.panel_file)
        self.panels_stack.addWidget(self.panel_postgres)
        self.panels_stack.addWidget(self.panel_mssql)
        self.panels_stack.addWidget(self.panel_api)

        root.addWidget(self.panels_stack)

        # 3b. Auto Ingestion Scheduler Card
        self.auto_ingest_card = self._build_auto_ingestion_card()
        root.addWidget(self.auto_ingest_card)

        # 4. Developer Reference Box (Shows variables ready for backend xyz.py)
        dev_note_card = self._build_dev_notes_card()
        root.addWidget(dev_note_card)

        root.addStretch()

    def _switch_tab(self, index: int):
        if self.panels_stack.currentIndex() == index:
            return
        for i, btn in enumerate(self.tab_buttons):
            btn.set_active(i == index)
        self.panels_stack.setCurrentIndex(index)
        self.panels_stack.updateGeometry()
        curr = self.panels_stack.currentWidget()
        if curr is not None and self.isVisible():
            if self._tab_fade_anim is not None:
                self._tab_fade_anim.stop()
                self._tab_fade_anim.deleteLater()
                self._tab_fade_anim = None
            if self._tab_fade_target is not None:
                self._tab_fade_target.setGraphicsEffect(None)
                self._tab_fade_target = None
            eff = QGraphicsOpacityEffect(curr)
            eff.setOpacity(0.45)
            curr.setGraphicsEffect(eff)
            self._tab_fade_target = curr
            anim = QVariantAnimation(self)
            anim.setDuration(130)
            anim.setStartValue(0.45)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.valueChanged.connect(lambda v, e=eff: e.setOpacity(float(v)))

            def _done():
                if self._tab_fade_target is curr:
                    curr.setGraphicsEffect(None)
                    self._tab_fade_target = None
                if self._tab_fade_anim is anim:
                    self._tab_fade_anim = None
                anim.deleteLater()

            anim.finished.connect(_done)
            self._tab_fade_anim = anim
            anim.start()

    # ═════════════════════════════════════════════════════════════════════════
    #  PANEL 1: FILE INGESTION (CSV, EXCEL)
    # ═════════════════════════════════════════════════════════════════════════
    def _build_file_panel(self) -> Card:
        card = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)

        # File selection row
        row = QHBoxLayout()
        row.setSpacing(12)

        self.input_file_path = QLineEdit()
        self.input_file_path.setPlaceholderText("Select or browse a CSV or Excel (.xlsx, .xls) file...")
        self.input_file_path.setReadOnly(True)
        self.input_file_path.setFixedHeight(40)
        self.input_file_path.setStyleSheet(
            f"QLineEdit {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; border-radius:6px; padding:4px 12px; font-size:13px; font-weight:bold; }}"
        )
        row.addWidget(self.input_file_path, 1)

        btn_browse = RetroButton("📂 BROWSE FILE", bg=T.YELLOW, hover_bg=T.ACCENT_HI, height=40)
        btn_browse.clicked.connect(self._browse_file)
        row.addWidget(btn_browse)

        lay.addLayout(row)

        # Options row: Data type format & conditional Excel sheet name
        opt_row = QHBoxLayout()
        opt_row.setSpacing(18)
        opt_row.setAlignment(Qt.AlignTop)

        # Format selector (CSV / Excel)
        fmt_box = QVBoxLayout()
        fmt_box.setSpacing(6)
        fmt_box.setAlignment(Qt.AlignTop)
        lbl_fmt = QLabel("DATA TYPE / FORMAT")
        lbl_fmt.setFont(F(8.5, NORMAL, 1.2))
        lbl_fmt.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        lbl_fmt.setFixedHeight(18)
        fmt_box.addWidget(lbl_fmt)

        self.combo_format = QComboBox()
        self.combo_format.addItems(["CSV (*.csv)", "Excel (*.xlsx, *.xls)"])
        self.combo_format.setFixedHeight(38)
        self.combo_format.setMinimumWidth(220)
        self.combo_format.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 4px 12px;"
            f"  font-weight: bold;"
            f"  font-size: 13px;"
            f"}}"
            f"QComboBox:hover {{"
            f"  border-color: {T.ACCENT};"
            f"}}"
            f"QComboBox::drop-down {{"
            f"  subcontrol-origin: padding;"
            f"  subcontrol-position: top right;"
            f"  width: 28px;"
            f"  border-left: 1px solid {T.LINE2};"
            f"  background: {T.SURFACE2};"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  padding: 4px;"
            f"}}"
        )
        self.combo_format.currentIndexChanged.connect(self._on_format_changed)
        fmt_box.addWidget(self.combo_format)
        opt_row.addLayout(fmt_box)

        # Excel Sheet Name container (ONLY visible if user uploads or selects an Excel file!)
        self.box_excel_sheet = QWidget()
        sheet_lay = QVBoxLayout(self.box_excel_sheet)
        sheet_lay.setContentsMargins(0, 0, 0, 0)
        sheet_lay.setSpacing(6)
        sheet_lay.setAlignment(Qt.AlignTop)
        lbl_sheet = QLabel("EXCEL SHEET NAME (OPTIONAL)")
        lbl_sheet.setFont(F(8.5, NORMAL, 1.2))
        lbl_sheet.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        lbl_sheet.setFixedHeight(18)
        sheet_lay.addWidget(lbl_sheet)

        self.input_excel_sheet = QLineEdit()
        self.input_excel_sheet.setPlaceholderText("e.g. Sheet1 (default: first sheet)")
        self.input_excel_sheet.setFixedHeight(38)
        self.input_excel_sheet.setStyleSheet(
            f"QLineEdit {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; border-radius:6px; padding:4px 10px; font-size:13px; font-weight:bold; }}"
        )
        sheet_lay.addWidget(self.input_excel_sheet)
        self.box_excel_sheet.setVisible(False)  # Hidden for CSV by default
        opt_row.addWidget(self.box_excel_sheet, 1)

        opt_row.addStretch()
        lay.addLayout(opt_row)

        # Action Buttons: 1. SHOW DATA  2. PROCESS DATA  3. CLEAR DATA
        lay.addSpacing(6)
        act_row = QHBoxLayout()
        act_row.setSpacing(14)

        # Option 1: SHOW DATA
        self.btn_show_data = PrimaryButton("👁️ SHOW DATA")
        self.btn_show_data.setFixedHeight(44)
        self.btn_show_data.clicked.connect(self._on_show_data_clicked)
        act_row.addWidget(self.btn_show_data, 2)

        # Option 2: PROCESS DATA (user writes processing logic in all_data_inputs.py)
        self.btn_process_data = RetroButton("⚙️ PROCESS DATA", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=44)
        self.btn_process_data.clicked.connect(self._on_process_data_clicked)
        act_row.addWidget(self.btn_process_data, 2)

        # Option 3: CLEAR DATA (frees preview + RAM immediately)
        self.btn_clear_data = RetroButton("🗑️ CLEAR DATA", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=44)
        self.btn_clear_data.setToolTip("Clear loaded preview data and free RAM immediately")
        self.btn_clear_data.clicked.connect(self._on_clear_file_data)
        act_row.addWidget(self.btn_clear_data, 1)

        lay.addLayout(act_row)

        # Animated Loading Banner (visible while loading/indexing/filtering)
        self.loading_banner = LoadingBanner(self)
        lay.addWidget(self.loading_banner)

        # ─────────────────────────────────────────────────────────────────────
        #  INTERACTIVE PAGINATED DATA PREVIEW CONTAINER (BELOW ACTION BUTTONS)
        # ─────────────────────────────────────────────────────────────────────
        lay.addSpacing(10)
        self.preview_container = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        self.preview_container.setVisible(False)  # Hidden initially until user clicks SHOW DATA
        p_lay = QVBoxLayout(self.preview_container)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(12)

        # 1. Real-time Filter Bar
        filter_box = QHBoxLayout()
        filter_box.setSpacing(10)

        lbl_filter_tag = QLabel("FILTER BY:")
        lbl_filter_tag.setFont(F(8, NORMAL, 1.0))
        lbl_filter_tag.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        filter_box.addWidget(lbl_filter_tag)

        self.combo_filter_col = QComboBox()
        self.combo_filter_col.addItem("All Columns")
        self.combo_filter_col.setFixedHeight(34)
        self.combo_filter_col.setMinimumWidth(130)
        self.combo_filter_col.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 2px 8px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_filter_col.currentIndexChanged.connect(self._on_filter_changed)
        filter_box.addWidget(self.combo_filter_col)

        self.input_filter = QLineEdit()
        self.input_filter.setPlaceholderText("🔍 Search / filter rows in real-time (case-insensitive keyword)...")
        self.input_filter.setFixedHeight(34)
        self.input_filter.setStyleSheet(
            f"QLineEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 4px 10px;"
            f"  font-size: 12px;"
            f"}}"
        )
        self.input_filter.textChanged.connect(self._on_filter_changed)
        filter_box.addWidget(self.input_filter, 1)

        self.btn_clear_filter = RetroButton("✖ CLEAR", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34)
        self.btn_clear_filter.setToolTip("Clear search filter text, or click to clear dataset view")
        self.btn_clear_filter.clicked.connect(self._on_clear_filter)
        filter_box.addWidget(self.btn_clear_filter)

        self.lbl_filter_match = badge("ALL ROWS", bg=T.BADGE_PINK, size=7)
        filter_box.addWidget(self.lbl_filter_match)

        p_lay.addLayout(filter_box)

        # 2. Interactive Table View (Clean, borderless table, all rows solid white)
        self.preview_table = QTableView()
        self.preview_table = QTableView()
        self.preview_table.setMinimumHeight(300)
        self.preview_model = PaginatedPolarsTableModel()
        self.preview_table.setModel(self.preview_model)
        self.preview_table.setShowGrid(True)
        self.preview_table.setWordWrap(False)
        self.preview_table.setAlternatingRowColors(False)
        self.preview_table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        self.preview_table.verticalHeader().setDefaultSectionSize(30)
        self.preview_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.preview_table.setStyleSheet(
            f"QTableView {{"
            f"  background-color: {T.INSET_TOP};"
            f"  border: none;"
            f"  color: {T.TEXT};"
            f"  gridline-color: {T.LINE};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  font-size: 13px;"
            f"}}"
            f"QTableView::item {{"
            f"  color: {T.TEXT};"
            f"  padding: 6px 12px;"
            f"  border-bottom: 1px solid {T.LINE};"
            f"}}"
            f"QTableView::item:selected {{"
            f"  background-color: {T.ACCENT_LIGHT};"
            f"  color: {T.TEXT};"
            f"}}"
            f"QHeaderView::section {{"
            f"  background-color: {T.SURFACE2};"
            f"  color: {T.TEXT};"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 8px 12px;"
            f"}}"
        )
        p_lay.addWidget(self.preview_table)

        # 3. Pagination Controls Bar (Crisp, fully visible numbers and controls)
        p_nav = QHBoxLayout()
        p_nav.setSpacing(8)

        self.btn_first = RetroButton("⏮ FIRST", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_first.clicked.connect(lambda: self._go_to_page(1))
        p_nav.addWidget(self.btn_first)

        self.btn_prev = RetroButton("◀ PREV", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_prev.clicked.connect(lambda: self._go_to_page(self.preview_model.current_page - 1))
        p_nav.addWidget(self.btn_prev)

        lbl_p_tag = QLabel("PAGE:")
        lbl_p_tag.setFont(F(8, NORMAL))
        lbl_p_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_p_tag)

        self.spin_page = QSpinBox()
        self.spin_page.setRange(1, 1)
        self.spin_page.setValue(1)
        self.spin_page.setFixedHeight(32)
        self.spin_page.setFixedWidth(64)
        self.spin_page.setStyleSheet(
            f"QSpinBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 13px;"
            f"  padding: 2px 4px;"
            f"}}"
        )
        self.spin_page.valueChanged.connect(self._go_to_page)
        p_nav.addWidget(self.spin_page)

        self.lbl_total_pages = QLabel("of 1")
        self.lbl_total_pages.setFont(F(8.5, NORMAL))
        self.lbl_total_pages.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_total_pages)

        self.btn_next = RetroButton("NEXT ▶", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_next.clicked.connect(lambda: self._go_to_page(self.preview_model.current_page + 1))
        p_nav.addWidget(self.btn_next)

        self.btn_last = RetroButton("LAST ⏭", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_last.clicked.connect(lambda: self._go_to_page(self.preview_model.total_pages))
        p_nav.addWidget(self.btn_last)

        p_nav.addSpacing(16)
        lbl_sz_tag = QLabel("PAGE SIZE:")
        lbl_sz_tag.setFont(F(8, NORMAL))
        lbl_sz_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_sz_tag)

        self.combo_page_size = QComboBox()
        self.combo_page_size.addItems(["25 rows / page", "50 rows / page", "100 rows / page", "250 rows / page"])
        self.combo_page_size.setCurrentIndex(1)  # Default 50
        self.combo_page_size.setFixedHeight(32)
        self.combo_page_size.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  padding: 2px 6px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        p_nav.addWidget(self.combo_page_size)

        p_nav.addStretch()
        self.lbl_page_records = QLabel("No dataset loaded yet")
        self.lbl_page_records.setFont(F(8, NORMAL))
        self.lbl_page_records.setStyleSheet(f"color: {T.MUTED}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_page_records)

        p_lay.addLayout(p_nav)

        lay.addWidget(self.preview_container)
        lay.addStretch(1)
        return card

    def _on_format_changed(self, idx: int):
        is_excel = (idx == 1)
        self.box_excel_sheet.setVisible(is_excel)

    def _persist_ingestion_state(self, active_source: str = "file"):
        """Persist file path and connection credentials into core/.env for standalone scripts."""
        env_entries = {
            "ACTIVE_SOURCE": active_source,
            "VAR_FILE_PATH": self.var_file_path,
            "VAR_FILE_TYPE": self.var_file_type,
            "VAR_CSV_DELIMITER": self.var_csv_delimiter,
            "VAR_EXCEL_SHEET": self.var_excel_sheet,
            "VAR_POSTGRES_HOST": self.var_postgres_host,
            "VAR_POSTGRES_PORT": self.var_postgres_port,
            "VAR_POSTGRES_DATABASE": self.var_postgres_database,
            "VAR_POSTGRES_USERNAME": self.var_postgres_username,
            "VAR_POSTGRES_PASSWORD": self.var_postgres_password,
            "VAR_POSTGRES_QUERY": self.var_postgres_query,
            "VAR_MSSQL_SERVER": self.var_mssql_server,
            "VAR_MSSQL_PORT": self.var_mssql_port,
            "VAR_MSSQL_DATABASE": self.var_mssql_database,
            "VAR_MSSQL_USERNAME": self.var_mssql_username,
            "VAR_MSSQL_PASSWORD": self.var_mssql_password,
            "VAR_MSSQL_QUERY": self.var_mssql_query,
            "VAR_API_URL": self.var_api_url,
            "VAR_API_METHOD": self.var_api_method,
            "VAR_API_HEADERS": self.var_api_headers,
            "VAR_API_PAYLOAD": self.var_api_payload,
        }
        with _BACKEND_LOCK:
            try:
                env_path = ROOT_DIR / "user" / "inputs" /"metadata" / ".env_user_creds"
                env_path.parent.mkdir(parents=True, exist_ok=True)
                if not env_path.exists():
                    env_path.write_text("", encoding="utf-8")
                for key, val in env_entries.items():
                    set_key(env_path, key, str(val or ""))
            except OSError:
                pass

    def _browse_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Data File", "",
            "Data Files (*.csv *.tsv *.xlsx *.xls);;CSV Files (*.csv);;Excel Files (*.xlsx *.xls);;All Files (*)"
        )
        if path:
            self.input_file_path.setText(path)
            self.var_file_path = path
            ext = os.path.splitext(path)[1].lower()
            if ext == ".csv":
                self.combo_format.setCurrentIndex(0)
                self.box_excel_sheet.setVisible(False)
                self.var_file_type = "csv"
            elif ext in (".xlsx", ".xls"):
                self.combo_format.setCurrentIndex(1)
                self.box_excel_sheet.setVisible(True)
                self.var_file_type = "excel"
            self._persist_ingestion_state("file")

    def _sync_input_variables(self):
        """Synchronizes UI values into page state and variables."""
        self.var_file_path = self.input_file_path.text().strip()
        idx = self.combo_format.currentIndex()
        self.var_file_type = "csv" if idx == 0 else "excel"
        self.var_csv_delimiter = ","
        self.var_excel_sheet = self.input_excel_sheet.text().strip() if self.var_file_type == "excel" else ""

        for st in self._page_states():
            st.var_file_path = self.var_file_path
            st.var_file_type = self.var_file_type
            st.var_csv_delimiter = self.var_csv_delimiter
            st.var_excel_sheet = self.var_excel_sheet
        self._persist_ingestion_state("file")

    def _page_states(self) -> list[IngestionState]:
        """Return active IngestionState instances (handles standalone __main__ vs package import)."""
        states = [page]
        mod = sys.modules.get("frontend.pages.data_ingestion")
        if mod is not None and getattr(mod, "page", None) is not None and mod.page is not page:
            states.append(mod.page)
        return states

    def _clear_backend_module_caches(self):
        """Clear any cached dataset references stored on all_data_inputs module."""
        with _BACKEND_LOCK:
            adi = sys.modules.get("user.inputs.raw.all_data_inputs")
            if adi is not None:
                for attr in ("df", "user_csv_df", "user_xl_df"):
                    if hasattr(adi, attr):
                        setattr(adi, attr, None)

    def _set_raw_data(self, data):
        for st in self._page_states():
            st.raw_data = data

    def _retire_worker(self, w: QThread | None, *, wait_ms: int = 0):
        """Cancel a QThread and delete it only after the OS thread has exited."""
        if w is None:
            return
        if hasattr(w, "cancel"):
            w.cancel()
        if not w.isRunning():
            w.deleteLater()
            return
        if wait_ms > 0:
            w.wait(wait_ms)
            if not w.isRunning():
                w.deleteLater()
                return
        self._retired_workers.add(w)

        def _cleanup(worker=w):
            self._retired_workers.discard(worker)
            worker.deleteLater()

        w.finished.connect(_cleanup)

    def _banner_start(self, key: str, owner: str, msg: str):
        owners = self._banner_owners.setdefault(key, set())
        was_empty = len(owners) == 0
        owners.add(owner)
        self._panel_config(key)["banner"].start(msg)
        if was_empty:
            self.panels_stack.updateGeometry()

    def _banner_progress(self, key: str, owner: str, done, tot, stage: str):
        owners = self._banner_owners.setdefault(key, set())
        was_empty = len(owners) == 0
        owners.add(owner)
        banner = self._panel_config(key)["banner"]
        if isinstance(tot, int) and tot > 0 and isinstance(done, int):
            pct = min(100 if done >= tot else 99, max(0, int(done * 100 / tot)))
            banner.set_progress(pct, f"{stage} — {pct}%")
        else:
            banner.start(stage)
        if was_empty:
            self.panels_stack.updateGeometry()

    def _banner_stop(self, key: str, owner: str):
        owners = self._banner_owners.get(key)
        if owners is not None:
            owners.discard(owner)
            if owners:
                return
        banner = self._panel_config(key)["banner"]
        if banner.isVisible():
            banner.stop()
            self.panels_stack.updateGeometry()

    def _cancel_background_workers(self, panel_key: str | None = None, *, include_process: bool = True):
        """Cancel active worker threads safely without destroying still-running QThreads."""
        if panel_key is not None and not isinstance(panel_key, str):
            panel_key = None
        shutting_down = panel_key is None
        wait_ms = 5000 if shutting_down else 0

        if panel_key is None or panel_key == "file":
            self._index_gen += 1
            self._filter_gen += 1
            for attr in ("_index_worker", "_filter_worker"):
                w = getattr(self, attr, None)
                setattr(self, attr, None)
                self._retire_worker(w, wait_ms=wait_ms)

        keys = [panel_key] if panel_key else list(
            set(self._panel_workers)
            | set(self._panel_filter_workers)
            | set(self._panel_filter_timers)
            | set(self._process_workers)
            | set(self._conn_workers)
            | set(self._page_workers)
        )
        stores = [
            self._panel_workers,
            self._panel_filter_workers,
            self._conn_workers,
            self._page_workers,
        ]
        if include_process:
            stores.append(self._process_workers)

        for k in keys:
            t = self._panel_filter_timers.get(k)
            if t is not None:
                t.stop()
            self._panel_gens[k] = self._panel_gens.get(k, 0) + 1
            self._panel_filter_gens[k] = self._panel_filter_gens.get(k, 0) + 1
            self._conn_gens[k] = self._conn_gens.get(k, 0) + 1
            self._page_gens[k] = self._page_gens.get(k, 0) + 1
            if include_process:
                self._process_gens[k] = self._process_gens.get(k, 0) + 1
            for store in stores:
                w = store.get(k)
                store[k] = None
                self._retire_worker(w, wait_ms=wait_ms)

        if shutting_down:
            self.stop_auto_ingestion(silent=True)
            for w in list(self._retired_workers):
                if w.isRunning():
                    w.wait(5000)
                self._retired_workers.discard(w)
                w.deleteLater()

    def _panel_config(self, key: str) -> dict:
        if key == "file":
            return {
                "model": self.preview_model,
                "table": self.preview_table,
                "container": self.preview_container,
                "filter_input": self.input_filter,
                "filter_combo": self.combo_filter_col,
                "banner": self.loading_banner,
                "update_ui": self._update_pagination_ui,
                "update_cols": self._update_filter_columns,
                "buttons": [self.btn_show_data],
                "filter_badge": self.lbl_filter_match,
            }
        if key == "pg":
            return {
                "model": self.pg_preview_model,
                "table": self.pg_preview_table,
                "container": self.pg_preview_container,
                "filter_input": self.input_pg_filter,
                "filter_combo": self.combo_pg_filter_col,
                "banner": self.pg_loading_banner,
                "update_ui": self._update_pg_pagination_ui,
                "update_cols": self._update_pg_filter_columns,
                "buttons": [self.btn_pg_show_table, self.btn_pg_exec_query],
                "filter_badge": self.lbl_pg_filter_match,
            }
        if key == "ms":
            return {
                "model": self.ms_preview_model,
                "table": self.ms_preview_table,
                "container": self.ms_preview_container,
                "filter_input": self.input_ms_filter,
                "filter_combo": self.combo_ms_filter_col,
                "banner": self.ms_loading_banner,
                "update_ui": self._update_ms_pagination_ui,
                "update_cols": self._update_ms_filter_columns,
                "buttons": [self.btn_ms_show_table, self.btn_ms_exec_query],
                "filter_badge": self.lbl_ms_filter_match,
            }
        return {
            "model": self.api_preview_model,
            "table": self.api_preview_table,
            "container": self.api_preview_container,
            "filter_input": self.input_api_filter,
            "filter_combo": self.combo_api_filter_col,
            "banner": self.api_loading_banner,
            "update_ui": self._update_api_pagination_ui,
            "update_cols": self._update_api_filter_columns,
            "buttons": [self.btn_api_show_data],
            "filter_badge": self.lbl_api_filter_match,
        }

    def _run_panel_task(
        self,
        key: str,
        loading_msg: str,
        task_fn,
        on_success,
        on_error=None,
    ):
        """Release previous panel data, show LoadingBanner, and run `task_fn` on QThread."""
        cfg = self._panel_config(key)
        self._cancel_background_workers(key, include_process=False)
        self._release_preview_memory(
            cfg["model"],
            cfg["table"],
            cfg["container"],
            cfg["filter_input"],
            cfg["filter_combo"],
            cfg["update_ui"],
            hide_container=False,
        )
        for btn in cfg["buttons"]:
            btn.setEnabled(False)
        if key == "file":
            self._loading_file = True
            self.btn_show_data.setText("⏳ LOADING...")
        self._banner_start(key, "panel", loading_msg)
        self.panels_stack.updateGeometry()

        gen = self._panel_gens.get(key, 0) + 1
        self._panel_gens[key] = gen
        worker = _AsyncTaskWorker(task_fn, gen, self)

        def _on_prog(g, done, tot, stage):
            if g != self._panel_gens.get(key):
                return
            self._banner_progress(key, "panel", done, tot, stage)

        def _on_done(g, result, exc):
            w = self._panel_workers.get(key)
            if w is not None and w.generation == g:
                self._panel_workers[key] = None
                self._retire_worker(w)
            if g != self._panel_gens.get(key):
                return
            self._banner_stop(key, "panel")
            for btn in cfg["buttons"]:
                btn.setEnabled(True)
            if key == "file":
                self._loading_file = False
                self.btn_show_data.setText("👁️ SHOW DATA")
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                if on_error is not None:
                    on_error(exc)
                else:
                    err_msg = str(exc).splitlines()[0] if str(exc) else "Operation failed"
                    self._notify_action(f"⚠️ Error: {err_msg}")
                return
            on_success(result)

        worker.progress.connect(_on_prog)
        worker.finished_task.connect(_on_done)
        self._panel_workers[key] = worker
        worker.start(QThread.LowPriority)

    def _run_process_task(
        self,
        key: str,
        btn: QPushButton,
        orig_text: str,
        loading_msg: str,
        task_fn,
        on_success,
        on_error=None,
    ):
        """Run an extractor task on a background QThread without clearing the preview table."""
        prev = self._process_workers.get(key)
        if prev is not None and prev.isRunning():
            return
        if prev is not None:
            self._process_workers[key] = None
            self._retire_worker(prev)

        btn.setEnabled(False)
        btn.setText("⏳ PROCESSING...")
        self._banner_start(key, "process", loading_msg)

        gen = self._process_gens.get(key, 0) + 1
        self._process_gens[key] = gen
        worker = _AsyncTaskWorker(task_fn, gen, self)

        def _on_prog(g, done, tot, stage):
            if g != self._process_gens.get(key):
                return
            self._banner_progress(key, "process", done, tot, stage)

        def _on_done(g, result, exc):
            w = self._process_workers.get(key)
            if w is not None and w.generation == g:
                self._process_workers[key] = None
                self._retire_worker(w)
            if g != self._process_gens.get(key):
                return
            self._banner_stop(key, "process")
            btn.setEnabled(True)
            btn.setText(orig_text)
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                if on_error is not None:
                    on_error(exc)
                else:
                    err_msg = str(exc).splitlines()[0] if str(exc) else "Extraction failed"
                    self._notify_action(f"⚠️ Error: {err_msg}")
                return
            on_success(result)

        worker.progress.connect(_on_prog)
        worker.finished_task.connect(_on_done)
        self._process_workers[key] = worker
        worker.start(QThread.LowPriority)

    def _run_conn_task(
        self,
        key: str,
        btn: QPushButton,
        busy_text: str,
        orig_text: str,
        task_fn,
        on_success,
        on_error,
    ):
        """Run connection test or table discovery on a background QThread without blocking UI."""
        prev = self._conn_workers.get(key)
        if prev is not None:
            self._conn_workers[key] = None
            self._retire_worker(prev)

        btn.setEnabled(False)
        btn.setText(busy_text)
        gen = self._conn_gens.get(key, 0) + 1
        self._conn_gens[key] = gen
        worker = _AsyncTaskWorker(task_fn, gen, self)

        def _on_done(g, result, exc):
            w = self._conn_workers.get(key)
            if w is not None and w.generation == g:
                self._conn_workers[key] = None
                self._retire_worker(w)
            if g != self._conn_gens.get(key):
                return
            btn.setEnabled(True)
            btn.setText(orig_text)
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                on_error(exc)
                return
            on_success(result)

        worker.finished_task.connect(_on_done)
        self._conn_workers[key] = worker
        worker.start(QThread.LowPriority)

    def _go_to_panel_page(self, key: str, page_num: int):
        """Paginate smoothly without blocking the GUI thread on SQL or disk reads."""
        cfg = self._panel_config(key)
        model: PaginatedPolarsTableModel = cfg["model"]
        clamped, offset, limit, src, filtered_idx = model.page_fetch_params(page_num)

        if src is None:
            model.set_page(clamped)
            cfg["update_ui"]()
            return

        prev = self._page_workers.get(key)
        if prev is not None:
            self._page_workers[key] = None
            self._retire_worker(prev)

        gen = self._page_gens.get(key, 0) + 1
        self._page_gens[key] = gen

        # Only reveal LoadingBanner if the page fetch takes longer than 120ms
        banner_timer = QTimer(self)
        banner_timer.setSingleShot(True)
        banner_timer.setInterval(120)
        banner_timer.timeout.connect(
            lambda g=gen, k=key: self._banner_start(k, "page", "Loading page, please wait...")
            if self._page_gens.get(k) == g
            else None
        )
        banner_timer.start()

        def _fetch(_prog, _cancel):
            if filtered_idx is not None:
                return src.read_filtered_slice(filtered_idx, offset, limit)
            return src.read_slice(offset, limit)

        def _on_done(g, rows, exc):
            banner_timer.stop()
            banner_timer.deleteLater()
            w = self._page_workers.get(key)
            if w is not None and w.generation == g:
                self._page_workers[key] = None
                self._retire_worker(w)
            if g != self._page_gens.get(key):
                return
            self._banner_stop(key, "page")
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                err_msg = str(exc).splitlines()[0] if str(exc) else "Failed to load page"
                self._notify_action(f"⚠️ Page load error: {err_msg}")
                return
            cfg["table"].setUpdatesEnabled(False)
            try:
                model.apply_precomputed_page(clamped, rows or [])
            finally:
                cfg["table"].setUpdatesEnabled(True)
            cfg["update_ui"]()

        worker = _AsyncTaskWorker(_fetch, gen, self)
        worker.finished_task.connect(_on_done)
        self._page_workers[key] = worker
        worker.start(QThread.LowPriority)

    def _execute_extractor(self, extractor_cls_name: str, progress_cb=None, cancel_event=None) -> str | None:
        """Refresh `.env_user_creds` and run `extractor_cls_name().extract()` safely."""
        with _BACKEND_LOCK:
            import engines.transformer.extractors.main as ext_mod
            load_dotenv(ext_mod.ENV_DIR, override=True)

            extractor_cls = getattr(ext_mod, extractor_cls_name, None)
            if extractor_cls is None:
                raise NotImplementedError(
                    f"{extractor_cls_name} is not implemented in engines/transformer/extractors/main.py"
                )

            raw_dir = ext_mod.get_extractors_root() / ext_mod.DEFAULT_DATABASE
            before = (
                {p.name: p.stat().st_mtime_ns for p in raw_dir.glob("raw_*.parquet")}
                if raw_dir.exists()
                else {}
            )
            extractor = extractor_cls()

        try:
            res = extractor.extract(progress_cb=progress_cb, cancel_event=cancel_event)
        except TypeError:
            res = extractor.extract()
        if isinstance(res, Exception):
            raise res

        if raw_dir.exists():
            changed = [
                p for p in raw_dir.glob("raw_*.parquet")
                if p.name not in before or p.stat().st_mtime_ns > before[p.name]
            ]
            if changed:
                newest = max(changed, key=lambda p: p.stat().st_mtime_ns)
                return str(newest)
        return None

    def _set_last_parquet_path(self, parquet_path: str | None):
        self.last_parquet_path = parquet_path
        for st in self._page_states():
            st.last_parquet_path = parquet_path

    def _schedule_panel_filter(self, key: str):
        """Debounce and dispatch filtering on background QThread for paginated/large sources."""
        cfg = self._panel_config(key)
        model = cfg["model"]
        if model._disk_source is None and model.total_row_count <= 1000:
            model.set_filter(cfg["filter_input"].text(), cfg["filter_combo"].currentText())
            cfg["update_ui"]()
            return

        timer = self._panel_filter_timers.get(key)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(180)
            timer.timeout.connect(lambda k=key: self._apply_panel_filter_now(k))
            self._panel_filter_timers[key] = timer
        timer.start()

    def _apply_panel_filter_now(self, key: str):
        cfg = self._panel_config(key)
        model = cfg["model"]
        query = cfg["filter_input"].text()
        col = cfg["filter_combo"].currentText()
        src = model._disk_source
        if src is None:
            model.set_filter(query, col)
            cfg["update_ui"]()
            return

        prev = self._panel_filter_workers.get(key)
        if prev is not None:
            self._panel_filter_workers[key] = None
            self._retire_worker(prev)

        gen = self._panel_filter_gens.get(key, 0) + 1
        self._panel_filter_gens[key] = gen
        if not query.strip():
            self._banner_stop(key, "filter")
            model.apply_precomputed_filter("", col, None)
            cfg["update_ui"]()
            return

        self._banner_start(key, "filter", "Filtering data, please wait...")
        cfg["filter_badge"].setText("FILTERING…")
        worker = _CsvFilterWorker(src, query, col, gen, self)

        def _on_filtered(g, q_txt, c_txt, matched, err_msg):
            w = self._panel_filter_workers.get(key)
            if w is not None and w.generation == g:
                self._panel_filter_workers[key] = None
                self._retire_worker(w)
            if g != self._panel_filter_gens.get(key):
                return
            self._banner_stop(key, "filter")
            if err_msg:
                self._notify_action(f"⚠️ Filter failed: {err_msg}")
                return
            model.apply_precomputed_filter(q_txt, c_txt, matched)
            cfg["update_ui"]()

        worker.finished_filter.connect(_on_filtered)
        self._panel_filter_workers[key] = worker
        worker.start(QThread.LowPriority)

    @staticmethod
    def _prefetch_initial_rows(source, page_size: int) -> list[list[str]] | None:
        """Read page 1 on the background thread so the GUI thread stays 100% responsive."""
        if source is None or isinstance(source, pl.DataFrame):
            return None
        if not getattr(source, "index_ready", True) and hasattr(source, "read_head_slice"):
            return source.read_head_slice(page_size)
        if hasattr(source, "read_slice"):
            return source.read_slice(0, page_size)
        return None

    def _display_panel_result(self, key: str, result, notify_text: str, initial_rows: list[list[str]] | None = None):
        cfg = self._panel_config(key)
        self._set_raw_data(result)
        cfg["container"].setVisible(True)
        self.panels_stack.updateGeometry()
        cfg["table"].setUpdatesEnabled(False)
        try:
            if isinstance(result, pl.DataFrame):
                cfg["model"].set_dataframe(result)
            else:
                cfg["model"].set_source(result, initial_rows=initial_rows)
            cfg["update_cols"]()
            cfg["update_ui"]()
            cfg["table"].resizeColumnsToContents()
        finally:
            cfg["table"].setUpdatesEnabled(True)
        self._notify_action(notify_text)

    def _set_file_nav_enabled(self, enabled: bool):
        self.spin_page.setEnabled(enabled)
        self.combo_page_size.setEnabled(enabled)
        self.input_filter.setEnabled(enabled)
        self.combo_filter_col.setEnabled(enabled)
        if not enabled:
            self.btn_first.setEnabled(False)
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            self.btn_last.setEnabled(False)

    def _release_preview_memory(
        self,
        model: PaginatedPolarsTableModel,
        table: QTableView,
        container: QWidget,
        filter_input: QLineEdit,
        filter_combo: QComboBox,
        update_ui_fn,
        *,
        hide_container: bool = True,
        notify_msg: str | None = None,
    ):
        """Release model/DataFrame/disk-source references, reset filter UI, and reclaim RAM."""
        if model is getattr(self, "preview_model", None):
            if hasattr(self, "_file_filter_timer"):
                self._file_filter_timer.stop()
            self._cancel_background_workers("file", include_process=False)
            self._set_file_nav_enabled(True)
            self._loading_file = False
            self.btn_show_data.setEnabled(True)
            self.btn_show_data.setText("👁️ SHOW DATA")
            for owner in ("panel", "index", "filter", "page"):
                self._banner_stop("file", owner)
        elif model is getattr(self, "pg_preview_model", None):
            self._cancel_background_workers("pg", include_process=False)
            for owner in ("panel", "filter", "page"):
                self._banner_stop("pg", owner)
        elif model is getattr(self, "ms_preview_model", None):
            self._cancel_background_workers("ms", include_process=False)
            for owner in ("panel", "filter", "page"):
                self._banner_stop("ms", owner)
        elif model is getattr(self, "api_preview_model", None):
            self._cancel_background_workers("api", include_process=False)
            for owner in ("panel", "filter", "page"):
                self._banner_stop("api", owner)

        filter_input.blockSignals(True)
        filter_input.clear()
        filter_input.blockSignals(False)

        filter_combo.blockSignals(True)
        filter_combo.clear()
        filter_combo.addItem("All Columns")
        filter_combo.setCurrentIndex(0)
        filter_combo.blockSignals(False)

        table.clearSelection()
        model.clear()
        self._set_raw_data(None)
        self._clear_backend_module_caches()

        if hide_container:
            container.setVisible(False)
            self.panels_stack.updateGeometry()

        update_ui_fn()
        table.viewport().update()
        QTimer.singleShot(40, gc.collect)

        if notify_msg:
            self._notify_action(notify_msg)

    def _on_show_data_clicked(self):
        """Option 1: SHOW DATA
        Loads CSV or Excel via paginated disk readers off the GUI thread with animated
        LoadingBanner so the UI stays responsive even on 10+ GB datasets.
        """
        if self._loading_file:
            return
        self._sync_input_variables()
        path = self.var_file_path

        if not path:
            self._notify_action("⚠️ Please browse and select a CSV or Excel file first.")
            return
        if not os.path.exists(path):
            self._notify_action(f"⚠️ Selected file does not exist: {path}")
            return

        if self.var_file_type == "excel":
            self._loading_file = True
            self.btn_show_data.setText("⏳ LOADING...")
            excel_sheet = self.var_excel_sheet

            def _load_excel(prog, _cancel):
                prog(20, 100, "Opening Excel workbook")
                with _BACKEND_LOCK:
                    import user.inputs.raw.all_data_inputs as adi
                    ds = getattr(adi, "df", None) or getattr(adi, "user_xl_df", None)
                if ds is None and hasattr(adi, "ExcelCsv"):
                    if hasattr(adi.ExcelCsv, "user_input_xl_paginated"):
                        res = adi.ExcelCsv.user_input_xl_paginated()
                    elif hasattr(adi.ExcelCsv, "user_input_xl"):
                        try:
                            res = adi.ExcelCsv.user_input_xl(paginated=True)
                        except TypeError:
                            res = adi.ExcelCsv.user_input_xl()
                    else:
                        res = None
                    if isinstance(res, Exception):
                        raise res
                    ds = res
                if ds is None:
                    from user.inputs.raw.all_data_inputs import ExcelDiskSource
                    ds = ExcelDiskSource(path, sheet_name=excel_sheet or None)
                prog(75, 100, "Loading first page")
                initial_rows = self._prefetch_initial_rows(ds, self.preview_model.page_size)
                prog(100, 100, "Ready")
                return ds, initial_rows

            def _on_xl_ok(res_pair):
                ds, initial_rows = res_pair
                if isinstance(ds, pl.DataFrame):
                    self._display_panel_result(
                        "file", ds, f"Showing {ds.height:,} rows × {ds.width} cols from all_data_inputs.py"
                    )
                elif ds is not None and hasattr(ds, "read_slice"):
                    self._display_panel_result(
                        "file", ds, f"Showing {ds.total_rows:,} rows × {len(ds.headers)} cols (sheet-paginated)",
                        initial_rows=initial_rows,
                    )
                else:
                    self._notify_action("⚠️ Could not load Excel data: Empty dataset")

            self._run_panel_task(
                "file",
                "Loading Excel sheet, please wait...",
                _load_excel,
                _on_xl_ok,
                on_error=lambda ex: self._notify_action(f"⚠️ Could not load Excel file: {ex}"),
            )
            return

        delim = self.var_csv_delimiter

        def _open_csv(_prog, _cancel):
            data_source = None
            err_msg = ""
            try:
                with _BACKEND_LOCK:
                    import user.inputs.raw.all_data_inputs as adi

                    data_source = getattr(adi, "df", None)
                if data_source is None:
                    data_source = getattr(adi, "user_csv_df", None)
                    if data_source is None and hasattr(adi, "ExcelCsv"):
                        if hasattr(adi.ExcelCsv, "user_input_csv_paginated"):
                            res = adi.ExcelCsv.user_input_csv_paginated(defer_index=True)
                        elif hasattr(adi.ExcelCsv, "user_input_csv"):
                            try:
                                res = adi.ExcelCsv.user_input_csv(paginated=True, defer_index=True)
                            except TypeError:
                                res = adi.ExcelCsv.user_input_csv()
                        else:
                            res = None
                        if isinstance(res, Exception):
                            err_msg = str(res)
                        elif res is not None:
                            data_source = res
            except Exception as e:
                err_msg = str(e)

            if data_source is None:
                try:
                    from user.inputs.raw.all_data_inputs import CsvDiskSource
                    data_source = CsvDiskSource(path, delimiter=delim, build_index=False)
                except Exception as e:
                    err_msg = f"Direct file read error: {e}"
            initial_rows = self._prefetch_initial_rows(data_source, self.preview_model.page_size)
            return data_source, err_msg, initial_rows

        def _on_csv_opened(res_tuple):
            data_source, err_msg, initial_rows = res_tuple
            if isinstance(data_source, pl.DataFrame):
                self._set_raw_data(data_source)
                self._display_preview_data(data_source)
                self._notify_action(f"Showing {data_source.height:,} rows × {data_source.width} cols from all_data_inputs.py")
            elif data_source is not None and hasattr(data_source, "read_slice"):
                self._set_raw_data(data_source)
                self._display_preview_source(data_source, initial_rows=initial_rows)
                if getattr(data_source, "index_ready", True):
                    self._notify_action(
                        f"Showing {data_source.total_rows:,} rows × {len(data_source.headers)} cols (disk-paginated)"
                    )
                else:
                    self._loading_file = True
                    self.btn_show_data.setEnabled(False)
                    self.btn_show_data.setText("⏳ LOADING...")
                    self._set_file_nav_enabled(False)
                    self._banner_start("file", "index", "Loading data, please wait...")
                    self.loading_banner.set_progress(0, "Loading data, please wait... (0 rows indexed)")
                    self.lbl_page_records.setText("Showing Page 1 (indexing file in background…)")
                    self.lbl_filter_match.setText("INDEXING 0%")
                    self._notify_action("Showing Page 1 — indexing full CSV in background…")
                    self._index_gen += 1
                    gen = self._index_gen
                    worker = _CsvIndexWorker(data_source, gen, self)
                    worker.progress.connect(self._on_csv_index_progress)
                    worker.finished_source.connect(self._on_csv_index_finished)
                    self._index_worker = worker
                    worker.start(QThread.LowPriority)
            else:
                self._notify_action(f"⚠️ Could not load data: {err_msg or 'Empty DataFrame'}")

        self._run_panel_task(
            "file",
            "Loading CSV file, please wait...",
            _open_csv,
            _on_csv_opened,
            on_error=lambda ex: self._notify_action(f"⚠️ Could not load CSV file: {ex}"),
        )

    def _on_csv_index_progress(self, gen: int, bytes_read: int, total_bytes: int, rows_found: int):
        if gen != self._index_gen:
            return
        pct = min(99, int(bytes_read * 100 / max(1, total_bytes)))
        self.loading_banner.set_progress(pct, f"Loading data, please wait... {pct}% ({rows_found:,} rows indexed)")
        self.lbl_page_records.setText(f"Showing Page 1 · Indexing {pct}% ({rows_found:,} rows found)…")
        self.lbl_filter_match.setText(f"INDEXING {pct}%")

    def _on_csv_index_finished(self, gen: int, source, err_msg: str):
        w = self._index_worker
        if w is not None and w.generation == gen:
            self._index_worker = None
            self._retire_worker(w)
        if gen != self._index_gen:
            return
        self._banner_stop("file", "index")
        self.panels_stack.updateGeometry()
        self._loading_file = False
        self.btn_show_data.setEnabled(True)
        self.btn_show_data.setText("👁️ SHOW DATA")
        self._set_file_nav_enabled(True)
        if source is not None:
            self.preview_model.refresh_index()
            self._update_pagination_ui()
            self._notify_action(
                f"Showing {source.total_rows:,} rows × {len(source.headers)} cols (disk-paginated)"
            )
        elif err_msg != "cancelled":
            self._update_pagination_ui()
            self._notify_action(f"⚠️ CSV indexing failed: {err_msg}")

    def _on_process_data_clicked(self):
        """Option 2: PROCESS DATA
        Persists input parameters and runs the extractor from engines/transformer/extractors/main.py.
        """
        self._sync_input_variables()
        path = self.var_file_path

        if not path:
            self._notify_action("⚠️ Please browse and select a CSV or Excel file first.")
            return
        if not os.path.exists(path):
            self._notify_action(f"⚠️ Selected file does not exist: {path}")
            return

        cls_name = "CSVExtractor" if self.var_file_type == "csv" else "ExcelExtractor"
        if cls_name != "CSVExtractor":
            import engines.transformer.extractors.main as ext_mod
            if not hasattr(ext_mod, cls_name):
                self._notify_action(
                    "⚠️ Excel extractor not yet implemented in engines/transformer/extractors/main.py (CSVExtractor only)."
                )
                return

        def _task(prog, cancel):
            return self._execute_extractor(cls_name, progress_cb=prog, cancel_event=cancel)

        def _ok(parquet_path):
            self._set_last_parquet_path(parquet_path)
            if parquet_path:
                self._notify_action(f"✓ Extracted CSV to {Path(parquet_path).name}")
            else:
                self._notify_action("⚠️ Extraction finished, but no Parquet file was written.")
            payload = {
                "action": "process_data",
                "source_type": self.var_file_type,
                "file_path": self.var_file_path,
                "delimiter": self.var_csv_delimiter,
                "sheet_name": self.var_excel_sheet,
                "parquet_path": parquet_path,
            }
            self.ingest_requested.emit(payload)

        self._run_process_task(
            "file",
            self.btn_process_data,
            "⚙️ PROCESS DATA",
            f"Extracting {Path(path).name} to Parquet via {cls_name}...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"⚠️ Extraction error: {str(ex).splitlines()[0] if str(ex) else 'Failed to extract file'}"
            ),
        )

    def _display_preview_data(self, df: pl.DataFrame):
        self.preview_container.setVisible(True)
        self.panels_stack.updateGeometry()
        self.preview_table.setUpdatesEnabled(False)
        try:
            self.preview_model.set_dataframe(df)
            self._update_filter_columns()
            self._update_pagination_ui()
            self.preview_table.resizeColumnsToContents()
        finally:
            self.preview_table.setUpdatesEnabled(True)

    def _display_preview_source(self, source, initial_rows: list[list[str]] | None = None):
        self.preview_container.setVisible(True)
        self.panels_stack.updateGeometry()
        self.preview_table.setUpdatesEnabled(False)
        try:
            self.preview_model.set_source(source, initial_rows=initial_rows)
            self._update_filter_columns()
            self._update_pagination_ui()
            self.preview_table.resizeColumnsToContents()
        finally:
            self.preview_table.setUpdatesEnabled(True)

    def _update_filter_columns(self):
        current_selection = self.combo_filter_col.currentText()
        self.combo_filter_col.blockSignals(True)
        self.combo_filter_col.clear()
        self.combo_filter_col.addItem("All Columns")
        for c in self.preview_model.columns:
            self.combo_filter_col.addItem(str(c))
        idx = self.combo_filter_col.findText(current_selection)
        if idx >= 0:
            self.combo_filter_col.setCurrentIndex(idx)
        else:
            self.combo_filter_col.setCurrentIndex(0)
        self.combo_filter_col.blockSignals(False)

    def _on_filter_changed(self):
        if self.preview_model._disk_source is not None or self.preview_model.total_row_count > 1000:
            self._file_filter_timer.start()
        else:
            self._apply_file_filter_now()

    def _apply_file_filter_now(self):
        query = self.input_filter.text()
        col = self.combo_filter_col.currentText()
        src = self.preview_model._disk_source
        if src is not None:
            if self._filter_worker is not None:
                w, self._filter_worker = self._filter_worker, None
                self._retire_worker(w)
            self._filter_gen += 1
            if not query.strip():
                self.preview_model.apply_precomputed_filter("", col, None)
                self._update_pagination_ui()
                return
            if not getattr(src, "index_ready", True):
                return
            gen = self._filter_gen
            self._banner_start("file", "filter", "Filtering data, please wait...")
            self.lbl_filter_match.setText("FILTERING…")
            worker = _CsvFilterWorker(src, query, col, gen, self)
            worker.finished_filter.connect(self._on_csv_filter_finished)
            self._filter_worker = worker
            worker.start(QThread.LowPriority)
            return

        self.preview_model.set_filter(query, col)
        self._update_pagination_ui()

    def _on_csv_filter_finished(self, gen: int, query: str, col: str, matched, err_msg: str):
        w = self._filter_worker
        if w is not None and w.generation == gen:
            self._filter_worker = None
            self._retire_worker(w)
        if gen != self._filter_gen:
            return
        self._banner_stop("file", "filter")
        self.panels_stack.updateGeometry()
        if err_msg:
            self._notify_action(f"⚠️ Filter failed: {err_msg}")
            return
        self.preview_model.apply_precomputed_filter(query, col, matched)
        self._update_pagination_ui()

    def _on_clear_file_data(self):
        """Unconditionally clear loaded file preview data and free RAM."""
        self._release_preview_memory(
            self.preview_model,
            self.preview_table,
            self.preview_container,
            self.input_filter,
            self.combo_filter_col,
            self._update_pagination_ui,
            hide_container=True,
            notify_msg="✓ Dataset cleared and memory released.",
        )

    def _on_clear_filter(self):
        self._file_filter_timer.stop()
        has_filter = bool(self.input_filter.text().strip())
        if not has_filter:
            # When filter is already empty, CLEAR clears the loaded preview dataset and frees RAM
            self._on_clear_file_data()
            return

        self.input_filter.blockSignals(True)
        self.input_filter.clear()
        self.input_filter.blockSignals(False)
        self.combo_filter_col.blockSignals(True)
        self.combo_filter_col.setCurrentIndex(0)
        self.combo_filter_col.blockSignals(False)
        self.preview_model.set_filter("", "All Columns")
        self._update_pagination_ui()
        self.preview_table.viewport().update()

    def _go_to_page(self, page_num: int):
        self._go_to_panel_page("file", page_num)

    def _on_page_size_changed(self, idx: int):
        sizes = [25, 50, 100, 250]
        size = sizes[idx] if idx < len(sizes) else 50
        self._on_panel_page_size_changed("file", size)

    def _on_panel_page_size_changed(self, key: str, size: int):
        cfg = self._panel_config(key)
        model: PaginatedPolarsTableModel = cfg["model"]
        if model._disk_source is None:
            model.set_page_size(size)
            cfg["update_ui"]()
            return
        model.page_size = max(1, size)
        model.current_page = 1
        model.total_pages = max(1, math.ceil(model.filtered_row_count / model.page_size))
        self._go_to_panel_page(key, 1)

    def _update_pagination_ui(self):
        m = self.preview_model
        total_p = m.total_pages
        curr_p = m.current_page

        self.spin_page.blockSignals(True)
        self.spin_page.setRange(1, total_p)
        self.spin_page.setValue(curr_p)
        self.spin_page.blockSignals(False)

        self.lbl_total_pages.setText(f"of {total_p:,}")
        self.btn_first.setEnabled(curr_p > 1)
        self.btn_prev.setEnabled(curr_p > 1)
        self.btn_next.setEnabled(curr_p < total_p)
        self.btn_last.setEnabled(curr_p < total_p)

        total_rows = m.filtered_row_count
        full_rows = m.total_row_count

        if full_rows == 0:
            self.lbl_page_records.setText("No dataset loaded yet")
            self.lbl_filter_match.setText("NO DATA")
        elif total_rows == 0:
            self.lbl_page_records.setText("0 matching rows found")
            self.lbl_filter_match.setText("0 MATCHES")
            self.lbl_filter_match.setStyleSheet(
                f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
            )
        else:
            start_row = (curr_p - 1) * m.page_size + 1
            end_row = min(curr_p * m.page_size, total_rows)
            filter_suffix = f" (filtered from {full_rows:,})" if total_rows != full_rows else ""
            self.lbl_page_records.setText(f"Showing {start_row:,}–{end_row:,} of {total_rows:,} rows{filter_suffix}")
            if total_rows != full_rows:
                self.lbl_filter_match.setText(f"{total_rows:,} MATCHES")
                self.lbl_filter_match.setStyleSheet(
                    f"background:{T.YELLOW};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;font-weight:bold;"
                )
            else:
                self.lbl_filter_match.setText(f"ALL {full_rows:,} ROWS")
                self.lbl_filter_match.setStyleSheet(
                    f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
                )

    # ═════════════════════════════════════════════════════════════════════════
    #  PANEL 2: POSTGRESQL INGESTION
    # ═════════════════════════════════════════════════════════════════════════
    def _build_postgres_panel(self) -> Card:
        card = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        # Connection grid
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)

        # Host
        grid.addWidget(label("HOST / SERVER", 8, T.TEXT, NORMAL, 1.2), 0, 0)
        self.input_pg_host = QLineEdit("localhost")
        self.input_pg_host.setFixedHeight(36)
        grid.addWidget(self.input_pg_host, 1, 0)

        # Port
        grid.addWidget(label("PORT", 8, T.TEXT, NORMAL, 1.2), 0, 1)
        self.input_pg_port = QLineEdit("5432")
        self.input_pg_port.setFixedHeight(36)
        grid.addWidget(self.input_pg_port, 1, 1)

        # Database
        grid.addWidget(label("DATABASE NAME", 8, T.TEXT, NORMAL, 1.2), 0, 2)
        self.input_pg_db = QLineEdit()
        self.input_pg_db.setPlaceholderText("analytics_db")
        self.input_pg_db.setFixedHeight(36)
        grid.addWidget(self.input_pg_db, 1, 2)

        # Username
        grid.addWidget(label("USERNAME", 8, T.TEXT, NORMAL, 1.2), 2, 0)
        self.input_pg_user = QLineEdit("postgres")
        self.input_pg_user.setFixedHeight(36)
        grid.addWidget(self.input_pg_user, 3, 0)

        # Password
        grid.addWidget(label("PASSWORD", 8, T.TEXT, NORMAL, 1.2), 2, 1)
        self.input_pg_pass = QLineEdit()
        self.input_pg_pass.setEchoMode(QLineEdit.Password)
        self.input_pg_pass.setPlaceholderText("••••••••")
        self.input_pg_pass.setFixedHeight(36)
        grid.addWidget(self.input_pg_pass, 3, 1)

        lay.addLayout(grid)

        # Action Buttons Row: 1. TEST CONNECTION  2. FETCH TABLES FROM DATABASE
        act_row = QHBoxLayout()
        act_row.setSpacing(12)

        self.btn_pg_test_conn = RetroButton("🔌 1. TEST CONNECTION", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=40)
        self.btn_pg_test_conn.clicked.connect(self._on_pg_test_connection)
        act_row.addWidget(self.btn_pg_test_conn)

        self.btn_pg_fetch_tables = PrimaryButton("📋 2. FETCH TABLES FROM DATABASE")
        self.btn_pg_fetch_tables.setFixedHeight(40)
        self.btn_pg_fetch_tables.clicked.connect(self._on_pg_fetch_tables)
        act_row.addWidget(self.btn_pg_fetch_tables)

        self.lbl_pg_conn_status = badge("STATUS: NOT TESTED", bg=T.ACCENT_LIGHT, size=7.5)
        act_row.addWidget(self.lbl_pg_conn_status)
        act_row.addStretch()

        lay.addLayout(act_row)

        # Subtle divider
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.HLine)
        sep1.setStyleSheet(f"background-color:{T.LINE}; min-height:1px; max-height:1px; border:none; margin:4px 0;")
        lay.addWidget(sep1)

        # ─────────────────────────────────────────────────────────────────────
        #  TABLE EXPLORER ROW (CLEAN, BORDERLESS SECTION)
        # ─────────────────────────────────────────────────────────────────────
        tbl_top = QHBoxLayout()
        tbl_top.addWidget(label("SELECT DATABASE TABLE:", 8, T.TEXT, NORMAL, 1.2))
        tbl_top.addStretch()
        self.lbl_pg_table_count = label("No tables fetched yet", 8, T.MUTED, NORMAL)
        tbl_top.addWidget(self.lbl_pg_table_count)
        lay.addLayout(tbl_top)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(10)

        self.combo_pg_tables = QComboBox()
        self.combo_pg_tables.addItem("Select a table (click 'FETCH TABLES' above)...")
        self.combo_pg_tables.setFixedHeight(38)
        self.combo_pg_tables.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_pg_tables.setMinimumContentsLength(16)
        self.combo_pg_tables.setStyleSheet(
            f"QComboBox {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; border-radius:6px; font-weight:bold; font-size:13px; padding:4px 10px; }}"
            f"QComboBox QAbstractItemView {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; selection-background-color:{T.ACCENT_LIGHT}; selection-color:{T.TEXT}; }}"
        )
        sel_row.addWidget(self.combo_pg_tables, 1)

        self.btn_pg_show_table = PrimaryButton("👁️ SHOW TABLE")
        self.btn_pg_show_table.setFixedHeight(38)
        self.btn_pg_show_table.clicked.connect(self._on_pg_show_table)
        sel_row.addWidget(self.btn_pg_show_table)

        self.btn_pg_process_table = RetroButton("⚙️ PROCESS TABLE", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=38)
        self.btn_pg_process_table.clicked.connect(self._on_pg_process_table)
        sel_row.addWidget(self.btn_pg_process_table)

        lay.addLayout(sel_row)

        # Subtle divider
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet(f"background-color:{T.LINE}; min-height:1px; max-height:1px; border:none; margin:4px 0;")
        lay.addWidget(sep2)

        # ─────────────────────────────────────────────────────────────────────
        #  CUSTOM SQL VIEW QUERY (CLEAN, BORDERLESS SECTION)
        # ─────────────────────────────────────────────────────────────────────
        q_top = QHBoxLayout()
        q_top.addWidget(label("CUSTOM SQL VIEW QUERY (READ-ONLY):", 8, T.TEXT, NORMAL, 1.2))
        q_top.addWidget(badge("🔒 STRICT READ-ONLY", bg=T.ACCENT_LIGHT, size=7.0))
        q_top.addStretch()
        lay.addLayout(q_top)

        self.input_pg_query = QPlainTextEdit()
        self.input_pg_query.setPlaceholderText("SELECT * FROM public.sales_records LIMIT 1000;")
        self.input_pg_query.setFixedHeight(72)
        self.input_pg_query.setStyleSheet(
            f"QPlainTextEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 8px;"
            f"  font-family: Consolas, monospace;"
            f"  font-size: 13px;"
            f"  font-weight: bold;"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        lay.addWidget(self.input_pg_query)

        q_btn_row = QHBoxLayout()
        self.btn_pg_exec_query = PrimaryButton("👁️ EXECUTE VIEW QUERY")
        self.btn_pg_exec_query.setFixedHeight(38)
        self.btn_pg_exec_query.clicked.connect(self._on_pg_execute_query)
        q_btn_row.addWidget(self.btn_pg_exec_query)

        self.btn_pg_clear_data = RetroButton("🗑️ CLEAR DATA", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=38)
        self.btn_pg_clear_data.setToolTip("Clear loaded PostgreSQL preview data and free RAM immediately")
        self.btn_pg_clear_data.clicked.connect(self._on_clear_pg_data)
        q_btn_row.addWidget(self.btn_pg_clear_data)

        self.lbl_pg_security_alert = badge("READ-ONLY VERIFIED", bg=T.ACCENT_LIGHT, size=7.5)
        q_btn_row.addStretch()
        q_btn_row.addWidget(self.lbl_pg_security_alert)
        lay.addLayout(q_btn_row)

        self.pg_loading_banner = LoadingBanner(self)
        lay.addWidget(self.pg_loading_banner)

        # ─────────────────────────────────────────────────────────────────────
        #  PAGINATED POSTGRESQL DATA PREVIEW (FILTERING + PAGINATION)
        # ─────────────────────────────────────────────────────────────────────
        lay.addSpacing(6)
        self.pg_preview_container = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        self.pg_preview_container.setVisible(False)  # Hidden initially until user clicks SHOW TABLE or EXECUTE QUERY
        p_lay = QVBoxLayout(self.pg_preview_container)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(12)

        # 1. Filter bar
        filter_box = QHBoxLayout()
        filter_box.setSpacing(10)

        lbl_pg_f_tag = QLabel("FILTER BY:")
        lbl_pg_f_tag.setFont(F(8, NORMAL, 1.0))
        lbl_pg_f_tag.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        filter_box.addWidget(lbl_pg_f_tag)

        self.combo_pg_filter_col = QComboBox()
        self.combo_pg_filter_col.addItem("All Columns")
        self.combo_pg_filter_col.setFixedHeight(34)
        self.combo_pg_filter_col.setMinimumWidth(130)
        self.combo_pg_filter_col.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 2px 8px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_pg_filter_col.currentIndexChanged.connect(self._on_pg_filter_changed)
        filter_box.addWidget(self.combo_pg_filter_col)

        self.input_pg_filter = QLineEdit()
        self.input_pg_filter.setPlaceholderText("🔍 Search / filter rows in real-time (case-insensitive keyword)...")
        self.input_pg_filter.setFixedHeight(34)
        self.input_pg_filter.setStyleSheet(
            f"QLineEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 4px 10px;"
            f"  font-size: 12px;"
            f"}}"
        )
        self.input_pg_filter.textChanged.connect(self._on_pg_filter_changed)
        filter_box.addWidget(self.input_pg_filter, 1)

        self.btn_pg_clear_filter = RetroButton("✖ CLEAR", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34)
        self.btn_pg_clear_filter.setToolTip("Clear search filter text, or click to clear dataset view")
        self.btn_pg_clear_filter.clicked.connect(self._on_pg_clear_filter)
        filter_box.addWidget(self.btn_pg_clear_filter)

        self.lbl_pg_filter_match = badge("ALL ROWS", bg=T.BADGE_PINK, size=7)
        filter_box.addWidget(self.lbl_pg_filter_match)

        p_lay.addLayout(filter_box)

        # 2. Table View (Clean, borderless table, all rows solid white)
        self.pg_preview_table = QTableView()
        self.pg_preview_table.setMinimumHeight(300)
        self.pg_preview_model = PaginatedPolarsTableModel()
        self.pg_preview_table.setModel(self.pg_preview_model)
        self.pg_preview_table.setShowGrid(True)
        self.pg_preview_table.setWordWrap(False)
        self.pg_preview_table.setAlternatingRowColors(False)
        self.pg_preview_table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.pg_preview_table.horizontalHeader().setStretchLastSection(True)
        self.pg_preview_table.verticalHeader().setDefaultSectionSize(30)
        self.pg_preview_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.pg_preview_table.setStyleSheet(
            f"QTableView {{"
            f"  background-color: {T.INSET_TOP};"
            f"  border: none;"
            f"  color: {T.TEXT};"
            f"  gridline-color: {T.LINE};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  font-size: 13px;"
            f"}}"
            f"QTableView::item {{"
            f"  color: {T.TEXT};"
            f"  padding: 6px 12px;"
            f"  border-bottom: 1px solid {T.LINE};"
            f"}}"
            f"QTableView::item:selected {{"
            f"  background-color: {T.ACCENT_LIGHT};"
            f"  color: {T.TEXT};"
            f"}}"
            f"QHeaderView::section {{"
            f"  background-color: {T.SURFACE2};"
            f"  color: {T.TEXT};"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 8px 12px;"
            f"}}"
        )
        p_lay.addWidget(self.pg_preview_table)

        # 3. Pagination Bar (Crisp, fully visible numbers and controls)
        p_nav = QHBoxLayout()
        p_nav.setSpacing(8)

        self.btn_pg_first = RetroButton("⏮ FIRST", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_pg_first.clicked.connect(lambda: self._go_to_pg_page(1))
        p_nav.addWidget(self.btn_pg_first)

        self.btn_pg_prev = RetroButton("◀ PREV", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_pg_prev.clicked.connect(lambda: self._go_to_pg_page(self.pg_preview_model.current_page - 1))
        p_nav.addWidget(self.btn_pg_prev)

        lbl_pg_p_tag = QLabel("PAGE:")
        lbl_pg_p_tag.setFont(F(8, NORMAL))
        lbl_pg_p_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_pg_p_tag)

        self.spin_pg_page = QSpinBox()
        self.spin_pg_page.setRange(1, 1)
        self.spin_pg_page.setValue(1)
        self.spin_pg_page.setFixedHeight(32)
        self.spin_pg_page.setFixedWidth(64)
        self.spin_pg_page.setStyleSheet(
            f"QSpinBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 13px;"
            f"  padding: 2px 4px;"
            f"}}"
        )
        self.spin_pg_page.valueChanged.connect(self._go_to_pg_page)
        p_nav.addWidget(self.spin_pg_page)

        self.lbl_pg_total_pages = QLabel("of 1")
        self.lbl_pg_total_pages.setFont(F(8.5, NORMAL))
        self.lbl_pg_total_pages.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_pg_total_pages)

        self.btn_pg_next = RetroButton("NEXT ▶", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_pg_next.clicked.connect(lambda: self._go_to_pg_page(self.pg_preview_model.current_page + 1))
        p_nav.addWidget(self.btn_pg_next)

        self.btn_pg_last = RetroButton("LAST ⏭", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_pg_last.clicked.connect(lambda: self._go_to_pg_page(self.pg_preview_model.total_pages))
        p_nav.addWidget(self.btn_pg_last)

        p_nav.addSpacing(16)
        lbl_pg_sz_tag = QLabel("PAGE SIZE:")
        lbl_pg_sz_tag.setFont(F(8, NORMAL))
        lbl_pg_sz_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_pg_sz_tag)

        self.combo_pg_page_size = QComboBox()
        self.combo_pg_page_size.addItems(["25 rows / page", "50 rows / page", "100 rows / page", "250 rows / page"])
        self.combo_pg_page_size.setCurrentIndex(1)
        self.combo_pg_page_size.setFixedHeight(32)
        self.combo_pg_page_size.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  padding: 2px 6px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_pg_page_size.currentIndexChanged.connect(self._on_pg_page_size_changed)
        p_nav.addWidget(self.combo_pg_page_size)

        p_nav.addStretch()
        self.lbl_pg_page_records = QLabel("No dataset loaded yet")
        self.lbl_pg_page_records.setFont(F(8, NORMAL))
        self.lbl_pg_page_records.setStyleSheet(f"color: {T.MUTED}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_pg_page_records)

        p_lay.addLayout(p_nav)

        lay.addWidget(self.pg_preview_container)
        lay.addStretch(1)
        return card

    def _sync_postgres_variables(self):
        self.var_postgres_host = self.input_pg_host.text().strip() or "localhost"
        self.var_postgres_port = self.input_pg_port.text().strip() or "5432"
        self.var_postgres_database = self.input_pg_db.text().strip()
        self.var_postgres_username = self.input_pg_user.text().strip()
        self.var_postgres_password = self.input_pg_pass.text()
        self.var_postgres_query = self.input_pg_query.toPlainText().strip()

        page.var_postgres_host = self.var_postgres_host
        page.var_postgres_port = self.var_postgres_port
        page.var_postgres_database = self.var_postgres_database
        page.var_postgres_username = self.var_postgres_username
        page.var_postgres_password = self.var_postgres_password
        page.var_postgres_query = self.var_postgres_query
        self._persist_ingestion_state("postgres")

    def _on_pg_test_connection(self):
        self._sync_postgres_variables()
        db_name = self.var_postgres_database
        self.lbl_pg_conn_status.setText("⏳ TESTING CONNECTION...")

        def _task(_prog, _cancel):
            import user.inputs.raw.all_data_inputs as adi
            return adi.PostgreSQL.test_connection()

        def _ok(res):
            ok, msg = res
            if ok:
                self.lbl_pg_conn_status.setText("🟢 CONNECTED SUCCESSFULLY")
                self.lbl_pg_conn_status.setStyleSheet(
                    f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"PostgreSQL connection to '{db_name}' succeeded!")
            else:
                self.lbl_pg_conn_status.setText("🔴 CONNECTION FAILED")
                self.lbl_pg_conn_status.setStyleSheet(
                    f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"PostgreSQL error: {msg}")

        def _err(e):
            err_msg = str(e).splitlines()[0] if str(e) else "Connection failed"
            self.lbl_pg_conn_status.setText("🔴 CONNECTION FAILED")
            self.lbl_pg_conn_status.setStyleSheet(
                f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            self._notify_action(f"PostgreSQL error: {err_msg}")

        self._run_conn_task(
            "pg_test",
            self.btn_pg_test_conn,
            "⏳ TESTING...",
            "🔌 1. TEST CONNECTION",
            _task,
            _ok,
            _err,
        )

    def _on_pg_fetch_tables(self):
        self._sync_postgres_variables()
        self.lbl_pg_conn_status.setText("⏳ FETCHING TABLES...")

        def _task(_prog, _cancel):
            import user.inputs.raw.all_data_inputs as adi
            return adi.PostgreSQL.fetch_tables()

        def _ok(tables):
            self.combo_pg_tables.blockSignals(True)
            self.combo_pg_tables.clear()
            if tables:
                for t in tables:
                    self.combo_pg_tables.addItem(t)
                self.lbl_pg_table_count.setText(f"Found {len(tables)} tables")
                self.lbl_pg_conn_status.setText("🟢 TABLES FETCHED")
                self.lbl_pg_conn_status.setStyleSheet(
                    f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"Fetched {len(tables)} tables via all_data_inputs.py")
            else:
                self.combo_pg_tables.addItem("No user tables found in database.")
                self.lbl_pg_table_count.setText("0 tables found")
                self._notify_action("Connected, but 0 base tables found.")
            self.combo_pg_tables.blockSignals(False)

        def _err(e):
            err_msg = str(e).splitlines()[0] if str(e) else "Failed to fetch tables"
            self.lbl_pg_conn_status.setText("🔴 FETCH FAILED")
            self.lbl_pg_conn_status.setStyleSheet(
                f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            self._notify_action(f"Failed to fetch tables: {err_msg}")

        self._run_conn_task(
            "pg_fetch",
            self.btn_pg_fetch_tables,
            "⏳ FETCHING...",
            "📋 2. FETCH TABLES FROM DATABASE",
            _task,
            _ok,
            _err,
        )

    def _on_pg_show_table(self):
        tbl = self.combo_pg_tables.currentText().strip()
        if not tbl or tbl.startswith("Select") or tbl.startswith("No user") or tbl.startswith("Error"):
            self._notify_action("⚠️ Please fetch and select a valid table first.")
            return

        self.input_pg_query.setPlainText(f"SELECT * FROM {tbl};")
        self._sync_postgres_variables()

        def _task(prog, _cancel):
            prog(25, 100, f"Querying PostgreSQL '{tbl}'")
            import user.inputs.raw.all_data_inputs as adi
            res = adi.PostgreSQL.fetch_table_paginated(tbl) if hasattr(adi.PostgreSQL, "fetch_table_paginated") else adi.PostgreSQL.fetch_table_data(tbl)
            prog(75, 100, "Loading first page")
            initial_rows = self._prefetch_initial_rows(res, self.pg_preview_model.page_size)
            prog(100, 100, "Ready")
            return res, initial_rows

        def _ok(res_pair):
            res, initial_rows = res_pair
            if isinstance(res, pl.DataFrame):
                msg = f"Loaded {res.height:,} rows × {res.width} cols from {tbl} (via all_data_inputs.py)"
            else:
                msg = f"Showing {res.total_rows:,} rows × {len(res.headers)} cols from {tbl} (server-paginated)"
            self._display_panel_result("pg", res, msg, initial_rows=initial_rows)

        self._run_panel_task(
            "pg",
            f"Loading PostgreSQL table '{tbl}', please wait...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"PostgreSQL Query Error: {str(ex).splitlines()[0] if str(ex) else 'Failed to load table'}"
            ),
        )

    def _on_pg_process_table(self):
        tbl = self.combo_pg_tables.currentText().strip()
        if not tbl or tbl.startswith("Select") or tbl.startswith("No user") or tbl.startswith("Error"):
            self._notify_action("⚠️ Please fetch and select a valid table first.")
            return

        self._sync_postgres_variables()
        self.var_postgres_query = f"SELECT * FROM {tbl};"
        for st in self._page_states():
            st.var_postgres_query = self.var_postgres_query
        self._persist_ingestion_state("postgres")

        def _task(prog, cancel):
            return self._execute_extractor("PostGresExtractor", progress_cb=prog, cancel_event=cancel)

        def _ok(parquet_path):
            self._set_last_parquet_path(parquet_path)
            if parquet_path:
                self._notify_action(f"✓ Extracted '{tbl}' to {Path(parquet_path).name}")
            else:
                self._notify_action(
                    f"⚠️ No Parquet generated for '{tbl}' (0 rows or PostgreSQL connection/query error)."
                )
            payload = {
                "action": "process_table",
                "source_type": "postgres",
                "table_name": tbl,
                "host": self.var_postgres_host,
                "port": self.var_postgres_port,
                "database": self.var_postgres_database,
                "username": self.var_postgres_username,
                "query": self.var_postgres_query,
                "parquet_path": parquet_path,
            }
            self.ingest_requested.emit(payload)

        self._run_process_task(
            "pg",
            self.btn_pg_process_table,
            "⚙️ PROCESS TABLE",
            f"Extracting PostgreSQL table '{tbl}' via PostGresExtractor...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"PostgreSQL Extraction Error: {str(ex).splitlines()[0] if str(ex) else 'Failed to extract table'}"
            ),
        )

    def _on_pg_execute_query(self):
        query = self.input_pg_query.toPlainText().strip()
        if not query:
            self._notify_action("⚠️ Please enter a SQL query.")
            return

        self._sync_postgres_variables()

        def _task(prog, _cancel):
            prog(25, 100, "Executing PostgreSQL query")
            import user.inputs.raw.all_data_inputs as adi
            res = adi.PostgreSQL.execute_view_query_paginated(query) if hasattr(adi.PostgreSQL, "execute_view_query_paginated") else adi.PostgreSQL.execute_view_query(query)
            prog(75, 100, "Loading first page")
            initial_rows = self._prefetch_initial_rows(res, self.pg_preview_model.page_size)
            prog(100, 100, "Ready")
            return res, initial_rows

        def _ok(res_pair):
            res, initial_rows = res_pair
            self.lbl_pg_security_alert.setText("🔒 READ-ONLY: VALIDATED")
            self.lbl_pg_security_alert.setStyleSheet(
                f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            if isinstance(res, pl.DataFrame):
                msg = f"Loaded {res.height:,} rows × {res.width} cols (via all_data_inputs.py)"
            else:
                msg = f"Showing {res.total_rows:,} rows × {len(res.headers)} cols (server-paginated)"
            self._display_panel_result("pg", res, msg, initial_rows=initial_rows)

        def _err(ex):
            if isinstance(ex, PermissionError):
                self.lbl_pg_security_alert.setText(f"🚫 {ex}")
                self.lbl_pg_security_alert.setStyleSheet(
                    f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"Blocked by security rule: {ex}")
            else:
                err_msg = str(ex).splitlines()[0] if str(ex) else "Query execution failed"
                self._notify_action(f"PostgreSQL Query Error: {err_msg}")

        self._run_panel_task(
            "pg",
            "Executing PostgreSQL query, please wait...",
            _task,
            _ok,
            on_error=_err,
        )

    def _display_pg_preview_data(self, df: pl.DataFrame):
        self.pg_preview_container.setVisible(True)
        self.panels_stack.updateGeometry()
        self.pg_preview_table.setUpdatesEnabled(False)
        try:
            self.pg_preview_model.set_dataframe(df)
            self._update_pg_filter_columns()
            self._update_pg_pagination_ui()
            self.pg_preview_table.resizeColumnsToContents()
        finally:
            self.pg_preview_table.setUpdatesEnabled(True)

    def _update_pg_filter_columns(self):
        current_selection = self.combo_pg_filter_col.currentText()
        self.combo_pg_filter_col.blockSignals(True)
        self.combo_pg_filter_col.clear()
        self.combo_pg_filter_col.addItem("All Columns")
        for c in self.pg_preview_model.columns:
            self.combo_pg_filter_col.addItem(str(c))
        idx = self.combo_pg_filter_col.findText(current_selection)
        if idx >= 0:
            self.combo_pg_filter_col.setCurrentIndex(idx)
        else:
            self.combo_pg_filter_col.setCurrentIndex(0)
        self.combo_pg_filter_col.blockSignals(False)

    def _on_pg_filter_changed(self):
        self._schedule_panel_filter("pg")

    def _on_clear_pg_data(self):
        self._release_preview_memory(
            self.pg_preview_model,
            self.pg_preview_table,
            self.pg_preview_container,
            self.input_pg_filter,
            self.combo_pg_filter_col,
            self._update_pg_pagination_ui,
            hide_container=True,
            notify_msg="✓ PostgreSQL data preview cleared and memory released.",
        )

    def _on_pg_clear_filter(self):
        has_filter = bool(self.input_pg_filter.text().strip())
        if not has_filter:
            self._on_clear_pg_data()
            return

        self.input_pg_filter.blockSignals(True)
        self.input_pg_filter.clear()
        self.input_pg_filter.blockSignals(False)
        self.combo_pg_filter_col.blockSignals(True)
        self.combo_pg_filter_col.setCurrentIndex(0)
        self.combo_pg_filter_col.blockSignals(False)
        self._apply_panel_filter_now("pg")
        self.pg_preview_table.viewport().update()

    def _go_to_pg_page(self, page_num: int):
        self._go_to_panel_page("pg", page_num)

    def _on_pg_page_size_changed(self, idx: int):
        sizes = [25, 50, 100, 250]
        size = sizes[idx] if idx < len(sizes) else 50
        self._on_panel_page_size_changed("pg", size)

    def _update_pg_pagination_ui(self):
        m = self.pg_preview_model
        total_p = m.total_pages
        curr_p = m.current_page

        self.spin_pg_page.blockSignals(True)
        self.spin_pg_page.setRange(1, total_p)
        self.spin_pg_page.setValue(curr_p)
        self.spin_pg_page.blockSignals(False)

        self.lbl_pg_total_pages.setText(f"of {total_p:,}")
        self.btn_pg_first.setEnabled(curr_p > 1)
        self.btn_pg_prev.setEnabled(curr_p > 1)
        self.btn_pg_next.setEnabled(curr_p < total_p)
        self.btn_pg_last.setEnabled(curr_p < total_p)

        total_rows = m.filtered_row_count
        full_rows = m.total_row_count

        if full_rows == 0:
            self.lbl_pg_page_records.setText("No dataset loaded yet")
            self.lbl_pg_filter_match.setText("NO DATA")
        elif total_rows == 0:
            self.lbl_pg_page_records.setText("0 matching rows found")
            self.lbl_pg_filter_match.setText("0 MATCHES")
            self.lbl_pg_filter_match.setStyleSheet(
                f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
            )
        else:
            start_row = (curr_p - 1) * m.page_size + 1
            end_row = min(curr_p * m.page_size, total_rows)
            filter_suffix = f" (filtered from {full_rows:,})" if total_rows != full_rows else ""
            self.lbl_pg_page_records.setText(f"Showing {start_row:,}–{end_row:,} of {total_rows:,} rows{filter_suffix}")
            if total_rows != full_rows:
                self.lbl_pg_filter_match.setText(f"{total_rows:,} MATCHES")
                self.lbl_pg_filter_match.setStyleSheet(
                    f"background:{T.YELLOW};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;font-weight:bold;"
                )
            else:
                self.lbl_pg_filter_match.setText(f"ALL {full_rows:,} ROWS")
                self.lbl_pg_filter_match.setStyleSheet(
                    f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
                )

    # ═════════════════════════════════════════════════════════════════════════
    #  PANEL 3: MSSQL SERVER INGESTION
    # ═════════════════════════════════════════════════════════════════════════
    def _build_mssql_panel(self) -> Card:
        card = Card(shadow_color="#FFF3D6", bg_color=T.SURFACE)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        # Connection grid
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)

        # Server
        grid.addWidget(label("MSSQL SERVER / HOST", 8, T.TEXT, NORMAL, 1.2), 0, 0)
        self.input_ms_server = QLineEdit("localhost")
        self.input_ms_server.setFixedHeight(36)
        grid.addWidget(self.input_ms_server, 1, 0)

        # Port
        grid.addWidget(label("PORT", 8, T.TEXT, NORMAL, 1.2), 0, 1)
        self.input_ms_port = QLineEdit("1433")
        self.input_ms_port.setFixedHeight(36)
        grid.addWidget(self.input_ms_port, 1, 1)

        # Database
        grid.addWidget(label("DATABASE NAME", 8, T.TEXT, NORMAL, 1.2), 0, 2)
        self.input_ms_db = QLineEdit()
        self.input_ms_db.setPlaceholderText("EnterpriseDB")
        self.input_ms_db.setFixedHeight(36)
        grid.addWidget(self.input_ms_db, 1, 2)

        # Username
        grid.addWidget(label("USERNAME (SA / SQL AUTH)", 8, T.TEXT, NORMAL, 1.2), 2, 0)
        self.input_ms_user = QLineEdit("sa")
        self.input_ms_user.setFixedHeight(36)
        grid.addWidget(self.input_ms_user, 3, 0)

        # Password
        grid.addWidget(label("PASSWORD", 8, T.TEXT, NORMAL, 1.2), 2, 1)
        self.input_ms_pass = QLineEdit()
        self.input_ms_pass.setEchoMode(QLineEdit.Password)
        self.input_ms_pass.setPlaceholderText("••••••••")
        self.input_ms_pass.setFixedHeight(36)
        grid.addWidget(self.input_ms_pass, 3, 1)

        lay.addLayout(grid)

        # Action Buttons Row: 1. TEST CONNECTION  2. FETCH TABLES FROM DATABASE
        act_row = QHBoxLayout()
        act_row.setSpacing(12)

        self.btn_ms_test_conn = RetroButton("🔌 1. TEST CONNECTION", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=40)
        self.btn_ms_test_conn.clicked.connect(self._on_ms_test_connection)
        act_row.addWidget(self.btn_ms_test_conn)

        self.btn_ms_fetch_tables = PrimaryButton("📋 2. FETCH TABLES FROM DATABASE")
        self.btn_ms_fetch_tables.setFixedHeight(40)
        self.btn_ms_fetch_tables.clicked.connect(self._on_ms_fetch_tables)
        act_row.addWidget(self.btn_ms_fetch_tables)

        self.lbl_ms_conn_status = badge("STATUS: NOT TESTED", bg=T.ACCENT_LIGHT, size=7.5)
        act_row.addWidget(self.lbl_ms_conn_status)
        act_row.addStretch()

        lay.addLayout(act_row)

        # Subtle divider
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.HLine)
        sep1.setStyleSheet(f"background-color:{T.LINE}; min-height:1px; max-height:1px; border:none; margin:4px 0;")
        lay.addWidget(sep1)

        # ─────────────────────────────────────────────────────────────────────
        #  TABLE EXPLORER ROW (CLEAN, BORDERLESS SECTION)
        # ─────────────────────────────────────────────────────────────────────
        tbl_top = QHBoxLayout()
        tbl_top.addWidget(label("SELECT MSSQL TABLE:", 8, T.TEXT, NORMAL, 1.2))
        tbl_top.addStretch()
        self.lbl_ms_table_count = label("No tables fetched yet", 8, T.MUTED, NORMAL)
        tbl_top.addWidget(self.lbl_ms_table_count)
        lay.addLayout(tbl_top)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(10)

        self.combo_ms_tables = QComboBox()
        self.combo_ms_tables.addItem("Select a table (click 'FETCH TABLES' above)...")
        self.combo_ms_tables.setFixedHeight(38)
        self.combo_ms_tables.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_ms_tables.setMinimumContentsLength(16)
        self.combo_ms_tables.setStyleSheet(
            f"QComboBox {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; border-radius:6px; font-weight:bold; font-size:13px; padding:4px 10px; }}"
            f"QComboBox QAbstractItemView {{ background:{T.INSET_TOP}; color:{T.TEXT}; border:1px solid {T.LINE2}; selection-background-color:{T.ACCENT_LIGHT}; selection-color:{T.TEXT}; }}"
        )
        sel_row.addWidget(self.combo_ms_tables, 1)

        self.btn_ms_show_table = PrimaryButton("👁️ SHOW TABLE")
        self.btn_ms_show_table.setFixedHeight(38)
        self.btn_ms_show_table.clicked.connect(self._on_ms_show_table)
        sel_row.addWidget(self.btn_ms_show_table)

        self.btn_ms_process_table = RetroButton("⚙️ PROCESS TABLE", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=38)
        self.btn_ms_process_table.clicked.connect(self._on_ms_process_table)
        sel_row.addWidget(self.btn_ms_process_table)

        lay.addLayout(sel_row)

        # Subtle divider
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        sep2.setStyleSheet(f"background-color:{T.LINE}; min-height:1px; max-height:1px; border:none; margin:4px 0;")
        lay.addWidget(sep2)

        # ─────────────────────────────────────────────────────────────────────
        #  CUSTOM SQL VIEW QUERY (CLEAN, BORDERLESS SECTION)
        # ─────────────────────────────────────────────────────────────────────
        q_top = QHBoxLayout()
        q_top.addWidget(label("CUSTOM T-SQL VIEW QUERY (READ-ONLY):", 8, T.TEXT, NORMAL, 1.2))
        q_top.addWidget(badge("🔒 STRICT READ-ONLY", bg=T.ACCENT_LIGHT, size=7.0))
        q_top.addStretch()
        lay.addLayout(q_top)

        self.input_ms_query = QPlainTextEdit()
        self.input_ms_query.setPlaceholderText("SELECT TOP 1000 * FROM dbo.Orders;")
        self.input_ms_query.setFixedHeight(72)
        self.input_ms_query.setStyleSheet(
            f"QPlainTextEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 8px;"
            f"  font-family: Consolas, monospace;"
            f"  font-size: 13px;"
            f"  font-weight: bold;"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        lay.addWidget(self.input_ms_query)

        q_btn_row = QHBoxLayout()
        self.btn_ms_exec_query = PrimaryButton("👁️ EXECUTE VIEW QUERY")
        self.btn_ms_exec_query.setFixedHeight(38)
        self.btn_ms_exec_query.clicked.connect(self._on_ms_execute_query)
        q_btn_row.addWidget(self.btn_ms_exec_query)

        self.btn_ms_clear_data = RetroButton("🗑️ CLEAR DATA", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=38)
        self.btn_ms_clear_data.setToolTip("Clear loaded MSSQL preview data and free RAM immediately")
        self.btn_ms_clear_data.clicked.connect(self._on_clear_ms_data)
        q_btn_row.addWidget(self.btn_ms_clear_data)

        self.lbl_ms_security_alert = badge("READ-ONLY VERIFIED", bg=T.ACCENT_LIGHT, size=7.5)
        q_btn_row.addStretch()
        q_btn_row.addWidget(self.lbl_ms_security_alert)
        lay.addLayout(q_btn_row)

        self.ms_loading_banner = LoadingBanner(self)
        lay.addWidget(self.ms_loading_banner)

        # ─────────────────────────────────────────────────────────────────────
        #  PAGINATED MSSQL DATA PREVIEW (FILTERING + PAGINATION)
        # ─────────────────────────────────────────────────────────────────────
        lay.addSpacing(6)
        self.ms_preview_container = Card(shadow_color="#FFF3D6", bg_color=T.SURFACE)
        self.ms_preview_container.setVisible(False)  # Hidden initially until user clicks SHOW TABLE or EXECUTE QUERY
        p_lay = QVBoxLayout(self.ms_preview_container)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(12)

        # 1. Filter bar
        filter_box = QHBoxLayout()
        filter_box.setSpacing(10)

        lbl_ms_f_tag = QLabel("FILTER BY:")
        lbl_ms_f_tag.setFont(F(8, NORMAL, 1.0))
        lbl_ms_f_tag.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        filter_box.addWidget(lbl_ms_f_tag)

        self.combo_ms_filter_col = QComboBox()
        self.combo_ms_filter_col.addItem("All Columns")
        self.combo_ms_filter_col.setFixedHeight(34)
        self.combo_ms_filter_col.setMinimumWidth(130)
        self.combo_ms_filter_col.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 2px 8px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_ms_filter_col.currentIndexChanged.connect(self._on_ms_filter_changed)
        filter_box.addWidget(self.combo_ms_filter_col)

        self.input_ms_filter = QLineEdit()
        self.input_ms_filter.setPlaceholderText("🔍 Search / filter rows in real-time (case-insensitive keyword)...")
        self.input_ms_filter.setFixedHeight(34)
        self.input_ms_filter.setStyleSheet(
            f"QLineEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 4px 10px;"
            f"  font-size: 12px;"
            f"}}"
        )
        self.input_ms_filter.textChanged.connect(self._on_ms_filter_changed)
        filter_box.addWidget(self.input_ms_filter, 1)

        self.btn_ms_clear_filter = RetroButton("✖ CLEAR", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34)
        self.btn_ms_clear_filter.setToolTip("Clear search filter text, or click to clear dataset view")
        self.btn_ms_clear_filter.clicked.connect(self._on_ms_clear_filter)
        filter_box.addWidget(self.btn_ms_clear_filter)

        self.lbl_ms_filter_match = badge("ALL ROWS", bg=T.BADGE_PINK, size=7)
        filter_box.addWidget(self.lbl_ms_filter_match)

        p_lay.addLayout(filter_box)

        # 2. Table View (Clean, borderless table, all rows solid white)
        self.ms_preview_table = QTableView()
        self.ms_preview_table.setMinimumHeight(300)
        self.ms_preview_model = PaginatedPolarsTableModel()
        self.ms_preview_table.setModel(self.ms_preview_model)
        self.ms_preview_table.setShowGrid(True)
        self.ms_preview_table.setWordWrap(False)
        self.ms_preview_table.setAlternatingRowColors(False)
        self.ms_preview_table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.ms_preview_table.horizontalHeader().setStretchLastSection(True)
        self.ms_preview_table.verticalHeader().setDefaultSectionSize(30)
        self.ms_preview_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.ms_preview_table.setStyleSheet(
            f"QTableView {{"
            f"  background-color: {T.INSET_TOP};"
            f"  border: none;"
            f"  color: {T.TEXT};"
            f"  gridline-color: {T.LINE};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  font-size: 13px;"
            f"}}"
            f"QTableView::item {{"
            f"  color: {T.TEXT};"
            f"  padding: 6px 12px;"
            f"  border-bottom: 1px solid {T.LINE};"
            f"}}"
            f"QTableView::item:selected {{"
            f"  background-color: {T.ACCENT_LIGHT};"
            f"  color: {T.TEXT};"
            f"}}"
            f"QHeaderView::section {{"
            f"  background-color: {T.SURFACE2};"
            f"  color: {T.TEXT};"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 8px 12px;"
            f"}}"
        )
        p_lay.addWidget(self.ms_preview_table)

        # 3. Pagination Bar (Crisp, fully visible numbers and controls)
        p_nav = QHBoxLayout()
        p_nav.setSpacing(8)

        self.btn_ms_first = RetroButton("⏮ FIRST", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_ms_first.clicked.connect(lambda: self._go_to_ms_page(1))
        p_nav.addWidget(self.btn_ms_first)

        self.btn_ms_prev = RetroButton("◀ PREV", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_ms_prev.clicked.connect(lambda: self._go_to_ms_page(self.ms_preview_model.current_page - 1))
        p_nav.addWidget(self.btn_ms_prev)

        lbl_ms_p_tag = QLabel("PAGE:")
        lbl_ms_p_tag.setFont(F(8, NORMAL))
        lbl_ms_p_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_ms_p_tag)

        self.spin_ms_page = QSpinBox()
        self.spin_ms_page.setRange(1, 1)
        self.spin_ms_page.setValue(1)
        self.spin_ms_page.setFixedHeight(32)
        self.spin_ms_page.setFixedWidth(64)
        self.spin_ms_page.setStyleSheet(
            f"QSpinBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 13px;"
            f"  padding: 2px 4px;"
            f"}}"
        )
        self.spin_ms_page.valueChanged.connect(self._go_to_ms_page)
        p_nav.addWidget(self.spin_ms_page)

        self.lbl_ms_total_pages = QLabel("of 1")
        self.lbl_ms_total_pages.setFont(F(8.5, NORMAL))
        self.lbl_ms_total_pages.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_ms_total_pages)

        self.btn_ms_next = RetroButton("NEXT ▶", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_ms_next.clicked.connect(lambda: self._go_to_ms_page(self.ms_preview_model.current_page + 1))
        p_nav.addWidget(self.btn_ms_next)

        self.btn_ms_last = RetroButton("LAST ⏭", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_ms_last.clicked.connect(lambda: self._go_to_ms_page(self.ms_preview_model.total_pages))
        p_nav.addWidget(self.btn_ms_last)

        p_nav.addSpacing(16)
        lbl_ms_sz_tag = QLabel("PAGE SIZE:")
        lbl_ms_sz_tag.setFont(F(8, NORMAL))
        lbl_ms_sz_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_ms_sz_tag)

        self.combo_ms_page_size = QComboBox()
        self.combo_ms_page_size.addItems(["25 rows / page", "50 rows / page", "100 rows / page", "250 rows / page"])
        self.combo_ms_page_size.setCurrentIndex(1)
        self.combo_ms_page_size.setFixedHeight(32)
        self.combo_ms_page_size.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  padding: 2px 6px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_ms_page_size.currentIndexChanged.connect(self._on_ms_page_size_changed)
        p_nav.addWidget(self.combo_ms_page_size)

        p_nav.addStretch()
        self.lbl_ms_page_records = QLabel("No dataset loaded yet")
        self.lbl_ms_page_records.setFont(F(8, NORMAL))
        self.lbl_ms_page_records.setStyleSheet(f"color: {T.MUTED}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_ms_page_records)

        p_lay.addLayout(p_nav)

        lay.addWidget(self.ms_preview_container)
        lay.addStretch(1)
        return card

    def _sync_mssql_variables(self):
        self.var_mssql_server = self.input_ms_server.text().strip() or "localhost"
        self.var_mssql_port = self.input_ms_port.text().strip() or "1433"
        self.var_mssql_database = self.input_ms_db.text().strip()
        self.var_mssql_username = self.input_ms_user.text().strip()
        self.var_mssql_password = self.input_ms_pass.text()
        self.var_mssql_query = self.input_ms_query.toPlainText().strip()

        page.var_mssql_server = self.var_mssql_server
        page.var_mssql_port = self.var_mssql_port
        page.var_mssql_database = self.var_mssql_database
        page.var_mssql_username = self.var_mssql_username
        page.var_mssql_password = self.var_mssql_password
        page.var_mssql_query = self.var_mssql_query
        self._persist_ingestion_state("mssql")

    def _on_ms_test_connection(self):
        self._sync_mssql_variables()
        db_name = self.var_mssql_database
        self.lbl_ms_conn_status.setText("⏳ TESTING CONNECTION...")

        def _task(_prog, _cancel):
            import user.inputs.raw.all_data_inputs as adi
            return adi.MsSQL.test_connections()

        def _ok(res):
            ok, msg = res
            if ok:
                self.lbl_ms_conn_status.setText("🟢 CONNECTED SUCCESSFULLY")
                self.lbl_ms_conn_status.setStyleSheet(
                    f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"MSSQL connection to '{db_name}' succeeded!")
            else:
                self.lbl_ms_conn_status.setText("🔴 CONNECTION FAILED")
                self.lbl_ms_conn_status.setStyleSheet(
                    f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"MSSQL error: {msg}")

        def _err(e):
            err_msg = str(e).splitlines()[0] if str(e) else "Connection failed"
            self.lbl_ms_conn_status.setText("🔴 CONNECTION FAILED")
            self.lbl_ms_conn_status.setStyleSheet(
                f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            self._notify_action(f"MSSQL error: {err_msg}")

        self._run_conn_task(
            "ms_test",
            self.btn_ms_test_conn,
            "⏳ TESTING...",
            "🔌 1. TEST CONNECTION",
            _task,
            _ok,
            _err,
        )

    def _on_ms_fetch_tables(self):
        self._sync_mssql_variables()
        self.lbl_ms_conn_status.setText("⏳ FETCHING TABLES...")

        def _task(_prog, _cancel):
            import user.inputs.raw.all_data_inputs as adi
            return adi.MsSQL.fetch_tables()

        def _ok(tables):
            self.combo_ms_tables.blockSignals(True)
            self.combo_ms_tables.clear()
            if tables:
                for t in tables:
                    self.combo_ms_tables.addItem(t)
                self.lbl_ms_table_count.setText(f"Found {len(tables)} tables")
                self.lbl_ms_conn_status.setText("🟢 TABLES FETCHED")
                self.lbl_ms_conn_status.setStyleSheet(
                    f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"Fetched {len(tables)} tables via all_data_inputs.py")
            else:
                self.combo_ms_tables.addItem("No user tables found in database.")
                self.lbl_ms_table_count.setText("0 tables found")
                self._notify_action("Connected, but 0 base tables found.")
            self.combo_ms_tables.blockSignals(False)

        def _err(e):
            err_msg = str(e).splitlines()[0] if str(e) else "Failed to fetch tables"
            self.lbl_ms_conn_status.setText("🔴 FETCH FAILED")
            self.lbl_ms_conn_status.setStyleSheet(
                f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            self._notify_action(f"Failed to fetch tables: {err_msg}")

        self._run_conn_task(
            "ms_fetch",
            self.btn_ms_fetch_tables,
            "⏳ FETCHING...",
            "📋 2. FETCH TABLES FROM DATABASE",
            _task,
            _ok,
            _err,
        )

    def _on_ms_show_table(self):
        tbl = self.combo_ms_tables.currentText().strip()
        if not tbl or tbl.startswith("Select") or tbl.startswith("No user") or tbl.startswith("Error"):
            self._notify_action("⚠️ Please fetch and select a valid table first.")
            return

        self.input_ms_query.setPlainText(f"SELECT * FROM {tbl};")
        self._sync_mssql_variables()

        def _task(prog, _cancel):
            prog(25, 100, f"Querying MSSQL '{tbl}'")
            import user.inputs.raw.all_data_inputs as adi
            res = adi.MsSQL.fetch_table_paginated(tbl) if hasattr(adi.MsSQL, "fetch_table_paginated") else adi.MsSQL.fetch_table_data(tbl)
            prog(75, 100, "Loading first page")
            initial_rows = self._prefetch_initial_rows(res, self.ms_preview_model.page_size)
            prog(100, 100, "Ready")
            return res, initial_rows

        def _ok(res_pair):
            res, initial_rows = res_pair
            if isinstance(res, pl.DataFrame):
                msg = f"Loaded {res.height:,} rows × {res.width} cols from {tbl} (via all_data_inputs.py)"
            else:
                msg = f"Showing {res.total_rows:,} rows × {len(res.headers)} cols from {tbl} (server-paginated)"
            self._display_panel_result("ms", res, msg, initial_rows=initial_rows)

        self._run_panel_task(
            "ms",
            f"Loading MSSQL table '{tbl}', please wait...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"MSSQL Query Error: {str(ex).splitlines()[0] if str(ex) else 'Failed to load table'}"
            ),
        )

    def _on_ms_process_table(self):
        tbl = self.combo_ms_tables.currentText().strip()
        if not tbl or tbl.startswith("Select") or tbl.startswith("No user") or tbl.startswith("Error"):
            self._notify_action("⚠️ Please fetch and select a valid table first.")
            return

        self._sync_mssql_variables()
        self.var_mssql_query = f"SELECT TOP 1000 * FROM {tbl};"
        for st in self._page_states():
            st.var_mssql_query = self.var_mssql_query
        self._persist_ingestion_state("mssql")

        def _task(prog, cancel):
            return self._execute_extractor("SSMSExtractor", progress_cb=prog, cancel_event=cancel)

        def _ok(parquet_path):
            self._set_last_parquet_path(parquet_path)
            if parquet_path:
                self._notify_action(f"✓ Extracted '{tbl}' to {Path(parquet_path).name}")
            else:
                self._notify_action(
                    f"⚠️ No Parquet generated for '{tbl}' (0 rows or MSSQL connection/query error)."
                )
            payload = {
                "action": "process_table",
                "source_type": "mssql",
                "table_name": tbl,
                "server": self.var_mssql_server,
                "port": self.var_mssql_port,
                "database": self.var_mssql_database,
                "username": self.var_mssql_username,
                "query": self.var_mssql_query,
                "parquet_path": parquet_path,
            }
            self.ingest_requested.emit(payload)

        self._run_process_task(
            "ms",
            self.btn_ms_process_table,
            "⚙️ PROCESS TABLE",
            f"Extracting MSSQL table '{tbl}' via SSMSExtractor...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"MSSQL Extraction Error: {str(ex).splitlines()[0] if str(ex) else 'Failed to extract table'}"
            ),
        )

    def _on_ms_execute_query(self):
        query = self.input_ms_query.toPlainText().strip()
        if not query:
            self._notify_action("⚠️ Please enter a SQL query.")
            return

        self._sync_mssql_variables()

        def _task(prog, _cancel):
            prog(25, 100, "Executing MSSQL query")
            import user.inputs.raw.all_data_inputs as adi
            res = adi.MsSQL.execute_view_query_paginated(query) if hasattr(adi.MsSQL, "execute_view_query_paginated") else adi.MsSQL.execute_view_query(query)
            prog(75, 100, "Loading first page")
            initial_rows = self._prefetch_initial_rows(res, self.ms_preview_model.page_size)
            prog(100, 100, "Ready")
            return res, initial_rows

        def _ok(res_pair):
            res, initial_rows = res_pair
            self.lbl_ms_security_alert.setText("🔒 READ-ONLY: VALIDATED")
            self.lbl_ms_security_alert.setStyleSheet(
                f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
            )
            if isinstance(res, pl.DataFrame):
                msg = f"Loaded {res.height:,} rows × {res.width} cols (via all_data_inputs.py)"
            else:
                msg = f"Showing {res.total_rows:,} rows × {len(res.headers)} cols (server-paginated)"
            self._display_panel_result("ms", res, msg, initial_rows=initial_rows)

        def _err(ex):
            if isinstance(ex, PermissionError):
                self.lbl_ms_security_alert.setText(f"🚫 {ex}")
                self.lbl_ms_security_alert.setStyleSheet(
                    f"background:{T.NEG};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:4px;padding:3px 10px;font-weight:bold;"
                )
                self._notify_action(f"Blocked by security rule: {ex}")
            else:
                err_msg = str(ex).splitlines()[0] if str(ex) else "Query execution failed"
                self._notify_action(f"MSSQL Query Error: {err_msg}")

        self._run_panel_task(
            "ms",
            "Executing MSSQL query, please wait...",
            _task,
            _ok,
            on_error=_err,
        )

    def _display_ms_preview_data(self, df: pl.DataFrame):
        self.ms_preview_container.setVisible(True)
        self.panels_stack.updateGeometry()
        self.ms_preview_table.setUpdatesEnabled(False)
        try:
            self.ms_preview_model.set_dataframe(df)
            self._update_ms_filter_columns()
            self._update_ms_pagination_ui()
            self.ms_preview_table.resizeColumnsToContents()
        finally:
            self.ms_preview_table.setUpdatesEnabled(True)

    def _update_ms_filter_columns(self):
        current_selection = self.combo_ms_filter_col.currentText()
        self.combo_ms_filter_col.blockSignals(True)
        self.combo_ms_filter_col.clear()
        self.combo_ms_filter_col.addItem("All Columns")
        for c in self.ms_preview_model.columns:
            self.combo_ms_filter_col.addItem(str(c))
        idx = self.combo_ms_filter_col.findText(current_selection)
        if idx >= 0:
            self.combo_ms_filter_col.setCurrentIndex(idx)
        else:
            self.combo_ms_filter_col.setCurrentIndex(0)
        self.combo_ms_filter_col.blockSignals(False)

    def _on_ms_filter_changed(self):
        self._schedule_panel_filter("ms")

    def _on_clear_ms_data(self):
        self._release_preview_memory(
            self.ms_preview_model,
            self.ms_preview_table,
            self.ms_preview_container,
            self.input_ms_filter,
            self.combo_ms_filter_col,
            self._update_ms_pagination_ui,
            hide_container=True,
            notify_msg="✓ MSSQL data preview cleared and memory released.",
        )

    def _on_ms_clear_filter(self):
        has_filter = bool(self.input_ms_filter.text().strip())
        if not has_filter:
            self._on_clear_ms_data()
            return

        self.input_ms_filter.blockSignals(True)
        self.input_ms_filter.clear()
        self.input_ms_filter.blockSignals(False)
        self.combo_ms_filter_col.blockSignals(True)
        self.combo_ms_filter_col.setCurrentIndex(0)
        self.combo_ms_filter_col.blockSignals(False)
        self._apply_panel_filter_now("ms")
        self.ms_preview_table.viewport().update()

    def _go_to_ms_page(self, page_num: int):
        self._go_to_panel_page("ms", page_num)

    def _on_ms_page_size_changed(self, idx: int):
        sizes = [25, 50, 100, 250]
        size = sizes[idx] if idx < len(sizes) else 50
        self._on_panel_page_size_changed("ms", size)

    def _update_ms_pagination_ui(self):
        m = self.ms_preview_model
        total_p = m.total_pages
        curr_p = m.current_page

        self.spin_ms_page.blockSignals(True)
        self.spin_ms_page.setRange(1, total_p)
        self.spin_ms_page.setValue(curr_p)
        self.spin_ms_page.blockSignals(False)

        self.lbl_ms_total_pages.setText(f"of {total_p:,}")
        self.btn_ms_first.setEnabled(curr_p > 1)
        self.btn_ms_prev.setEnabled(curr_p > 1)
        self.btn_ms_next.setEnabled(curr_p < total_p)
        self.btn_ms_last.setEnabled(curr_p < total_p)

        total_rows = m.filtered_row_count
        full_rows = m.total_row_count

        if full_rows == 0:
            self.lbl_ms_page_records.setText("No dataset loaded yet")
            self.lbl_ms_filter_match.setText("NO DATA")
        elif total_rows == 0:
            self.lbl_ms_page_records.setText("0 matching rows found")
            self.lbl_ms_filter_match.setText("0 MATCHES")
            self.lbl_ms_filter_match.setStyleSheet(
                f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
            )
        else:
            start_row = (curr_p - 1) * m.page_size + 1
            end_row = min(curr_p * m.page_size, total_rows)
            filter_suffix = f" (filtered from {full_rows:,})" if total_rows != full_rows else ""
            self.lbl_ms_page_records.setText(f"Showing {start_row:,}–{end_row:,} of {total_rows:,} rows{filter_suffix}")
            if total_rows != full_rows:
                self.lbl_ms_filter_match.setText(f"{total_rows:,} MATCHES")
                self.lbl_ms_filter_match.setStyleSheet(
                    f"background:{T.YELLOW};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;font-weight:bold;"
                )
            else:
                self.lbl_ms_filter_match.setText(f"ALL {full_rows:,} ROWS")
                self.lbl_ms_filter_match.setStyleSheet(
                    f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
                )

    # ═════════════════════════════════════════════════════════════════════════
    #  PANEL 4: REST API INGESTION
    # ═════════════════════════════════════════════════════════════════════════
    def _build_api_panel(self) -> Card:
        card = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        tag = badge("SOURCE TYPE: REST API ENDPOINT", bg=T.BADGE_PINK, size=8)
        lay.addWidget(tag, 0, Qt.AlignLeft)

        # URL + Method row
        url_row = QHBoxLayout()
        url_row.setSpacing(12)

        self.combo_api_method = QComboBox()
        self.combo_api_method.addItems(["GET", "POST"])
        self.combo_api_method.setFixedSize(90, 40)
        self.combo_api_method.setStyleSheet(
            f"QComboBox {{ background:{T.INSET_TOP}; border:1px solid {T.LINE2}; border-radius:6px; font-weight:bold; padding-left:12px; }}"
        )
        url_row.addWidget(self.combo_api_method)

        self.input_api_url = QLineEdit()
        self.input_api_url.setPlaceholderText("https://api.example.com/v1/analytics/records?format=json")
        self.input_api_url.setFixedHeight(40)
        url_row.addWidget(self.input_api_url, 1)

        lay.addLayout(url_row)

        # Headers & Body
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)

        lbl_headers = label("REQUEST HEADERS (JSON OR KEY: VALUE)", 8, T.TEXT, NORMAL, 1.2)
        lbl_headers.setFixedHeight(18)
        grid.addWidget(lbl_headers, 0, 0)
        self.input_api_headers = QPlainTextEdit()
        self.input_api_headers.setPlaceholderText('{\n  "Authorization": "Bearer YOUR_TOKEN",\n  "Accept": "application/json"\n}')
        self.input_api_headers.setFixedHeight(80)
        self.input_api_headers.setStyleSheet(
            f"QPlainTextEdit {{ background:{T.INSET_TOP}; border:1px solid {T.LINE2}; border-radius:6px; padding:8px; font-family:Consolas, monospace; }}"
        )
        grid.addWidget(self.input_api_headers, 1, 0)

        lbl_payload = label("BODY PAYLOAD / QUERY PARAMS (FOR POST)", 8, T.TEXT, NORMAL, 1.2)
        lbl_payload.setFixedHeight(18)
        grid.addWidget(lbl_payload, 0, 1)
        self.input_api_payload = QPlainTextEdit()
        self.input_api_payload.setPlaceholderText('{\n  "limit": 1000,\n  "filter": "active"\n}')
        self.input_api_payload.setFixedHeight(80)
        self.input_api_payload.setStyleSheet(
            f"QPlainTextEdit {{ background:{T.INSET_TOP}; border:1px solid {T.LINE2}; border-radius:6px; padding:8px; font-family:Consolas, monospace; }}"
        )
        grid.addWidget(self.input_api_payload, 1, 1)

        lay.addLayout(grid)

        # Action Buttons: 1. SHOW DATA  2. PROCESS DATA  3. CLEAR DATA
        lay.addSpacing(6)
        act_row = QHBoxLayout()
        act_row.setSpacing(14)

        # Option 1: SHOW DATA (Fetches and renders tabular preview)
        self.btn_api_show_data = PrimaryButton("👁️ SHOW DATA")
        self.btn_api_show_data.setFixedHeight(44)
        self.btn_api_show_data.clicked.connect(self._on_api_show_data_clicked)
        act_row.addWidget(self.btn_api_show_data, 2)

        # Option 2: PROCESS DATA (Dispatches parameters for backend processing)
        self.btn_api_process_data = RetroButton("⚙️ PROCESS DATA", bg=T.YELLOW, hover_bg=T.ACCENT_HI, fg=T.TEXT, height=44)
        self.btn_api_process_data.clicked.connect(self._on_api_process_data_clicked)
        act_row.addWidget(self.btn_api_process_data, 2)

        # Option 3: CLEAR DATA
        self.btn_api_clear_data = RetroButton("🗑️ CLEAR DATA", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=44)
        self.btn_api_clear_data.setToolTip("Clear loaded REST API preview data and free RAM immediately")
        self.btn_api_clear_data.clicked.connect(self._on_clear_api_data)
        act_row.addWidget(self.btn_api_clear_data, 1)

        # Backward compatibility alias
        self.btn_ingest_api = self.btn_api_show_data

        lay.addLayout(act_row)

        self.api_loading_banner = LoadingBanner(self)
        lay.addWidget(self.api_loading_banner)

        # ─────────────────────────────────────────────────────────────────────
        #  INTERACTIVE PAGINATED DATA PREVIEW CONTAINER (REST API TABULAR VIEW)
        # ─────────────────────────────────────────────────────────────────────
        lay.addSpacing(10)
        self.api_preview_container = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        self.api_preview_container.setVisible(False)  # Hidden initially until user clicks SHOW DATA
        p_lay = QVBoxLayout(self.api_preview_container)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(12)

        # 1. Real-time Filter Bar
        filter_box = QHBoxLayout()
        filter_box.setSpacing(10)

        lbl_api_f_tag = QLabel("FILTER BY:")
        lbl_api_f_tag.setFont(F(8, NORMAL, 1.0))
        lbl_api_f_tag.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        filter_box.addWidget(lbl_api_f_tag)

        self.combo_api_filter_col = QComboBox()
        self.combo_api_filter_col.addItem("All Columns")
        self.combo_api_filter_col.setFixedHeight(34)
        self.combo_api_filter_col.setMinimumWidth(130)
        self.combo_api_filter_col.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 2px 8px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_api_filter_col.currentIndexChanged.connect(self._on_api_filter_changed)
        filter_box.addWidget(self.combo_api_filter_col)

        self.input_api_filter = QLineEdit()
        self.input_api_filter.setPlaceholderText("🔍 Search / filter rows in real-time (case-insensitive keyword)...")
        self.input_api_filter.setFixedHeight(34)
        self.input_api_filter.setStyleSheet(
            f"QLineEdit {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 6px;"
            f"  padding: 4px 10px;"
            f"  font-size: 12px;"
            f"}}"
        )
        self.input_api_filter.textChanged.connect(self._on_api_filter_changed)
        filter_box.addWidget(self.input_api_filter, 1)

        self.btn_api_clear_filter = RetroButton("✖ CLEAR", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34)
        self.btn_api_clear_filter.setToolTip("Clear search filter text, or click to clear dataset view")
        self.btn_api_clear_filter.clicked.connect(self._on_api_clear_filter)
        filter_box.addWidget(self.btn_api_clear_filter)

        self.lbl_api_filter_match = badge("ALL ROWS", bg=T.BADGE_PINK, size=7)
        filter_box.addWidget(self.lbl_api_filter_match)

        p_lay.addLayout(filter_box)

        # 2. Interactive Table View (Clean, borderless, uniform white rows)
        self.api_preview_table = QTableView()
        self.api_preview_table.setMinimumHeight(300)
        self.api_preview_model = PaginatedPolarsTableModel()
        self.api_preview_table.setModel(self.api_preview_model)
        self.api_preview_table.setShowGrid(True)
        self.api_preview_table.setWordWrap(False)
        self.api_preview_table.setAlternatingRowColors(False)
        self.api_preview_table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.api_preview_table.horizontalHeader().setStretchLastSection(True)
        self.api_preview_table.verticalHeader().setDefaultSectionSize(30)
        self.api_preview_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.api_preview_table.setStyleSheet(
            f"QTableView {{"
            f"  background-color: {T.INSET_TOP};"
            f"  border: none;"
            f"  color: {T.TEXT};"
            f"  gridline-color: {T.LINE};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"  font-size: 13px;"
            f"}}"
            f"QTableView::item {{"
            f"  color: {T.TEXT};"
            f"  padding: 6px 12px;"
            f"  border-bottom: 1px solid {T.LINE};"
            f"}}"
            f"QTableView::item:selected {{"
            f"  background-color: {T.ACCENT_LIGHT};"
            f"  color: {T.TEXT};"
            f"}}"
            f"QHeaderView::section {{"
            f"  background-color: {T.SURFACE2};"
            f"  color: {T.TEXT};"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 8px 12px;"
            f"}}"
        )
        p_lay.addWidget(self.api_preview_table)

        # 3. Pagination Controls Bar
        p_nav = QHBoxLayout()
        p_nav.setSpacing(8)

        self.btn_api_first = RetroButton("⏮ FIRST", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_api_first.clicked.connect(lambda: self._go_to_api_page(1))
        p_nav.addWidget(self.btn_api_first)

        self.btn_api_prev = RetroButton("◀ PREV", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_api_prev.clicked.connect(lambda: self._go_to_api_page(self.api_preview_model.current_page - 1))
        p_nav.addWidget(self.btn_api_prev)

        lbl_p_tag = QLabel("PAGE:")
        lbl_p_tag.setFont(F(8, NORMAL))
        lbl_p_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_p_tag)

        self.spin_api_page = QSpinBox()
        self.spin_api_page.setRange(1, 1)
        self.spin_api_page.setValue(1)
        self.spin_api_page.setFixedHeight(32)
        self.spin_api_page.setFixedWidth(64)
        self.spin_api_page.setStyleSheet(
            f"QSpinBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 13px;"
            f"  padding: 2px 4px;"
            f"}}"
        )
        self.spin_api_page.valueChanged.connect(self._go_to_api_page)
        p_nav.addWidget(self.spin_api_page)

        self.lbl_api_total_pages = QLabel("/ 1")
        self.lbl_api_total_pages.setFont(F(8.5, NORMAL))
        self.lbl_api_total_pages.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_api_total_pages)

        self.btn_api_next = RetroButton("NEXT ▶", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_api_next.clicked.connect(lambda: self._go_to_api_page(self.api_preview_model.current_page + 1))
        p_nav.addWidget(self.btn_api_next)

        self.btn_api_last = RetroButton("LAST ⏭", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=32)
        self.btn_api_last.clicked.connect(lambda: self._go_to_api_page(self.api_preview_model.total_pages))
        p_nav.addWidget(self.btn_api_last)

        p_nav.addSpacing(16)
        lbl_sz = QLabel("PAGE SIZE:")
        lbl_sz.setFont(F(8, NORMAL))
        lbl_sz.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_sz)

        self.combo_api_page_size = QComboBox()
        self.combo_api_page_size.addItems(["25 rows", "50 rows", "100 rows", "250 rows"])
        self.combo_api_page_size.setCurrentIndex(1)
        self.combo_api_page_size.setFixedHeight(32)
        self.combo_api_page_size.setStyleSheet(
            f"QComboBox {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 4px;"
            f"  font-weight: bold;"
            f"  font-size: 12px;"
            f"  padding: 2px 6px;"
            f"}}"
            f"QComboBox QAbstractItemView {{"
            f"  background: {T.INSET_TOP};"
            f"  color: {T.TEXT};"
            f"  selection-background-color: {T.ACCENT_LIGHT};"
            f"  selection-color: {T.TEXT};"
            f"}}"
        )
        self.combo_api_page_size.currentIndexChanged.connect(self._on_api_page_size_changed)
        p_nav.addWidget(self.combo_api_page_size)

        p_nav.addStretch()
        self.lbl_api_page_records = QLabel("No dataset loaded yet")
        self.lbl_api_page_records.setFont(F(8, NORMAL))
        self.lbl_api_page_records.setStyleSheet(f"color: {T.MUTED}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_api_page_records)

        p_lay.addLayout(p_nav)

        lay.addWidget(self.api_preview_container)
        lay.addStretch(1)

        return card

    def _sync_api_variables(self):
        self.var_api_url = self.input_api_url.text().strip()
        self.var_api_method = self.combo_api_method.currentText()
        self.var_api_headers = self.input_api_headers.toPlainText().strip()
        self.var_api_payload = self.input_api_payload.toPlainText().strip()

        page.var_api_url = self.var_api_url
        page.var_api_method = self.var_api_method
        page.var_api_headers = self.var_api_headers
        page.var_api_payload = self.var_api_payload
        self._persist_ingestion_state("api")

    def _on_api_show_data_clicked(self):
        """Option 1: SHOW DATA (Streams REST API response off GUI thread with LoadingBanner)"""
        self._sync_api_variables()
        if not self.var_api_url:
            self._notify_action("⚠️ Please enter a REST API URL before fetching.")
            return

        self._notify_action(f"Fetching REST API data from: {self.var_api_url}...")

        def _task(prog, cancel):
            import user.inputs.raw.all_data_inputs as adi
            res = adi.RestAPI.fetch_data_paginated(progress_cb=prog, cancel_event=cancel) if hasattr(adi.RestAPI, "fetch_data_paginated") else adi.RestAPI.fetch_data()
            initial_rows = self._prefetch_initial_rows(res, self.api_preview_model.page_size)
            return res, initial_rows

        def _ok(res_pair):
            res, initial_rows = res_pair
            if isinstance(res, pl.DataFrame):
                self._display_panel_result(
                    "api", res, f"Showing {res.height:,} rows × {res.width} cols from REST API"
                )
            elif res is not None and hasattr(res, "read_slice"):
                self._display_panel_result(
                    "api", res, f"Showing {res.total_rows:,} rows × {len(res.headers)} cols (streamed disk-paginated)",
                    initial_rows=initial_rows,
                )
            else:
                self._notify_action("⚠️ REST API returned empty or unrecognized dataset.")

        self._run_panel_task(
            "api",
            "Fetching REST API data, please wait...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"REST API Error: {str(ex).splitlines()[0] if str(ex) else 'REST API fetch failed'}"
            ),
        )

    def _on_api_process_data_clicked(self):
        """Option 2: PROCESS DATA (Runs REST API extractor if available, otherwise dispatches payload)"""
        self._sync_api_variables()
        if not self.var_api_url:
            self._notify_action("⚠️ Please enter a REST API URL before processing.")
            return

        import engines.transformer.extractors.main as ext_mod
        cls_name = next(
            (name for name in ("RestAPIExtractor", "APIExtractor") if hasattr(ext_mod, name)),
            None,
        )
        if cls_name is None:
            self._notify_action(
                "⚠️ REST API extractor not yet implemented in engines/transformer/extractors/main.py — payload dispatched."
            )
            payload = {
                "action": "process_data",
                "source_type": "api",
                "url": self.var_api_url,
                "method": self.var_api_method,
                "headers": self.var_api_headers,
                "payload": self.var_api_payload,
            }
            self.ingest_requested.emit(payload)
            return

        def _task(prog, cancel):
            return self._execute_extractor(cls_name, progress_cb=prog, cancel_event=cancel)

        def _ok(parquet_path):
            self._set_last_parquet_path(parquet_path)
            if parquet_path:
                self._notify_action(f"✓ Extracted REST API data to {Path(parquet_path).name}")
            else:
                self._notify_action("⚠️ REST API extraction finished, but no Parquet file was written.")
            payload = {
                "action": "process_data",
                "source_type": "api",
                "url": self.var_api_url,
                "method": self.var_api_method,
                "headers": self.var_api_headers,
                "payload": self.var_api_payload,
                "parquet_path": parquet_path,
            }
            self.ingest_requested.emit(payload)

        self._run_process_task(
            "api",
            self.btn_api_process_data,
            "⚙️ PROCESS DATA",
            f"Extracting REST API data via {cls_name}...",
            _task,
            _ok,
            on_error=lambda ex: self._notify_action(
                f"REST API Extraction Error: {str(ex).splitlines()[0] if str(ex) else 'Failed to extract API data'}"
            ),
        )

    def _on_trigger_api_ingest(self):
        """Legacy trigger method alias pointing to _on_api_show_data_clicked."""
        self._on_api_show_data_clicked()

    def _display_api_preview_data(self, df: pl.DataFrame):
        self.api_preview_container.setVisible(True)
        self.panels_stack.updateGeometry()
        self.api_preview_table.setUpdatesEnabled(False)
        try:
            self.api_preview_model.set_dataframe(df)
            self._update_api_filter_columns()
            self._update_api_pagination_ui()
            self.api_preview_table.resizeColumnsToContents()
        finally:
            self.api_preview_table.setUpdatesEnabled(True)

    def _update_api_filter_columns(self):
        current_selection = self.combo_api_filter_col.currentText()
        self.combo_api_filter_col.blockSignals(True)
        self.combo_api_filter_col.clear()
        self.combo_api_filter_col.addItem("All Columns")
        for c in self.api_preview_model.columns:
            self.combo_api_filter_col.addItem(str(c))
        idx = self.combo_api_filter_col.findText(current_selection)
        if idx >= 0:
            self.combo_api_filter_col.setCurrentIndex(idx)
        else:
            self.combo_api_filter_col.setCurrentIndex(0)
        self.combo_api_filter_col.blockSignals(False)

    def _on_api_filter_changed(self):
        self._schedule_panel_filter("api")

    def _on_clear_api_data(self):
        self._release_preview_memory(
            self.api_preview_model,
            self.api_preview_table,
            self.api_preview_container,
            self.input_api_filter,
            self.combo_api_filter_col,
            self._update_api_pagination_ui,
            hide_container=True,
            notify_msg="✓ REST API data preview cleared and memory released.",
        )

    def _on_api_clear_filter(self):
        has_filter = bool(self.input_api_filter.text().strip())
        if not has_filter:
            self._on_clear_api_data()
            return

        self.input_api_filter.blockSignals(True)
        self.input_api_filter.clear()
        self.input_api_filter.blockSignals(False)
        self.combo_api_filter_col.blockSignals(True)
        self.combo_api_filter_col.setCurrentIndex(0)
        self.combo_api_filter_col.blockSignals(False)
        self._apply_panel_filter_now("api")
        self.api_preview_table.viewport().update()

    def _go_to_api_page(self, page_num: int):
        self._go_to_panel_page("api", page_num)

    def _on_api_page_size_changed(self, idx: int):
        sizes = [25, 50, 100, 250]
        size = sizes[idx] if idx < len(sizes) else 50
        self._on_panel_page_size_changed("api", size)

    def _update_api_pagination_ui(self):
        m = self.api_preview_model
        total_p = m.total_pages
        curr_p = m.current_page
        total_rows = m.filtered_row_count
        unfiltered_rows = m.total_row_count

        self.spin_api_page.blockSignals(True)
        self.spin_api_page.setRange(1, total_p)
        self.spin_api_page.setValue(curr_p)
        self.spin_api_page.blockSignals(False)

        self.lbl_api_total_pages.setText(f"/ {total_p}")
        self.btn_api_first.setEnabled(curr_p > 1)
        self.btn_api_prev.setEnabled(curr_p > 1)
        self.btn_api_next.setEnabled(curr_p < total_p)
        self.btn_api_last.setEnabled(curr_p < total_p)

        if unfiltered_rows == 0:
            self.lbl_api_page_records.setText("No dataset loaded yet")
            self.lbl_api_filter_match.setText("ALL ROWS")
            self.lbl_api_filter_match.setStyleSheet(
                f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
            )
        else:
            start = (curr_p - 1) * m.page_size + 1 if total_rows > 0 else 0
            end = min(curr_p * m.page_size, total_rows)
            self.lbl_api_page_records.setText(f"Showing rows {start:,}–{end:,} of {total_rows:,} (Total: {unfiltered_rows:,})")
            if total_rows < unfiltered_rows:
                self.lbl_api_filter_match.setText(f"FILTERED: {total_rows:,} / {unfiltered_rows:,}")
                self.lbl_api_filter_match.setStyleSheet(
                    f"background:{T.YELLOW};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;font-weight:bold;"
                )
            else:
                self.lbl_api_filter_match.setText(f"ALL {total_rows:,} ROWS")
                self.lbl_api_filter_match.setStyleSheet(
                    f"background:{T.BADGE_PINK};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:4px;padding:2px 8px;"
                )

    # ═════════════════════════════════════════════════════════════════════════
    #  AUTO INGESTION SCHEDULER (CONFIGURABLE TIME FREQUENCY)
    # ═════════════════════════════════════════════════════════════════════════
    def _build_auto_ingestion_card(self) -> Card:
        card = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        top = QHBoxLayout()
        top.addWidget(badge("⏱️  AUTO INGESTION", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.5), 0, Qt.AlignLeft)
        top.addStretch()
        self.lbl_auto_badge = badge("IDLE", bg=T.SURFACE2, fg=T.MUTED, size=7.2)
        top.addWidget(self.lbl_auto_badge, 0, Qt.AlignRight)
        lay.addLayout(top)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(10)

        ctrl.addWidget(label("Source:", 8.4, T.MUTED, NORMAL))
        self.combo_auto_source = QComboBox()
        self.combo_auto_source.setFixedHeight(34)
        self.combo_auto_source.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_auto_source.setMinimumContentsLength(14)
        for text, key in (
            ("Active Tab (Current Source)", "active"),
            ("CSV / Excel File", "file"),
            ("PostgreSQL", "postgres"),
            ("MSSQL Server", "mssql"),
            ("REST API", "api"),
        ):
            self.combo_auto_source.addItem(text, key)
        ctrl.addWidget(self.combo_auto_source, 2)

        ctrl.addWidget(label("Every:", 8.4, T.MUTED, NORMAL))
        self.spin_auto_interval = QSpinBox()
        self.spin_auto_interval.setRange(1, 1440)
        self.spin_auto_interval.setValue(5)
        self.spin_auto_interval.setFixedHeight(34)
        self.spin_auto_interval.setFixedWidth(82)
        ctrl.addWidget(self.spin_auto_interval)

        self.combo_auto_unit = QComboBox()
        self.combo_auto_unit.setFixedHeight(34)
        for text, mult_ms in (
            ("Seconds", 1_000),
            ("Minutes", 60_000),
            ("Hours", 3_600_000),
        ):
            self.combo_auto_unit.addItem(text, mult_ms)
        self.combo_auto_unit.setCurrentIndex(1)  # Default: Minutes
        ctrl.addWidget(self.combo_auto_unit, 1)

        self.chk_auto_run_now = QCheckBox("Ingest immediately")
        self.chk_auto_run_now.setChecked(True)
        self.chk_auto_run_now.setStyleSheet(
            f"QCheckBox {{ color: {T.TEXT}; spacing: 6px; font-size: 12px; background: transparent; }}"
            f"QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px;"
            f" border: 1px solid {T.LINE2}; background: {T.INSET_TOP}; }}"
            f"QCheckBox::indicator:checked {{ background: {T.ACCENT}; border-color: {T.ACCENT_HI}; }}"
        )
        ctrl.addWidget(self.chk_auto_run_now)

        self.btn_auto_toggle = PrimaryButton("▶  START AUTO INGEST")
        self.btn_auto_toggle.setFixedHeight(36)
        self.btn_auto_toggle.clicked.connect(self._on_auto_toggle_clicked)
        ctrl.addWidget(self.btn_auto_toggle)
        lay.addLayout(ctrl)

        self.lbl_auto_status = label(
            "Configure a time frequency above to automatically ingest data from your selected source.",
            8.3,
            T.DIM,
            LIGHT,
            wrap=True,
        )
        lay.addWidget(self.lbl_auto_status)
        return card

    def auto_interval_ms(self) -> int:
        val = max(1, int(self.spin_auto_interval.value()))
        mult = int(self.combo_auto_unit.currentData() or 60_000)
        return val * mult

    def _resolve_auto_source_key(self) -> str:
        choice = str(self.combo_auto_source.currentData() or "active")
        if choice == "active":
            idx = self.panels_stack.currentIndex()
            return ("file", "postgres", "mssql", "api")[idx] if 0 <= idx < 4 else "file"
        return choice

    def _validate_auto_source_ready(self, src_key: str) -> str | None:
        if src_key == "file":
            self._sync_input_variables()
            if not self.var_file_path:
                return "Please select a CSV/Excel file first before starting Auto Ingestion."
            if not os.path.exists(self.var_file_path):
                return f"Selected file does not exist: {self.var_file_path}"
            return None
        if src_key == "postgres":
            self._sync_postgres_variables()
            tbl = self.combo_pg_tables.currentText().strip()
            if not tbl or tbl.startswith(("Select", "No user", "Error")):
                return "Please fetch and select a PostgreSQL table first."
            return None
        if src_key == "mssql":
            self._sync_mssql_variables()
            tbl = self.combo_ms_tables.currentText().strip()
            if not tbl or tbl.startswith(("Select", "No user", "Error")):
                return "Please fetch and select an MSSQL table first."
            return None
        if src_key == "api":
            self._sync_api_variables()
            if not self.var_api_url:
                return "Please enter a REST API URL before starting Auto Ingestion."
            return None
        return f"Unknown source '{src_key}'."

    def _on_auto_toggle_clicked(self):
        if self._auto_ingest_active:
            self.stop_auto_ingestion()
        else:
            self.start_auto_ingestion()

    def start_auto_ingestion(self) -> bool:
        src_key = self._resolve_auto_source_key()
        err = self._validate_auto_source_ready(src_key)
        if err:
            self._notify_action(f"⚠️ {err}")
            return False

        interval_ms = self.auto_interval_ms()
        self._auto_ingest_source_key = src_key
        self._auto_ingest_active = True
        self._auto_next_run_at = time.monotonic() + (interval_ms / 1000.0)

        for w in (self.combo_auto_source, self.spin_auto_interval, self.combo_auto_unit, self.chk_auto_run_now):
            w.setEnabled(False)
        self.btn_auto_toggle.setText("⏹  STOP AUTO INGEST")

        unit_label = self.combo_auto_unit.currentText()
        freq_txt = f"{self.spin_auto_interval.value()} {unit_label}"
        self.lbl_auto_badge.setText(f"ACTIVE · {freq_txt.upper()}")
        self.lbl_auto_badge.setStyleSheet(
            f"background:{T.POS};color:#FFFFFF;border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;font-weight:bold;"
        )

        self._auto_ingest_timer.start(interval_ms)
        self._auto_tick_timer.start()
        self._update_auto_countdown()
        self._notify_action(f"✓ Auto Ingestion started ({src_key.upper()} every {freq_txt})")

        if self.chk_auto_run_now.isChecked():
            self._trigger_auto_ingest_once()
        return True

    def stop_auto_ingestion(self, *, silent: bool = False):
        self._auto_ingest_timer.stop()
        self._auto_tick_timer.stop()
        was_active = self._auto_ingest_active
        self._auto_ingest_active = False
        self._auto_next_run_at = None

        for w in (self.combo_auto_source, self.spin_auto_interval, self.combo_auto_unit, self.chk_auto_run_now):
            w.setEnabled(True)
        self.btn_auto_toggle.setText("▶  START AUTO INGEST")
        self.lbl_auto_badge.setText("IDLE")
        self.lbl_auto_badge.setStyleSheet(
            f"background:{T.SURFACE2};color:{T.MUTED};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
        )
        self.lbl_auto_status.setText(
            f"Stopped · Runs completed: {self._auto_run_count} · Last run: {self._auto_last_run_text}"
        )
        if was_active and not silent:
            self._notify_action("✓ Auto Ingestion stopped.")

    def _on_auto_ingest_tick(self):
        if not self._auto_ingest_active:
            return
        self._auto_next_run_at = time.monotonic() + (self.auto_interval_ms() / 1000.0)
        self._trigger_auto_ingest_once()

    def _trigger_auto_ingest_once(self):
        src_key = self._auto_ingest_source_key
        worker_key = {"file": "file", "postgres": "pg", "mssql": "ms", "api": "api"}.get(src_key, "file")
        running_worker = self._process_workers.get(worker_key)
        if running_worker is not None and running_worker.isRunning():
            self.lbl_auto_status.setText(
                f"Active ({src_key.upper()}) · Previous run still in progress; waiting for next tick."
            )
            return

        if src_key == "file":
            self._on_process_data_clicked()
        elif src_key == "postgres":
            self._on_pg_process_table()
        elif src_key == "mssql":
            self._on_ms_process_table()
        elif src_key == "api":
            self._on_api_process_data_clicked()

    def _on_auto_ingest_completed(self, payload: dict):
        if not self._auto_ingest_active:
            return
        self._auto_run_count += 1
        ts = datetime.now().strftime("%H:%M:%S")
        pq = payload.get("parquet_path")
        name = Path(pq).name if pq else payload.get("source_type", "data")
        self._auto_last_run_text = f"{ts} ({name})"
        self._update_auto_countdown()

    def _update_auto_countdown(self):
        if not self._auto_ingest_active:
            return
        rem = 0
        if self._auto_next_run_at is not None:
            rem = max(0, int(round(self._auto_next_run_at - time.monotonic())))
        mins, secs = divmod(rem, 60)
        hrs, mins = divmod(mins, 60)
        eta = f"{hrs:02d}:{mins:02d}:{secs:02d}" if hrs else f"{mins:02d}:{secs:02d}"
        self.lbl_auto_status.setText(
            f"Active ({self._auto_ingest_source_key.upper()}) · Next run in {eta} · "
            f"Runs: {self._auto_run_count} · Last: {self._auto_last_run_text}"
        )

    # ═════════════════════════════════════════════════════════════════════════
    #  DEVELOPER REFERENCE CARD (EXPOSES BACKEND VARIABLE NAMES CLEARLY)
    # ═════════════════════════════════════════════════════════════════════════
    def _build_dev_notes_card(self) -> Card:
        card = Card(shadow_color=T.PINK_SHADOW, bg_color=T.SURFACE)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)

        top = QHBoxLayout()
        b = badge("DEVELOPER HOOK REFERENCE", bg=T.ACCENT_LIGHT, fg=T.TEXT, size=7.5)
        top.addWidget(b, 0, Qt.AlignLeft)
        top.addStretch()
        tag = badge("STATE SYNC", bg=T.SURFACE2, fg=T.TEXT, size=7.0)
        top.addWidget(tag, 0, Qt.AlignRight)
        lay.addLayout(top)

        # Status Banner (Wraps cleanly onto new lines without stretching the window)
        self.lbl_status = QLabel("Status: Ready to Ingest")
        self.lbl_status.setFont(F(8, NORMAL, 0.4))
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_status.setMinimumWidth(0)
        self.lbl_status.setStyleSheet(
            f"color: {T.ACCENT_HI}; background: {T.ACCENT_LIGHT}; border: 1px solid {T.LINE2}; "
            f"border-radius: 4px; padding: 6px 12px; font-weight: bold;"
        )
        lay.addWidget(self.lbl_status)

        return card

    def _notify_action(self, msg: str):
        self.lbl_status.setText(f"Status: {msg}")
        is_error = any(w in msg.lower() for w in ["error", "failed", "blocked", "forbidden", "violation", "⚠️", "🚫", "fail"])

        # Top-right strictly small notification message
        clean = msg
        for prefix in ["✓ ", "⚠️ ", "🔴 ", "🟢 ", "🚫 "]:
            if clean.startswith(prefix):
                clean = clean[len(prefix):]
        if len(clean) > 52:
            clean = clean[:49] + "..."

        if is_error:
            self.lbl_status.setStyleSheet(
                f"color: {T.NEG}; background: {T.BADGE_PINK}; border: 1px solid {T.LINE2}; "
                f"border-radius: 4px; padding: 6px 12px; font-weight: bold;"
            )
            self.top_toast.setText(f"🔴 {clean}")
            self.top_toast.setStyleSheet(
                f"color: #FFFFFF; background: {T.NEG}; border: 1px solid {T.LINE2}; "
                f"border-radius: 6px; padding: 4px 12px; font-weight: bold; font-size: 11px;"
            )
        else:
            self.lbl_status.setStyleSheet(
                f"color: {T.ACCENT_HI}; background: {T.ACCENT_LIGHT}; border: 1px solid {T.LINE2}; "
                f"border-radius: 4px; padding: 6px 12px; font-weight: bold;"
            )
            self.top_toast.setText(f"🟢 {clean}")
            self.top_toast.setStyleSheet(
                f"color: #FFFFFF; background: {T.POS}; border: 1px solid {T.LINE2}; "
                f"border-radius: 6px; padding: 4px 12px; font-weight: bold; font-size: 11px;"
            )
        self.top_toast.setVisible(True)

        from PySide6.QtCore import QTimer
        QTimer.singleShot(6000, lambda: self.top_toast.setVisible(False) if self.top_toast.text().endswith(clean) else None)


# Standalone runner
if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    win = QWidget()
    win.setWindowTitle("ORBIT — Data Ingestion Preview")
    win.resize(1200, 840)
    win.setStyleSheet(f"background-color: {T.BG};")

    lay = QVBoxLayout(win)
    page = DataIngestionPage()
    page.ingest_requested.connect(lambda d: print("Ingest Requested Payload:", d))
    lay.addWidget(scrollable(page))

    win.show()
    sys.exit(app.exec())

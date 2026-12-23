"""orbit DataBase Explorer Page (MyWarehouse -> DataBase)
======================================================
SSMS-style orbit Server Object Explorer & fast paginated Parquet viewer:
- Displays databases (folders under engines/transformer/extractors/) -> tables (.parquet)
- Fixes empty-database layout spacing by keeping the tree always expanded to fill space
- Keeps the right workspace blank with a prompt when no Parquet file is selected
- Clicking any Parquet file directly loads and displays its data via fast pagination
"""
from __future__ import annotations

import gc
import math
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

import polars as pl
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QFont
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QSpinBox, QSplitter,
                               QStackedWidget, QTableView, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

DEFAULT_DATABASE = "raw_parquets"


def _sanitize_db_name(name: str | None) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (name or "").strip().replace(" ", "_")).strip("._-")
    if not cleaned or cleaned.lower() == "__pycache__":
        return DEFAULT_DATABASE
    return cleaned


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
from frontend.pages.data_ingestion import (LoadingBanner,
                                           PaginatedPolarsTableModel,
                                           _AsyncTaskWorker, _CsvFilterWorker)
from frontend.theme import (F, LIGHT, NORMAL, QSS, T, Card, GhostButton,
                            PrimaryButton, RetroButton, badge, label,
                            page_header, qc, scrollable)

EXTRACTORS_DIR = ROOT_DIR / "engines" / "transformer" / "extractors"
RAW_PARQUETS_DIR = EXTRACTORS_DIR / DEFAULT_DATABASE


def _fmt_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


class _ParquetFilterToken:
    """Lightweight filter descriptor passed through PaginatedPolarsTableModel."""

    def __init__(self, query: str, column: str, expr: pl.Expr, total_matches: int):
        self.query = query
        self.column = column
        self.expr = expr
        self.total_matches = total_matches

    def __len__(self) -> int:
        return self.total_matches


class ParquetDiskSource:
    """Lazy Parquet reader using Polars slice/predicate pushdown for fast, low-RAM pagination."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        lf = pl.scan_parquet(self.path)
        schema = lf.collect_schema()
        self.headers: list[str] = list(schema.names())
        self.total_rows: int = int(lf.select(pl.len()).collect().item())
        self.index_ready: bool = True

    @staticmethod
    def _df_to_rows(df: pl.DataFrame) -> list[list[str]]:
        return [
            [str(v) if v is not None else "" for v in row]
            for row in df.iter_rows()
        ]

    def _build_filter_expr(self, query: str, column: str) -> pl.Expr:
        pattern = f"(?i){re.escape(query.strip())}"
        if column != "All Columns" and column in self.headers:
            return pl.col(column).cast(pl.Utf8, strict=False).fill_null("").str.contains(pattern)
        return pl.any_horizontal([
            pl.col(c).cast(pl.Utf8, strict=False).fill_null("").str.contains(pattern)
            for c in self.headers
        ])

    def read_slice(self, offset: int, limit: int) -> list[list[str]]:
        if not self.path or self.total_rows == 0 or offset >= self.total_rows or limit <= 0:
            return []
        df = pl.scan_parquet(self.path).slice(offset, limit).collect()
        return self._df_to_rows(df)

    def filter_rows(self, query: str, column: str = "All Columns", cancel_event=None):
        q = query.strip()
        if not q or not self.headers or self.total_rows == 0:
            return None
        if cancel_event is not None and cancel_event.is_set():
            return None
        expr = self._build_filter_expr(q, column)
        cnt = int(pl.scan_parquet(self.path).filter(expr).select(pl.len()).collect().item())
        if cancel_event is not None and cancel_event.is_set():
            return None
        return _ParquetFilterToken(q, column, expr, cnt)

    def read_filtered_slice(
        self, token: _ParquetFilterToken, offset: int, limit: int
    ) -> list[list[str]]:
        if token is None or token.total_matches == 0 or offset >= token.total_matches or limit <= 0:
            return []
        df = pl.scan_parquet(self.path).filter(token.expr).slice(offset, limit).collect()
        return self._df_to_rows(df)

    def close(self):
        self.headers = []
        self.total_rows = 0
        self.index_ready = False


class DataBasePage(QWidget):
    """orbit Server SSMS-style Object Explorer with direct fast Parquet viewer."""

    action_triggered = Signal(str)
    file_deleted = Signal(str)
    database_changed = Signal(str)

    def __init__(
        self,
        parquet_dir: Path | None = None,
        extractors_dir: Path | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._fixed_parquet_dir: Path | None = Path(parquet_dir) if parquet_dir else None
        self.extractors_dir: Path = Path(extractors_dir) if extractors_dir else EXTRACTORS_DIR
        self._databases: list[str] = []
        self._db_files: dict[str, list[Path]] = {}
        self._expanded_dbs: set[str] = set()
        self.current_database: str = (
            self._fixed_parquet_dir.name if self._fixed_parquet_dir else DEFAULT_DATABASE
        )
        self.parquet_dir: Path = (
            self._fixed_parquet_dir
            if self._fixed_parquet_dir
            else (self.extractors_dir / self.current_database)
        )

        self._files: list[Path] = []
        self._catalog_snapshot: tuple | None = None
        self.selected_parquet_path: Path | None = None

        self._load_worker: _AsyncTaskWorker | None = None
        self._filter_worker: _CsvFilterWorker | None = None
        self._page_worker: _AsyncTaskWorker | None = None
        self._load_gen: int = 0
        self._filter_gen: int = 0
        self._page_gen: int = 0

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._apply_filter_now)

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

        # Header right actions
        right_box = QHBoxLayout()
        right_box.setSpacing(10)

        self.btn_refresh = GhostButton("↻ REFRESH")
        self.btn_refresh.setFixedHeight(40)
        self.btn_refresh.clicked.connect(lambda: self.refresh_databases(force=True))
        right_box.addWidget(self.btn_refresh)

        self.btn_go_ingest = PrimaryButton("+ DATA INGESTION")
        self.btn_go_ingest.setFixedHeight(40)
        self.btn_go_ingest.clicked.connect(lambda: self.action_triggered.emit("ingestion"))
        right_box.addWidget(self.btn_go_ingest)

        right_wrap = QWidget()
        right_wrap.setLayout(right_box)

        root.addWidget(
            page_header(
                "MYWAREHOUSE · DATABASE",
                "ORBIT Server",
                "Expand any database to browse Parquet tables and click a table to view its data immediately.",
                right=right_wrap,
            )
        )

        # Split SSMS Object Explorer (left) + Selected file viewer (right)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(10)
        splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        # ── LEFT: SSMS-STYLE OBJECT EXPLORER (DATABASE -> TABLES) ───────────
        left_card = Card(radius=20)
        left_card.setMinimumWidth(260)
        left_card.setMaximumWidth(380)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(18, 18, 18, 18)
        l_lay.setSpacing(10)

        srv_row = QHBoxLayout()
        srv_row.setSpacing(8)
        srv_row.addWidget(label("⛁  ORBIT SERVER", 11, T.TEXT, QFont.Weight.DemiBold, 0.6))
        srv_row.addStretch()
        srv_row.addWidget(badge("● ONLINE", bg=T.SURFACE2, fg=T.POS, size=7.0))
        l_lay.addLayout(srv_row)

        # Object Explorer toolbar (+ NEW DB, Delete DB, summary badge)
        self.lbl_count = badge("0 DB · 0 TABLES", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.0)
        l_lay.addWidget(self.lbl_count, 0, Qt.AlignLeft)

        db_bar = QHBoxLayout()
        db_bar.setSpacing(8)

        self.btn_new_db = GhostButton("+ NEW DB")
        self.btn_new_db.setFixedHeight(32)
        self.btn_new_db.setToolTip("Create a new database folder inside engines/transformer/extractors/")
        self.btn_new_db.clicked.connect(lambda: self.create_database())
        db_bar.addWidget(self.btn_new_db)

        self.btn_delete_db = GhostButton("🗑")
        self.btn_delete_db.setFixedSize(38, 32)
        self.btn_delete_db.setToolTip("Delete selected custom database folder")
        self.btn_delete_db.clicked.connect(lambda: self.delete_current_database(confirm=True))
        db_bar.addWidget(self.btn_delete_db)
        db_bar.addStretch()

        if self._fixed_parquet_dir is not None:
            self.btn_new_db.setEnabled(False)
            self.btn_delete_db.setEnabled(False)

        l_lay.addLayout(db_bar)

        # SSMS-style hierarchical Tree: Database -> Parquet Tables
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setAnimated(True)
        self.tree.setIndentation(18)
        self.tree.setRootIsDecorated(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.setStyleSheet(
            f"QTreeWidget {{"
            f"  background: {T.INSET_TOP};"
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 12px;"
            f"  padding: 6px;"
            f"  color: {T.TEXT};"
            f"  outline: none;"
            f"}}"
            f"QTreeWidget::item {{"
            f"  padding: 7px 8px;"
            f"  border-radius: 8px;"
            f"  color: {T.TEXT};"
            f"}}"
            f"QTreeWidget::item:hover {{"
            f"  background: {T.SURFACE};"
            f"}}"
            f"QTreeWidget::item:selected {{"
            f"  background: {T.ACCENT_LIGHT};"
            f"  color: {T.ACCENT_HI};"
            f"  border: 1px solid {T.ACCENT};"
            f"}}"
        )
        self.tree.currentItemChanged.connect(self._on_tree_current_changed)
        self.tree.itemClicked.connect(self._on_tree_item_clicked)
        self.tree.itemExpanded.connect(self._on_tree_expanded)
        self.tree.itemCollapsed.connect(self._on_tree_collapsed)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        l_lay.addWidget(self.tree, 1)

        self.btn_panel_ingest = RetroButton("⇣  DATA INGESTION", bg=T.ACCENT, fg="#FFFFFF", height=40, primary=True)
        self.btn_panel_ingest.setToolTip("Open Data Ingestion workspace")
        self.btn_panel_ingest.clicked.connect(lambda: self.action_triggered.emit("ingestion"))
        l_lay.addWidget(self.btn_panel_ingest)

        splitter.addWidget(left_card)

        # ── RIGHT: BLANK WHEN UNSELECTED · DIRECT DATA VIEW ON CLICK ───────
        right_card = Card(radius=20)
        r_outer = QVBoxLayout(right_card)
        r_outer.setContentsMargins(20, 18, 20, 18)
        r_outer.setSpacing(0)

        self.right_stack = QStackedWidget()
        r_outer.addWidget(self.right_stack, 1)

        # Page 0: Blank state when no Parquet file is selected
        self.unselected_view = QWidget()
        u_lay = QVBoxLayout(self.unselected_view)
        u_lay.setContentsMargins(24, 32, 24, 32)
        u_lay.setSpacing(10)
        u_lay.addStretch(1)

        u_lay.addWidget(badge("NO FILE SELECTED", bg=T.SURFACE2, fg=T.DIM, size=7.5), 0, Qt.AlignCenter)
        u_lay.addWidget(label("Select a Parquet File", 15, T.TEXT, QFont.Weight.DemiBold), 0, Qt.AlignCenter)
        u_lay.addWidget(
            label(
                "Expand a database on the left and click any Parquet table to view its data immediately or delete it.",
                9.0,
                T.DIM,
                LIGHT,
                wrap=True,
            ),
            0,
            Qt.AlignCenter,
        )
        u_lay.addStretch(1)
        self.right_stack.addWidget(self.unselected_view)

        # Page 1: Selected file controls + fast paginated preview
        self.selected_view = QWidget()
        s_lay = QVBoxLayout(self.selected_view)
        s_lay.setContentsMargins(0, 0, 0, 0)
        s_lay.setSpacing(14)

        top_meta = QVBoxLayout()
        top_meta.setSpacing(10)

        file_info_col = QVBoxLayout()
        file_info_col.setSpacing(4)
        self.lbl_selected_name = label("—", 14, T.TEXT, QFont.Weight.DemiBold)
        file_info_col.addWidget(self.lbl_selected_name)

        meta_badges = QHBoxLayout()
        meta_badges.setSpacing(8)
        self.lbl_selected_db_badge = badge("—", bg=T.SURFACE2, fg=T.ACCENT_HI, size=7.2)
        meta_badges.addWidget(self.lbl_selected_db_badge)
        self.lbl_selected_size = badge("—", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        meta_badges.addWidget(self.lbl_selected_size)
        self.lbl_selected_time = badge("—", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        meta_badges.addWidget(self.lbl_selected_time)
        self.lbl_data_status = badge("READY", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.2)
        meta_badges.addWidget(self.lbl_data_status)
        meta_badges.addStretch()
        file_info_col.addLayout(meta_badges)

        top_meta.addLayout(file_info_col)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_show_data = PrimaryButton("👁️ SHOW DATA")
        self.btn_show_data.setFixedHeight(40)
        self.btn_show_data.clicked.connect(self.show_selected_data)
        btn_row.addWidget(self.btn_show_data)

        self.btn_clear_data = GhostButton("✖ CLEAR VIEW")
        self.btn_clear_data.setFixedHeight(40)
        self.btn_clear_data.setVisible(False)
        self.btn_clear_data.clicked.connect(self._on_clear_data_clicked)
        btn_row.addWidget(self.btn_clear_data)

        self.btn_delete_file = RetroButton(
            "🗑️ DELETE FILE",
            bg=T.SURFACE2,
            hover_bg=T.NEG,
            fg=T.NEG,
            height=40,
            font_size=9.0,
        )
        self.btn_delete_file.setToolTip("Permanently delete the selected Parquet file")
        self.btn_delete_file.clicked.connect(lambda: self.delete_selected_file(confirm=True))
        btn_row.addWidget(self.btn_delete_file)
        btn_row.addStretch()

        top_meta.addLayout(btn_row)
        s_lay.addLayout(top_meta)

        self.loading_banner = LoadingBanner(self)
        s_lay.addWidget(self.loading_banner)

        # Blank area shown only if user explicitly clears the table view
        self.blank_preview_area = QWidget()
        self.blank_preview_area.setStyleSheet("background: transparent;")
        s_lay.addWidget(self.blank_preview_area, 1)

        # Fast paginated data preview container (same strategy as Data Ingestion)
        self.preview_container = QWidget()
        self.preview_container.setVisible(False)
        p_lay = QVBoxLayout(self.preview_container)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(12)

        # 1. Filter bar
        filter_box = QHBoxLayout()
        filter_box.setSpacing(10)

        lbl_filter_tag = QLabel("FILTER BY:")
        lbl_filter_tag.setFont(F(8, NORMAL, 1.0))
        lbl_filter_tag.setStyleSheet(f"color:{T.TEXT}; background:transparent; font-weight:bold;")
        filter_box.addWidget(lbl_filter_tag)

        self.combo_filter_col = QComboBox()
        self.combo_filter_col.addItem("All Columns")
        self.combo_filter_col.setFixedHeight(34)
        self.combo_filter_col.setMinimumWidth(110)
        self.combo_filter_col.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_filter_col.setMinimumContentsLength(10)
        self.combo_filter_col.currentIndexChanged.connect(self._on_filter_changed)
        filter_box.addWidget(self.combo_filter_col)

        self.input_filter = QLineEdit()
        self.input_filter.setPlaceholderText("🔍 Search / filter rows in real-time (case-insensitive keyword)...")
        self.input_filter.setFixedHeight(34)
        self.input_filter.textChanged.connect(self._on_filter_changed)
        filter_box.addWidget(self.input_filter, 1)

        self.btn_clear_filter = RetroButton("✖ CLEAR", bg=T.SURFACE2, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34)
        self.btn_clear_filter.setToolTip("Clear search filter text")
        self.btn_clear_filter.clicked.connect(self._on_clear_filter_clicked)
        filter_box.addWidget(self.btn_clear_filter)

        self.lbl_filter_match = badge("ALL ROWS", bg=T.BADGE_PINK, size=7)
        filter_box.addWidget(self.lbl_filter_match)

        p_lay.addLayout(filter_box)

        # 2. Interactive Table View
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
            f"  border: 1px solid {T.LINE2};"
            f"  border-radius: 12px;"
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
            f"  color: {T.ACCENT_HI};"
            f"  font-weight: bold;"
            f"  font-size: 11px;"
            f"  border: none;"
            f"  border-bottom: 1px solid {T.LINE2};"
            f"  border-right: 1px solid {T.LINE};"
            f"  padding: 8px 12px;"
            f"}}"
        )
        p_lay.addWidget(self.preview_table, 1)

        # 3. Pagination Controls Bar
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

        p_nav.addSpacing(12)
        lbl_sz_tag = QLabel("PAGE SIZE:")
        lbl_sz_tag.setFont(F(8, NORMAL))
        lbl_sz_tag.setStyleSheet(f"color: {T.TEXT}; background: transparent; font-weight: bold;")
        p_nav.addWidget(lbl_sz_tag)

        self.combo_page_size = QComboBox()
        self.combo_page_size.addItems(["25 rows / page", "50 rows / page", "100 rows / page", "250 rows / page"])
        self.combo_page_size.setCurrentIndex(1)
        self.combo_page_size.setFixedHeight(32)
        self.combo_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        p_nav.addWidget(self.combo_page_size)

        p_nav.addStretch()
        self.lbl_page_records = QLabel("No dataset loaded yet")
        self.lbl_page_records.setFont(F(8, NORMAL))
        self.lbl_page_records.setStyleSheet(f"color: {T.MUTED}; background: transparent; font-weight: bold;")
        p_nav.addWidget(self.lbl_page_records)

        p_lay.addLayout(p_nav)
        s_lay.addWidget(self.preview_container, 1)

        self.right_stack.addWidget(self.selected_view)
        self.right_stack.setCurrentWidget(self.unselected_view)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        root.addWidget(splitter, 1)

    def _cancel_workers(self):
        self._filter_timer.stop()
        self._load_gen += 1
        self._filter_gen += 1
        self._page_gen += 1
        for attr in ("_load_worker", "_filter_worker", "_page_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                w.cancel()
                w.wait(2000)
                w.deleteLater()
                setattr(self, attr, None)

    def _release_preview_memory(self):
        self._cancel_workers()
        self.loading_banner.stop()
        self.btn_show_data.setEnabled(True)
        self.btn_show_data.setText("👁️ SHOW DATA")

        self.input_filter.blockSignals(True)
        self.input_filter.clear()
        self.input_filter.blockSignals(False)

        self.combo_filter_col.blockSignals(True)
        self.combo_filter_col.clear()
        self.combo_filter_col.addItem("All Columns")
        self.combo_filter_col.setCurrentIndex(0)
        self.combo_filter_col.blockSignals(False)

        self.preview_table.clearSelection()
        self.preview_model.clear()
        self.preview_container.setVisible(False)
        self.blank_preview_area.setVisible(True)
        self.btn_clear_data.setVisible(False)
        self._update_pagination_ui()
        self.preview_table.viewport().update()
        QTimer.singleShot(40, gc.collect)

    def _scan_catalog(self) -> tuple[list[str], dict[str, list[tuple[Path, int, int, float]]], tuple]:
        if self._fixed_parquet_dir is not None:
            dbs = [self._fixed_parquet_dir.name]
            db_dirs = {self._fixed_parquet_dir.name: self._fixed_parquet_dir}
        else:
            dbs = _list_database_folders(self.extractors_dir)
            db_dirs = {db: self.extractors_dir / db for db in dbs}

        db_entries: dict[str, list[tuple[Path, int, int, float]]] = {}
        snap_list = []
        for db in dbs:
            folder = db_dirs[db]
            entries = []
            if folder.exists():
                for p in folder.glob("*.parquet"):
                    st = p.stat()
                    entries.append((p, st.st_size, st.st_mtime_ns, st.st_mtime))
                entries.sort(key=lambda item: item[3], reverse=True)
            db_entries[db] = entries
            snap_list.append((db, tuple((str(e[0]), e[1], e[2]) for e in entries)))

        return dbs, db_entries, tuple(snap_list)

    def refresh_databases(self, select_db: str | None = None, force: bool = False):
        """Scan folders inside engines/transformer/extractors/ and rebuild SSMS tree if changed."""
        dbs, db_entries, snapshot = self._scan_catalog()

        if select_db and select_db in dbs:
            self.current_database = select_db
            self._expanded_dbs.add(select_db)
        elif self.current_database not in dbs:
            self.current_database = dbs[0] if dbs else DEFAULT_DATABASE

        self.parquet_dir = (
            self._fixed_parquet_dir
            if self._fixed_parquet_dir is not None
            else (self.extractors_dir / self.current_database)
        )

        if not force and snapshot == self._catalog_snapshot:
            self._update_db_buttons()
            return

        self._catalog_snapshot = snapshot
        self._databases = dbs
        self._db_files = {db: [e[0] for e in db_entries[db]] for db in dbs}
        self._files = self._db_files.get(self.current_database, [])

        if not self._expanded_dbs and dbs:
            self._expanded_dbs.add(self.current_database)

        prev_selected = self.selected_parquet_path
        target_item: QTreeWidgetItem | None = None
        total_files = 0

        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        self.tree.clear()

        for db in dbs:
            entries = db_entries[db]
            total_files += len(entries)
            db_item = QTreeWidgetItem([f"🗄️  {db}   ({len(entries)})"])
            db_item.setFont(0, F(9.2, NORMAL))
            db_item.setData(0, Qt.UserRole, {"kind": "db", "db_name": db})
            db_item.setToolTip(0, f"Database folder: {db} ({len(entries)} Parquet file(s))")
            self.tree.addTopLevelItem(db_item)

            if entries:
                for p, size, _, mtime in entries:
                    ts = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                    t_item = QTreeWidgetItem([f"▤  {p.name}   ·   {_fmt_size(size)}"])
                    t_item.setFont(0, F(8.6, LIGHT))
                    t_item.setData(0, Qt.UserRole, {"kind": "file", "db_name": db, "path": str(p)})
                    t_item.setToolTip(0, f"{p.name}\nSize: {_fmt_size(size)}\nModified: {ts}")
                    db_item.addChild(t_item)
                    if prev_selected is not None and p == prev_selected:
                        target_item = t_item
            else:
                empty_item = QTreeWidgetItem(["(no parquet files)"])
                empty_item.setFont(0, F(8.2, LIGHT))
                empty_item.setForeground(0, QBrush(qc(T.DIM)))
                empty_item.setFlags(Qt.ItemIsEnabled)
                empty_item.setData(0, Qt.UserRole, {"kind": "empty", "db_name": db})
                db_item.addChild(empty_item)

            db_item.setExpanded(db in self._expanded_dbs)

        if target_item is not None:
            if target_item.parent() is not None:
                target_item.parent().setExpanded(True)
            self.tree.setCurrentItem(target_item)
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)
            self._update_selected_header(prev_selected)
        else:
            self.tree.setCurrentItem(None)
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)
            self._clear_selection()

        db_word = "DB" if len(dbs) == 1 else "DBs"
        tbl_word = "TABLE" if total_files == 1 else "TABLES"
        self.lbl_count.setText(f"{len(dbs)} {db_word} · {total_files} {tbl_word}")
        self._update_db_buttons()

    def refresh_files(self, force: bool = False):
        """Alias kept for callers refreshing the active database catalog."""
        self.refresh_databases(force=force)

    def _update_db_buttons(self):
        if self._fixed_parquet_dir is not None:
            self.btn_new_db.setEnabled(False)
            self.btn_delete_db.setEnabled(False)
            return
        self.btn_new_db.setEnabled(True)
        self.btn_delete_db.setEnabled(
            self.current_database != DEFAULT_DATABASE and len(self._databases) > 1
        )

    def _on_tree_expanded(self, item: QTreeWidgetItem):
        meta = item.data(0, Qt.UserRole) or {}
        if meta.get("kind") == "db":
            self._expanded_dbs.add(meta["db_name"])

    def _on_tree_collapsed(self, item: QTreeWidgetItem):
        meta = item.data(0, Qt.UserRole) or {}
        if meta.get("kind") == "db":
            self._expanded_dbs.discard(meta["db_name"])

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _col: int):
        meta = item.data(0, Qt.UserRole) or {}
        kind = meta.get("kind")
        if kind == "db":
            item.setExpanded(not item.isExpanded())
            return
        if kind == "file":
            if not self.preview_container.isVisible() and self._load_worker is None:
                self.show_selected_data()

    def _on_tree_current_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None):
        if current is None:
            self._clear_selection()
            return

        meta = current.data(0, Qt.UserRole) or {}
        kind = meta.get("kind")
        db_name = meta.get("db_name")
        if db_name and db_name != self.current_database:
            self.current_database = db_name
            self.parquet_dir = (
                self._fixed_parquet_dir
                if self._fixed_parquet_dir is not None
                else (self.extractors_dir / db_name)
            )
            self._files = self._db_files.get(db_name, [])
            self._update_db_buttons()
            self.database_changed.emit(db_name)

        if kind == "file":
            path = Path(meta["path"])
            if path == self.selected_parquet_path and self.right_stack.currentWidget() is self.selected_view:
                self._update_selected_header(path)
                if not self.preview_container.isVisible() and self._load_worker is None:
                    self.show_selected_data()
                return
            self.selected_parquet_path = path
            self._update_selected_header(path)
            self.right_stack.setCurrentWidget(self.selected_view)
            self.show_selected_data()
        else:
            self._clear_selection()

    def _on_tree_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: {T.SURFACE2}; color: {T.TEXT}; border: 1px solid {T.LINE2};"
            f" border-radius: 8px; padding: 4px; }}"
            f"QMenu::item {{ padding: 6px 14px; border-radius: 6px; }}"
            f"QMenu::item:selected {{ background: {T.ACCENT_LIGHT}; color: {T.ACCENT_HI}; }}"
        )
        if item is not None:
            meta = item.data(0, Qt.UserRole) or {}
            kind = meta.get("kind")
            if kind == "file":
                act_show = menu.addAction("👁️  Show Data")
                act_del = menu.addAction("🗑️  Delete Parquet File")
                act_show.triggered.connect(self.show_selected_data)
                act_del.triggered.connect(lambda: self.delete_selected_file(confirm=True))
                menu.addSeparator()
            elif kind == "db":
                db_name = meta.get("db_name")
                if db_name and db_name != DEFAULT_DATABASE and self._fixed_parquet_dir is None:
                    act_del_db = menu.addAction(f"🗑️  Delete Database '{db_name}'")
                    act_del_db.triggered.connect(lambda: self.delete_current_database(confirm=True))
                    menu.addSeparator()

        if self._fixed_parquet_dir is None:
            act_new = menu.addAction("+  New Database…")
            act_new.triggered.connect(lambda: self.create_database())
        act_ref = menu.addAction("↻  Refresh")
        act_ref.triggered.connect(lambda: self.refresh_databases(force=True))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def select_parquet_file(self, path: str | Path) -> bool:
        """Programmatically select a Parquet item in the tree and load its data."""
        target = str(Path(path))
        for i in range(self.tree.topLevelItemCount()):
            db_item = self.tree.topLevelItem(i)
            for j in range(db_item.childCount()):
                child = db_item.child(j)
                meta = child.data(0, Qt.UserRole) or {}
                if meta.get("kind") == "file" and meta.get("path") == target:
                    db_item.setExpanded(True)
                    self.tree.setCurrentItem(child)
                    return True
        return False

    def create_database(self, db_name: str | None = None) -> str | None:
        """Create a new database folder under engines/transformer/extractors/."""
        if self._fixed_parquet_dir is not None:
            return None

        if db_name is None:
            dlg = QInputDialog(self)
            dlg.setWindowTitle("Create New Database")
            dlg.setLabelText("Enter database folder name (letters, numbers, _, -):")
            dlg.setStyleSheet(
                f"QInputDialog {{ background: {T.SURFACE2}; color: {T.TEXT}; }}"
                f"QLabel {{ color: {T.TEXT}; background: transparent; }}"
                f"QLineEdit {{ background: {T.INSET_TOP}; color: {T.TEXT}; border: 1px solid {T.LINE2};"
                f" border-radius: 8px; padding: 6px 10px; }}"
                f"QPushButton {{ background: {T.SURFACE}; color: {T.TEXT}; border: 1px solid {T.LINE2};"
                f" border-radius: 8px; padding: 6px 14px; min-width: 70px; }}"
                f"QPushButton:hover {{ border-color: {T.ACCENT}; }}"
            )
            if dlg.exec() != QInputDialog.Accepted:
                return None
            db_name = dlg.textValue()

        safe_name = _sanitize_db_name(db_name)
        target_dir = self.extractors_dir / safe_name
        target_dir.mkdir(parents=True, exist_ok=True)
        self._expanded_dbs.add(safe_name)
        self._clear_selection()
        self.refresh_databases(select_db=safe_name, force=True)
        self._focus_database_item(safe_name)
        self.database_changed.emit(safe_name)
        return safe_name

    def _focus_database_item(self, db_name: str):
        for i in range(self.tree.topLevelItemCount()):
            db_item = self.tree.topLevelItem(i)
            meta = db_item.data(0, Qt.UserRole) or {}
            if meta.get("db_name") == db_name:
                db_item.setExpanded(True)
                self.tree.setCurrentItem(db_item)
                break

    def delete_current_database(self, confirm: bool = True) -> bool:
        """Delete the currently selected custom database folder and its Parquet files."""
        if self._fixed_parquet_dir is not None:
            return False
        db_name = self.current_database
        if db_name == DEFAULT_DATABASE or len(self._databases) <= 1:
            return False

        target_dir = self.extractors_dir / db_name
        if confirm:
            file_cnt = len(self._db_files.get(db_name, []))
            box = QMessageBox(self)
            box.setWindowTitle("Delete Database")
            box.setText(f"Delete database '{db_name}'?")
            box.setInformativeText(
                f"This will permanently delete folder '{db_name}' and {file_cnt} Parquet file(s) inside it."
            )
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.No)
            box.setStyleSheet(
                f"QMessageBox {{ background: {T.SURFACE2}; color: {T.TEXT}; }}"
                f"QLabel {{ color: {T.TEXT}; background: transparent; }}"
                f"QPushButton {{ background: {T.SURFACE}; color: {T.TEXT}; border: 1px solid {T.LINE2};"
                f" border-radius: 8px; padding: 6px 16px; min-width: 72px; }}"
                f"QPushButton:hover {{ border-color: {T.ACCENT}; }}"
            )
            if box.exec() != QMessageBox.Yes:
                return False

        self._clear_selection()
        try:
            if target_dir.exists() and target_dir.is_dir():
                shutil.rmtree(target_dir)
        except OSError as exc:
            err_msg = str(exc).splitlines()[0] if str(exc) else "Delete failed"
            self.lbl_data_status.setText(f"DELETE ERROR: {err_msg}")
            return False

        self._expanded_dbs.discard(db_name)
        self.refresh_databases(select_db=DEFAULT_DATABASE, force=True)
        self.database_changed.emit(self.current_database)
        return True

    def _clear_selection(self):
        self._release_preview_memory()
        self.selected_parquet_path = None
        self.lbl_selected_name.setText("—")
        self.lbl_selected_db_badge.setText("—")
        self.lbl_selected_size.setText("—")
        self.lbl_selected_time.setText("—")
        self.lbl_data_status.setText("READY")
        self.right_stack.setCurrentWidget(self.unselected_view)

    def _update_selected_header(self, path: Path):
        st = path.stat()
        ts = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        self.lbl_selected_name.setText(f"▤  {path.name}")
        self.lbl_selected_db_badge.setText(f"🗄️ {path.parent.name}")
        self.lbl_selected_size.setText(_fmt_size(st.st_size))
        self.lbl_selected_time.setText(ts)

    def show_selected_data(self):
        """Load selected Parquet file via lazy ParquetDiskSource off the GUI thread."""
        path = self.selected_parquet_path
        if path is None or not path.exists():
            self._clear_selection()
            self.refresh_databases(force=True)
            return

        self._release_preview_memory()
        self.btn_show_data.setEnabled(False)
        self.btn_show_data.setText("⏳ LOADING...")
        self.lbl_data_status.setText("LOADING…")
        self.loading_banner.start(f"Opening {path.name}, please wait...")

        self._load_gen += 1
        gen = self._load_gen
        target_path = path

        def _load(_prog, _cancel):
            return ParquetDiskSource(target_path)

        def _on_done(g, source, exc):
            w = self._load_worker
            if w is not None and w.generation == g:
                w.wait(2000)
                w.deleteLater()
                self._load_worker = None
            if g != self._load_gen:
                if source is not None:
                    source.close()
                return
            self.loading_banner.stop()
            self.btn_show_data.setEnabled(True)
            self.btn_show_data.setText("👁️ SHOW DATA")
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                err_msg = str(exc).splitlines()[0] if str(exc) else "Failed to read Parquet"
                self.lbl_data_status.setText(f"ERROR: {err_msg}")
                return
            if source is None:
                self.lbl_data_status.setText("EMPTY PARQUET")
                return

            self.blank_preview_area.setVisible(False)
            self.preview_container.setVisible(True)
            self.btn_clear_data.setVisible(True)
            self.preview_table.setUpdatesEnabled(False)
            try:
                self.preview_model.set_source(source)
                self._update_filter_columns()
                self._update_pagination_ui()
                self.preview_table.resizeColumnsToContents()
            finally:
                self.preview_table.setUpdatesEnabled(True)
            self.lbl_data_status.setText(f"{source.total_rows:,} ROWS × {len(source.headers)} COLS")

        worker = _AsyncTaskWorker(_load, gen, self)
        worker.finished_task.connect(_on_done)
        self._load_worker = worker
        worker.start()

    def _on_clear_data_clicked(self):
        self._release_preview_memory()
        self.lbl_data_status.setText("READY")

    def delete_selected_file(self, confirm: bool = True) -> bool:
        """Delete the selected Parquet file from disk and return to the unselected blank view."""
        path = self.selected_parquet_path
        if path is None:
            return False

        if confirm:
            box = QMessageBox(self)
            box.setWindowTitle("Delete Parquet File")
            box.setText(f"Permanently delete '{path.name}'?")
            box.setInformativeText(f"This will remove the Parquet file from database '{path.parent.name}'.")
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.setDefaultButton(QMessageBox.No)
            box.setStyleSheet(
                f"QMessageBox {{ background: {T.SURFACE2}; color: {T.TEXT}; }}"
                f"QLabel {{ color: {T.TEXT}; background: transparent; }}"
                f"QPushButton {{ background: {T.SURFACE}; color: {T.TEXT}; border: 1px solid {T.LINE2};"
                f" border-radius: 8px; padding: 6px 16px; min-width: 72px; }}"
                f"QPushButton:hover {{ border-color: {T.ACCENT}; }}"
            )
            if box.exec() != QMessageBox.Yes:
                return False

        self._release_preview_memory()
        deleted_str = str(path)
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            err_msg = str(exc).splitlines()[0] if str(exc) else "Delete failed"
            self.lbl_data_status.setText(f"DELETE ERROR: {err_msg}")
            return False

        self.selected_parquet_path = None
        self.refresh_databases(force=True)
        self.file_deleted.emit(deleted_str)
        return True

    def _update_filter_columns(self):
        current = self.combo_filter_col.currentText()
        self.combo_filter_col.blockSignals(True)
        self.combo_filter_col.clear()
        self.combo_filter_col.addItem("All Columns")
        for c in self.preview_model.columns:
            self.combo_filter_col.addItem(str(c))
        idx = self.combo_filter_col.findText(current)
        self.combo_filter_col.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_filter_col.blockSignals(False)

    def _on_filter_changed(self):
        if self.preview_model._disk_source is not None:
            self._filter_timer.start()

    def _apply_filter_now(self):
        src = self.preview_model._disk_source
        if src is None:
            return
        query = self.input_filter.text()
        col = self.combo_filter_col.currentText()

        prev = self._filter_worker
        if prev is not None:
            prev.cancel()
            prev.wait(2000)
            prev.deleteLater()
            self._filter_worker = None

        self._filter_gen += 1
        gen = self._filter_gen
        if not query.strip():
            self.loading_banner.stop()
            self.preview_model.apply_precomputed_filter("", col, None)
            self._update_pagination_ui()
            return

        self.loading_banner.start("Filtering Parquet rows, please wait...")
        self.lbl_filter_match.setText("FILTERING…")
        worker = _CsvFilterWorker(src, query, col, gen, self)

        def _on_filtered(g, q_txt, c_txt, matched, err_msg):
            w = self._filter_worker
            if w is not None and w.generation == g:
                w.wait(2000)
                w.deleteLater()
                self._filter_worker = None
            if g != self._filter_gen:
                return
            self.loading_banner.stop()
            if err_msg:
                self.lbl_data_status.setText(f"FILTER ERROR: {err_msg}")
                return
            self.preview_table.setUpdatesEnabled(False)
            try:
                self.preview_model.apply_precomputed_filter(q_txt, c_txt, matched)
                self._update_pagination_ui()
            finally:
                self.preview_table.setUpdatesEnabled(True)

        worker.finished_filter.connect(_on_filtered)
        self._filter_worker = worker
        worker.start()

    def _on_clear_filter_clicked(self):
        self._filter_timer.stop()
        if not self.input_filter.text().strip():
            return
        self.input_filter.blockSignals(True)
        self.input_filter.clear()
        self.input_filter.blockSignals(False)
        self.combo_filter_col.blockSignals(True)
        self.combo_filter_col.setCurrentIndex(0)
        self.combo_filter_col.blockSignals(False)
        self._apply_filter_now()

    def _go_to_page(self, page_num: int):
        clamped, offset, limit, src, filtered_idx = self.preview_model.page_fetch_params(page_num)
        if src is None:
            self.preview_model.set_page(clamped)
            self._update_pagination_ui()
            return

        prev = self._page_worker
        if prev is not None:
            prev.cancel()
            prev.wait(2000)
            prev.deleteLater()
            self._page_worker = None

        self._page_gen += 1
        gen = self._page_gen

        banner_timer = QTimer(self)
        banner_timer.setSingleShot(True)
        banner_timer.setInterval(120)
        banner_timer.timeout.connect(
            lambda g=gen: self.loading_banner.start("Loading page, please wait...")
            if self._page_gen == g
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
            w = self._page_worker
            if w is not None and w.generation == g:
                w.wait(2000)
                w.deleteLater()
                self._page_worker = None
            if g != self._page_gen:
                return
            self.loading_banner.stop()
            if exc is not None:
                if isinstance(exc, InterruptedError) and str(exc) == "cancelled":
                    return
                err_msg = str(exc).splitlines()[0] if str(exc) else "Page load error"
                self.lbl_data_status.setText(f"ERROR: {err_msg}")
                return
            self.preview_table.setUpdatesEnabled(False)
            try:
                self.preview_model.apply_precomputed_page(clamped, rows or [])
                self._update_pagination_ui()
            finally:
                self.preview_table.setUpdatesEnabled(True)

        worker = _AsyncTaskWorker(_fetch, gen, self)
        worker.finished_task.connect(_on_done)
        self._page_worker = worker
        worker.start()

    def _on_page_size_changed(self, idx: int):
        sizes = [25, 50, 100, 250]
        size = sizes[idx] if idx < len(sizes) else 50
        m = self.preview_model
        if m._disk_source is None:
            m.set_page_size(size)
            self._update_pagination_ui()
            return
        m.page_size = max(1, size)
        m.current_page = 1
        m.total_pages = max(1, math.ceil(m.filtered_row_count / m.page_size))
        self._go_to_page(1)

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


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    win = QWidget()
    win.setWindowTitle("ORBIT — DataBase Preview")
    win.resize(1240, 820)
    win.setStyleSheet(f"background-color: {T.BG};")

    lay = QVBoxLayout(win)
    pg = DataBasePage()
    pg.action_triggered.connect(lambda r: print("Navigate to:", r))
    lay.addWidget(scrollable(pg))

    win.show()
    sys.exit(app.exec())

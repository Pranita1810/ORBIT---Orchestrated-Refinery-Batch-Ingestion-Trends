"""EDETH Transformation Page (Data Engineering -> Transformation)
================================================================
Select any Parquet table from an EDETH database, run the EDETH
transformer pipeline, save the cleaned output into the
`transformed_data` database folder, and preview the results.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

import polars as pl
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.transformer.extractors.main import (
    DEFAULT_DATABASE,
    TRANSFORMED_DATABASE,
    list_database_folders,
    sanitize_db_name,
)
from engines.transformer.trans_pipeline import TransformConfig, run_pipeline
from frontend.pages.data_ingestion import LoadingBanner, _AsyncTaskWorker
from frontend.theme import (
    LIGHT,
    NORMAL,
    T,
    Card,
    GhostButton,
    PrimaryButton,
    badge,
    label,
    page_header,
    qc,
)

EXTRACTORS_DIR = ROOT_DIR / "engines" / "transformer" / "extractors"

CHECKBOX_QSS = (
    f"QCheckBox {{ color: {T.TEXT}; spacing: 8px; font-size: 12.5px; background: transparent; }}"
    f"QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 5px;"
    f" border: 1px solid {T.LINE2}; background: {T.INSET_TOP}; }}"
    f"QCheckBox::indicator:checked {{ background: {T.ACCENT}; border-color: {T.ACCENT_HI}; }}"
)

TABLE_QSS = (
    f"QTableView {{ background: {T.INSET_TOP}; border: 1px solid {T.LINE}; border-radius: 12px;"
    f" color: {T.TEXT}; selection-background-color: {T.ACCENT_LIGHT}; selection-color: {T.TEXT}; font-size: 12.5px; }}"
    f"QTableView::item {{ padding: 6px 12px; border-bottom: 1px solid {T.LINE}; }}"
    f"QHeaderView::section {{ background: {T.SURFACE2}; color: {T.MUTED}; font-weight: 600; font-size: 11.5px;"
    f" border: none; border-bottom: 1px solid {T.LINE2}; padding: 9px 12px; }}"
)


def _fmt_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


class _PreviewTableModel(QAbstractTableModel):
    """Read-only table model displaying a Polars DataFrame slice."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cols: list[str] = []
        self._rows: list[tuple] = []

    def set_dataframe(self, df: pl.DataFrame | None, limit: int = 200):
        self.beginResetModel()
        if df is None or df.width == 0:
            self._cols = []
            self._rows = []
        else:
            self._cols = list(df.columns)
            self._rows = df.head(limit).rows()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self._cols)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal and 0 <= section < len(self._cols):
            return self._cols[section]
        if orientation == Qt.Vertical:
            return str(section + 1)
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if r >= len(self._rows) or c >= len(self._cols):
            return None
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.INSET_TOP if r % 2 == 0 else T.INSET_BOT))
        if role == Qt.DisplayRole:
            val = self._rows[r][c]
            return "—" if val is None else str(val)
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        return None


class TransformationPage(QWidget):
    """Tabular Transformation workspace backed by `engines/transformer`."""

    transformation_completed = Signal(dict)

    def __init__(self, extractors_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.extractors_dir = Path(extractors_dir) if extractors_dir else EXTRACTORS_DIR
        self._worker: _AsyncTaskWorker | None = None
        self._gen = 0
        self.selected_database = DEFAULT_DATABASE
        self.selected_parquet_path: Path | None = None
        self.last_output_path: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(16)

        self.btn_refresh = GhostButton("↻  REFRESH DBS")
        self.btn_refresh.setFixedHeight(38)
        self.btn_refresh.clicked.connect(lambda: self.refresh_databases())

        self.btn_transform = PrimaryButton("✦  TRANSFORM & SAVE")
        self.btn_transform.setFixedHeight(38)
        self.btn_transform.clicked.connect(self._on_run_transform)

        actions = QWidget()
        act_lay = QHBoxLayout(actions)
        act_lay.setContentsMargins(0, 0, 0, 0)
        act_lay.setSpacing(10)
        act_lay.addWidget(self.btn_refresh)
        act_lay.addWidget(self.btn_transform)

        root.addWidget(
            page_header(
                "DATA ENGINEERING · TRANSFORMATION",
                "Tabular Transformer",
                f"Select any ORBIT database table, clean & normalize it, and save into '{TRANSFORMED_DATABASE}'.",
                right=actions,
            )
        )

        # ── 1. Source Selection Card ──────────────────────────────────────────
        src_card = Card(radius=18)
        sc = QVBoxLayout(src_card)
        sc.setContentsMargins(20, 16, 20, 16)
        sc.setSpacing(10)
        sc.addWidget(label("01 · SOURCE DATA (ORBIT DATABASE)", 8.2, T.ACCENT_HI, NORMAL, 1.0))

        src_row = QHBoxLayout()
        src_row.setSpacing(10)

        self.combo_db = QComboBox()
        self.combo_db.setFixedHeight(36)
        self.combo_db.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_db.setMinimumContentsLength(12)
        self.combo_db.currentTextChanged.connect(self._on_db_changed)

        self.combo_file = QComboBox()
        self.combo_file.setFixedHeight(36)
        self.combo_file.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_file.setMinimumContentsLength(16)
        self.combo_file.currentIndexChanged.connect(self._on_file_changed)

        self.in_output_name = QLineEdit()
        self.in_output_name.setPlaceholderText("Output table name (saved in transformed_data)")
        self.in_output_name.setFixedHeight(36)

        src_row.addWidget(self.combo_db, 1)
        src_row.addWidget(self.combo_file, 2)
        src_row.addWidget(self.in_output_name, 2)
        sc.addLayout(src_row)

        self.lbl_source_info = label("Select a database and Parquet table to transform.", 8.4, T.DIM, LIGHT, wrap=True)
        self.lbl_source_info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sc.addWidget(self.lbl_source_info)
        root.addWidget(src_card)

        # ── 2. Transformation Settings Card ───────────────────────────────────
        cfg_card = Card(radius=18)
        cc = QVBoxLayout(cfg_card)
        cc.setContentsMargins(20, 16, 20, 16)
        cc.setSpacing(12)
        cc.addWidget(label("02 · CLEANING & NORMALIZATION OPTIONS", 8.2, T.ACCENT_HI, NORMAL, 1.0))

        chk_row = QHBoxLayout()
        chk_row.setSpacing(18)
        self.chk_norm_cols = QCheckBox("Normalize Columns")
        self.chk_norm_cols.setChecked(True)
        self.chk_infer_types = QCheckBox("Auto-Cast Types")
        self.chk_infer_types.setChecked(True)
        self.chk_dedup = QCheckBox("Deduplicate Rows")
        self.chk_dedup.setChecked(True)
        self.chk_ai_labels = QCheckBox("Standardize Labels")
        self.chk_ai_labels.setChecked(True)
        self.chk_dt_parts = QCheckBox("Extract Date Parts")
        self.chk_dt_parts.setChecked(False)

        for chk in (self.chk_norm_cols, self.chk_infer_types, self.chk_dedup, self.chk_ai_labels, self.chk_dt_parts):
            chk.setStyleSheet(CHECKBOX_QSS)
            chk_row.addWidget(chk)
        chk_row.addStretch()
        cc.addLayout(chk_row)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(12)

        self.combo_nulls = QComboBox()
        self.combo_nulls.setFixedHeight(34)
        self.combo_nulls.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_nulls.setMinimumContentsLength(14)
        for text, key in (
            ("Nulls: Auto (Median / Mode / Unknown)", "auto"),
            ("Nulls: Median", "median"),
            ("Nulls: Mean", "mean"),
            ("Nulls: Mode", "mode"),
            ("Nulls: Drop Rows", "drop"),
            ("Nulls: Keep As-Is", "none"),
        ):
            self.combo_nulls.addItem(text, key)

        self.combo_outlier_method = QComboBox()
        self.combo_outlier_method.setFixedHeight(34)
        self.combo_outlier_method.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_outlier_method.setMinimumContentsLength(12)
        for text, key in (
            ("Outliers: IQR (1.5x)", "iqr"),
            ("Outliers: Z-Score (3σ)", "zscore"),
            ("Outliers: Off", "none"),
        ):
            self.combo_outlier_method.addItem(text, key)

        self.combo_outlier_action = QComboBox()
        self.combo_outlier_action.setFixedHeight(34)
        self.combo_outlier_action.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_outlier_action.setMinimumContentsLength(12)
        for text, key in (
            ("Action: Clip (Winsorize)", "clip"),
            ("Action: Drop Rows", "drop"),
            ("Action: Replace with Null", "null"),
        ):
            self.combo_outlier_action.addItem(text, key)

        opt_row.addWidget(self.combo_nulls, 2)
        opt_row.addWidget(self.combo_outlier_method, 1)
        opt_row.addWidget(self.combo_outlier_action, 1)
        cc.addLayout(opt_row)
        root.addWidget(cfg_card)

        self.loading_banner = LoadingBanner(self)
        root.addWidget(self.loading_banner)

        # ── 3. Summary & Preview Card ─────────────────────────────────────────
        out_card = Card(radius=18)
        oc = QVBoxLayout(out_card)
        oc.setContentsMargins(20, 16, 20, 16)
        oc.setSpacing(12)

        head_row = QHBoxLayout()
        head_row.addWidget(label("03 · TRANSFORMED OUTPUT & PREVIEW", 8.2, T.ACCENT_HI, NORMAL, 1.0))
        head_row.addStretch()
        self.lbl_status_badge = badge("READY", bg=T.SURFACE2, fg=T.MUTED, size=7.5)
        head_row.addWidget(self.lbl_status_badge)
        oc.addLayout(head_row)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self._kpi_vals: dict[str, object] = {}
        for key, title in (
            ("rows", "ROWS (BEFORE → AFTER)"),
            ("cols", "COLUMNS"),
            ("nulls", "NULLS (BEFORE → AFTER)"),
            ("dups", "DUPLICATES REMOVED"),
        ):
            box = Card(radius=12)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 10, 14, 10)
            bl.setSpacing(4)
            bl.addWidget(label(title, 7.2, T.DIM, NORMAL, 0.8))
            val_lbl = label("—", 12.5, T.TEXT, QFont.Weight.DemiBold)
            bl.addWidget(val_lbl)
            self._kpi_vals[key] = val_lbl
            kpi_row.addWidget(box, 1)
        oc.addLayout(kpi_row)

        self.lbl_saved_path = label("Transformed tables are saved in database: transformed_data", 8.4, T.DIM, LIGHT, wrap=True)
        self.lbl_saved_path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        oc.addWidget(self.lbl_saved_path)

        self.preview_model = _PreviewTableModel(self)
        self.preview_table = QTableView()
        self.preview_table.setModel(self.preview_model)
        self.preview_table.setStyleSheet(TABLE_QSS)
        self.preview_table.setAlternatingRowColors(False)
        self.preview_table.setSelectionBehavior(QTableView.SelectRows)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        self.preview_table.setMinimumHeight(200)
        oc.addWidget(self.preview_table, 1)

        root.addWidget(out_card, 1)
        self.refresh_databases()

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
                self.combo_file.addItem(f"{p.name}   ({_fmt_size(p.stat().st_size)})", str(p))
            if prev is not None and prev in files:
                self.combo_file.setCurrentIndex(files.index(prev))
            else:
                self.combo_file.setCurrentIndex(0)
            self.combo_file.setEnabled(True)
        else:
            self.combo_file.addItem("No Parquet tables in this database", "")
            self.combo_file.setEnabled(False)
        self.combo_file.blockSignals(False)
        self._on_file_changed(self.combo_file.currentIndex())

    def _on_db_changed(self, db_name: str):
        if not db_name:
            return
        self.selected_database = db_name
        self.selected_parquet_path = None
        self._load_files_for_db(db_name)

    def _on_file_changed(self, idx: int):
        data = self.combo_file.itemData(idx) if idx >= 0 else None
        if not data:
            self.selected_parquet_path = None
            self.btn_transform.setEnabled(False)
            self.lbl_source_info.setText("No Parquet table selected.")
            return

        path = Path(str(data))
        self.selected_parquet_path = path
        self.btn_transform.setEnabled(True)
        stem = path.stem[:-12] if path.stem.endswith("_transformed") else path.stem
        self.in_output_name.setText(f"{stem}_transformed")
        self.lbl_source_info.setText(f"Source: {self.selected_database}/{path.name} ({_fmt_size(path.stat().st_size)})")

    def _build_config(self) -> TransformConfig:
        return TransformConfig(
            normalize_columns=self.chk_norm_cols.isChecked(),
            infer_types=self.chk_infer_types.isChecked(),
            deduplicate_rows=self.chk_dedup.isChecked(),
            use_ai=self.chk_ai_labels.isChecked(),
            extract_datetime_parts=self.chk_dt_parts.isChecked(),
            default_null_strategy=str(self.combo_nulls.currentData() or "auto"),
            outlier_method=str(self.combo_outlier_method.currentData() or "iqr"),
            outlier_action=str(self.combo_outlier_action.currentData() or "clip"),
        )

    def _cancel_workers(self):
        self._gen += 1
        self.loading_banner.stop()
        w, self._worker = self._worker, None
        if w is not None:
            w.cancel()
            if w.isRunning():
                w.wait(2500)
            w.deleteLater()

    def _on_run_transform(self):
        if self.selected_parquet_path is None or not self.selected_parquet_path.exists():
            return

        src_path = self.selected_parquet_path
        cfg = self._build_config()
        raw_name = self.in_output_name.text().strip() or f"{src_path.stem}_transformed"
        safe_name = sanitize_db_name(raw_name.removesuffix(".parquet"))
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = self.extractors_dir / TRANSFORMED_DATABASE
        out_path = out_dir / f"{safe_name}_{ts}.parquet"

        self._cancel_workers()
        gen = self._gen
        self.btn_transform.setEnabled(False)
        self.btn_transform.setText("⏳ TRANSFORMING...")
        self.lbl_status_badge.setText("RUNNING")
        self.loading_banner.start(f"Transforming {src_path.name} → {TRANSFORMED_DATABASE}/...")

        def _task(_prog, _cancel):
            before_df = pl.read_parquet(src_path)
            before_rows, before_cols = before_df.shape
            before_nulls = int(sum(before_df.null_count().row(0))) if before_cols else 0
            before_dups = int(before_df.is_duplicated().sum()) if before_rows else 0

            # Create `transformed_data` database folder upon transformation completion
            out_dir.mkdir(parents=True, exist_ok=True)
            cleaned_lf = run_pipeline(
                src_path,
                output_path=out_path,
                extract_path=None,
                config=cfg,
            )
            after_df = cleaned_lf.collect()
            after_rows, after_cols = after_df.shape
            after_nulls = int(sum(after_df.null_count().row(0))) if after_cols else 0
            after_dups = int(after_df.is_duplicated().sum()) if after_rows else 0

            return {
                "out_path": out_path,
                "before": (before_rows, before_cols, before_nulls, before_dups),
                "after": (after_rows, after_cols, after_nulls, after_dups),
                "preview": after_df.head(200),
            }

        def _done(g, result, exc):
            if self._worker is not None and self._worker.generation == g:
                w, self._worker = self._worker, None
                if w.isRunning():
                    w.wait(2000)
                w.deleteLater()
            if g != self._gen:
                return

            self.loading_banner.stop()
            self.btn_transform.setEnabled(True)
            self.btn_transform.setText("✦  TRANSFORM & SAVE")

            if exc is not None:
                self.lbl_status_badge.setText("ERROR")
                self.lbl_status_badge.setStyleSheet(
                    f"color:{T.NEG};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
                )
                self.lbl_saved_path.setText(f"Transformation failed: {exc}")
                return

            saved: Path = result["out_path"]
            b_rows, b_cols, b_nulls, b_dups = result["before"]
            a_rows, a_cols, a_nulls, a_dups = result["after"]
            self.last_output_path = saved

            self._kpi_vals["rows"].setText(f"{b_rows:,} → {a_rows:,}")
            self._kpi_vals["cols"].setText(f"{b_cols} → {a_cols}")
            self._kpi_vals["nulls"].setText(f"{b_nulls:,} → {a_nulls:,}")
            self._kpi_vals["dups"].setText(f"{max(0, b_dups - a_dups):,}")

            self.lbl_status_badge.setText("SAVED")
            self.lbl_status_badge.setStyleSheet(
                f"color:{T.POS};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
            )
            self.lbl_saved_path.setText(f"✓ Saved to database '{TRANSFORMED_DATABASE}': {saved.name}")
            self.preview_model.set_dataframe(result["preview"])
            self.preview_table.resizeColumnsToContents()

            self.refresh_databases(select_db=self.selected_database)
            self.transformation_completed.emit({
                "database": TRANSFORMED_DATABASE,
                "output_path": str(saved),
                "rows": a_rows,
                "columns": a_cols,
            })

        worker = _AsyncTaskWorker(_task, gen, self)
        worker.finished_task.connect(_done)
        self._worker = worker
        worker.start()

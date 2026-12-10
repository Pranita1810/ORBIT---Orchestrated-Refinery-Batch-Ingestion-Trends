"""EDETH ETL Pipelines Page (Data Engineering -> ETL)
====================================================
Minimalist Databricks-style ETL view backed by Apache Airflow:
- `+ Create` popup to connect Airflow & schedule an automated pipeline
- Per-DAG Run, Pause/Resume, and Delete buttons
- Live Pipeline Runs table (double-click any run to view task logs)
"""
from __future__ import annotations

from pathlib import Path
import sys

from dotenv import dotenv_values
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.pipeline.airflow_client import AirflowClient, get_airflow_config
from engines.pipeline.main import PipelineSpec, deploy_pipeline, sanitize_dag_id
from engines.transformer.extractors.main import DEFAULT_DATABASE, ETL_LOADED_DATABASE, list_database_folders
from frontend.pages.data_ingestion import LoadingBanner, _AsyncTaskWorker
from frontend.theme import (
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
CREDS_ENV = ROOT_DIR / "user" / "inputs" / "metadata" / ".env_user_creds"

SCHEDULES = [
    ("Manual (On Demand)", ""),
    ("Every 15 Minutes (*/15 * * * *)", "*/15 * * * *"),
    ("Hourly (@hourly)", "@hourly"),
    ("Daily (@daily)", "@daily"),
    ("Weekly (@weekly)", "@weekly"),
    ("Custom Cron", "__custom__"),
]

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


def _btn_qss(fg: str, bg: str, hover: str) -> str:
    return (
        f"QPushButton {{ color: {fg}; background: {bg}; border: 1px solid {T.LINE2}; border-radius: 7px;"
        f" padding: 3px 10px; font-size: 11px; font-weight: 600; }}"
        f"QPushButton:hover {{ background: {hover}; }}"
    )


def _retire_worker(worker: _AsyncTaskWorker | None):
    if worker is not None:
        worker.cancel()
        if worker.isRunning():
            worker.wait(2500)
        worker.deleteLater()


class _DictTableModel(QAbstractTableModel):
    """Lightweight read-only table model backed by a list of dicts."""

    def __init__(self, headers: list[str], keys: list[str], status_col: int = -1, parent=None):
        super().__init__(parent)
        self.headers = headers
        self.keys = keys
        self.status_col = status_col
        self._rows: list[dict] = []

    def set_rows(self, rows: list[dict] | None):
        self.beginResetModel()
        self._rows = list(rows or [])
        self.endResetModel()

    def add_row(self, row: dict):
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._rows.insert(0, dict(row))
        self.endInsertRows()

    def get_row(self, idx: int) -> dict | None:
        return self._rows[idx] if 0 <= idx < len(self._rows) else None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent and parent.isValid() else len(self.headers)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if r >= len(self._rows) or c >= len(self.headers):
            return None
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.INSET_TOP if r % 2 == 0 else T.INSET_BOT))
        if c >= len(self.keys):
            return None
        val = self._rows[r].get(self.keys[c])
        text = str(val) if val not in (None, "") else "—"
        if role == Qt.DisplayRole:
            return text
        if role == Qt.TextAlignmentRole:
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            if c == self.status_col:
                low = text.lower()
                if any(w in low for w in ("success", "active", "done")):
                    return QBrush(qc(T.POS))
                if any(w in low for w in ("fail", "error")):
                    return QBrush(qc(T.NEG))
                if any(w in low for w in ("run", "queue", "pause")):
                    return QBrush(qc(T.WARN))
            return QBrush(qc(T.TEXT if c in (0, 1) else T.MUTED))
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            return self.headers[section] if orientation == Qt.Horizontal else str(section + 1)
        if role == Qt.ForegroundRole:
            return QBrush(qc(T.ACCENT_HI if orientation == Qt.Horizontal else T.DIM))
        if role == Qt.BackgroundRole:
            return QBrush(qc(T.SURFACE2))
        return None


class CreateETLPipelineDialog(QDialog):
    """Simple popup to connect Apache Airflow and create an automated pipeline."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Create ETL Pipeline (Apache Airflow)")
        self.setModal(True)
        self.resize(680, 620)
        self.setStyleSheet(f"QDialog {{ background: {T.BG}; color: {T.TEXT}; }}" + QSS + CHECKBOX_QSS)

        self.deploy_result: dict | None = None
        self._worker: _AsyncTaskWorker | None = None
        self._gen = 0
        self._build_ui()
        self._load_databases()
        self._test_airflow()
        self.finished.connect(self._cancel_worker)

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(10)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(6, 4, 6, 8)
        lay.setSpacing(12)
        lay.addWidget(page_header("APACHE AIRFLOW", "Create ETL Pipeline", "Set up Airflow and schedule an automated pipeline."))

        # 1. Airflow connection
        af_card = Card(radius=16)
        af = QVBoxLayout(af_card)
        af.setContentsMargins(18, 14, 18, 14)
        af.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(label("01 · AIRFLOW CONNECTION", 8.2, T.ACCENT_HI, NORMAL, 1.0))
        top.addStretch()
        self.lbl_af_status = badge("CHECKING…", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        top.addWidget(self.lbl_af_status)
        af.addLayout(top)

        url, user, pwd = get_airflow_config()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.in_url = QLineEdit(url)
        self.in_user = QLineEdit(user)
        self.in_pass = QLineEdit(pwd)
        self.in_pass.setEchoMode(QLineEdit.Password)
        for w, stretch in ((self.in_url, 2), (self.in_user, 1), (self.in_pass, 1)):
            w.setFixedHeight(34)
            row.addWidget(w, stretch)
        btn_test = GhostButton("TEST")
        btn_test.setFixedHeight(34)
        btn_test.clicked.connect(self._test_airflow)
        row.addWidget(btn_test)
        btn_start = GhostButton("▶ START")
        btn_start.setFixedHeight(34)
        btn_start.clicked.connect(self._start_airflow)
        row.addWidget(btn_start)
        af.addLayout(row)
        self.lbl_af_msg = label("", 8.0, T.DIM, LIGHT, wrap=True)
        af.addWidget(self.lbl_af_msg)
        lay.addWidget(af_card)

        # 2. Pipeline & data source
        src_card = Card(radius=16)
        sc = QVBoxLayout(src_card)
        sc.setContentsMargins(18, 14, 18, 14)
        sc.setSpacing(8)
        s_top = QHBoxLayout()
        s_top.addWidget(label("02 · DATA SOURCE & DESTINATION", 8.2, T.ACCENT_HI, NORMAL, 1.0))
        s_top.addStretch()
        self.lbl_dag = badge("DAG: edeth_pipeline", bg=T.SURFACE2, fg=T.MUTED, size=7.2)
        s_top.addWidget(self.lbl_dag)
        sc.addLayout(s_top)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        self.in_name = QLineEdit()
        self.in_name.setPlaceholderText("Pipeline name (e.g. orders_daily)")
        self.in_name.setFixedHeight(36)
        self.in_name.textChanged.connect(lambda t: self.lbl_dag.setText(f"DAG: {sanitize_dag_id(t or 'edeth_pipeline')}"))
        r1.addWidget(self.in_name, 2)

        self.combo_src = QComboBox()
        self.combo_src.addItems(["Existing Parquet Table", "CSV File", "PostgreSQL Query", "MSSQL Query"])
        self.combo_src.setFixedHeight(36)
        self.combo_src.currentIndexChanged.connect(self._on_src_changed)
        r1.addWidget(self.combo_src, 1)
        sc.addLayout(r1)

        self.src_stack = QStackedWidget()
        pq_w = QWidget()
        pq_l = QHBoxLayout(pq_w)
        pq_l.setContentsMargins(0, 0, 0, 0)
        pq_l.setSpacing(8)
        self.combo_db = QComboBox()
        self.combo_db.setFixedHeight(34)
        self.combo_db.currentTextChanged.connect(self._load_parquet_files)
        self.combo_file = QComboBox()
        self.combo_file.setFixedHeight(34)
        pq_l.addWidget(self.combo_db, 1)
        pq_l.addWidget(self.combo_file, 2)
        self.src_stack.addWidget(pq_w)

        csv_w = QWidget()
        csv_l = QHBoxLayout(csv_w)
        csv_l.setContentsMargins(0, 0, 0, 0)
        csv_l.setSpacing(8)
        self.in_csv = QLineEdit()
        self.in_csv.setPlaceholderText("CSV path (e.g. user/inputs/raw/sample_sales.csv)")
        self.in_csv.setFixedHeight(34)
        btn_browse = GhostButton("BROWSE…")
        btn_browse.setFixedHeight(34)
        btn_browse.clicked.connect(self._browse_csv)
        csv_l.addWidget(self.in_csv, 1)
        csv_l.addWidget(btn_browse)
        self.src_stack.addWidget(csv_w)

        sql_w = QWidget()
        sql_l = QVBoxLayout(sql_w)
        sql_l.setContentsMargins(0, 0, 0, 0)
        self.in_sql = QPlainTextEdit()
        self.in_sql.setPlaceholderText("SELECT * FROM your_table LIMIT 10000  (uses .env_user_creds)")
        self.in_sql.setFixedHeight(68)
        sql_l.addWidget(self.in_sql)
        self.src_stack.addWidget(sql_w)
        sc.addWidget(self.src_stack)

        t_row = QHBoxLayout()
        t_row.addWidget(label("Target Database:", 8.2, T.MUTED, NORMAL))
        self.combo_target = QComboBox()
        self.combo_target.setEditable(True)
        self.combo_target.setFixedHeight(34)
        t_row.addWidget(self.combo_target, 1)
        sc.addLayout(t_row)
        lay.addWidget(src_card)

        # 3. Schedule & options
        sch_card = Card(radius=16)
        sh = QVBoxLayout(sch_card)
        sh.setContentsMargins(18, 14, 18, 14)
        sh.setSpacing(8)
        sh.addWidget(label("03 · SCHEDULE & OPTIONS", 8.2, T.ACCENT_HI, NORMAL, 1.0))

        sr = QHBoxLayout()
        sr.setSpacing(8)
        self.combo_sched = QComboBox()
        for name, _ in SCHEDULES:
            self.combo_sched.addItem(name)
        self.combo_sched.setCurrentIndex(3)
        self.combo_sched.setFixedHeight(34)
        self.combo_sched.currentIndexChanged.connect(self._on_sched_changed)
        self.in_cron = QLineEdit("@daily")
        self.in_cron.setFixedHeight(34)
        self.in_cron.setEnabled(False)
        sr.addWidget(self.combo_sched, 2)
        sr.addWidget(self.in_cron, 1)
        sh.addLayout(sr)

        opts = QHBoxLayout()
        self.chk_clean = QCheckBox("Transform & Clean (ORBIT Transformer)")
        self.chk_clean.setChecked(True)
        self.chk_profile = QCheckBox("Run DataProfiler")
        self.chk_profile.setChecked(True)
        self.chk_trigger = QCheckBox("Run Immediately")
        self.chk_trigger.setChecked(True)
        for c in (self.chk_clean, self.chk_profile, self.chk_trigger):
            opts.addWidget(c)
        sh.addLayout(opts)
        lay.addWidget(sch_card)

        outer.addWidget(scrollable(body), 1)
        self.banner = LoadingBanner(self)
        outer.addWidget(self.banner)
        self.lbl_err = label("", 8.2, T.NEG, NORMAL, wrap=True)
        self.lbl_err.setVisible(False)
        outer.addWidget(self.lbl_err)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_cancel = GhostButton("CANCEL")
        btn_cancel.setFixedHeight(38)
        btn_cancel.clicked.connect(self.reject)
        self.btn_create = PrimaryButton("✦  CREATE PIPELINE")
        self.btn_create.setFixedHeight(38)
        self.btn_create.clicked.connect(self._on_create)
        foot.addWidget(btn_cancel)
        foot.addWidget(self.btn_create)
        outer.addLayout(foot)

    def _client(self) -> AirflowClient:
        return AirflowClient(self.in_url.text().strip(), self.in_user.text().strip(), self.in_pass.text().strip())

    def _load_databases(self):
        dbs = list_database_folders(EXTRACTORS_DIR)
        self.combo_db.blockSignals(True)
        self.combo_db.clear()
        self.combo_db.addItems(dbs)
        self.combo_db.blockSignals(False)
        self.combo_target.clear()
        self.combo_target.addItems(dbs)
        if ETL_LOADED_DATABASE in dbs:
            self.combo_target.setCurrentText(ETL_LOADED_DATABASE)
        elif DEFAULT_DATABASE in dbs:
            self.combo_target.setCurrentText(DEFAULT_DATABASE)
        self._load_parquet_files(self.combo_db.currentText())

    def _load_parquet_files(self, db: str):
        self.combo_file.clear()
        folder = EXTRACTORS_DIR / db
        files = sorted(folder.glob("*.parquet"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.exists() else []
        for p in files:
            self.combo_file.addItem(p.name, str(p))
        if not files:
            self.combo_file.addItem("No Parquet files", "")

    def _on_src_changed(self, idx: int):
        self.src_stack.setCurrentIndex(0 if idx == 0 else (1 if idx == 1 else 2))
        if idx in (2, 3) and not self.in_sql.toPlainText().strip() and CREDS_ENV.exists():
            creds = dotenv_values(CREDS_ENV)
            q = creds.get("VAR_POSTGRES_QUERY" if idx == 2 else "VAR_MSSQL_QUERY", "")
            if q:
                self.in_sql.setPlainText(q)

    def _on_sched_changed(self, idx: int):
        val = SCHEDULES[idx][1]
        self.in_cron.setEnabled(val == "__custom__")
        self.in_cron.setText("0 * * * *" if val == "__custom__" else (val or "Manual"))

    def _browse_csv(self):
        p, _ = QFileDialog.getOpenFileName(self, "Select CSV", str(ROOT_DIR / "user/inputs/raw"), "CSV (*.csv *.tsv);;All (*)")
        if p:
            self.in_csv.setText(p)

    def _cancel_worker(self):
        self._gen += 1
        self.banner.stop()
        w, self._worker = self._worker, None
        _retire_worker(w)

    def _run_bg(self, msg: str, fn, cb):
        self._cancel_worker()
        self.lbl_err.setVisible(False)
        self.btn_create.setEnabled(False)
        self.banner.start(msg)
        gen = self._gen
        worker = _AsyncTaskWorker(fn, gen, self)
        worker.progress.connect(lambda g, d, t, s: self.banner.set_progress(min(99, int(d * 100 / t)), s) if g == self._gen and t else None)

        def _done(g, res, exc):
            if self._worker is not None and self._worker.generation == g:
                w, self._worker = self._worker, None
                _retire_worker(w)
            if g != self._gen:
                return
            self.banner.stop()
            self.btn_create.setEnabled(True)
            cb(res, exc)

        worker.finished_task.connect(_done)
        self._worker = worker
        worker.start()

    def _test_airflow(self):
        c = self._client()
        self._run_bg("Checking Airflow...", lambda _p, _c: c.health(), self._on_health)

    def _start_airflow(self):
        c = self._client()

        def _task(prog, cancel):
            prog(5, 100, "Starting Airflow Docker containers... (180s)")
            ok, msg = c.start_docker(
                wait_seconds=180,
                progress_cb=lambda d, tot, st: prog(5 + int(50 * d / max(1, tot)), 100, st),
                cancel_event=cancel,
            )
            if not ok:
                raise RuntimeError(msg)
            import time
            total_af = 120
            deadline = time.monotonic() + total_af
            for _ in range(total_af):
                if cancel.is_set():
                    raise InterruptedError("cancelled")
                st = c.health()
                if st[0]:
                    return st
                rem = max(0, int(round(deadline - time.monotonic())))
                prog(55 + int(44 * (total_af - rem) / total_af), 100, f"Waiting for Airflow webserver... ({rem}s remaining)")
                if time.monotonic() >= deadline:
                    break
                time.sleep(1)
            return c.health()

        self._run_bg("Starting Airflow Docker...", _task, self._on_health)

    def _on_health(self, res, exc):
        ok, msg = (False, str(exc)) if exc else res
        self.lbl_af_status.setText("● CONNECTED" if ok else "● OFFLINE")
        col = T.POS if ok else T.WARN
        self.lbl_af_status.setStyleSheet(f"color:{col};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;")
        self.lbl_af_msg.setText(msg)

    def _on_create(self):
        name = self.in_name.text().strip()
        if not name:
            return self._fail("Please enter a pipeline name.")
        idx = self.combo_src.currentIndex()
        src_type = ("parquet", "csv", "postgres", "mssql")[idx]
        src_path = (self.combo_file.currentData() or "") if idx == 0 else (self.in_csv.text().strip() if idx == 1 else "")
        sql = self.in_sql.toPlainText().strip() if idx in (2, 3) else ""
        if src_type == "parquet" and not src_path:
            return self._fail("Please select a Parquet file.")
        if src_type == "csv" and (not src_path or not Path(src_path).is_file()):
            return self._fail("Please select a valid CSV file.")
        if src_type in ("postgres", "mssql") and not sql:
            return self._fail("Please enter a SELECT query.")

        preset = SCHEDULES[self.combo_sched.currentIndex()][1]
        sched = self.in_cron.text().strip() if preset == "__custom__" else (preset or None)
        spec = PipelineSpec(
            name=name, source_type=src_type, source_path=src_path, sql_query=sql,
            target_db=(self.combo_target.currentText() or DEFAULT_DATABASE).strip(),
            schedule=sched, run_clean=self.chk_clean.isChecked(),
            run_profile=self.chk_profile.isChecked(), trigger_now=self.chk_trigger.isChecked(),
        )
        c = self._client()

        def _done(res, exc):
            if exc is not None:
                return self._fail(str(exc))
            self.deploy_result = res
            QTimer.singleShot(0, self.accept)

        self._run_bg(f"Deploying '{spec.dag_id}'...", lambda p, _c: deploy_pipeline(spec, c, start_if_offline=True, progress_cb=p), _done)

    def _fail(self, msg: str):
        self.lbl_err.setText(f"⚠ {msg}")
        self.lbl_err.setVisible(True)


class RunLogsDialog(QDialog):
    """Shows Airflow task logs for a clicked run."""

    def __init__(self, run: dict, client: AirflowClient, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Logs — {run.get('dag_id', '')}")
        self.resize(740, 500)
        self.setStyleSheet(f"QDialog {{ background: {T.BG}; color: {T.TEXT}; }}" + QSS)
        self._worker: _AsyncTaskWorker | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(page_header(f"RUN · {run.get('status', '').upper()}", run.get("dag_id", "—"), run.get("dag_run_id", "")))

        self.logs = QPlainTextEdit("Loading logs…")
        self.logs.setReadOnly(True)
        self.logs.setStyleSheet(f"background:{T.INSET_TOP};color:{T.TEXT};border:1px solid {T.LINE2};border-radius:10px;padding:10px;font-family:Consolas,monospace;")
        lay.addWidget(self.logs, 1)

        btn = GhostButton("CLOSE")
        btn.setFixedHeight(34)
        btn.clicked.connect(self.accept)
        lay.addWidget(btn, 0, Qt.AlignRight)

        if run.get("dag_id") and run.get("dag_run_id"):
            self._worker = _AsyncTaskWorker(lambda _p, _c: client.get_logs(run["dag_id"], run["dag_run_id"]), 1, self)
            self._worker.finished_task.connect(lambda _g, res, exc: self.logs.setPlainText(str(exc) if exc else (res or "No logs yet.")))
            self._worker.start()
        self.finished.connect(self._cleanup)

    def _cleanup(self):
        w, self._worker = self._worker, None
        _retire_worker(w)


class ETLPage(QWidget):
    """Databricks-style ETL Jobs & Runs workspace backed by Apache Airflow."""

    create_requested = Signal()
    run_selected = Signal(dict)
    pipeline_deployed = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._client = AirflowClient()
        self._worker: _AsyncTaskWorker | None = None
        self._action_worker: _AsyncTaskWorker | None = None
        self._gen = 0
        self._action_gen = 0
        self._poll = QTimer(self)
        self._poll.setInterval(5000)
        self._poll.timeout.connect(lambda: self.refresh_runs(quiet=True) if self.isVisible() and self._worker is None else None)
        self._init_ui()
        self.destroyed.connect(self._cancel_workers)
        if QApplication.instance():
            QApplication.instance().aboutToQuit.connect(self._cancel_workers)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(16)

        right = QHBoxLayout()
        right.setSpacing(10)
        self.lbl_airflow_status = badge("AIRFLOW: —", bg=T.SURFACE2, fg=T.DIM, size=7.2)
        self.btn_start_docker = GhostButton("▶  ACTIVATE DOCKER")
        self.btn_start_docker.setFixedHeight(38)
        self.btn_start_docker.setToolTip("Start Docker & Apache Airflow containers")
        self.btn_start_docker.clicked.connect(self._activate_docker)
        btn_ref = GhostButton("↻  REFRESH")
        btn_ref.setFixedHeight(38)
        btn_ref.clicked.connect(self.refresh_runs)
        self.btn_create = PrimaryButton("+  Create")
        self.btn_create.setFixedHeight(38)
        self.btn_create.clicked.connect(self._on_create_clicked)
        for w in (self.lbl_airflow_status, self.btn_start_docker, btn_ref, self.btn_create):
            right.addWidget(w)
        wrap = QWidget()
        wrap.setLayout(right)

        root.addWidget(page_header("DATA ENGINEERING · ETL", "ETL", "Apache Airflow DAGs & pipeline runs", right=wrap))
        self.loading_banner = LoadingBanner(self)
        root.addWidget(self.loading_banner)

        # Pipelines (DAGs) card
        p_card = Card(radius=18)
        p_lay = QVBoxLayout(p_card)
        p_lay.setContentsMargins(18, 14, 18, 14)
        p_lay.setSpacing(8)
        p_lay.addWidget(label("PIPELINES (DAGS)", 8.5, T.ACCENT_HI, NORMAL, 1.2))

        self.pipelines_model = _DictTableModel(
            ["Pipeline (DAG ID)", "Source", "Schedule", "State", "Actions"],
            ["dag_id", "source", "schedule", "state"],
            status_col=3,
            parent=self,
        )
        self.pipelines_table = self._make_table(self.pipelines_model, row_h=42)
        self.pipelines_table.setMinimumHeight(130)
        self.pipelines_table.setMaximumHeight(200)
        ph = self.pipelines_table.horizontalHeader()
        ph.setSectionResizeMode(QHeaderView.Stretch)
        ph.setSectionResizeMode(4, QHeaderView.Fixed)
        ph.resizeSection(4, 295)
        p_lay.addWidget(self.pipelines_table)
        self.lbl_no_dags = label("No DAGs yet — click + Create to add one.", 8.5, T.DIM, LIGHT)
        self.lbl_no_dags.setAlignment(Qt.AlignCenter)
        p_lay.addWidget(self.lbl_no_dags)
        root.addWidget(p_card)

        # Runs card
        r_card = Card(radius=18)
        r_lay = QVBoxLayout(r_card)
        r_lay.setContentsMargins(18, 14, 18, 14)
        r_lay.setSpacing(8)
        r_lay.addWidget(label("PIPELINE RUNS (DOUBLE-CLICK FOR LOGS)", 8.5, T.ACCENT_HI, NORMAL, 1.2))

        self.model = _DictTableModel(
            ["Start Time", "Name", "Type", "Duration", "Status"],
            ["start_time", "name", "type", "duration", "status"],
            status_col=4,
            parent=self,
        )
        self.table = self._make_table(self.model, row_h=34)
        self.table.setMinimumHeight(160)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.clicked.connect(lambda idx: self.run_selected.emit(self.model.get_row(idx.row()) or {}))
        self.table.doubleClicked.connect(self._open_logs)
        r_lay.addWidget(self.table, 1)
        self.lbl_empty = label("No runs yet — click ▶ Run on any DAG above or click + Create.", 8.5, T.DIM, LIGHT)
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        r_lay.addWidget(self.lbl_empty)
        root.addWidget(r_card, 1)

    @staticmethod
    def _make_table(model: QAbstractTableModel, row_h: int) -> QTableView:
        tv = QTableView()
        tv.setModel(model)
        tv.setShowGrid(False)
        tv.setWordWrap(False)
        tv.setSelectionBehavior(QTableView.SelectRows)
        tv.setSelectionMode(QTableView.SingleSelection)
        tv.verticalHeader().setVisible(False)
        tv.verticalHeader().setDefaultSectionSize(row_h)
        tv.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        tv.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tv.horizontalHeader().setHighlightSections(False)
        tv.setStyleSheet(TABLE_QSS)
        return tv

    def _cancel_workers(self):
        self._poll.stop()
        self.loading_banner.stop()
        self._gen += 1
        self._action_gen += 1
        for attr in ("_worker", "_action_worker"):
            w = getattr(self, attr, None)
            setattr(self, attr, None)
            _retire_worker(w)

    def _on_create_clicked(self):
        self.create_requested.emit()
        dlg = CreateETLPipelineDialog(self)
        try:
            if dlg.exec() == QDialog.Accepted and dlg.deploy_result:
                res = dlg.deploy_result
                if res.get("triggered"):
                    self.add_run({"start_time": "Just now", "name": res.get("dag_id", "—"), "type": "Manual", "duration": "queued…", "status": "queued"})
                self.pipeline_deployed.emit(res)
                QTimer.singleShot(50, self.refresh_runs)
        finally:
            dlg.deleteLater()

    def _populate_actions(self):
        for row in range(self.pipelines_model.rowCount()):
            pipe = self.pipelines_model.get_row(row)
            if not pipe:
                continue
            dag_id, paused = pipe["dag_id"], bool(pipe.get("is_paused"))
            cell = QWidget()
            cell.setStyleSheet("background: transparent;")
            lay = QHBoxLayout(cell)
            lay.setContentsMargins(6, 4, 6, 4)
            lay.setSpacing(6)
            for txt, qss, fn in (
                ("▶ Run", _btn_qss("#fff", T.ACCENT, T.ACCENT_HI), lambda _=False, d=dag_id: self._run_dag(d)),
                ("▶ Resume" if paused else "⏸ Pause", _btn_qss(T.TEXT, T.SURFACE2, T.SURFACE_TOP), lambda _=False, d=dag_id, p=not paused: self._toggle_pause(d, p)),
                ("🗑 Delete", _btn_qss(T.NEG, T.SURFACE2, "#3a2228"), lambda _=False, d=dag_id: self._delete_dag(d)),
            ):
                b = QPushButton(txt)
                b.setFixedHeight(28)
                b.setMinimumWidth(b.fontMetrics().horizontalAdvance(txt) + 22)
                b.setCursor(Qt.PointingHandCursor)
                b.setStyleSheet(qss)
                b.clicked.connect(fn)
                lay.addWidget(b)
            lay.addStretch()
            self.pipelines_table.setIndexWidget(self.pipelines_model.index(row, 4), cell)

    def set_pipelines(self, pipelines: list[dict] | None):
        self.pipelines_model.set_rows(pipelines)
        self._populate_actions()
        self.lbl_no_dags.setVisible(self.pipelines_model.rowCount() == 0)

    def set_runs(self, runs: list[dict] | None):
        self.model.set_rows(runs)
        self.lbl_empty.setVisible(self.model.rowCount() == 0)

    def add_run(self, run: dict):
        self.model.add_row(run)
        self.lbl_empty.setVisible(False)

    def clear_runs(self):
        self.set_runs([])

    def refresh_runs(self, quiet: bool = False):
        if self._worker is not None:
            return
        self._gen += 1
        gen = self._gen
        if not quiet:
            self.loading_banner.start("Syncing Apache Airflow...")

        def _task(_p, _c):
            ok, msg = self._client.health()
            if not ok:
                return False, msg, [], []
            pipelines, runs = self._client.list_dags_and_runs()
            return True, msg, pipelines, runs

        def _done(g, res, exc):
            if self._worker is not None and self._worker.generation == g:
                w, self._worker = self._worker, None
                _retire_worker(w)
            if g != self._gen:
                return
            self.loading_banner.stop()
            ok, _msg, pipelines, runs = (False, str(exc), [], []) if exc else res
            self.lbl_airflow_status.setText("● AIRFLOW ONLINE" if ok else "● AIRFLOW OFFLINE")
            col = T.POS if ok else T.WARN
            self.lbl_airflow_status.setStyleSheet(f"color:{col};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;")
            self.btn_start_docker.setVisible(not ok)
            if ok:
                self.set_pipelines(pipelines)
                self.set_runs(runs)
                active = any(r.get("status") in ("running", "queued") for r in runs)
                self._poll.start() if active and not self._poll.isActive() else (self._poll.stop() if not active else None)
            else:
                self._poll.stop()

        w = _AsyncTaskWorker(_task, gen, self)
        w.finished_task.connect(_done)
        self._worker = w
        w.start()

    def _run_action(self, msg: str, fn, *, show_error_popup: bool = True, on_progress=None, on_finish=None):
        if self._action_worker is not None:
            _retire_worker(self._action_worker)
            self._action_worker = None
        self._action_gen += 1
        gen = self._action_gen
        self.loading_banner.start(msg)

        def _prog(g, done, total, stage):
            if g != self._action_gen:
                return
            pct = max(0, min(99, int(done * 100 / total))) if total else 0
            self.loading_banner.set_progress(pct, stage)
            if callable(on_progress):
                on_progress(done, total, stage)

        def _done(g, _res, exc):
            if self._action_worker is not None and self._action_worker.generation == g:
                w, self._action_worker = self._action_worker, None
                _retire_worker(w)
            if g != self._action_gen:
                return
            self.loading_banner.stop()
            if callable(on_finish):
                on_finish(exc)
            if exc and not isinstance(exc, InterruptedError):
                if show_error_popup:
                    QMessageBox.warning(self, "Airflow Error", str(exc))
                else:
                    short = str(exc).splitlines()[0][:60]
                    self.lbl_airflow_status.setText(f"● {short}")
                    self.lbl_airflow_status.setStyleSheet(
                        f"color:{T.WARN};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
                    )
            else:
                self.refresh_runs()

        w = _AsyncTaskWorker(fn, gen, self)
        w.progress.connect(_prog)
        w.finished_task.connect(_done)
        self._action_worker = w
        w.start()

    def _activate_docker(self):
        self.btn_start_docker.setEnabled(False)
        self.btn_start_docker.setText("⏳ STARTING (180s)")
        self.lbl_airflow_status.setText("● STARTING DOCKER (180s)")
        self.lbl_airflow_status.setStyleSheet(
            f"color:{T.ACCENT_HI};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
        )

        def _task(prog, cancel):
            import time

            prog(2, 100, "Starting Docker Desktop... (180s remaining)")
            ok, msg = self._client.start_docker(
                wait_seconds=180,
                progress_cb=lambda d, tot, st: prog(2 + int(53 * d / max(1, tot)), 100, st),
                cancel_event=cancel,
            )
            if not ok:
                raise RuntimeError(msg)

            total_af = 120
            deadline = time.monotonic() + total_af
            for _ in range(total_af):
                if cancel.is_set():
                    raise InterruptedError("cancelled")
                healthy, _ = self._client.health()
                if healthy:
                    prog(100, 100, "Airflow is online!")
                    return True
                rem = max(0, int(round(deadline - time.monotonic())))
                prog(55 + int(44 * (total_af - rem) / total_af), 100, f"Waiting for Airflow webserver... ({rem}s remaining)")
                if time.monotonic() >= deadline:
                    break
                time.sleep(1)

            healthy, hmsg = self._client.health()
            if not healthy:
                raise RuntimeError(f"Docker started, Airflow still booting: {hmsg}")
            return True

        def _on_prog(_d, _tot, stage: str):
            import re
            m = re.search(r"(\d+s)", stage)
            sec = m.group(1) if m else "..."
            phase = "AIRFLOW" if "webserver" in stage.lower() else "DOCKER"
            self.btn_start_docker.setText(f"⏳ {phase} ({sec})")
            self.lbl_airflow_status.setText(f"● STARTING {phase} ({sec})")

        def _on_finish(_exc):
            self.btn_start_docker.setEnabled(True)
            self.btn_start_docker.setText("▶  ACTIVATE DOCKER")

        self._run_action(
            "Starting Docker & Apache Airflow...",
            _task,
            show_error_popup=False,
            on_progress=_on_prog,
            on_finish=_on_finish,
        )

    def _run_dag(self, dag_id: str):
        self._run_action(f"Running '{dag_id}'...", lambda _p, _c: (self._client.set_paused(dag_id, False), self._client.trigger(dag_id)))

    def _toggle_pause(self, dag_id: str, paused: bool):
        self._run_action(f"{'Pausing' if paused else 'Resuming'} '{dag_id}'...", lambda _p, _c: self._client.set_paused(dag_id, paused))

    def _delete_dag(self, dag_id: str):
        if QMessageBox.question(self, "Delete DAG", f"Delete DAG '{dag_id}' and its files?") != QMessageBox.Yes:
            return
        self._run_action(f"Deleting '{dag_id}'...", lambda _p, _c: self._client.delete_dag(dag_id))

    def _open_logs(self, index: QModelIndex):
        run = self.model.get_row(index.row())
        if run:
            dlg = RunLogsDialog(run, self._client, self)
            try:
                dlg.exec()
            finally:
                dlg.deleteLater()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    win = QWidget()
    win.setWindowTitle("ORBIT — ETL")
    win.resize(1180, 780)
    win.setStyleSheet(f"background: {T.BG};")
    QVBoxLayout(win).addWidget(scrollable(ETLPage()))
    win.show()
    sys.exit(app.exec())

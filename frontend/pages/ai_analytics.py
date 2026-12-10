"""EDETH AI Analytics Page (Analytics -> AI Analytics)
======================================================
Minimalist 2-part AI Analytics Studio:
1. Main Dashboard — Executive KPIs, overall summary & ALL charts (Pie, Bar, Line, Scatter, Histogram, Heatmap)
2. AI Summary     — API-gated AI Business Logic, Solutions & Action Summary (unavailable until API key)
Bottom CTA        — Download cool minimalist HTML5 report enhanced by AI
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

import polars as pl
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engines.analytics.analyzer import coerce_dataframe_for_analytics, load_analysis_frame
from engines.analytics.chart_templates import ChartSpec, DashboardPlan
from engines.analytics.dashboard_planner import plan_and_build_dashboard
from engines.analytics.report_builder import build_cool_html_report
from engines.transformer.extractors.main import DEFAULT_DATABASE, list_database_folders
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
)
from frontend.widgets.charts import ChartCard
from services.AI_.llm.client import generate_action_summary_with_llm, load_llm_defaults

EXTRACTORS_DIR = ROOT_DIR / "engines" / "transformer" / "extractors"
REPORTS_DIR = ROOT_DIR / "user" / "deliverables" / "reports"


def _tab_btn_qss(active: bool) -> str:
    if active:
        return (
            f"QPushButton {{ background: {T.ACCENT_LIGHT}; color: #ffffff; border: 1px solid {T.ACCENT_HI};"
            f" border-radius: 10px; padding: 7px 14px; font-size: 12px; font-weight: 600; }}"
        )
    return (
        f"QPushButton {{ background: {T.SURFACE2}; color: {T.MUTED}; border: 1px solid {T.LINE};"
        f" border-radius: 10px; padding: 7px 14px; font-size: 12px; font-weight: 500; }}"
        f"QPushButton:hover {{ color: {T.TEXT}; border-color: {T.LINE2}; }}"
    )


class AIAnalyticsPage(QWidget):
    """Minimalist AI Analytics page with Main Dashboard (all charts) + API-gated AI Summary."""

    analysis_completed = Signal(dict)

    def __init__(self, extractors_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.extractors_dir = Path(extractors_dir) if extractors_dir else EXTRACTORS_DIR
        self._worker: _AsyncTaskWorker | None = None
        self._gen = 0
        self.selected_database = DEFAULT_DATABASE
        self.selected_parquet_path: Path | None = None
        self.last_analysis: dict | None = None
        self.last_html: str = ""
        self._dashboard_cards: list[ChartCard] = []
        self._action_cards: list[Card] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(16)

        self.btn_refresh = GhostButton("↻  REFRESH")
        self.btn_refresh.setFixedHeight(38)
        self.btn_refresh.clicked.connect(lambda: self.refresh_databases())

        self.btn_run = PrimaryButton("✦  RUN AI ANALYTICS")
        self.btn_run.setFixedHeight(38)
        self.btn_run.clicked.connect(self._on_run_analytics)

        act_w = QWidget()
        act_lay = QHBoxLayout(act_w)
        act_lay.setContentsMargins(0, 0, 0, 0)
        act_lay.setSpacing(10)
        act_lay.addWidget(self.btn_refresh)
        act_lay.addWidget(self.btn_run)

        root.addWidget(
            page_header(
                "ANALYTICS · AI ANALYTICS",
                "AI Analytics Studio",
                "Main multi-chart dashboard + API-powered AI Summary & downloadable executive HTML5 report.",
                right=act_w,
            )
        )

        # ── 1. Dataset, Filters & AI API Card ─────────────────────────────────
        ctrl_card = Card(radius=18)
        cc = QVBoxLayout(ctrl_card)
        cc.setContentsMargins(20, 16, 20, 16)
        cc.setSpacing(10)
        cc.addWidget(label("01 · DATASET, FILTERS & AI API", 8.2, T.ACCENT_HI, NORMAL, 1.0))

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.combo_db = QComboBox()
        self.combo_db.setFixedHeight(34)
        self.combo_db.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_db.setMinimumContentsLength(10)
        self.combo_db.currentTextChanged.connect(self._on_db_changed)

        self.combo_file = QComboBox()
        self.combo_file.setFixedHeight(34)
        self.combo_file.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_file.setMinimumContentsLength(14)
        self.combo_file.currentIndexChanged.connect(self._on_file_changed)

        self.combo_target = QComboBox()
        self.combo_target.setFixedHeight(34)
        self.combo_target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_target.setMinimumContentsLength(10)
        self.combo_target.addItem("Target KPI: Auto", None)

        self.combo_horizon = QComboBox()
        self.combo_horizon.setFixedHeight(34)
        self.combo_horizon.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_horizon.setMinimumContentsLength(10)
        for txt, steps in (("Horizon: 6 Steps", 6), ("Horizon: 12 Steps", 12), ("Horizon: 18 Steps", 18)):
            self.combo_horizon.addItem(txt, steps)

        row1.addWidget(self.combo_db, 1)
        row1.addWidget(self.combo_file, 2)
        row1.addWidget(self.combo_target, 1)
        row1.addWidget(self.combo_horizon, 1)
        cc.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.combo_filter_col = QComboBox()
        self.combo_filter_col.setFixedHeight(34)
        self.combo_filter_col.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_filter_col.setMinimumContentsLength(10)
        self.combo_filter_col.addItem("Filter: All Rows", None)
        self.combo_filter_col.currentIndexChanged.connect(self._on_filter_col_changed)

        self.combo_filter_val = QComboBox()
        self.combo_filter_val.setFixedHeight(34)
        self.combo_filter_val.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_filter_val.setMinimumContentsLength(10)
        self.combo_filter_val.addItem("Value: All", None)

        def_key, _, def_model = load_llm_defaults()
        self.in_api_key = QLineEdit(def_key)
        self.in_api_key.setEchoMode(QLineEdit.Password)
        self.in_api_key.setPlaceholderText("AI API Key (required for AI Summary & AI HTML Report)")
        self.in_api_key.setFixedHeight(34)

        self.in_model = QLineEdit(def_model or "gpt-4o-mini")
        self.in_model.setPlaceholderText("Model")
        self.in_model.setFixedHeight(34)
        self.in_model.setFixedWidth(135)

        row2.addWidget(self.combo_filter_col, 1)
        row2.addWidget(self.combo_filter_val, 1)
        row2.addWidget(self.in_api_key, 2)
        row2.addWidget(self.in_model)
        cc.addLayout(row2)
        root.addWidget(ctrl_card)

        self.loading_banner = LoadingBanner(self)
        root.addWidget(self.loading_banner)

        # ── 2. Section Switcher (Main Dashboard + AI Summary Only) ────────────
        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(8)
        self._tab_buttons: list[QPushButton] = []
        for idx, title in enumerate((
            "01 · Main Dashboard",
            "02 · AI Summary",
        )):
            btn = QPushButton(title)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(_tab_btn_qss(idx == 0))
            btn.clicked.connect(lambda _=False, i=idx: self._switch_section(i))
            self._tab_buttons.append(btn)
            tabs_row.addWidget(btn)
        tabs_row.addStretch()
        self.lbl_chart_count = badge("0 CHARTS", bg=T.SURFACE2, fg=T.DIM, size=7.3)
        self.lbl_status_pill = badge("READY", bg=T.SURFACE2, fg=T.MUTED, size=7.3)
        tabs_row.addWidget(self.lbl_chart_count)
        tabs_row.addWidget(self.lbl_status_pill)
        root.addLayout(tabs_row)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_main_dashboard_tab())
        self.stack.addWidget(self._build_ai_summary_tab())
        root.addWidget(self.stack, 1)

        # ── 3. Bottom HTML Report Download Bar ────────────────────────────────
        foot_card = Card(radius=16)
        fl = QHBoxLayout(foot_card)
        fl.setContentsMargins(20, 14, 20, 14)
        fl.setSpacing(12)
        self.lbl_report_hint = label(
            "Download a minimalist HTML5 report with all dashboard charts (+ AI business logic & solutions when API key is provided).",
            8.4,
            T.MUTED,
            LIGHT,
            wrap=True,
        )
        fl.addWidget(self.lbl_report_hint, 1)
        self.btn_download_html = PrimaryButton("⬇  DOWNLOAD FULL AI HTML REPORT")
        self.btn_download_html.setFixedHeight(38)
        self.btn_download_html.setEnabled(False)
        self.btn_download_html.clicked.connect(self._on_download_html)
        fl.addWidget(self.btn_download_html)
        root.addWidget(foot_card)

        self.refresh_databases()

    # ── Views ─────────────────────────────────────────────────────────────────
    def _build_main_dashboard_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(14)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self._kpis: dict[str, object] = {}
        self._kpi_subs: dict[str, object] = {}
        for key, title in (
            ("records", "RECORDS"),
            ("kpi_total", "TARGET KPI TOTAL"),
            ("kpi_mean", "TARGET KPI MEAN"),
            ("top_seg", "TOP SEGMENT"),
        ):
            box = Card(radius=14)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(16, 12, 16, 12)
            bl.setSpacing(4)
            bl.addWidget(label(title, 7.2, T.DIM, NORMAL, 0.8))
            v = label("—", 14.0, T.TEXT, QFont.Weight.Bold)
            s = label("Run analytics to compute", 7.8, T.MUTED, LIGHT)
            bl.addWidget(v)
            bl.addWidget(s)
            self._kpis[key] = v
            self._kpi_subs[key] = s
            kpi_row.addWidget(box, 1)
        lay.addLayout(kpi_row)

        sum_card = Card(radius=16)
        sl = QVBoxLayout(sum_card)
        sl.setContentsMargins(18, 14, 18, 14)
        sl.setSpacing(6)
        sl.addWidget(label("EXECUTIVE OVERVIEW", 8.0, T.ACCENT_HI, NORMAL, 0.9))
        self.lbl_exec_summary = label(
            "Select a dataset and click RUN AI ANALYTICS to build the full multi-chart dashboard.",
            8.9,
            T.TEXT,
            LIGHT,
            wrap=True,
        )
        self.lbl_exec_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sl.addWidget(self.lbl_exec_summary)
        lay.addWidget(sum_card)

        self.grid_host = QWidget()
        self.chart_grid = QGridLayout(self.grid_host)
        self.chart_grid.setContentsMargins(0, 0, 0, 0)
        self.chart_grid.setSpacing(14)
        lay.addWidget(self.grid_host)
        lay.addStretch()
        return w

    def _build_ai_summary_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(14)

        card = Card(radius=18)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(20, 18, 20, 18)
        cl.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(label("AI SUMMARY, BUSINESS LOGIC & SOLUTIONS", 8.2, T.ACCENT_HI, NORMAL, 1.0))
        head.addStretch()
        self.lbl_action_badge = badge("API REQUIRED", bg=T.SURFACE2, fg=T.WARN, size=7.2)
        head.addWidget(self.lbl_action_badge)
        cl.addLayout(head)

        self.lbl_action_gate = label(
            "AI Summary is not available until an AI API key is provided above.",
            9.2,
            T.MUTED,
            LIGHT,
            wrap=True,
        )
        self.lbl_action_gate.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_business_logic = label("", 8.8, T.TEXT, LIGHT, wrap=True)
        self.lbl_business_logic.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_business_logic.setVisible(False)
        cl.addWidget(self.lbl_action_gate)
        cl.addWidget(self.lbl_business_logic)

        self.actions_host = QWidget()
        self.actions_lay = QVBoxLayout(self.actions_host)
        self.actions_lay.setContentsMargins(0, 0, 0, 0)
        self.actions_lay.setSpacing(10)
        cl.addWidget(self.actions_host)

        lay.addWidget(card)
        lay.addStretch()
        return w

    def _switch_section(self, idx: int):
        self.stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._tab_buttons):
            btn.setStyleSheet(_tab_btn_qss(i == idx))
        if self.stack.currentWidget() is not None:
            self.stack.currentWidget().updateGeometry()
        self.stack.updateGeometry()

    # ── Database & Filter Population ──────────────────────────────────────────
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
            self._load_files_for_db(db_name)

    def _on_file_changed(self, idx: int):
        data = self.combo_file.itemData(idx) if idx >= 0 else None
        self.combo_target.blockSignals(True)
        self.combo_filter_col.blockSignals(True)
        self.combo_target.clear()
        self.combo_target.addItem("Target KPI: Auto", None)
        self.combo_filter_col.clear()
        self.combo_filter_col.addItem("Filter: All Rows", None)
        self.combo_filter_val.clear()
        self.combo_filter_val.addItem("Value: All", None)

        if not data:
            self.selected_parquet_path = None
            self.btn_run.setEnabled(False)
            self.combo_target.blockSignals(False)
            self.combo_filter_col.blockSignals(False)
            return

        path = Path(str(data))
        self.selected_parquet_path = path
        self.btn_run.setEnabled(True)
        try:
            preview = coerce_dataframe_for_analytics(pl.scan_parquet(path).head(250).collect())
            for col, dt in preview.schema.items():
                if dt.is_numeric() and col.strip() and not col.strip().lower().endswith("_id") and col.strip().lower() != "id":
                    self.combo_target.addItem(f"KPI: {col}", col)
                elif dt == pl.String:
                    self.combo_filter_col.addItem(f"Filter: {col}", col)
        except Exception:
            pass
        self.combo_target.blockSignals(False)
        self.combo_filter_col.blockSignals(False)

    def _on_filter_col_changed(self, idx: int):
        col = self.combo_filter_col.itemData(idx) if idx >= 0 else None
        self.combo_filter_val.clear()
        self.combo_filter_val.addItem("Value: All", None)
        if not col or not self.selected_parquet_path or not self.selected_parquet_path.exists():
            return
        try:
            vals = (
                pl.scan_parquet(self.selected_parquet_path)
                .head(50_000)
                .select(pl.col(col).cast(pl.String))
                .drop_nulls()
                .unique()
                .head(30)
                .collect()[col]
                .to_list()
            )
            for v in sorted(str(x) for x in vals):
                self.combo_filter_val.addItem(v, v)
        except Exception:
            pass

    # ── Execution & Rendering ─────────────────────────────────────────────────
    def _cancel_workers(self):
        self._gen += 1
        self.loading_banner.stop()
        w, self._worker = self._worker, None
        if w is not None:
            w.cancel()
            if w.isRunning():
                w.wait(2500)
            w.deleteLater()

    def _on_run_analytics(self):
        if self.selected_parquet_path is None or not self.selected_parquet_path.exists():
            return

        src_path = self.selected_parquet_path
        target_col = self.combo_target.currentData()
        horizon = int(self.combo_horizon.currentData() or 6)
        filter_col = self.combo_filter_col.currentData()
        filter_val = self.combo_filter_val.currentData()
        api_key = self.in_api_key.text().strip()
        model = self.in_model.text().strip() or "gpt-4o-mini"

        self._cancel_workers()
        gen = self._gen
        self.btn_run.setEnabled(False)
        self.btn_run.setText("⏳ ANALYZING...")
        self.lbl_status_pill.setText("RUNNING")
        self.loading_banner.start(f"Building dashboard & charts for {src_path.name}...")

        def _task(prog, _cancel):
            df, exact_stats = load_analysis_frame(
                src_path,
                filter_col=filter_col,
                filter_val=filter_val,
                target_col=target_col,
            )
            analysis = plan_and_build_dashboard(
                df,
                dataset_name=src_path.stem,
                file_path=src_path,
                target_col=target_col,
                horizon=horizon,
                exact_stats=exact_stats,
                use_llm=bool(api_key),
                progress_cb=prog,
            )
            generate_action_summary_with_llm(analysis, api_key=api_key, model=model)
            analysis["html_preview"] = build_cool_html_report(analysis)
            return analysis

        def _done(g, result, exc):
            if self._worker is not None and self._worker.generation == g:
                w, self._worker = self._worker, None
                if w.isRunning():
                    w.wait(2000)
                w.deleteLater()
            if g != self._gen:
                return

            self.loading_banner.stop()
            self.btn_run.setEnabled(True)
            self.btn_run.setText("✦  RUN AI ANALYTICS")

            if exc is not None:
                self.lbl_status_pill.setText("ERROR")
                self.lbl_exec_summary.setText(f"Analytics failed: {exc}")
                return

            self._render_all(result)

        worker = _AsyncTaskWorker(_task, gen, self)
        worker.progress.connect(
            lambda g, d, t, s: self.loading_banner.set_progress(min(99, int(d * 100 / t)), s) if g == self._gen and t else None
        )
        worker.finished_task.connect(_done)
        self._worker = worker
        worker.start()

    @staticmethod
    def _collect_all_dashboard_charts(analysis: dict) -> list[ChartSpec]:
        """Merge planned dashboard charts with extra segment/feature charts without duplicates."""
        plan: DashboardPlan | None = analysis.get("dashboard_plan")
        sec = analysis.get("section_charts") or {}

        merged: list[ChartSpec] = []
        seen: set[tuple[str, str]] = set()

        for spec in list(plan.charts if plan else []) + list(sec.get("executive") or []) + list(sec.get("diagnostic") or []) + list(sec.get("predictive") or []):
            sig = (spec.chart_type.lower(), spec.title.lower())
            if sig not in seen:
                seen.add(sig)
                merged.append(spec)
        return merged

    def _render_all(self, analysis: dict):
        self.last_analysis = analysis
        self.last_html = analysis.get("html_preview", "")
        self.btn_download_html.setEnabled(True)
        self.lbl_status_pill.setText("READY")

        summary = analysis["summary"]
        ov = summary["overview"]
        rc = analysis["root_cause"]
        ai = analysis["ai_narrative"]

        # 1. Main Dashboard KPIs + Summary
        self._kpis["records"].setText(f"{ov.get('total_rows', 0):,} × {ov.get('total_columns', 0)}")
        self._kpi_subs["records"].setText(f"Quality {ov.get('data_quality', 0):.1f}%")

        t_col = analysis.get("target_col") or "N/A"
        t_sum = summary.get("target_sum")
        t_mean = summary.get("target_mean")
        self._kpis["kpi_total"].setText(f"{t_sum:,.2f}" if isinstance(t_sum, (int, float)) else "—")
        self._kpi_subs["kpi_total"].setText(f"Target: {t_col}")
        self._kpis["kpi_mean"].setText(f"{t_mean:,.2f}" if isinstance(t_mean, (int, float)) else "—")
        self._kpi_subs["kpi_mean"].setText(f"Mean across {ov.get('total_rows', 0):,} rows")

        top_seg = (rc.get("segment_drivers") or [None])[0]
        if top_seg:
            self._kpis["top_seg"].setText(str(top_seg["segment"]))
            self._kpi_subs["top_seg"].setText(f"{top_seg['dimension']} ({top_seg['lift_pct']:+.1f}% lift)")
        else:
            self._kpis["top_seg"].setText("—")
            self._kpi_subs["top_seg"].setText("No segmented lift")

        self.lbl_exec_summary.setText(
            f"{ai.get('executive_summary', '')}\n• " + "\n• ".join(summary.get("highlights") or [])
        )

        # Populate ALL charts into Main Dashboard grid
        for card in self._dashboard_cards:
            self.chart_grid.removeWidget(card)
            card.deleteLater()
        self._dashboard_cards.clear()

        all_charts = self._collect_all_dashboard_charts(analysis)
        self.lbl_chart_count.setText(f"{len(all_charts)} CHART{'S' if len(all_charts) != 1 else ''}")
        for idx, spec in enumerate(all_charts):
            card = ChartCard(spec, self.grid_host)
            self._dashboard_cards.append(card)
            self.chart_grid.addWidget(card, idx // 2, idx % 2)

        # 2. API-Gated AI Summary Tab
        for c in self._action_cards:
            self.actions_lay.removeWidget(c)
            c.deleteLater()
        self._action_cards.clear()

        act_res = analysis.get("ai_action_summary") or {"available": False, "message": "AI API key required."}
        if act_res.get("available"):
            self.lbl_action_badge.setText(str(act_res.get("mode", "AI READY")).upper())
            self.lbl_action_badge.setStyleSheet(
                f"color:{T.POS};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
            )
            self.lbl_action_gate.setText(str(ai.get("executive_summary") or "AI Business Summary & Solutions:"))
            logic = str(act_res.get("business_logic") or "").strip()
            self.lbl_business_logic.setVisible(bool(logic))
            self.lbl_business_logic.setText(f"Business Logic: {logic}" if logic else "")

            for item in (act_res.get("solutions") or []):
                scard = Card(radius=12)
                scard.setParent(self.actions_host)
                sl_c = QVBoxLayout(scard)
                sl_c.setContentsMargins(14, 10, 14, 10)
                sl_c.setSpacing(4)
                sl_c.addWidget(badge("SOLUTION", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.0), 0, Qt.AlignLeft)
                sl_c.addWidget(label(str(item.get("problem", "")), 9.6, T.TEXT, QFont.Weight.DemiBold, wrap=True))
                sl_c.addWidget(label(str(item.get("solution", "")), 8.2, T.MUTED, LIGHT, wrap=True))
                self._action_cards.append(scard)
                self.actions_lay.addWidget(scard)

            for act in (act_res.get("actions") or []):
                acard = Card(radius=12)
                acard.setParent(self.actions_host)
                al_c = QVBoxLayout(acard)
                al_c.setContentsMargins(14, 10, 14, 10)
                al_c.setSpacing(4)
                prio = str(act.get("priority", "MEDIUM")).upper()
                al_c.addWidget(badge(f"ACTION · {prio}", bg=T.SURFACE2, fg=T.POS if prio == "LOW" else T.WARN, size=7.0), 0, Qt.AlignLeft)
                al_c.addWidget(label(str(act.get("title", "")), 9.6, T.TEXT, QFont.Weight.DemiBold, wrap=True))
                al_c.addWidget(label(str(act.get("detail", "")), 8.2, T.MUTED, LIGHT, wrap=True))
                self._action_cards.append(acard)
                self.actions_lay.addWidget(acard)
        else:
            self.lbl_action_badge.setText("UNAVAILABLE · API KEY REQUIRED")
            self.lbl_action_badge.setStyleSheet(
                f"color:{T.WARN};background:{T.SURFACE2};border:1px solid {T.LINE2};border-radius:10px;padding:3px 10px;"
            )
            self.lbl_action_gate.setText(
                str(act_res.get("message") or "AI Summary is not available until an AI API key is provided.")
            )
            self.lbl_business_logic.setVisible(False)

        self.analysis_completed.emit({
            "dataset": analysis.get("dataset_name"),
            "target_col": t_col,
            "charts": len(all_charts),
            "ai_available": bool(act_res.get("available")),
        })

    def _on_download_html(self):
        if not self.last_analysis:
            return
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"{self.last_analysis.get('dataset_name', 'edeth')}_{ts}_ai_report.html"
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Download AI Analytics HTML Report",
            str(REPORTS_DIR / default_name),
            "HTML Report (*.html);;All (*)",
        )
        if not out_str:
            return

        api_key = self.in_api_key.text().strip()
        model = self.in_model.text().strip() or "gpt-4o-mini"
        if api_key and not (self.last_analysis.get("ai_action_summary") or {}).get("available"):
            generate_action_summary_with_llm(self.last_analysis, api_key=api_key, model=model)

        self.last_html = build_cool_html_report(self.last_analysis, output_path=out_str)
        self.lbl_report_hint.setText(f"✓ Saved full minimalist HTML5 report to: {out_str}")

"""orbit — Autonomous Analytics & Decision Platform
===================================================
Main Application Entry Point (Frontend)
Dark + purple soft neumorphic UI with Databricks-style sectioned sidebar.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (QColor, QFont, QKeySequence, QPainter, QPalette, QPen,
                           QShortcut)
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsOpacityEffect,
                               QHBoxLayout, QLabel, QPushButton, QSizeGrip,
                               QStackedWidget, QVBoxLayout, QWidget)

from frontend.pages import (AIAnalyticsPage, DataBasePage, DataIngestionPage,
                            ETLPage, LoginPage, ProfilingPage,
                            TransformationPage, WelcomePage)
from frontend.theme import (F, LIGHT, NORMAL, QSS, T, inset, label, mix, qc,
                            raised, scrollable)


# ════════════════════════════════════════════════════════════════════════════
#  WINDOWS CAPTION BUTTONS (MINIMIZE, MAXIMIZE / RESTORE, CLOSE)
# ════════════════════════════════════════════════════════════════════════════
class WindowCaptionButton(QPushButton):
    """Minimalist dark-mode Windows caption buttons."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self._is_maximized = False
        self.setFixedSize(46, 48)
        self.setCursor(Qt.ArrowCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self._apply_style()

    def set_maximized(self, is_max: bool):
        self._is_maximized = is_max
        self.update()

    def _apply_style(self):
        if self.kind == "close":
            self.setStyleSheet(
                "QPushButton { background: transparent; border: none; }"
                "QPushButton:hover { background-color: #d9434f; }"
                "QPushButton:pressed { background-color: #b5323d; }"
            )
        else:
            self.setStyleSheet(
                "QPushButton { background: transparent; border: none; }"
                "QPushButton:hover { background-color: rgba(169, 141, 255, 0.14); }"
                "QPushButton:pressed { background-color: rgba(169, 141, 255, 0.24); }"
            )

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        w, h = self.width(), self.height()
        cx, cy = w // 2, h // 2

        pen = QPen(QColor(T.TEXT), 1.25)
        pen.setCapStyle(Qt.SquareCap)
        p.setPen(pen)

        if self.kind == "min":
            p.drawLine(cx - 5, cy, cx + 5, cy)
        elif self.kind == "max":
            if self._is_maximized:
                p.drawRect(cx - 3, cy - 5, 8, 8)
                p.drawLine(cx - 5, cy - 3, cx - 5, cy + 5)
                p.drawLine(cx - 5, cy + 5, cx + 3, cy + 5)
                p.drawLine(cx + 3, cy + 5, cx + 3, cy + 3)
            else:
                p.drawRect(cx - 5, cy - 5, 10, 10)
        elif self.kind == "close":
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(QPen(QColor(T.TEXT), 1.35))
            p.drawLine(cx - 5, cy - 5, cx + 5, cy + 5)
            p.drawLine(cx + 5, cy - 5, cx - 5, cy + 5)


# ════════════════════════════════════════════════════════════════════════════
#  TITLE BAR
# ════════════════════════════════════════════════════════════════════════════
class TitleBar(QWidget):
    home_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(48)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 0, 0, 0)
        lay.setSpacing(0)

        left_box = QHBoxLayout()
        left_box.setSpacing(10)

        self.brand_title = QPushButton("⬢  ORBIT")
        self.brand_title.setCursor(Qt.PointingHandCursor)
        self.brand_title.setToolTip("Go to Home")
        self.brand_title.setFont(F(11.5, NORMAL, 1.5))
        self.brand_title.setStyleSheet(
            f"QPushButton {{ color: {T.ACCENT_HI}; background: transparent; border: none;"
            f" padding: 4px 8px; border-radius: 8px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: rgba(143, 107, 255, 0.14); }}"
        )
        self.brand_title.clicked.connect(self.home_requested)
        left_box.addWidget(self.brand_title)

        self.mode_badge = label("LAKEHOUSE WORKSPACE", 7.2, T.DIM, NORMAL, 1.8)
        self.mode_badge.setStyleSheet(
            f"background:{T.INSET_TOP};color:{T.DIM};border:1px solid {T.LINE};"
            f"padding:2px 9px;border-radius:8px;"
        )
        left_box.addWidget(self.mode_badge)

        lay.addLayout(left_box)
        lay.addStretch()

        self.chip = label("AUTHENTICATION REQUIRED", 8, T.ACCENT_HI, NORMAL, 1.0)
        self.chip.setStyleSheet(
            f"background:{T.ACCENT_LIGHT};color:{T.ACCENT_HI};border:1px solid {T.LINE2};"
            f"padding:3px 12px;border-radius:10px;"
        )
        lay.addWidget(self.chip)
        lay.addSpacing(8)

        self.author_sign = label("✦ PRANIT UGALE", 7.6, T.MUTED, NORMAL, 1.2)
        self.author_sign.setToolTip("Created by Pranit Ugale")
        self.author_sign.setStyleSheet(
            f"background:{T.INSET_TOP};color:{T.MUTED};border:1px solid {T.LINE2};"
            f"padding:3px 10px;border-radius:10px;"
        )
        lay.addWidget(self.author_sign)
        lay.addSpacing(14)

        self.btn_min = WindowCaptionButton("min", self)
        self.btn_max = WindowCaptionButton("max", self)
        self.btn_close = WindowCaptionButton("close", self)

        lay.addWidget(self.btn_min)
        lay.addWidget(self.btn_max)
        lay.addWidget(self.btn_close)

    def minimumSizeHint(self):
        return QSize(540, 48)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w = self.width()
        self.mode_badge.setVisible(w >= 980)
        self.chip.setVisible(w >= 760)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.btn_max.click()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T.SURFACE2))
        p.setPen(QPen(QColor(T.LINE), 1))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)


# ════════════════════════════════════════════════════════════════════════════
#  DATABRICKS-STYLE SIDEBAR (SECTIONS & SUBSECTIONS)
# ════════════════════════════════════════════════════════════════════════════
class SidebarNavButton(QPushButton):
    """Minimalist dark neumorphic sidebar item with active purple pill indicator."""

    def __init__(self, text: str, route_key: str, icon: str = "", is_sub: bool = False, parent=None):
        super().__init__(parent)
        self.route_key = route_key
        self.label_text = text
        self.icon_text = icon
        self.is_sub = is_sub
        self._active = False
        self._compact = False
        self._hover_t = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_t)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(text)
        self.setFixedHeight(32 if is_sub else 38)
        self.setFont(F(8.8 if is_sub else 9.6, NORMAL if not is_sub else LIGHT))

    def _on_hover_t(self, v):
        self._hover_t = float(v)
        self.update()

    def enterEvent(self, e):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()
        super().leaveEvent(e)

    def set_active(self, active: bool):
        self._active = active
        self.setFont(F(8.8 if self.is_sub else 9.6, NORMAL if active or not self.is_sub else LIGHT))
        self.update()

    def set_compact(self, compact: bool):
        self._compact = compact
        self.setFixedHeight(38 if compact else (32 if self.is_sub else 38))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        if self._compact:
            r = QRectF(4, 2, self.width() - 8, self.height() - 4)
            if self._active:
                inset(p, r, 10, focus=False)
                p.setPen(Qt.NoPen)
                p.setBrush(qc(T.ACCENT, 0.24))
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 9, 9)
                icon_col = QColor("#ffffff")
            else:
                if self._hover_t > 0.01:
                    p.setPen(Qt.NoPen)
                    p.setBrush(qc(T.SURFACE_TOP, 0.45 * self._hover_t))
                    p.drawRoundedRect(r, 10, 10)
                base_col = T.ACCENT_HI if not self.is_sub else T.MUTED
                icon_col = mix(base_col, T.ACCENT_HI, self._hover_t)

            p.setPen(icon_col)
            p.setFont(F(12.0, NORMAL))
            p.drawText(r, Qt.AlignCenter, self.icon_text or self.label_text[:1])
            return

        if self.is_sub:
            p.setPen(QPen(qc(T.ACCENT_HI if self._active else T.LINE2, 0.7 if self._active else 0.9), 1.4))
            p.drawLine(QPointF(15, 0), QPointF(15, self.height()))

        r = QRectF(22 if self.is_sub else 4, 2, self.width() - (26 if self.is_sub else 8), self.height() - 4)

        if self._active:
            inset(p, r, 9, focus=False)
            p.setPen(Qt.NoPen)
            p.setBrush(qc(T.ACCENT, 0.22))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 8, 8)
            p.setBrush(QColor(T.ACCENT_HI))
            p.drawRoundedRect(QRectF(r.left() + 4, r.top() + 6, 3, r.height() - 12), 1.5, 1.5)
            text_col = QColor("#ffffff" if self.is_sub else T.ACCENT_HI)
            icon_col = QColor(T.ACCENT_HI)
        else:
            if self._hover_t > 0.01:
                p.setPen(Qt.NoPen)
                p.setBrush(qc(T.SURFACE_TOP, 0.45 * self._hover_t))
                p.drawRoundedRect(r, 9, 9)
            text_col = mix(T.MUTED if self.is_sub else T.TEXT, T.TEXT, self._hover_t)
            icon_col = mix(T.DIM if self.is_sub else T.ACCENT_HI, T.ACCENT_HI, self._hover_t)

        left_pad = r.left() + 12
        if self.icon_text:
            p.setPen(icon_col)
            p.setFont(F(9.0 if self.is_sub else 10.5, NORMAL))
            p.drawText(QRectF(left_pad, r.top(), 16, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.icon_text)
            left_pad += 20

        p.setPen(text_col)
        p.setFont(self.font())
        p.drawText(
            QRectF(left_pad, r.top(), r.right() - left_pad - 8, r.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            self.label_text,
        )


class SidebarSectionHeader(QPushButton):
    """Collapsible Databricks-style section header with distinct icon badge and highlight."""

    def __init__(self, title: str, icon: str, expanded: bool = True, parent=None):
        super().__init__(parent)
        self.title = title
        self.icon = icon
        self.expanded = expanded
        self._has_active_child = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        self.setFont(F(8.0, QFont.Weight.Bold, 1.1))

    def set_expanded(self, expanded: bool):
        self.expanded = expanded
        self.update()

    def set_has_active_child(self, active: bool):
        self._has_active_child = active
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(4, 2, self.width() - 8, self.height() - 4)

        p.setPen(QPen(qc(T.ACCENT if self._has_active_child else T.LINE, 0.55 if self._has_active_child else 0.8), 1))
        if self.underMouse():
            p.setBrush(qc(T.SURFACE_TOP, 0.42))
        elif self._has_active_child:
            p.setBrush(qc(T.ACCENT_LIGHT, 0.75))
        else:
            p.setBrush(qc(T.SURFACE2, 0.85))
        p.drawRoundedRect(r, 9, 9)

        chip = QRectF(r.left() + 6, r.center().y() - 9, 18, 18)
        p.setPen(Qt.NoPen)
        p.setBrush(qc(T.ACCENT if self._has_active_child else T.SURFACE_TOP, 0.85))
        p.drawRoundedRect(chip, 5, 5)

        p.setPen(QColor("#ffffff" if self._has_active_child else T.ACCENT_HI))
        p.setFont(F(8.5, NORMAL))
        p.drawText(chip, Qt.AlignCenter, self.icon)

        p.setPen(QColor(T.TEXT if (self._has_active_child or self.underMouse()) else T.MUTED))
        p.setFont(self.font())
        p.drawText(
            QRectF(chip.right() + 8, r.top(), r.right() - chip.right() - 28, r.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            self.title.upper(),
        )

        chev = "▾" if self.expanded else "▸"
        p.setPen(QColor(T.ACCENT_HI if self._has_active_child else T.DIM))
        p.setFont(F(9, NORMAL))
        p.drawText(QRectF(r.right() - 22, r.top(), 16, r.height()), Qt.AlignCenter, chev)


class DatabricksSidebar(QWidget):
    """Databricks-style sectioned sidebar in dark + purple soft neumorphic style."""

    selected = Signal(str)

    SECTIONS = [
        (
            "MyWarehouse",
            "▤",
            [("DataBase", "database", "⛁"), ("Ingestion", "ingestion", "⇣"), ("Profiling", "profiling", "◎")],
        ),
        (
            "Data Engineering",
            "⇄",
            [("ETL", "etl", "⇄"), ("Transformation", "transformation", "✦")],
        ),
        (
            "Analytics",
            "✧",
            [("AI Analytics", "ai_analytics", "✧")],
        ),
    ]

    EXPANDED_W = 240
    COLLAPSED_W = 78

    def __init__(self, parent=None):
        super().__init__(parent)
        self.is_collapsed = False
        self.setFixedWidth(self.EXPANDED_W)
        self._buttons: dict[str, SidebarNavButton] = {}
        self._section_headers: list[tuple[SidebarSectionHeader, set[str]]] = []
        self._section_containers: list[tuple[SidebarSectionHeader, QWidget, QFrame | None]] = []
        self._active_route = "home"
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 14, 8, 14)
        outer.setSpacing(0)

        panel = QWidget(self)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 16, 12, 14)
        lay.setSpacing(6)
        self._panel_lay = lay

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(6, 2, 4, 10)
        self.brand_lbl = label("⬢  ORBIT", 12, T.ACCENT_HI, QFont.Weight.DemiBold, 1.2)
        brand_row.addWidget(self.brand_lbl)
        brand_row.addStretch()

        self.btn_toggle = QPushButton("«")
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.setFixedSize(28, 28)
        self.btn_toggle.setToolTip("Hide sidebar (symbol view)")
        self.btn_toggle.setFont(F(11, NORMAL))
        self.btn_toggle.setStyleSheet(
            f"QPushButton {{ color: {T.MUTED}; background: {T.SURFACE2}; border: 1px solid {T.LINE};"
            f" border-radius: 8px; }}"
            f"QPushButton:hover {{ color: {T.ACCENT_HI}; border-color: {T.ACCENT}; }}"
        )
        self.btn_toggle.clicked.connect(self.toggle_collapsed)
        brand_row.addWidget(self.btn_toggle)
        lay.addLayout(brand_row)

        # 1. Home (no subsections)
        home_btn = SidebarNavButton("Home", "home", icon="⌂", is_sub=False, parent=panel)
        home_btn.clicked.connect(lambda: self._on_route_clicked("home"))
        self._buttons["home"] = home_btn
        lay.addWidget(home_btn)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"background:{T.LINE};max-height:1px;border:none;margin:6px 6px;")
        lay.addWidget(sep)

        # 2..4 Sections & Subsections
        for idx, (sec_title, sec_icon, items) in enumerate(self.SECTIONS):
            header = SidebarSectionHeader(sec_title, sec_icon, expanded=True, parent=panel)
            sub_container = QWidget(panel)
            sub_lay = QVBoxLayout(sub_container)
            sub_lay.setContentsMargins(0, 2, 0, 8)
            sub_lay.setSpacing(2)

            routes_in_sec: set[str] = set()
            for item_label, route_key, sub_icon in items:
                btn = SidebarNavButton(item_label, route_key, icon=sub_icon, is_sub=True, parent=sub_container)
                btn.clicked.connect(lambda _=False, rk=route_key: self._on_route_clicked(rk))
                self._buttons[route_key] = btn
                routes_in_sec.add(route_key)
                sub_lay.addWidget(btn)

            self._section_headers.append((header, routes_in_sec))

            sec_sep: QFrame | None = None
            if idx < len(self.SECTIONS) - 1:
                sec_sep = QFrame(panel)
                sec_sep.setFrameShape(QFrame.HLine)
                sec_sep.setStyleSheet(f"background:{T.LINE};max-height:1px;border:none;margin:4px 8px;")
                sec_sep.setVisible(False)
            self._section_containers.append((header, sub_container, sec_sep))

            def _toggle(_checked=False, h=header, c=sub_container):
                new_state = not h.expanded
                h.set_expanded(new_state)
                c.setVisible(new_state)

            header.clicked.connect(_toggle)
            lay.addWidget(header)
            lay.addWidget(sub_container)
            if sec_sep is not None:
                lay.addWidget(sec_sep)

        lay.addStretch()

        self.status_lbl = label("● SYSTEM ONLINE", 7.8, T.POS, NORMAL, 0.8)
        self.status_lbl.setContentsMargins(10, 8, 10, 2)
        lay.addWidget(self.status_lbl)

        outer.addWidget(panel)
        self._panel = panel
        self.set_active("home")

    def toggle_collapsed(self):
        self.set_collapsed(not self.is_collapsed)

    def set_collapsed(self, collapsed: bool):
        self.is_collapsed = collapsed
        self.setFixedWidth(self.COLLAPSED_W if collapsed else self.EXPANDED_W)
        self._panel_lay.setContentsMargins(8 if collapsed else 12, 16, 8 if collapsed else 12, 14)

        self.brand_lbl.setVisible(not collapsed)
        self.btn_toggle.setText("»" if collapsed else "«")
        self.btn_toggle.setToolTip("Expand sidebar" if collapsed else "Hide sidebar (symbol view)")

        for btn in self._buttons.values():
            btn.set_compact(collapsed)

        for header, container, sec_sep in self._section_containers:
            header.setVisible(not collapsed)
            if sec_sep is not None:
                sec_sep.setVisible(collapsed)
            container.setVisible(True if collapsed else header.expanded)

        if collapsed:
            self.status_lbl.setText("●")
            self.status_lbl.setAlignment(Qt.AlignCenter)
            self.status_lbl.setContentsMargins(0, 8, 0, 2)
        else:
            self.status_lbl.setText("● SYSTEM ONLINE")
            self.status_lbl.setAlignment(Qt.AlignLeft)
            self.status_lbl.setContentsMargins(10, 8, 10, 2)
        self.update()

    def _on_route_clicked(self, route_key: str):
        self.set_active(route_key)
        self.selected.emit(route_key)

    def set_active(self, route_key: str):
        self._active_route = route_key
        for key, btn in self._buttons.items():
            btn.set_active(key == route_key)
        for header, routes in self._section_headers:
            header.set_has_active_child(route_key in routes)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(12, 14, self.width() - 20, self.height() - 28)
        raised(p, r, 22, d=5)


# ════════════════════════════════════════════════════════════════════════════
#  MAIN WINDOW APPLICATION SHELL
# ════════════════════════════════════════════════════════════════════════════
class MainWindow(QWidget):
    ROUTE_TITLES = {
        "home": "HOME",
        "database": "MYWAREHOUSE · DATABASE",
        "ingestion": "MYWAREHOUSE · INGESTION",
        "profiling": "MYWAREHOUSE · PROFILING",
        "ai_analytics": "ANALYTICS · AI ANALYTICS",
        "etl": "DATA ENGINEERING · ETL",
        "transformation": "DATA ENGINEERING · TRANSFORMATION",
    }

    def __init__(self):
        super().__init__()
        self.setWindowTitle("ORBIT — Orchestrated Refinery, Batch Ingestion & Trends")
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setMinimumSize(640, 480)
        self._fit_to_screen()
        self.logged_in = False
        self.current_dataset = None
        self._page_fade_anim: QVariantAnimation | None = None
        self._page_fade_target: QWidget | None = None
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        self.bar = TitleBar(self)
        root_lay.addWidget(self.bar)

        self.root_stack = QStackedWidget()
        root_lay.addWidget(self.root_stack, 1)

        # 1. Login View
        self.login_page = LoginPage()
        self.login_page.login_success.connect(self._on_login_success)
        self.root_stack.addWidget(self.login_page)

        # 2. Workspace View
        self.workspace_widget = QWidget()
        body_lay = QHBoxLayout(self.workspace_widget)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)

        self.sidebar = DatabricksSidebar(self)
        body_lay.addWidget(self.sidebar)

        self.page_stack = QStackedWidget()
        body_lay.addWidget(self.page_stack, 1)

        # Pages mapped by route_key
        self.welcome_page = WelcomePage()
        self.welcome_page.navigate_requested.connect(self.go_to_route)

        self.database_page = DataBasePage()
        self.database_page.action_triggered.connect(self.go_to_route)

        self.ingestion_page = DataIngestionPage()
        self.ingestion_page.ingest_requested.connect(self._on_ingest_requested)

        self.profiling_page = ProfilingPage()
        self.ai_analytics_page = AIAnalyticsPage()
        self.etl_page = ETLPage()
        self.etl_page.pipeline_deployed.connect(self._on_pipeline_deployed)
        self.transformation_page = TransformationPage()
        self.transformation_page.transformation_completed.connect(self._on_transformation_completed)

        self._route_widgets: dict[str, QWidget] = {
            "home": scrollable(self.welcome_page),
            "database": scrollable(self.database_page),
            "ingestion": scrollable(self.ingestion_page),
            "profiling": scrollable(self.profiling_page),
            "ai_analytics": scrollable(self.ai_analytics_page),
            "etl": scrollable(self.etl_page),
            "transformation": scrollable(self.transformation_page),
        }
        for widget in self._route_widgets.values():
            self.page_stack.addWidget(widget)

        self.root_stack.addWidget(self.workspace_widget)

        self.root_stack.setCurrentIndex(0)
        self.bar.chip.setText("AUTHENTICATION REQUIRED")

        self.bar.home_requested.connect(self.go_home)
        self.sidebar.selected.connect(self.go_to_route)

        self.bar.btn_min.clicked.connect(self.showMinimized)
        self.bar.btn_max.clicked.connect(self._toggle_maximize)
        self.bar.btn_close.clicked.connect(self.close)

        QShortcut(QKeySequence("F11"), self).activated.connect(self._toggle_fullscreen)
        self.grip = QSizeGrip(self)

    def _fit_to_screen(self):
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            min_w = min(760, avail.width())
            min_h = min(520, avail.height())
            self.setMinimumSize(min_w, min_h)
            w = max(min_w, min(1320, int(avail.width() * 0.94)))
            h = max(min_h, min(840, int(avail.height() * 0.92)))
            w = min(w, avail.width())
            h = min(h, avail.height())
            self.resize(w, h)
            self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)
        else:
            self.resize(1220, 760)

    def _stop_page_fade(self):
        if self._page_fade_anim is not None:
            self._page_fade_anim.stop()
            self._page_fade_anim.deleteLater()
            self._page_fade_anim = None
        if self._page_fade_target is not None:
            self._page_fade_target.setGraphicsEffect(None)
            self._page_fade_target = None

    def _fade_in_widget(self, widget: QWidget, duration: int = 150):
        self._stop_page_fade()
        eff = QGraphicsOpacityEffect(widget)
        eff.setOpacity(0.35)
        widget.setGraphicsEffect(eff)
        self._page_fade_target = widget

        anim = QVariantAnimation(self)
        anim.setDuration(duration)
        anim.setStartValue(0.35)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(lambda v, e=eff: e.setOpacity(float(v)))

        def _done():
            if self._page_fade_target is widget:
                widget.setGraphicsEffect(None)
                self._page_fade_target = None
            if self._page_fade_anim is anim:
                self._page_fade_anim = None
            anim.deleteLater()

        anim.finished.connect(_done)
        self._page_fade_anim = anim
        anim.start()

    def _on_login_success(self, username: str):
        self.logged_in = True
        self.bar.chip.setText(f"@{username.upper()} · ACTIVE")
        self.root_stack.setCurrentIndex(1)
        self.go_home()
        self._fade_in_widget(self.workspace_widget, duration=180)
        QTimer.singleShot(250, lambda: self.etl_page.refresh_runs(quiet=True))

    def _on_ingest_requested(self, payload: dict):
        src = payload.get("source_type", "DATA").upper()
        pq_path = payload.get("parquet_path")
        if pq_path:
            self.database_page.refresh_files()
            self.profiling_page.refresh_databases()
            self.transformation_page.refresh_databases()
            self.ai_analytics_page.refresh_databases()
            self.bar.chip.setText(f"EXTRACTED: {src} → {Path(pq_path).name}")
        else:
            self.bar.chip.setText(f"READY: {src} PAYLOAD DISPATCHED")

    def _on_pipeline_deployed(self, payload: dict):
        dag_id = payload.get("dag_id", "pipeline")
        self.database_page.refresh_databases()
        self.profiling_page.refresh_databases()
        self.transformation_page.refresh_databases()
        self.ai_analytics_page.refresh_databases()
        self.bar.chip.setText(f"AIRFLOW DEPLOYED: {dag_id}")

    def _on_transformation_completed(self, payload: dict):
        out_path = payload.get("output_path", "")
        db_name = payload.get("database", "transformed_data")
        self.database_page.refresh_databases(select_db=db_name)
        self.profiling_page.refresh_databases()
        self.ai_analytics_page.refresh_databases()
        self.bar.chip.setText(f"TRANSFORMED → {db_name}/{Path(out_path).name}")

    def logout(self):
        self.logged_in = False
        self.bar.chip.setText("AUTHENTICATION REQUIRED")
        self.login_page.reset_fields()
        self.root_stack.setCurrentIndex(0)

    def go_home(self):
        self.go_to_route("home")

    def go_to_route(self, route_key: str):
        if not self.logged_in or route_key not in self._route_widgets:
            return
        if route_key == "database":
            self.database_page.refresh_databases()
        elif route_key == "profiling":
            self.profiling_page.refresh_databases()
        elif route_key == "etl":
            self.etl_page.refresh_runs()
        elif route_key == "transformation":
            self.transformation_page.refresh_databases()
        elif route_key == "ai_analytics":
            self.ai_analytics_page.refresh_databases()
        target = self._route_widgets[route_key]
        changed = self.page_stack.currentWidget() is not target
        self.sidebar.set_active(route_key)
        self.page_stack.setCurrentWidget(target)
        self.bar.chip.setText(self.ROUTE_TITLES.get(route_key, route_key.upper()))
        if changed and self.workspace_widget.isVisible():
            self._fade_in_widget(target, duration=140)

    def changeEvent(self, e):
        if e.type() == QEvent.WindowStateChange:
            self.bar.btn_max.set_maximized(self.isMaximized())
        super().changeEvent(e)

    def _toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
            self.bar.btn_max.set_maximized(False)
        else:
            self.showMaximized()
            self.bar.btn_max.set_maximized(True)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, e):
        self.grip.move(self.width() - 20, self.height() - 20)
        self.grip.raise_()
        super().resizeEvent(e)

    def closeEvent(self, e):
        self._stop_page_fade()
        for page_obj, method_name in (
            (self.ingestion_page, "_cancel_background_workers"),
            (self.database_page, "_cancel_workers"),
            (self.profiling_page, "_cancel_workers"),
            (self.etl_page, "_cancel_workers"),
            (self.transformation_page, "_cancel_workers"),
            (self.ai_analytics_page, "_cancel_workers"),
        ):
            fn = getattr(page_obj, method_name, None)
            if callable(fn):
                fn()
        super().closeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T.BG))
        p.setPen(QPen(QColor(T.LINE), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))


def _install_crash_logger():
    import faulthandler
    import traceback

    log_path = ROOT_DIR / "user" / "inputs" / "metadata" / "orbit_ui.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(log_path, "a", encoding="utf-8")
    faulthandler.enable(file=log_f, all_threads=True)

    orig_hook = sys.excepthook

    def _hook(exc_type, exc_val, exc_tb):
        traceback.print_exception(exc_type, exc_val, exc_tb, file=log_f)
        log_f.flush()
        orig_hook(exc_type, exc_val, exc_tb)

    sys.excepthook = _hook


def main():
    _install_crash_logger()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = app.palette()
    pal.setColor(QPalette.WindowText, QColor(T.TEXT))
    pal.setColor(QPalette.Text, QColor(T.TEXT))
    pal.setColor(QPalette.ButtonText, QColor(T.TEXT))
    pal.setColor(QPalette.Base, QColor(T.INSET_TOP))
    pal.setColor(QPalette.Window, QColor(T.BG))
    app.setPalette(pal)
    app.setFont(F(10))
    app.setStyleSheet(QSS)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

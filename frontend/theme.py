"""EDETH Design System & Theme
================================
Dark + purple soft neumorphic theme derived from theme_test.py.
"""
from __future__ import annotations

from collections import OrderedDict
import math

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                           QPen, QPixmap)
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)


# ════════════════════════════════════════════════════════════════════════════
#  THEME CONSTANTS (DARK + PURPLE NEUMORPHIC PALETTE)
# ════════════════════════════════════════════════════════════════════════════
class T:
    BG = "#23262e"           # base dark slate
    GRID_LINE = "#2a2e38"    # subtle dark structural line
    SURFACE = "#2b2f3a"      # raised plate top
    SURFACE_BOT = "#22252d"  # raised plate bottom
    SURFACE_TOP = "#383d49"  # raised gradient start
    SURFACE2 = "#1e2128"     # recessed / secondary surface
    INSET_TOP = "#191b21"    # inset gradient top
    INSET_BOT = "#20232a"    # inset gradient bottom
    LINE = "#2e3340"         # soft divider
    LINE2 = "#383d49"        # subtle bevel rim
    TEXT = "#e6e8ee"         # crisp off-white primary text
    MUTED = "#a3a9b8"        # secondary text
    DIM = "#7b8190"          # muted / placeholder text
    ACCENT = "#8f6bff"       # primary purple accent
    ACCENT_HI = "#a98dff"    # bright purple highlight
    ACCENT_LIGHT = "#2e2847" # soft dark purple tint
    ACCENT2 = "#a98dff"      # secondary purple accent
    YELLOW = "#343947"       # secondary raised action fill
    PINK_SHADOW = "#16181e"  # soft dark drop shadow
    BADGE_PINK = "#2c2840"   # dark violet badge fill
    POS = "#2fd18c"          # success / positive emerald
    NEG = "#f06565"          # danger / negative coral
    WARN = "#f0b44c"         # warning amber
    PALETTE = [ACCENT, ACCENT_HI, POS, "#5ec2f2", "#f0b44c", NEG]


FAMILIES = ["Segoe UI", "Inter", "Lato", "Helvetica Neue", "Arial"]
DISPLAY = ["Segoe UI", "Inter", "Lato", "Arial"]
LIGHT, NORMAL = QFont.Weight.Normal, QFont.Weight.DemiBold


# ════════════════════════════════════════════════════════════════════════════
#  HELPERS & TYPOGRAPHY
# ════════════════════════════════════════════════════════════════════════════
def F(size: float = 10, weight=LIGHT, spacing: float = 0.0) -> QFont:
    f = QFont()
    f.setFamilies(DISPLAY if weight in (QFont.Weight.Black, QFont.Weight.ExtraBold) else FAMILIES)
    f.setPointSizeF(size)
    f.setWeight(weight)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def qc(hexs: str, a: float = 1.0) -> QColor:
    c = QColor(hexs)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def ease(t: float) -> float:
    return 1.0 - (1.0 - clamp(t, 0.0, 1.0)) ** 3


def mix(c1: str, c2: str, t: float) -> QColor:
    a, b = QColor(c1), QColor(c2)
    return QColor(
        int(lerp(a.red(), b.red(), t)),
        int(lerp(a.green(), b.green(), t)),
        int(lerp(a.blue(), b.blue(), t)),
        int(lerp(a.alpha(), b.alpha(), t)),
    )


def label(text: str = "", size: float = 10, color: str = T.TEXT, weight=LIGHT,
          spacing: float = 0.0, wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    lb.setFont(F(size, weight, spacing))
    lb.setStyleSheet(f"color:{color};background:transparent;")
    lb.setWordWrap(wrap)
    return lb


def badge(text: str, bg: str = T.ACCENT_LIGHT, fg: str = T.ACCENT_HI, size: float = 8) -> QLabel:
    lb = label(text, size, fg, NORMAL, 1.4)
    lb.setStyleSheet(
        f"color:{fg};background:{bg};border:1px solid {T.LINE2};"
        f"border-radius:10px;padding:3px 10px;"
    )
    return lb


# ════════════════════════════════════════════════════════════════════════════
#  NEUMORPHIC PAINT PRIMITIVES (FROM theme_test.py)
# ════════════════════════════════════════════════════════════════════════════
def _diag_grad(r: QRectF) -> QLinearGradient:
    return QLinearGradient(r.topLeft(), r.bottomRight())


def rim(p: QPainter, r: QRectF, rad: float, top_alpha: int, bot_alpha: int):
    g = _diag_grad(r)
    g.setColorAt(0.0, QColor(255, 255, 255, top_alpha))
    g.setColorAt(0.5, QColor(255, 255, 255, 0))
    g.setColorAt(1.0, QColor(0, 0, 0, bot_alpha))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QBrush(g), 1.2))
    p.drawRoundedRect(r.adjusted(0.6, 0.6, -0.6, -0.6), rad, rad)


_PLATE_CACHE: OrderedDict[tuple, QPixmap] = OrderedDict()
_PLATE_CACHE_MAX = 96
_PLATE_MAX_PIXELS = 2_200_000


def _cache_get(key: tuple) -> QPixmap | None:
    pm = _PLATE_CACHE.get(key)
    if pm is not None:
        _PLATE_CACHE.move_to_end(key)
    return pm


def _cache_put(key: tuple, pm: QPixmap) -> None:
    _PLATE_CACHE[key] = pm
    _PLATE_CACHE.move_to_end(key)
    while len(_PLATE_CACHE) > _PLATE_CACHE_MAX:
        _PLATE_CACHE.popitem(last=False)


def _device_dpr(p: QPainter) -> float:
    dev = p.device()
    if dev is None:
        return 1.0
    try:
        return max(1.0, float(dev.devicePixelRatioF()))
    except Exception:
        return 1.0


def _draw_raised_direct(p: QPainter, r: QRectF, rad: float, d: int, accent: bool):
    p.setPen(Qt.NoPen)
    depth = max(d - 1, 2)
    for i in range(2 * depth, 0, -1):
        g_off = i * 0.45
        p.setBrush(QColor(0, 0, 0, 6))
        p.drawRoundedRect(
            r.translated(depth, depth).adjusted(-g_off, -g_off, g_off, g_off),
            rad + g_off,
            rad + g_off,
        )
    g = _diag_grad(r)
    g.setColorAt(0.0, QColor(T.ACCENT_HI if accent else T.SURFACE_TOP))
    g.setColorAt(1.0, QColor(T.ACCENT if accent else T.SURFACE_BOT))
    p.setBrush(g)
    p.drawRoundedRect(r, rad, rad)
    rim(p, r, rad, 75 if not accent else 95, 90)


def raised(p: QPainter, r: QRectF, rad: float = 18, d: int = 5, accent: bool = False):
    """Soft raised neumorphic plate: dark drop shadow + subtle top-left rim glow (cached)."""
    w_f = max(1.0, round(r.width() * 2.0) / 2.0)
    h_f = max(1.0, round(r.height() * 2.0) / 2.0)
    if w_f * h_f > _PLATE_MAX_PIXELS:
        _draw_raised_direct(p, r, rad, d, accent)
        return

    dpr = _device_dpr(p)
    margin = 14
    key = ("raised", w_f, h_f, round(rad, 1), int(d), bool(accent), round(dpr, 2))
    pm = _cache_get(key)
    if pm is None:
        lw = math.ceil(w_f) + 2 * margin
        lh = math.ceil(h_f) + 2 * margin
        pm = QPixmap(math.ceil(lw * dpr), math.ceil(lh * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        cp = QPainter(pm)
        cp.setRenderHint(QPainter.Antialiasing)
        _draw_raised_direct(cp, QRectF(margin, margin, w_f, h_f), rad, d, accent)
        cp.end()
        _cache_put(key, pm)

    p.drawPixmap(QPointF(r.left() - margin, r.top() - margin), pm)


def _draw_inset_direct(p: QPainter, r: QRectF, rad: float, focus: bool):
    g = _diag_grad(r)
    g.setColorAt(0.0, QColor(T.INSET_TOP))
    g.setColorAt(1.0, QColor(T.INSET_BOT))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(r, rad, rad)
    p.setBrush(Qt.NoBrush)
    for k in range(5):
        alpha = int(90 * (1 - k / 5) ** 2)
        gr = _diag_grad(r)
        gr.setColorAt(0.0, QColor(0, 0, 0, alpha))
        gr.setColorAt(0.45, QColor(0, 0, 0, 0))
        gr.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(QBrush(gr), 1.4))
        p.drawRoundedRect(
            r.adjusted(k + 1, k + 1, -k - 1, -k - 1),
            max(rad - k, 1.0),
            max(rad - k, 1.0),
        )
    if focus:
        p.setPen(QPen(QColor(T.ACCENT), 1.6))
        p.drawRoundedRect(r.adjusted(0.8, 0.8, -0.8, -0.8), rad, rad)


def inset(p: QPainter, r: QRectF, rad: float = 14, focus: bool = False):
    """Recessed neumorphic plate: dark top-left lip, faint bottom-right rim (cached)."""
    w_f = max(1.0, round(r.width() * 2.0) / 2.0)
    h_f = max(1.0, round(r.height() * 2.0) / 2.0)
    if w_f * h_f > _PLATE_MAX_PIXELS:
        _draw_inset_direct(p, r, rad, focus)
        return

    dpr = _device_dpr(p)
    margin = 2
    key = ("inset", w_f, h_f, round(rad, 1), bool(focus), round(dpr, 2))
    pm = _cache_get(key)
    if pm is None:
        lw = math.ceil(w_f) + 2 * margin
        lh = math.ceil(h_f) + 2 * margin
        pm = QPixmap(math.ceil(lw * dpr), math.ceil(lh * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        cp = QPainter(pm)
        cp.setRenderHint(QPainter.Antialiasing)
        _draw_inset_direct(cp, QRectF(margin, margin, w_f, h_f), rad, focus)
        cp.end()
        _cache_put(key, pm)

    p.drawPixmap(QPointF(r.left() - margin, r.top() - margin), pm)


# ════════════════════════════════════════════════════════════════════════════
#  GLOBAL STYLESHEET
# ════════════════════════════════════════════════════════════════════════════
QSS = f"""
* {{ outline: 0; }}
QToolTip {{
    background:{T.SURFACE2};
    color:{T.TEXT};
    border:1px solid {T.LINE2};
    border-radius:8px;
    padding:6px 10px;
}}
QScrollBar:vertical {{ background:transparent; width:8px; margin:4px 2px; }}
QScrollBar::handle:vertical {{ background:{T.LINE2}; border-radius:4px; min-height:40px; }}
QScrollBar::handle:vertical:hover {{ background:{T.ACCENT}; }}
QScrollBar:horizontal {{ background:transparent; height:8px; margin:2px 4px; }}
QScrollBar::handle:horizontal {{ background:{T.LINE2}; border-radius:4px; min-width:40px; }}
QScrollBar::handle:horizontal:hover {{ background:{T.ACCENT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}
QLineEdit {{
    background:{T.INSET_TOP};
    border:1px solid {T.LINE2};
    border-radius:12px;
    color:{T.TEXT};
    padding:8px 14px;
    selection-background-color:{T.ACCENT};
    selection-color:#FFFFFF;
}}
QLineEdit:focus {{ border:1px solid {T.ACCENT}; background:{T.INSET_BOT}; }}
QComboBox {{
    background:{T.INSET_TOP};
    border:1px solid {T.LINE2};
    border-radius:10px;
    color:{T.TEXT};
    padding:6px 12px;
    font-weight:600;
}}
QComboBox:hover {{ border-color:{T.ACCENT}; }}
QComboBox::drop-down {{ border:none; width:24px; }}
QComboBox QAbstractItemView {{
    background:{T.SURFACE2};
    color:{T.TEXT};
    border:1px solid {T.LINE2};
    selection-background-color:{T.ACCENT_LIGHT};
    selection-color:{T.ACCENT_HI};
}}
QSpinBox {{
    background:{T.INSET_TOP};
    border:1px solid {T.LINE2};
    border-radius:8px;
    color:{T.TEXT};
    font-weight:600;
    padding:3px 8px;
}}
QSpinBox:focus {{ border:1px solid {T.ACCENT}; }}
QPlainTextEdit, QTextEdit {{
    background:{T.INSET_TOP};
    border:1px solid {T.LINE2};
    border-radius:12px;
    color:{T.TEXT};
    padding:8px 12px;
    selection-background-color:{T.ACCENT};
    selection-color:#FFFFFF;
}}
QPlainTextEdit:focus, QTextEdit:focus {{ border:1px solid {T.ACCENT}; }}
"""


# ════════════════════════════════════════════════════════════════════════════
#  BASE SURFACES & BUTTONS
# ════════════════════════════════════════════════════════════════════════════
class Card(QWidget):
    """Soft neumorphic raised card matching theme_test.py."""

    def __init__(self, shadow_color: str = T.PINK_SHADOW, bg_color: str = T.SURFACE,
                 radius: int = 20):
        super().__init__()
        self.shadow_color = shadow_color
        self.bg_color = bg_color
        self.radius = radius
        self._h = 0.0
        self._a = QVariantAnimation(self)
        self._a.setDuration(220)
        self._a.setEasingCurve(QEasingCurve.OutCubic)
        self._a.valueChanged.connect(self._set_h)

    def _set_h(self, v):
        self._h = float(v)
        self.update()

    def _go(self, t):
        self._a.stop()
        self._a.setStartValue(self._h)
        self._a.setEndValue(t)
        self._a.start()

    def enterEvent(self, e):
        self._go(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._go(0.0)
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pad = 6
        r = QRectF(pad, pad, max(1, self.width() - 2 * pad), max(1, self.height() - 2 * pad))
        raised(p, r, float(self.radius), d=5 if self._h < 0.5 else 6, accent=False)
        if self._h > 0.01:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(qc(T.ACCENT_HI, 0.25 * self._h), 1.2))
            p.drawRoundedRect(r.adjusted(0.6, 0.6, -0.6, -0.6), self.radius, self.radius)


class RetroButton(QPushButton):
    """Soft neumorphic pill/rounded button with raised idle and inset press states."""

    def __init__(self, text: str, bg: str = T.SURFACE, hover_bg: str = T.SURFACE_TOP,
                 fg: str = T.TEXT, height: int = 40, font_size: float = 9.5,
                 primary: bool = False):
        super().__init__(text)
        self.bg = bg
        self.hover_bg = hover_bg
        self.fg = fg
        self.primary = primary or (bg == T.ACCENT)
        self._h = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._set_h)
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(F(font_size, NORMAL, 0.6))
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.apply_style()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        txt = self.text()
        text_w = max(fm.horizontalAdvance(txt), fm.boundingRect(txt).width())
        h_pad = 14 if len(txt.strip()) <= 2 else 36
        w = max(36 if len(txt.strip()) <= 2 else 64, int(math.ceil(text_w)) + h_pad)
        h = max(self.minimumHeight(), self.maximumHeight() if self.maximumHeight() < 16777215 else fm.height() + 14)
        return QSize(w, h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _set_h(self, v):
        self._h = float(v)
        self.update()

    def _go(self, target: float):
        self._anim.stop()
        self._anim.setStartValue(self._h)
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, e):
        self._go(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._go(0.0)
        super().leaveEvent(e)

    def apply_style(self):
        self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pad = 3
        r = QRectF(pad, pad, max(1, self.width() - 2 * pad), max(1, self.height() - 2 * pad))
        rad = min(14.0, r.height() / 2.0)

        if not self.isEnabled():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#262a32"))
            p.drawRoundedRect(r, rad, rad)
            rim(p, r, rad, 16, 16)
            col = QColor("#565c6b")
        elif self.isDown():
            inset(p, r, rad)
            col = QColor(T.ACCENT_HI if not self.primary else "#ffffff")
        else:
            raised(p, r, rad, 6 if self._h > 0.5 else 4, accent=self.primary)
            if self._h > 0.01:
                p.setBrush(Qt.NoBrush)
                glow_col = qc("#ffffff" if self.primary else T.ACCENT_HI, 0.28 * self._h)
                p.setPen(QPen(glow_col, 1.2))
                p.drawRoundedRect(r.adjusted(0.6, 0.6, -0.6, -0.6), rad, rad)
            col = QColor("#ffffff") if self.primary else mix(T.TEXT, T.ACCENT_HI, self._h)

        p.setFont(self.font())
        p.setPen(col)
        inset_x = 4 if self.width() <= 48 else 10
        p.drawText(r.adjusted(inset_x, 0, -inset_x, 0), Qt.AlignCenter, self.text())


class GhostButton(RetroButton):
    def __init__(self, text: str):
        super().__init__(text, bg=T.SURFACE, hover_bg=T.SURFACE_TOP, fg=T.TEXT, height=34, font_size=8.5)


class PrimaryButton(RetroButton):
    def __init__(self, text: str):
        super().__init__(text, bg=T.ACCENT, hover_bg=T.ACCENT_HI, fg="#FFFFFF", height=42, font_size=9.5, primary=True)


def panel(eyebrow: str | None, widget: QWidget, pad: int = 24,
          shadow_color: str = T.PINK_SHADOW) -> tuple[Card, QLabel | None]:
    c = Card(shadow_color=shadow_color)
    lay = QVBoxLayout(c)
    lay.setContentsMargins(pad, 20, pad, 18)
    lay.setSpacing(10)
    t = None
    if eyebrow:
        t = label(eyebrow, 8, T.DIM, NORMAL, 1.8)
        lay.addWidget(t)
    lay.addWidget(widget, 1)
    return c, t


def page_header(eyebrow: str, title: str, sub: str, right: QWidget | None = None) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(2, 0, 2, 4)
    col = QVBoxLayout()
    col.setSpacing(4)

    if eyebrow:
        e = label(eyebrow.upper(), 7.5, T.ACCENT_HI, NORMAL, 2.0)
        col.addWidget(e)

    title_lbl = label(title, 22, T.TEXT, QFont.Weight.DemiBold, 0.2)
    col.addWidget(title_lbl)

    if sub:
        sb = label(sub, 9.5, T.DIM, LIGHT, 0.1, wrap=True)
        sb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col.addWidget(sb)

    lay.addLayout(col, 1)
    if right is not None:
        lay.addWidget(right, 0, Qt.AlignVCenter)
    return w


class SmoothScrollArea(QScrollArea):
    """QScrollArea with 60fps eased wheel interpolation (trackpad pixelDelta passes 1:1)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._v_target = 0.0
        self._v_cur = 0.0
        self._h_target = 0.0
        self._h_cur = 0.0
        self._scrolling = False

        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(16)
        self._scroll_timer.timeout.connect(self._step_scroll)

    def _sync_from_bars(self):
        if not self._scrolling:
            vb = self.verticalScrollBar()
            hb = self.horizontalScrollBar()
            self._v_cur = self._v_target = float(vb.value())
            self._h_cur = self._h_target = float(hb.value())

    def wheelEvent(self, e):
        px = e.pixelDelta()
        if not px.isNull():
            self._scroll_timer.stop()
            self._scrolling = False
            super().wheelEvent(e)
            return

        ang = e.angleDelta()
        if ang.isNull():
            super().wheelEvent(e)
            return

        self._sync_from_bars()
        vb = self.verticalScrollBar()
        hb = self.horizontalScrollBar()

        horizontal = (e.modifiers() & Qt.ShiftModifier) or (abs(ang.x()) > abs(ang.y()))
        if horizontal and hb.maximum() > hb.minimum():
            delta = ang.x() if abs(ang.x()) >= abs(ang.y()) else ang.y()
            step = -delta * 0.85
            self._h_target = clamp(self._h_target + step, float(hb.minimum()), float(hb.maximum()))
        elif vb.maximum() > vb.minimum():
            step = -ang.y() * 0.85
            self._v_target = clamp(self._v_target + step, float(vb.minimum()), float(vb.maximum()))
        else:
            super().wheelEvent(e)
            return

        self._scrolling = True
        if not self._scroll_timer.isActive():
            self._scroll_timer.start()
        e.accept()

    def _step_scroll(self):
        vb = self.verticalScrollBar()
        hb = self.horizontalScrollBar()
        v_max, v_min = float(vb.maximum()), float(vb.minimum())
        h_max, h_min = float(hb.maximum()), float(hb.minimum())

        self._v_target = clamp(self._v_target, v_min, v_max)
        self._h_target = clamp(self._h_target, h_min, h_max)

        dv = self._v_target - self._v_cur
        dh = self._h_target - self._h_cur

        done_v = abs(dv) < 0.75
        done_h = abs(dh) < 0.75

        if done_v:
            self._v_cur = self._v_target
        else:
            self._v_cur += dv * 0.26

        if done_h:
            self._h_cur = self._h_target
        else:
            self._h_cur += dh * 0.26

        vb.setValue(int(round(self._v_cur)))
        hb.setValue(int(round(self._h_cur)))

        if done_v and done_h:
            self._scrolling = False
            self._scroll_timer.stop()

    def hideEvent(self, e):
        self._scrolling = False
        self._scroll_timer.stop()
        super().hideEvent(e)


def scrollable(w: QWidget) -> QScrollArea:
    a = SmoothScrollArea()
    a.setWidgetResizable(True)
    a.setFrameShape(QScrollArea.NoFrame)
    a.setWidget(w)
    a.viewport().setAutoFillBackground(False)
    w.setAutoFillBackground(False)
    a.setStyleSheet(
        "QScrollArea{background:transparent;border:none;}"
        "QScrollArea > QWidget > QWidget{background:transparent;}"
    )
    a.viewport().setStyleSheet("background:transparent;")
    return a

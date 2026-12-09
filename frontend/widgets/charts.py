"""Reusable PySide6 QPainter chart templates for EDETH dashboards."""
from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from engines.analytics.chart_templates import ChartSpec
from frontend.theme import F, LIGHT, NORMAL, T, Card, badge, clamp, label, mix, qc


class ChartCanvas(QWidget):
    """Unified QPainter chart renderer supporting line, bar, donut, scatter, histogram, heatmap."""

    def __init__(self, spec: ChartSpec | None = None, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.setMinimumHeight(245)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set_spec(self, spec: ChartSpec):
        self.spec = spec
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())

        if self.spec is None:
            self._paint_empty(p, w, h, "No chart specification")
            return

        ctype = (self.spec.chart_type or "").lower()
        data = self.spec.data or {}
        if ctype == "line":
            self._paint_line(p, w, h, data)
        elif ctype in ("bar", "histogram"):
            self._paint_bars(p, w, h, data, is_hist=(ctype == "histogram"))
        elif ctype == "pie":
            self._paint_pie(p, w, h, data, donut=False)
        elif ctype == "donut":
            self._paint_pie(p, w, h, data, donut=True)
        elif ctype == "scatter":
            self._paint_scatter(p, w, h, data)
        elif ctype == "heatmap":
            self._paint_heatmap(p, w, h, data)
        else:
            self._paint_empty(p, w, h, f"Unsupported chart type: {ctype}")

    def _paint_empty(self, p: QPainter, w: float, h: float, msg: str):
        p.setFont(F(8.8, LIGHT))
        p.setPen(QColor(T.DIM))
        p.drawText(QRectF(8, 8, w - 16, h - 16), Qt.AlignCenter, msg)

    def _paint_bars(self, p: QPainter, w: float, h: float, data: dict[str, Any], *, is_hist: bool = False):
        labels = [str(x) for x in (data.get("labels") or [])]
        values = [float(v) for v in (data.get("values") or [])]
        if not labels or not values:
            self._paint_empty(p, w, h, "Not enough data for bar chart")
            return

        pad_l, pad_r, pad_t, pad_b = 54.0, 14.0, 18.0, 42.0
        plot_w = max(40.0, w - pad_l - pad_r)
        plot_h = max(40.0, h - pad_t - pad_b)

        hi = max(values)
        lo = min(0.0, min(values))
        if hi <= lo:
            hi = lo + 1.0

        # Gridlines
        for step in range(5):
            gy = pad_t + (step / 4.0) * plot_h
            gv = hi - (step / 4.0) * (hi - lo)
            p.setPen(QPen(qc(T.LINE, 0.7), 1))
            p.drawLine(QPointF(pad_l, gy), QPointF(w - pad_r, gy))
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{gv:,.1f}")

        n = len(values)
        slot_w = plot_w / max(1, n)
        gap = 3.0 if is_hist else max(6.0, slot_w * 0.24)
        bar_w = max(8.0, slot_w - gap)
        zero_y = pad_t + plot_h - ((0.0 - lo) / (hi - lo)) * plot_h

        for i, (lbl, val) in enumerate(zip(labels, values)):
            val_y = pad_t + plot_h - ((val - lo) / (hi - lo)) * plot_h
            top_y = min(val_y, zero_y)
            bh = max(3.0, abs(zero_y - val_y))
            bx = pad_l + i * slot_w + (slot_w - bar_w) / 2.0

            col = QColor(T.ACCENT_HI if is_hist else T.PALETTE[i % len(T.PALETTE)])
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(bx, top_y, bar_w, bh), 5.0, 5.0)

            # Value label
            p.setFont(F(7.0, NORMAL))
            p.setPen(QColor(T.TEXT))
            val_txt = f"{val:,.0f}" if abs(val) >= 100 else f"{val:,.1f}"
            p.drawText(QRectF(bx - 6, max(2.0, top_y - 16), bar_w + 12, 14), Qt.AlignCenter, val_txt)

            # X label
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.MUTED))
            short = p.fontMetrics().elidedText(lbl, Qt.ElideRight, int(slot_w + 4))
            p.drawText(QRectF(pad_l + i * slot_w, h - pad_b + 6, slot_w, 28), Qt.AlignHCenter | Qt.AlignTop, short)

    def _paint_line(self, p: QPainter, w: float, h: float, data: dict[str, Any]):
        labels = [str(x) for x in (data.get("labels") or [])]
        values = [float(v) for v in (data.get("values") or [])]
        fc_labels = [str(x) for x in (data.get("forecast_labels") or [])]
        fc_vals = [float(v) for v in (data.get("forecast_values") or [])]
        upper = [float(v) for v in (data.get("upper") or fc_vals)]
        lower = [float(v) for v in (data.get("lower") or fc_vals)]

        if len(values) < 2:
            self._paint_empty(p, w, h, "Need at least 2 points for trend chart")
            return

        pad_l, pad_r, pad_t, pad_b = 56.0, 18.0, 18.0, 34.0
        plot_w = max(40.0, w - pad_l - pad_r)
        plot_h = max(40.0, h - pad_t - pad_b)

        all_v = values + fc_vals + upper + lower
        lo, hi = min(all_v), max(all_v)
        if hi <= lo:
            hi = lo + 1.0
        span = (hi - lo) * 0.1
        lo -= span
        hi += span

        total = len(values) + len(fc_vals)

        def _px(idx: int) -> float:
            return pad_l + (idx / max(1, total - 1)) * plot_w

        def _py(val: float) -> float:
            return pad_t + plot_h - ((val - lo) / (hi - lo)) * plot_h

        for step in range(5):
            gy = pad_t + (step / 4.0) * plot_h
            gv = hi - (step / 4.0) * (hi - lo)
            p.setPen(QPen(qc(T.LINE, 0.7), 1))
            p.drawLine(QPointF(pad_l, gy), QPointF(w - pad_r, gy))
            p.setFont(F(7.2, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{gv:,.1f}")

        pts = [QPointF(_px(i), _py(v)) for i, v in enumerate(values)]
        area = QPainterPath(pts[0])
        for pt in pts[1:]:
            area.lineTo(pt)
        area.lineTo(QPointF(pts[-1].x(), pad_t + plot_h))
        area.lineTo(QPointF(pts[0].x(), pad_t + plot_h))
        area.closeSubpath()

        grad = QLinearGradient(0, pad_t, 0, pad_t + plot_h)
        grad.setColorAt(0.0, qc(T.CYAN, 0.30))
        grad.setColorAt(1.0, qc(T.CYAN, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawPath(area)

        line_path = QPainterPath(pts[0])
        for pt in pts[1:]:
            line_path.lineTo(pt)
        p.setPen(QPen(QColor(T.CYAN), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line_path)

        if fc_vals:
            start = len(values) - 1
            fc_pts = [pts[-1]] + [QPointF(_px(start + 1 + j), _py(v)) for j, v in enumerate(fc_vals)]
            up_pts = [pts[-1]] + [QPointF(_px(start + 1 + j), _py(v)) for j, v in enumerate(upper)]
            dn_pts = [pts[-1]] + [QPointF(_px(start + 1 + j), _py(v)) for j, v in enumerate(lower)]

            band = QPainterPath(up_pts[0])
            for pt in up_pts[1:]:
                band.lineTo(pt)
            for pt in reversed(dn_pts):
                band.lineTo(pt)
            band.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(qc(T.ACCENT, 0.20))
            p.drawPath(band)

            fc_path = QPainterPath(fc_pts[0])
            for pt in fc_pts[1:]:
                fc_path.lineTo(pt)
            p.setPen(QPen(QColor(T.ACCENT_HI), 2.3, Qt.DashLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawPath(fc_path)

            p.setBrush(QColor("#ffffff"))
            p.setPen(QPen(QColor(T.ACCENT), 2.2))
            p.drawEllipse(fc_pts[-1], 4.5, 4.5)

        ticks = [(0, labels[0]), (len(labels) - 1, labels[-1])]
        if fc_labels:
            ticks.append((total - 1, fc_labels[-1]))
        p.setFont(F(7.2, LIGHT))
        p.setPen(QColor(T.MUTED))
        for idx, txt in ticks:
            p.drawText(QRectF(_px(idx) - 42, h - pad_b + 6, 84, 22), Qt.AlignCenter, txt[:14])

    def _paint_pie(self, p: QPainter, w: float, h: float, data: dict[str, Any], *, donut: bool = False):
        labels = [str(x) for x in (data.get("labels") or [])]
        values = [max(0.0, float(v)) for v in (data.get("values") or [])]
        total = sum(values)
        if not labels or total <= 0:
            self._paint_empty(p, w, h, "No positive category values for pie chart")
            return

        cx = min(w * 0.30, h * 0.52)
        cy = h * 0.5
        rad = max(38.0, min(cx - 16.0, h * 0.39))
        rect = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)

        start_angle = 90.0 * 16.0
        if donut:
            thickness = max(14.0, rad * 0.34)
            for i, val in enumerate(values):
                span = -(val / total) * 360.0 * 16.0
                col = QColor(T.PALETTE[i % len(T.PALETTE)])
                p.setPen(QPen(col, thickness, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(rect, int(round(start_angle)), int(round(span)))
                start_angle += span
            p.setFont(F(10.5, QFont.Weight.Bold))
            p.setPen(QColor(T.TEXT))
            p.drawText(rect, Qt.AlignCenter, f"{len(labels)}\ngroups")
        else:
            for i, val in enumerate(values):
                span = -(val / total) * 360.0 * 16.0
                col = QColor(T.PALETTE[i % len(T.PALETTE)])
                p.setPen(QPen(QColor(T.SURFACE), 1.6))
                p.setBrush(col)
                p.drawPie(rect, int(round(start_angle)), int(round(span)))
                start_angle += span

        # Legend on right
        lx = cx + rad + 26.0
        lw = max(80.0, w - lx - 10.0)
        row_h = min(26.0, (h - 24.0) / max(1, len(labels)))
        top_y = max(12.0, (h - len(labels) * row_h) / 2.0)

        for i, (lbl, val) in enumerate(zip(labels, values)):
            ry = top_y + i * row_h
            col = QColor(T.PALETTE[i % len(T.PALETTE)])
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(lx, ry + (row_h - 10) / 2.0, 10, 10), 3, 3)

            pct = val / total * 100.0
            p.setFont(F(8.0, NORMAL))
            p.setPen(QColor(T.TEXT))
            txt = p.fontMetrics().elidedText(f"{lbl} ({pct:.1f}%)", Qt.ElideRight, int(lw - 18))
            p.drawText(QRectF(lx + 16, ry, lw - 16, row_h), Qt.AlignVCenter | Qt.AlignLeft, txt)

    def _paint_scatter(self, p: QPainter, w: float, h: float, data: dict[str, Any]):
        pts = data.get("points") or []
        if len(pts) < 2:
            self._paint_empty(p, w, h, "Not enough paired numeric values for scatter plot")
            return

        xs = [float(pt[0]) for pt in pts]
        ys = [float(pt[1]) for pt in pts]
        x_lo, x_hi = min(xs), max(xs)
        y_lo, y_hi = min(ys), max(ys)
        if x_hi <= x_lo:
            x_hi = x_lo + 1.0
        if y_hi <= y_lo:
            y_hi = y_lo + 1.0

        pad_l, pad_r, pad_t, pad_b = 54.0, 18.0, 16.0, 32.0
        plot_w = max(40.0, w - pad_l - pad_r)
        plot_h = max(40.0, h - pad_t - pad_b)

        def _px(v: float) -> float:
            return pad_l + ((v - x_lo) / (x_hi - x_lo)) * plot_w

        def _py(v: float) -> float:
            return pad_t + plot_h - ((v - y_lo) / (y_hi - y_lo)) * plot_h

        for step in range(4):
            gy = pad_t + (step / 3.0) * plot_h
            gv = y_hi - (step / 3.0) * (y_hi - y_lo)
            p.setPen(QPen(qc(T.LINE, 0.7), 1))
            p.drawLine(QPointF(pad_l, gy), QPointF(w - pad_r, gy))
            p.setFont(F(7.0, LIGHT))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignRight | Qt.AlignVCenter, f"{gv:,.1f}")

        p.setPen(Qt.NoPen)
        p.setBrush(qc(T.CYAN, 0.72))
        for x, y in zip(xs, ys):
            p.drawEllipse(QPointF(_px(x), _py(y)), 3.6, 3.6)

        slope = data.get("slope")
        intercept = data.get("intercept")
        if slope is not None and intercept is not None:
            y1 = float(slope) * x_lo + float(intercept)
            y2 = float(slope) * x_hi + float(intercept)
            p.setPen(QPen(QColor(T.ACCENT_HI), 2.0, Qt.DashLine))
            p.drawLine(QPointF(_px(x_lo), _py(clamp(y1, y_lo, y_hi))), QPointF(_px(x_hi), _py(clamp(y2, y_lo, y_hi))))

        p.setFont(F(7.2, LIGHT))
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(pad_l, h - pad_b + 6, plot_w, 20), Qt.AlignCenter, f"{self.spec.x_label} → {self.spec.y_label}")

    def _paint_heatmap(self, p: QPainter, w: float, h: float, data: dict[str, Any]):
        cols = data.get("columns") or []
        mat = data.get("matrix") or []
        n = len(cols)
        if n < 2:
            self._paint_empty(p, w, h, "Need at least 2 numeric columns for heatmap")
            return

        left_pad = min(92.0, w * 0.25)
        top_pad = 28.0
        cell_w = max(20.0, (w - left_pad - 12.0) / n)
        cell_h = max(20.0, (h - top_pad - 10.0) / n)

        for i, cname in enumerate(cols):
            p.setFont(F(7.2, NORMAL))
            p.setPen(QColor(T.DIM))
            p.drawText(QRectF(left_pad + i * cell_w, 4, cell_w, 20), Qt.AlignCenter,
                       p.fontMetrics().elidedText(str(cname), Qt.ElideRight, int(cell_w - 4)))
            p.drawText(QRectF(4, top_pad + i * cell_h, left_pad - 10, cell_h), Qt.AlignRight | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(str(cname), Qt.ElideRight, int(left_pad - 12)))

            for j in range(n):
                val = mat[i][j] if i < len(mat) and j < len(mat[i]) else None
                rect = QRectF(left_pad + j * cell_w + 2, top_pad + i * cell_h + 2, cell_w - 4, cell_h - 4)
                if val is None or (isinstance(val, float) and math.isnan(val)):
                    bg, txt = QColor(T.INSET_TOP), "—"
                else:
                    v = clamp(float(val), -1.0, 1.0)
                    bg = mix(T.SURFACE2, T.ACCENT, v) if v >= 0 else mix(T.SURFACE2, T.NEG, -v)
                    txt = f"{v:.2f}"
                p.setPen(Qt.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(rect, 5.0, 5.0)
                p.setFont(F(7.4, NORMAL))
                p.setPen(QColor(T.TEXT))
                p.drawText(rect, Qt.AlignCenter, txt)


class ChartCard(Card):
    """Dashboard template card wrapping a ChartCanvas with title, AI rationale, and badge."""

    def __init__(self, spec: ChartSpec, parent=None):
        super().__init__(radius=18)
        if parent is not None:
            self.setParent(parent)
        self.spec = spec
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.addWidget(badge(spec.chart_type.upper(), bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.2))
        head.addStretch()
        if spec.x_label or spec.y_label:
            axis_txt = f"{spec.x_label} / {spec.y_label}".strip(" /")
            head.addWidget(label(axis_txt, 7.6, T.DIM, LIGHT))
        lay.addLayout(head)

        lay.addWidget(label(spec.title, 11.8, T.TEXT, QFont.Weight.DemiBold))
        if spec.subtitle:
            lay.addWidget(label(spec.subtitle, 8.2, T.MUTED, LIGHT, wrap=True))

        self.canvas = ChartCanvas(spec, self)
        lay.addWidget(self.canvas, 1)

        if spec.reason:
            lay.addWidget(label(f"AI Choice: {spec.reason}", 7.9, T.ACCENT_HI, LIGHT, wrap=True))

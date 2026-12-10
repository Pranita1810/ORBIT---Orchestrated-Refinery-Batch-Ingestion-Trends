"""EDETH Welcome Page Component (Home)
=====================================
Minimalist dark + purple soft neumorphic Home page:
1. Compact header
2. Workspace boards on top (clickable shortcuts to platform sections)
3. 6-step minimalist animated pipeline canvas at the bottom with clear messaging
"""
from __future__ import annotations

import math
import os
import random
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QSizePolicy,
                               QStackedLayout, QVBoxLayout, QWidget)

from frontend.theme import (F, LIGHT, NORMAL, QSS, T, Card, GhostButton, badge,
                            clamp, ease, inset, label, page_header, qc, raised,
                            scrollable)


# ════════════════════════════════════════════════════════════════════════════
#  MINIMALIST 6-STEP PIPELINE SIMULATION CANVAS
# ════════════════════════════════════════════════════════════════════════════
class PipelineSimulationCanvas(QWidget):
    """Minimalist 6-step animated pipeline visualizer in dark + purple neumorphic style."""

    stage_changed = Signal(int)

    STAGES = [
        ("CONNECT", "#8f6bff", "Connect PostgreSQL, MSSQL, local files & REST APIs safely."),
        ("INGEST", "#a98dff", "Stream raw batches in memory-safe chunks without blocking."),
        ("LAKE (S3)", "#5ec2f2", "Persist compressed Parquet objects inside MinIO S3 buckets."),
        ("PROFILE", "#f0b44c", "Inspect schemas, null ratios & statistical outliers automatically."),
        ("TRANSFORM", "#2fd18c", "Run lazy ETL cleaning, normalization & feature engineering."),
        ("AI ANALYTICS", "#a98dff", "Generate forecasts, correlations & clear executive insights."),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(330)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)

        self.current_stage = 0
        self.stage_progress = 0.0
        self._breadcrumb_pos = 0.0
        self._stage_fade = 1.0
        self.time_tick = 0.0
        self.paused = False
        self.speed = 1.0
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple[int, int, float] | None = None

        self.packets = [
            {"x": -0.1 * i, "speed": random.uniform(0.006, 0.011), "col": random.choice(T.PALETTE)}
            for i in range(14)
        ]
        self.chart_points = [
            math.sin(i * 0.45) * 0.30 + 0.52 + random.uniform(-0.04, 0.04)
            for i in range(26)
        ]

        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        self._chart_accum = 0.0

        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)

    def showEvent(self, e):
        self._elapsed.restart()
        if not self.paused and not self.timer.isActive():
            self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def set_stage(self, stage: int):
        new_stage = stage % len(self.STAGES)
        if new_stage != self.current_stage:
            self._stage_fade = 0.0
        self.current_stage = new_stage
        self.stage_progress = 0.0
        self.stage_changed.emit(self.current_stage)
        self.update()

    def toggle_pause(self):
        self.paused = not self.paused
        if self.paused:
            self.timer.stop()
        elif self.isVisible():
            self._elapsed.restart()
            self.timer.start()
        self.update()

    def _tick(self):
        if self.paused:
            return
        dt = clamp(self._elapsed.restart() / 16.0, 0.2, 3.0)
        self.time_tick += dt
        self.stage_progress += 0.0032 * self.speed * dt
        self._stage_fade = min(1.0, self._stage_fade + 0.075 * dt)

        if self.stage_progress >= 1.0:
            self.stage_progress = 0.0
            self.current_stage = (self.current_stage + 1) % len(self.STAGES)
            self._stage_fade = 0.0
            if self.current_stage == 0:
                self._breadcrumb_pos = 0.0
            self.stage_changed.emit(self.current_stage)

        target_pos = float(self.current_stage) + self.stage_progress
        self._breadcrumb_pos += (target_pos - self._breadcrumb_pos) * min(1.0, 0.22 * dt)

        for pkt in self.packets:
            pkt["x"] += pkt["speed"] * self.speed * dt
            if pkt["x"] > 1.12:
                pkt["x"] = -0.1

        self._chart_accum += dt
        if self._chart_accum >= 4.0:
            self._chart_accum -= 4.0
            t = self.time_tick * 0.05
            val = clamp(0.5 + 0.28 * math.sin(t) + 0.10 * math.cos(t * 1.7), 0.14, 0.88)
            self.chart_points.pop(0)
            self.chart_points.append(val)

        self.update()

    def _get_bg_pixmap(self, iw: int, ih: int, dpr: float) -> QPixmap:
        key = (iw, ih, round(dpr, 2))
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache

        pm = QPixmap(math.ceil(iw * dpr), math.ceil(ih * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        cp = QPainter(pm)
        cp.setRenderHint(QPainter.Antialiasing)
        inset(cp, QRectF(2, 2, iw - 4, ih - 4), 16)
        cp.setPen(QPen(qc(T.LINE2, 0.35), 1))
        for gx in range(28, iw - 20, 36):
            for gy in range(84, ih - 54, 36):
                cp.drawPoint(gx, gy)
        cp.end()

        self._bg_cache = pm
        self._bg_cache_key = key
        return pm

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        iw, ih = self.width(), self.height()
        w, h = float(iw), float(ih)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        p.drawPixmap(0, 0, self._get_bg_pixmap(iw, ih, dpr))

        self._draw_breadcrumbs(p, w)

        mid_y = h * 0.54
        idx = self.current_stage
        p.save()
        p.setOpacity(ease(self._stage_fade))
        if idx == 0:
            self._draw_connect_stage(p, w, mid_y)
        elif idx == 1:
            self._draw_ingest_stage(p, w, mid_y)
        elif idx == 2:
            self._draw_lake_stage(p, w, mid_y)
        elif idx == 3:
            self._draw_profile_stage(p, w, mid_y)
        elif idx == 4:
            self._draw_transform_stage(p, w, mid_y)
        else:
            self._draw_analytics_stage(p, w, mid_y)
        p.restore()

        self._draw_message_bar(p, w, h)

    def _draw_breadcrumbs(self, p: QPainter, w: float):
        n = len(self.STAGES)
        margin_x = 64.0
        step_x = (w - 2 * margin_x) / max(1, n - 1)
        y = 32.0

        p.setPen(QPen(qc(T.LINE2), 2.5))
        p.drawLine(QPointF(margin_x, y), QPointF(w - margin_x, y))

        active_end = min(w - margin_x, margin_x + self._breadcrumb_pos * step_x)
        grad = QLinearGradient(margin_x, y, active_end, y)
        grad.setColorAt(0.0, QColor(T.ACCENT))
        grad.setColorAt(1.0, QColor(T.ACCENT_HI))
        p.setPen(QPen(QBrush(grad), 3))
        p.drawLine(QPointF(margin_x, y), QPointF(active_end, y))

        for i, (name, col, _) in enumerate(self.STAGES):
            cx = margin_x + i * step_x
            active = i == self.current_stage
            done = i < self.current_stage

            if active:
                pulse = 12 + 3 * math.sin(self.time_tick * 0.11)
                p.setPen(Qt.NoPen)
                p.setBrush(qc(col, 0.24))
                p.drawEllipse(QPointF(cx, y), pulse, pulse)
                p.setBrush(qc(col))
                p.drawEllipse(QPointF(cx, y), 7, 7)
                p.setBrush(qc("#ffffff"))
                p.drawEllipse(QPointF(cx, y), 2.5, 2.5)
            elif done:
                p.setPen(Qt.NoPen)
                p.setBrush(qc(col))
                p.drawEllipse(QPointF(cx, y), 5.5, 5.5)
            else:
                p.setPen(QPen(qc(T.LINE2), 1.5))
                p.setBrush(qc(T.SURFACE2))
                p.drawEllipse(QPointF(cx, y), 5, 5)

            p.setFont(F(7.2, NORMAL if active else LIGHT, 0.8))
            p.setPen(qc(T.TEXT if active else T.DIM))
            p.drawText(QRectF(cx - 56, y + 12, 112, 18), Qt.AlignCenter, f"{i + 1}. {name}")

    def _draw_node(self, p: QPainter, rect: QRectF, title: str, subtitle: str, accent: str | None = None):
        raised(p, rect, 14, d=4, accent=False)
        if accent:
            p.setPen(Qt.NoPen)
            p.setBrush(qc(accent))
            p.drawRoundedRect(QRectF(rect.left() + 14, rect.top() + 10, 26, 3), 1.5, 1.5)
        p.setFont(F(8.5, NORMAL, 0.6))
        p.setPen(qc(T.TEXT))
        p.drawText(QRectF(rect.left() + 14, rect.top() + 18, rect.width() - 28, 20), Qt.AlignLeft, title)
        p.setFont(F(7.5, LIGHT))
        p.setPen(qc(T.DIM))
        p.drawText(QRectF(rect.left() + 14, rect.top() + 38, rect.width() - 28, 32), Qt.AlignLeft | Qt.TextWordWrap, subtitle)

    def _draw_connect_stage(self, p: QPainter, w: float, mid_y: float):
        cx = w / 2
        hub = QRectF(cx + 60, mid_y - 42, 170, 84)
        sources = [("PostgreSQL / MSSQL", "Read-only SQL"), ("CSV / Excel", "Disk-backed"), ("REST API", "JSON / CSV")]
        for i, (t, sub) in enumerate(sources):
            sy = mid_y - 78 + i * 56
            r = QRectF(cx - 250, sy, 175, 44)
            raised(p, r, 11, d=3)
            p.setFont(F(8, NORMAL))
            p.setPen(qc(T.TEXT))
            p.drawText(QRectF(r.left() + 14, r.top() + 6, r.width() - 28, 16), Qt.AlignLeft, t)
            p.setFont(F(7, LIGHT))
            p.setPen(qc(T.DIM))
            p.drawText(QRectF(r.left() + 14, r.top() + 23, r.width() - 28, 14), Qt.AlignLeft, sub)

            # Animated link dot
            start = QPointF(r.right(), r.center().y())
            end = QPointF(hub.left(), hub.center().y())
            p.setPen(QPen(qc(T.ACCENT, 0.45), 1.5, Qt.DashLine))
            p.drawLine(start, end)
            t_pos = ((self.time_tick * 0.015 + i * 0.33) % 1.0)
            px = start.x() + (end.x() - start.x()) * t_pos
            py = start.y() + (end.y() - start.y()) * t_pos
            p.setPen(Qt.NoPen)
            p.setBrush(qc(T.ACCENT_HI))
            p.drawEllipse(QPointF(px, py), 4, 4)

        self._draw_node(p, hub, "ORBIT CONNECTOR", "Validated credentials & safe read-only access", T.ACCENT)

    def _draw_ingest_stage(self, p: QPainter, w: float, mid_y: float):
        src = QRectF(70, mid_y - 44, 165, 88)
        dst = QRectF(w - 235, mid_y - 44, 165, 88)
        self._draw_node(p, src, "RAW SOURCE", "Chunked reader\n250k rows / batch", T.ACCENT_HI)
        self._draw_node(p, dst, "STAGING BUFFER", "Schema inferred\nParquet writer", T.POS)

        p.setPen(QPen(qc(T.LINE2), 2, Qt.DashLine))
        p.drawLine(QPointF(src.right(), mid_y), QPointF(dst.left(), mid_y))
        span = dst.left() - src.right()
        for pkt in self.packets:
            if 0.0 <= pkt["x"] <= 1.0:
                px = src.right() + pkt["x"] * span
                py = mid_y + math.sin(pkt["x"] * math.pi * 2.5 + self.time_tick * 0.05) * 16
                p.setPen(Qt.NoPen)
                p.setBrush(qc(pkt["col"], 0.25))
                p.drawEllipse(QPointF(px, py), 9, 9)
                p.setBrush(qc(pkt["col"]))
                p.drawRoundedRect(QRectF(px - 10, py - 5, 20, 10), 5, 5)

    def _draw_lake_stage(self, p: QPainter, w: float, mid_y: float):
        zones = [
            ("BRONZE ZONE", "Raw Parquet snapshots", "#f0b44c"),
            ("SILVER ZONE", "Validated & deduplicated", "#5ec2f2"),
            ("GOLD ZONE", "Analytics-ready tables", "#2fd18c"),
        ]
        card_w = min(175.0, (w - 140) / 3)
        start_x = (w - (3 * card_w + 44)) / 2
        for i, (title, sub, col) in enumerate(zones):
            r = QRectF(start_x + i * (card_w + 22), mid_y - 48, card_w, 96)
            self._draw_node(p, r, title, sub, col)
            if i < 2:
                x1, x2 = r.right() + 2, r.right() + 20
                p.setPen(QPen(qc(T.ACCENT_HI, 0.7), 2))
                p.drawLine(QPointF(x1, mid_y), QPointF(x2, mid_y))

    def _draw_profile_stage(self, p: QPainter, w: float, mid_y: float):
        cols = [
            ("SCHEMA", "Types & drift check", 0.96, T.POS),
            ("COMPLETENESS", "Null & empty scan", 0.88, "#5ec2f2"),
            ("OUTLIERS", "Z-score & IQR bounds", 0.78, "#f0b44c"),
        ]
        card_w = min(175.0, (w - 140) / 3)
        start_x = (w - (3 * card_w + 40)) / 2
        for i, (title, sub, fill, col) in enumerate(cols):
            r = QRectF(start_x + i * (card_w + 20), mid_y - 50, card_w, 100)
            self._draw_node(p, r, title, sub, col)
            bar_bg = QRectF(r.left() + 14, r.bottom() - 22, r.width() - 28, 7)
            p.setPen(Qt.NoPen)
            p.setBrush(qc(T.INSET_TOP))
            p.drawRoundedRect(bar_bg, 3.5, 3.5)
            anim_fill = fill * (0.7 + 0.3 * abs(math.sin(self.time_tick * 0.03 + i)))
            p.setBrush(qc(col))
            p.drawRoundedRect(QRectF(bar_bg.left(), bar_bg.top(), bar_bg.width() * anim_fill, bar_bg.height()), 3.5, 3.5)

    def _draw_transform_stage(self, p: QPainter, w: float, mid_y: float):
        steps = [
            ("CLEAN", "Impute & clip", T.ACCENT),
            ("FORMAT", "Cast & normalize", "#5ec2f2"),
            ("FEATURES", "Derive & PCA", T.POS),
        ]
        card_w = min(165.0, (w - 140) / 3)
        start_x = (w - (3 * card_w + 48)) / 2
        for i, (title, sub, col) in enumerate(steps):
            r = QRectF(start_x + i * (card_w + 24), mid_y - 44, card_w, 88)
            self._draw_node(p, r, title, sub, col)
            if i < 2:
                x1, x2 = r.right() + 4, r.right() + 20
                p.setPen(QPen(qc(T.ACCENT, 0.8), 2))
                p.drawLine(QPointF(x1, mid_y), QPointF(x2, mid_y))

    def _draw_analytics_stage(self, p: QPainter, w: float, mid_y: float):
        chart_w = min(500.0, w - 100)
        chart_h = 118.0
        rect = QRectF((w - chart_w) / 2, mid_y - chart_h / 2, chart_w, chart_h)
        raised(p, rect, 16, d=4)

        p.setFont(F(7.5, NORMAL, 1.0))
        p.setPen(qc(T.ACCENT_HI))
        p.drawText(QRectF(rect.left() + 18, rect.top() + 10, 220, 16), Qt.AlignLeft, "AI TREND & SIGNAL ENGINE")

        plot = QRectF(rect.left() + 18, rect.top() + 32, rect.width() - 36, rect.height() - 44)
        pts = [
            QPointF(plot.left() + i * (plot.width() / (len(self.chart_points) - 1)),
                    plot.bottom() - v * plot.height())
            for i, v in enumerate(self.chart_points)
        ]

        path = QPainterPath()
        path.moveTo(pts[0])
        for i in range(len(pts) - 1):
            p0, p1, p2, p3 = pts[max(i - 1, 0)], pts[i], pts[i + 1], pts[min(i + 2, len(pts) - 1)]
            c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6, p1.y() + (p2.y() - p0.y()) / 6)
            c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6, p2.y() - (p3.y() - p1.y()) / 6)
            path.cubicTo(c1, c2, p2)

        fill_path = QPainterPath(path)
        fill_path.lineTo(pts[-1].x(), plot.bottom())
        fill_path.lineTo(pts[0].x(), plot.bottom())
        fill_path.closeSubpath()

        grad = QLinearGradient(0, plot.top(), 0, plot.bottom())
        grad.setColorAt(0.0, qc(T.ACCENT, 0.38))
        grad.setColorAt(1.0, qc(T.ACCENT, 0.02))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        p.drawPath(fill_path)

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(qc(T.ACCENT_HI), 2.2))
        p.drawPath(path)

        tip = pts[-1]
        p.setPen(Qt.NoPen)
        p.setBrush(qc(T.ACCENT, 0.35))
        p.drawEllipse(tip, 8, 8)
        p.setBrush(qc("#ffffff"))
        p.drawEllipse(tip, 3.5, 3.5)

    def _draw_message_bar(self, p: QPainter, w: float, h: float):
        bar = QRectF(14, h - 42, w - 28, 30)
        raised(p, bar, 10, d=2)
        name, color, desc = self.STAGES[self.current_stage]

        p.setFont(F(7.5, NORMAL, 1.0))
        p.setPen(qc(color))
        p.drawText(
            QRectF(bar.left() + 14, bar.top(), 155, bar.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            f"STEP {self.current_stage + 1}/6 · {name}",
        )

        p.setFont(F(8.5, LIGHT))
        p.setPen(qc(T.TEXT))
        p.drawText(
            QRectF(bar.left() + 172, bar.top(), bar.width() - 186, bar.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            desc,
        )


# ════════════════════════════════════════════════════════════════════════════
#  WORKFLOW SHOWCASE CONTAINER (BOTTOM ANIMATION SECTION)
# ════════════════════════════════════════════════════════════════════════════
class WorkflowShowcaseWidget(Card):
    """Minimalist pipeline showcase supporting 6-step animation and optional video playback."""

    def __init__(self, parent=None):
        super().__init__(radius=20)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        top_bar.addWidget(badge("PIPELINE FLOW", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.5))
        self.status_lbl = label("6-step autonomous lifecycle", 8.5, T.DIM, LIGHT)
        top_bar.addWidget(self.status_lbl)
        top_bar.addStretch()

        self.step_buttons: list[GhostButton] = []
        for idx, (name, _, _) in enumerate(PipelineSimulationCanvas.STAGES):
            b = GhostButton(f"{idx + 1}. {name}")
            b.setFixedHeight(28)
            b.setFont(F(7.2, NORMAL, 0.5))
            b.clicked.connect(lambda _=False, i=idx: self.canvas.set_stage(i))
            self.step_buttons.append(b)
            top_bar.addWidget(b)

        self.btn_pause = GhostButton("⏸ PAUSE")
        self.btn_pause.setFixedHeight(28)
        self.btn_pause.setFont(F(7.2, NORMAL, 0.5))
        self.btn_pause.clicked.connect(self._toggle_pause)
        top_bar.addWidget(self.btn_pause)

        self.btn_video_toggle = GhostButton("🎬 VIDEO")
        self.btn_video_toggle.setFixedHeight(28)
        self.btn_video_toggle.setFont(F(7.2, NORMAL, 0.5))
        self.btn_video_toggle.clicked.connect(self._load_video_file)
        top_bar.addWidget(self.btn_video_toggle)

        layout.addLayout(top_bar)

        self.display_stack = QStackedLayout()
        self.canvas = PipelineSimulationCanvas(self)
        self.canvas.stage_changed.connect(self._on_stage_changed)
        self.display_stack.addWidget(self.canvas)

        self.player = None
        self.audio_output = None
        self.video_widget = None

        layout.addLayout(self.display_stack)
        self._on_stage_changed(0)

    def _ensure_player(self) -> bool:
        if self.player is not None and self.video_widget is not None:
            return True
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
        except ImportError:
            return False
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.player.setAudioOutput(self.audio_output)
        self.video_widget = QVideoWidget()
        self.video_widget.setStyleSheet(f"border:1px solid {T.LINE2};border-radius:14px;background:#12141a;")
        self.player.setVideoOutput(self.video_widget)
        self.display_stack.addWidget(self.video_widget)
        return True

    def _toggle_pause(self):
        self.canvas.toggle_pause()
        self.btn_pause.setText("▶ RESUME" if self.canvas.paused else "⏸ PAUSE")

    def _on_stage_changed(self, stage: int):
        for i, b in enumerate(self.step_buttons):
            b.primary = (i == stage)
            b.update()

    def _load_video_file(self):
        if not self._ensure_player():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Demo Video", "",
            "Video files (*.mp4 *.webm *.avi *.mkv);;All files (*)"
        )
        if path:
            self.player.setSource(QUrl.fromLocalFile(path))
            self.display_stack.setCurrentWidget(self.video_widget)
            self.player.play()
            self.status_lbl.setText(f"Playing: {os.path.basename(path)}")
            self.btn_video_toggle.setText("📊 SIM")
            self.btn_video_toggle.clicked.disconnect()
            self.btn_video_toggle.clicked.connect(self._show_simulation)

    def _show_simulation(self):
        if self.player:
            self.player.pause()
        self.display_stack.setCurrentWidget(self.canvas)
        self.status_lbl.setText("6-step autonomous lifecycle")
        self.btn_video_toggle.setText("🎬 VIDEO")
        self.btn_video_toggle.clicked.disconnect()
        self.btn_video_toggle.clicked.connect(self._load_video_file)


# ════════════════════════════════════════════════════════════════════════════
#  MINIMALIST BOARD CARD (TOP SECTION)
# ════════════════════════════════════════════════════════════════════════════
class PillarCard(Card):
    """Minimalist workspace board card shown at the top of the Home page."""

    clicked = Signal(str)

    def __init__(self, step_num: str, section: str, title: str, summary: str, route_key: str = ""):
        super().__init__(radius=18)
        self.route_key = route_key
        if route_key:
            self.setCursor(Qt.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(badge(f"{step_num} · {section}", bg=T.ACCENT_LIGHT, fg=T.ACCENT_HI, size=7.2))
        top.addStretch()
        lay.addLayout(top)

        lay.addWidget(label(title, 13, T.TEXT, QFont.Weight.DemiBold))
        lay.addWidget(label(summary, 8.8, T.DIM, LIGHT, wrap=True))
        lay.addStretch()

        if route_key:
            lay.addWidget(label("Open workspace →", 8, T.ACCENT_HI, NORMAL))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.route_key:
            self.clicked.emit(self.route_key)
        super().mousePressEvent(e)


# ════════════════════════════════════════════════════════════════════════════
#  WELCOME PAGE (HOME) — BOARDS ON TOP, ANIMATION BELOW
# ════════════════════════════════════════════════════════════════════════════
class WelcomePage(QWidget):
    """Minimalist Home Page: Workspace boards on top, 6-step animation below."""

    navigate_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(20)

        # 1. Minimalist Header
        root.addWidget(
            page_header(
                "ORBIT WORKSPACE",
                "Welcome to ORBIT",
                "Orchestrated Refinery, Batch Ingestion & Trends — ingest, store, transform, and decide.",
            )
        )

        # 2. Boards ON TOP
        boards_row = QHBoxLayout()
        boards_row.setSpacing(14)

        boards = [
            ("01", "MYWAREHOUSE", "DataBase & Ingestion", "Connect SQL, CSV/Excel & APIs into Parquet tables.", "ingestion"),
            ("02", "MYWAREHOUSE", "Data Profiling", "Inspect quality scores, correlations & anomaly bounds.", "profiling"),
            ("03", "DATA ENGINEERING", "ETL & Transformation", "Clean, normalize & engineer features lazily.", "etl"),
            ("04", "ANALYTICS", "AI Analytics", "Surface trends, anomalies & executive actions.", "ai_analytics"),
        ]
        for num, sec, title, summary, route in boards:
            card = PillarCard(num, sec, title, summary, route_key=route)
            card.clicked.connect(self.navigate_requested)
            boards_row.addWidget(card, 1)

        root.addLayout(boards_row)

        # 3. 6-Step Animation DOWN
        self.showcase = WorkflowShowcaseWidget(self)
        root.addWidget(self.showcase, 1)


if __name__ == "__main__":
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)

    window = QWidget()
    window.setWindowTitle("ORBIT — Home Preview")
    window.resize(1320, 880)
    window.setStyleSheet(f"background-color: {T.BG};")

    lay = QVBoxLayout(window)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(scrollable(WelcomePage()))

    window.show()
    sys.exit(app.exec())

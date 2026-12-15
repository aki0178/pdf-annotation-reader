from __future__ import annotations

import copy
import math
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QCheckBox,
    QDialogButtonBox,
    QComboBox,
    QDockWidget,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .annotation_service import AnnotationService
from .config import Config
from .geometry import (
    annotation_bounds,
    align_group_center_to_line,
    mirror_annotations_across_line,
    move_group_center_to_point,
    point_in_annotation,
    point_symmetry_annotations,
    rotate_point,
    select_by_rectangle,
    set_annotation_angle_about_center,
    snap_angle,
)
from .history import History
from .models import Annotation, Rect
from .ocr import OcrText
from .pdf_core import PdfDocument
from .shape_detection import ShapeDetectionService


class _EnterAcceptTextEdit(QTextEdit):
    """Enterで決定、Shift+Enterで改行するテキスト入力。"""

    def __init__(self, dialog: QDialog, parent=None):
        super().__init__(parent)
        self._dialog = dialog

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self._dialog.accept()
            return
        super().keyPressEvent(event)


def edit_text_dialog(parent, title: str, initial: str) -> tuple[str, bool]:
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Enterで決定、Shift+Enterで改行"))
    editor = _EnterAcceptTextEdit(dialog)
    editor.setPlainText(initial)
    editor.selectAll()
    layout.addWidget(editor)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    editor.setFocus()
    ok = dialog.exec() == QDialog.DialogCode.Accepted
    return editor.toPlainText(), ok


class Canvas(QWidget):
    annotations_changed = Signal()
    selection_changed = Signal()
    editing_started = Signal()
    status_changed = Signal(str)

    def __init__(self, config: Config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.service = AnnotationService(config)
        self.history = History()
        self.document: PdfDocument | None = None
        self.page_index = 0
        self.zoom = float(config.get("viewer.initial_zoom", 1.0))
        self.selected_ids: set[str] = set()
        self.edit_mode = "size"  # size / angle
        self.pending_kind: str | None = None
        self.pending_shape_fit: str | None = None
        self._shape_preview: list = []
        self.transform_mode: str | None = None
        self.transform_points: list[tuple[float, float]] = []
        self.mirror_shape = True
        self.reference_line: tuple[tuple[float, float], tuple[float, float]] | None = None
        self.reference_point: tuple[float, float] | None = None
        self.pending_reference_line: tuple[tuple[float, float], tuple[float, float]] | None = None
        self.pending_reference_point: tuple[float, float] | None = None
        self._line_start_pdf: tuple[float, float] | None = None
        self._line_preview: dict | None = None
        self.clipboard: list[Annotation] = []
        self.pending_rectangle: dict | None = None
        self._page_pixmap: QPixmap | None = None
        self._font_cache: dict[tuple[str, int], QFont] = {}
        self._perf: dict | None = None
        self._paint_marks: list[tuple[str, float]] = []
        self._drag: dict | None = None
        self.setMinimumSize(700, 900)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        # 初回テキスト描画でフォント解決が走って数秒かかる場合があるため、
        # 起動時に既定フォントを一度だけ温めておく。
        try:
            warmup_font = QFont(
                str(config.get("annotation.font_family", "MS Pゴシック"))
            )
            warmup_font.setPixelSize(
                max(1, round(float(config.get("annotation.font_size_pt", 12))))
            )
            QFontMetricsF(warmup_font).horizontalAdvance("あa")
            warmup_pixmap = QPixmap(64, 32)
            warmup_painter = QPainter(warmup_pixmap)
            warmup_painter.setFont(warmup_font)
            warmup_painter.drawText(0, 16, "あa")
            warmup_painter.end()
            self._font_cache[
                (
                    str(config.get("annotation.font_family", "MS Pゴシック")),
                    max(1, round(float(config.get("annotation.font_size_pt", 12)))),
                )
            ] = warmup_font
        except Exception:
            pass

    @property
    def margin(self) -> float:
        return float(self.config.get("viewer.page_margin_px", 24))

    def set_document(self, document: PdfDocument) -> None:
        self.document = document
        self.page_index = 0
        self.selected_ids.clear()
        self.history = History()
        self.refresh_page()

    def refresh_page(self) -> None:
        self._page_pixmap = None
        if self.document:
            png = self.document.render_page_png(self.page_index, self.zoom)
            image = QImage.fromData(png)
            info = self.document.page_info(self.page_index)
            # 表示サイズへ一度だけ縮小してキャッシュする。再描画のたびに
            # 高解像度ページ画像全体を拡大縮小すると、大きな図面で数秒かかる。
            display_size = image.size()
            display_size.scale(
                max(1, round(info.width_pt * self.zoom)),
                max(1, round(info.height_pt * self.zoom)),
                Qt.AspectRatioMode.IgnoreAspectRatio,
            )
            self._page_pixmap = QPixmap.fromImage(
                image.scaled(
                    display_size,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self.setMinimumSize(
                int(info.width_pt * self.zoom + self.margin * 2),
                int(info.height_pt * self.zoom + self.margin * 2),
            )
        self.update()
        self.selection_changed.emit()

    def current_annotations(self, visible_only: bool = True) -> list[Annotation]:
        if not self.document:
            return []
        return [
            annotation
            for annotation in self.document.annotations
            if annotation.page_index == self.page_index
            and not annotation.deleted
            and (not visible_only or self.document.layers.is_visible(annotation.layer))
        ]

    def selectable_annotations(self) -> list[Annotation]:
        if not self.document:
            return []
        return [
            annotation
            for annotation in self.current_annotations()
            if self.document.layers.is_selectable(
                annotation.layer,
                exclude_hidden=bool(
                    self.config.get("layers.exclude_hidden_from_selection", True)
                ),
                exclude_locked=bool(
                    self.config.get("layers.exclude_locked_from_selection", True)
                ),
            )
        ]

    @property
    def in_work_mode(self) -> bool:
        """テキストや図形を選択してから編集終了までを作業モードと呼ぶ。"""
        return bool(self.selected_ids)

    def selected_annotations(self) -> list[Annotation]:
        return [
            annotation
            for annotation in self.current_annotations()
            if annotation.id in self.selected_ids
        ]

    def pdf_to_screen(self, x: float, y: float) -> QPointF:
        return QPointF(self.margin + x * self.zoom, self.margin + y * self.zoom)

    def screen_to_pdf(self, point: QPointF) -> tuple[float, float]:
        return (
            (point.x() - self.margin) / self.zoom,
            (point.y() - self.margin) / self.zoom,
        )

    def _perf_start(self, label: str) -> None:
        self._perf = {"label": label, "start": time.perf_counter(), "marks": []}

    def _perf_mark(self, name: str) -> None:
        if self._perf is not None:
            self._perf["marks"].append((name, time.perf_counter()))

    def _perf_finish_paint(self, exposed_width: int, exposed_height: int) -> None:
        if self._perf is None:
            return
        perf = self._perf
        self._perf = None
        now = time.perf_counter()
        parts = []
        previous = perf["start"]
        for name, stamp in perf["marks"]:
            parts.append(f"{name} {(stamp - previous) * 1000:.0f}ms")
            previous = stamp
        parts.append(f"描画 {(now - previous) * 1000:.0f}ms")
        if len(self._paint_marks) > 1:
            paint_parts = []
            paint_previous = self._paint_marks[0][1]
            for name, stamp in self._paint_marks[1:]:
                paint_parts.append(f"{name} {(stamp - paint_previous) * 1000:.0f}ms")
                paint_previous = stamp
            paint_parts.append(f"その他 {(now - paint_previous) * 1000:.0f}ms")
            parts.append("描画内訳[" + ", ".join(paint_parts) + "]")
        total = (now - perf["start"]) * 1000
        annotation_count = len(self.document.annotations) if self.document else 0
        pixmap_size = (
            f"{self._page_pixmap.width()}x{self._page_pixmap.height()}"
            if self._page_pixmap
            else "-"
        )
        message = (
            f"計測 {perf['label']}: 合計 {total:.0f}ms / "
            + " / ".join(parts)
            + f" / 注釈{annotation_count}件 / ページ画像 {pixmap_size}"
            + f" / 再描画 {exposed_width}x{exposed_height}"
            + f" / キャンバス {self.width()}x{self.height()}"
        )
        self.status_changed.emit(message)
        try:
            with open("perf.log", "a", encoding="utf-8-sig") as log:
                log.write(message + "\n")
        except OSError:
            pass

    def begin_change(self) -> None:
        if self.document:
            self.history.push(self.document.annotations)

    def mark_changed(
        self, dirty_pdf_rect: Rect | None = None, *, refresh_list: bool = True
    ) -> None:
        if dirty_pdf_rect is None:
            self.update()
        else:
            # 注釈周辺だけを再描画する。ページ全体を無効化すると、
            # 大きな図面では表示範囲外まで描き直して数秒かかる。
            pad = 24.0
            top_left = self.pdf_to_screen(
                dirty_pdf_rect.x - pad, dirty_pdf_rect.y - pad
            )
            bottom_right = self.pdf_to_screen(
                dirty_pdf_rect.x2 + pad, dirty_pdf_rect.y2 + pad
            )
            self.update(
                int(top_left.x()),
                int(top_left.y()),
                max(1, int(bottom_right.x() - top_left.x())),
                max(1, int(bottom_right.y() - top_left.y())),
            )
        if refresh_list:
            self.annotations_changed.emit()
        self.selection_changed.emit()

    def paintEvent(self, event) -> None:  # noqa: N802
        paint_started = time.perf_counter()
        self._paint_marks = [("開始", paint_started)]
        painter = QPainter(self)
        self._paint_marks.append(("QPainter生成", time.perf_counter()))
        painter.fillRect(event.rect(), QColor("#E5E7EB"))
        if not self.document or not self._page_pixmap:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "PDFを開いてください")
            return
        info = self.document.page_info(self.page_index)
        page_rect = QRectF(
            self.margin,
            self.margin,
            info.width_pt * self.zoom,
            info.height_pt * self.zoom,
        )
        # 再描画が必要な範囲だけを塗り、転送する。
        exposed = QRectF(event.rect()).intersected(page_rect)
        if not exposed.isEmpty():
            painter.fillRect(exposed, Qt.GlobalColor.white)
        if not exposed.isEmpty():
            source = QRectF(
                exposed.x() - page_rect.x(),
                exposed.y() - page_rect.y(),
                exposed.width(),
                exposed.height(),
            )
            painter.drawPixmap(exposed, self._page_pixmap, source)
        self._paint_marks.append(("ページ画像", time.perf_counter()))
        painter.setPen(QPen(QColor("#9CA3AF"), 1))
        painter.drawRect(page_rect)
        exposed_pdf = Rect(
            *self.screen_to_pdf(QPointF(event.rect().x(), event.rect().y())),
            event.rect().width() / max(self.zoom, 0.01),
            event.rect().height() / max(self.zoom, 0.01),
        )
        annotations = self.current_annotations()
        for annotation in annotations:
            if annotation_bounds(annotation).intersects(exposed_pdf):
                self._draw_annotation(painter, annotation)
        self._paint_marks.append(("注釈描画", time.perf_counter()))
        for annotation in annotations:
            if annotation.id in self.selected_ids and annotation_bounds(
                annotation
            ).intersects(exposed_pdf):
                self._draw_selection(painter, annotation)
        self._paint_marks.append(("選択描画", time.perf_counter()))
        for candidate in self._shape_preview:
            painter.save()
            painter.setPen(QPen(QColor("#DC2626"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(220, 38, 38, 30))
            top_left = self.pdf_to_screen(candidate.rect.x, candidate.rect.y)
            bottom_right = self.pdf_to_screen(candidate.rect.x2, candidate.rect.y2)
            painter.drawRect(QRectF(top_left, bottom_right))
            painter.restore()
        if self.reference_line:
            painter.save()
            painter.setPen(QPen(QColor("#DC2626"), 1.5, Qt.PenStyle.DashLine))
            painter.drawLine(
                self.pdf_to_screen(*self.reference_line[0]),
                self.pdf_to_screen(*self.reference_line[1]),
            )
            painter.restore()
        if self.reference_point:
            painter.save()
            point = self.pdf_to_screen(*self.reference_point)
            painter.setPen(QPen(QColor("#DC2626"), 1.5))
            painter.drawLine(point + QPointF(-8, 0), point + QPointF(8, 0))
            painter.drawLine(point + QPointF(0, -8), point + QPointF(0, 8))
            painter.restore()
        if self._line_preview:
            painter.save()
            painter.setPen(QPen(QColor("#DC2626"), 2, Qt.PenStyle.DashLine))
            painter.drawLine(
                self._line_preview["start_screen"],
                self._line_preview["current_screen"],
            )
            painter.setBrush(QColor("#DC2626"))
            painter.drawEllipse(self._line_preview["start_screen"], 3.5, 3.5)
            painter.drawEllipse(self._line_preview["current_screen"], 3.5, 3.5)
            painter.restore()
        if self._drag and self._drag.get("type") == "transform_line":
            painter.save()
            painter.setPen(QPen(QColor("#DC2626"), 2, Qt.PenStyle.DashLine))
            painter.drawLine(self._drag["start_screen"], self._drag["current_screen"])
            painter.setBrush(QColor("#DC2626"))
            painter.drawEllipse(self._drag["start_screen"], 3.5, 3.5)
            painter.drawEllipse(self._drag["current_screen"], 3.5, 3.5)
            painter.restore()
        if self._drag and self._drag.get("type") == "create":
            painter.save()
            painter.setPen(QPen(QColor("#2563EB"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            preview = QRectF(
                self._drag["start_screen"], self._drag["current_screen"]
            ).normalized()
            if self._drag.get("kind") == "ellipse":
                painter.drawEllipse(preview)
            else:
                painter.drawRect(preview)
            painter.restore()
        rectangle = self.pending_rectangle or (
            self._drag if self._drag and self._drag.get("type") == "rectangle" else None
        )
        if rectangle:
            start = rectangle["start_screen"]
            current = rectangle["current_screen"]
            crossing = current.x() < start.x()
            color = QColor(
                str(
                    self.config.get(
                        "interaction.crossing_selection_color"
                        if crossing
                        else "interaction.window_selection_color"
                    )
                )
            )
            pen = QPen(color, 1.5)
            if crossing:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(color.red(), color.green(), color.blue(), 35))
            painter.drawRect(QRectF(start, current).normalized())
            label = "Crossing" if crossing else "Window"
            painter.drawText(current + QPointF(8, -8), label)
        painter.end()
        if self._perf is not None:
            self._perf_finish_paint(event.rect().width(), event.rect().height())
        elif time.perf_counter() - paint_started > 0.5:
            self.status_changed.emit(
                f"計測 描画のみ {(time.perf_counter() - paint_started) * 1000:.0f}ms"
                f" / 再描画 {event.rect().width()}x{event.rect().height()}"
                f" / キャンバス {self.width()}x{self.height()}"
            )

    def _draw_annotation(self, painter: QPainter, annotation: Annotation) -> None:
        rect = annotation.rect
        center = self.pdf_to_screen(*rect.center)
        painter.save()
        painter.translate(center)
        painter.rotate(annotation.angle_degrees)
        painter.scale(self.zoom, self.zoom)
        local = QRectF(-rect.width / 2, -rect.height / 2, rect.width, rect.height)
        pen = QPen(QColor(annotation.border_color), annotation.border_width_pt)
        if annotation.border_style == "dashed":
            pen.setDashPattern([float(v) for v in self.config.get("annotation.dash_pattern_pt", [4, 2])])
        elif annotation.border_style == "dotted":
            pen.setDashPattern([float(v) for v in self.config.get("annotation.dot_pattern_pt", [0.5, 2])])
        if annotation.border_style == "none":
            pen.setStyle(Qt.PenStyle.NoPen)
        painter.setPen(pen)
        if annotation.background_transparent:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        else:
            painter.setBrush(QColor(annotation.background_color))
        if annotation.kind == "ellipse":
            painter.drawEllipse(local)
        elif annotation.kind in {"line", "polygon"} and annotation.points:
            points = [
                QPointF(x - rect.center[0], y - rect.center[1])
                for x, y in annotation.points
            ]
            if annotation.kind == "polygon":
                painter.drawPolygon(points)
            else:
                painter.drawPolyline(points)
        elif annotation.kind != "text" or annotation.border_style != "none" or not annotation.background_transparent:
            painter.drawRect(local)
        if annotation.kind in {"text", "textbox"}:
            font_key = (annotation.font_family, max(1, round(annotation.font_size_pt)))
            font = self._font_cache.get(font_key)
            if font is None:
                font = QFont(annotation.font_family)
                # ローカル座標はpt単位なので、文字もptをピクセル数として扱う。
                font.setPixelSize(font_key[1])
                self._font_cache[font_key] = font
            painter.setFont(font)
            painter.setPen(QColor(annotation.text_color))
            padding = float(self.config.get("annotation.text_padding_pt", 4))
            metrics = QFontMetricsF(font)
            lines = annotation.text.splitlines() or [""]
            available_width = max(1.0, local.width() - padding * 2)
            if any(
                metrics.horizontalAdvance(line) > available_width for line in lines
            ):
                text_rect = local.adjusted(padding, 0, -padding, 0)
                painter.drawText(
                    text_rect,
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                    | Qt.TextFlag.TextWordWrap,
                    annotation.text,
                )
            else:
                # フォントのascent/descentではなく、実際の字形の上下で中央に置く。
                # 「aaa」のような小文字だけでも上が空きすぎない。
                tight_rects = [metrics.tightBoundingRect(line or " ") for line in lines]
                line_gap = max(0.0, metrics.leading())
                total_height = sum(rect.height() for rect in tight_rects) + line_gap * (
                    len(lines) - 1
                )
                y = local.center().y() - total_height / 2
                for line, tight in zip(lines, tight_rects):
                    baseline = y - tight.y()
                    painter.drawText(
                        QPointF(local.x() + padding - tight.x(), baseline), line
                    )
                    y += tight.height() + line_gap
        painter.restore()

    def _handle_points(self, annotation: Annotation) -> dict[str, QPointF]:
        rect = annotation.rect
        local_points = {
            "nw": (rect.x, rect.y),
            "n": (rect.center[0], rect.y),
            "ne": (rect.x2, rect.y),
            "e": (rect.x2, rect.center[1]),
            "se": (rect.x2, rect.y2),
            "s": (rect.center[0], rect.y2),
            "sw": (rect.x, rect.y2),
            "w": (rect.x, rect.center[1]),
        }
        result = {}
        for name, point in local_points.items():
            rotated = rotate_point(point, rect.center, annotation.angle_degrees)
            result[name] = self.pdf_to_screen(*rotated)
        return result

    def _draw_selection(self, painter: QPainter, annotation: Annotation) -> None:
        bounds = annotation_bounds(annotation)
        top_left = self.pdf_to_screen(bounds.x, bounds.y)
        bottom_right = self.pdf_to_screen(bounds.x2, bounds.y2)
        painter.save()
        painter.setPen(QPen(QColor("#2563EB"), 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(top_left, bottom_right))
        handles = self._handle_points(annotation)
        size = float(self.config.get("interaction.handle_size_px", 9))
        painter.setPen(QPen(QColor("#1D4ED8"), 1.2))
        painter.setBrush(QColor("#FFFFFF"))
        for point in handles.values():
            if self.edit_mode == "angle":
                painter.drawEllipse(point, size / 2, size / 2)
            else:
                painter.drawRect(
                    QRectF(point.x() - size / 2, point.y() - size / 2, size, size)
                )
        if self.edit_mode == "angle":
            center = self.pdf_to_screen(*annotation.rect.center)
            painter.setBrush(QColor("#2563EB"))
            painter.drawEllipse(center, 3.5, 3.5)
            if self.config.get("rotation.show_angle", True):
                decimals = int(self.config.get("rotation.angle_decimal_places", 1))
                painter.setPen(QColor("#1E3A8A"))
                painter.drawText(
                    center + QPointF(10, -10),
                    f"{annotation.angle_degrees:.{decimals}f}°",
                )
        painter.restore()

    def _hit_handle(self, point: QPointF) -> tuple[Annotation, str] | None:
        selected = self.selected_annotations()
        if len(selected) != 1:
            return None
        annotation = selected[0]
        tolerance = float(self.config.get("interaction.handle_size_px", 9))
        for name, handle in self._handle_points(annotation).items():
            if (point - handle).manhattanLength() <= tolerance:
                return annotation, name
        return None

    def _hit_annotation(self, pdf_point: tuple[float, float]) -> Annotation | None:
        tolerance = float(self.config.get("interaction.hit_tolerance_px", 6)) / self.zoom
        for annotation in reversed(self.selectable_annotations()):
            if point_in_annotation(annotation, pdf_point[0], pdf_point[1], tolerance):
                return annotation
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.document or event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus()
        screen_point = event.position()
        pdf_point = self.screen_to_pdf(screen_point)
        modifiers = event.modifiers()
        if self.pending_kind in {"text", "textbox"}:
            kind = self.pending_kind
            self.pending_kind = None
            text, ok = edit_text_dialog(self, "注釈テキスト", "")
            if ok:
                self._perf_start("テキスト生成")
                width = float(self.config.get("annotation.new_width_pt", 180))
                height = float(self.config.get("annotation.new_height_pt", 48))
                rect = Rect(pdf_point[0], pdf_point[1], width, height)
                self.begin_change()
                self._perf_mark("履歴保存")
                annotation = self.service.create(self.page_index, kind, rect, text)
                annotation.layer = self.document.layers.active_layer
                self.document.annotations.append(annotation)
                self.selected_ids = {annotation.id}
                self.edit_mode = "size"
                self._perf_mark("注釈生成")
                self.mark_changed(annotation.rect)
                self._perf_mark("一覧・クイック編集更新")
            return
        if self.pending_shape_fit:
            self._drag = {
                "type": "shape_fit",
                "kind": self.pending_shape_fit,
                "start_pdf": pdf_point,
                "current_pdf": pdf_point,
                "start_screen": screen_point,
                "current_screen": screen_point,
            }
            return
        if self.pending_kind:
            self._drag = {
                "type": "create",
                "kind": self.pending_kind,
                "start_pdf": pdf_point,
                "current_pdf": pdf_point,
                "start_screen": screen_point,
                "current_screen": screen_point,
            }
            return
        if self.transform_mode:
            if self.transform_mode in {"mirror_line", "align_to_line"}:
                # 基準線はクリックで開始、もう一度クリックで線を描画する。
                # Enter前にクリックすると最初の線は消え、再描画開始になる。
                if self._line_start_pdf is None:
                    self.reference_line = None
                    self.pending_reference_line = None
                    self._line_start_pdf = pdf_point
                    self._line_preview = {
                        "start_screen": screen_point,
                        "current_screen": screen_point,
                    }
                    self.status_changed.emit(
                        "基準線の始点を置きました。もう一度クリックで終点"
                    )
                else:
                    line_a = self._line_start_pdf
                    line_b = pdf_point
                    length = math.hypot(
                        line_b[0] - line_a[0], line_b[1] - line_a[1]
                    )
                    if length < 1:
                        self.status_changed.emit(
                            "基準線が短すぎます。もう一度クリックしてください"
                        )
                        self.update()
                        return
                    if modifiers & Qt.KeyboardModifier.ShiftModifier:
                        snap = float(
                            self.config.get("rotation.shift_snap_degrees", 15)
                        )
                        angle = math.degrees(
                            math.atan2(line_b[1] - line_a[1], line_b[0] - line_a[0])
                        )
                        snapped = math.radians(snap_angle(angle, snap))
                        line_b = (
                            line_a[0] + length * math.cos(snapped),
                            line_a[1] + length * math.sin(snapped),
                        )
                    self.reference_line = (line_a, line_b)
                    self.pending_reference_line = (line_a, line_b)
                    self._line_start_pdf = None
                    self._line_preview = None
                    self.status_changed.emit(
                        "基準線を描画しました。Enterで決定、クリックで再描画、Escで中止"
                    )
                self.update()
                return
            if self.transform_mode in {"point_symmetry", "move_to_point"}:
                # 作成しただけでは実行せず、Enter押下まで置き直し可能にする。
                self.reference_point = pdf_point
                self.pending_reference_point = pdf_point
                self.status_changed.emit("基準点を作成しました。Enterで実行、クリックで置き直し、Escで中止")
                self.update()
                return
        if self.pending_rectangle:
            rectangle = self.pending_rectangle
            self.pending_rectangle = None
            self._update_rectangle_selection(rectangle, pdf_point, screen_point)
            distance = (screen_point - rectangle["start_screen"]).manhattanLength()
            if distance < 4 and not rectangle["additive"] and not rectangle["subtractive"]:
                self.selected_ids.clear()
                self.status_changed.emit("選択を解除しました")
            else:
                self.status_changed.emit(f"矩形選択を確定: {len(self.selected_ids)}件")
            self.edit_mode = "size"
            self.mark_changed()
            return
        handle = self._hit_handle(screen_point)
        if handle:
            annotation, handle_name = handle
            self.begin_change()
            self._drag = {
                "type": "angle" if self.edit_mode == "angle" else "resize",
                "annotation": annotation,
                "handle": handle_name,
                "start_pdf": pdf_point,
                "original": copy.deepcopy(annotation),
                "start_angle": math.degrees(
                    math.atan2(
                        pdf_point[1] - annotation.rect.center[1],
                        pdf_point[0] - annotation.rect.center[0],
                    )
                ),
                "moved": False,
            }
            return
        annotation = self._hit_annotation(pdf_point)
        was_selected = bool(annotation and annotation.id in self.selected_ids)
        if annotation:
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                if annotation.id not in self.selected_ids:
                    self.selected_ids.add(annotation.id)
            elif annotation.id not in self.selected_ids:
                self.selected_ids = {annotation.id}
                self.edit_mode = "size"
            self.begin_change()
            originals = {
                item.id: copy.deepcopy(item) for item in self.selected_annotations()
            }
            self._drag = {
                "type": "move",
                "start_pdf": pdf_point,
                "current_pdf": pdf_point,
                "annotation": annotation,
                "originals": originals,
                "was_selected": was_selected,
                "copied": False,
                "moved": False,
            }
        elif self.in_work_mode and not (
            modifiers & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier)
        ):
            # 作業モードから抜ける空白クリックはキャンセルのみ。
            # 矩形選択モードには入らない。
            self.selected_ids.clear()
            self.edit_mode = "size"
            self.status_changed.emit("作業モードを終了しました")
        else:
            if not (modifiers & Qt.KeyboardModifier.ShiftModifier):
                self.selected_ids.clear()
            self.pending_rectangle = {
                "type": "rectangle",
                "start_pdf": pdf_point,
                "current_pdf": pdf_point,
                "start_screen": screen_point,
                "current_screen": screen_point,
                "additive": bool(modifiers & Qt.KeyboardModifier.ShiftModifier),
                "subtractive": bool(modifiers & Qt.KeyboardModifier.AltModifier),
                "base_selection": set(self.selected_ids),
            }
            self.status_changed.emit("矩形選択を開始しました。もう一度クリックで確定、Escで中止")
        self.update()
        self.selection_changed.emit()

    def _update_rectangle_selection(self, rectangle, pdf_point, screen_point) -> None:
        rectangle["current_pdf"] = pdf_point
        rectangle["current_screen"] = screen_point
        start = rectangle["start_pdf"]
        selection = Rect(
            start[0], start[1], pdf_point[0] - start[0], pdf_point[1] - start[1]
        )
        crossing = pdf_point[0] < start[0]
        found = {
            annotation.id
            for annotation in select_by_rectangle(
                self.selectable_annotations(), selection, crossing
            )
        }
        if rectangle["subtractive"]:
            self.selected_ids = rectangle["base_selection"] - found
        elif rectangle["additive"]:
            self.selected_ids = rectangle["base_selection"] | found
        else:
            self.selected_ids = found
        self.edit_mode = "size"
        self.status_changed.emit(
            f"{'Crossing' if crossing else 'Window'}選択: {len(found)}件（クリックで確定）"
        )

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._line_start_pdf is not None and self.document:
            start_screen = self.pdf_to_screen(*self._line_start_pdf)
            current_screen = event.position()
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                pdf_point = self.screen_to_pdf(current_screen)
                line_a = self._line_start_pdf
                length = math.hypot(
                    pdf_point[0] - line_a[0], pdf_point[1] - line_a[1]
                )
                if length >= 1:
                    snap = float(self.config.get("rotation.shift_snap_degrees", 15))
                    angle = math.degrees(
                        math.atan2(pdf_point[1] - line_a[1], pdf_point[0] - line_a[0])
                    )
                    snapped = math.radians(snap_angle(angle, snap))
                    current_screen = self.pdf_to_screen(
                        line_a[0] + length * math.cos(snapped),
                        line_a[1] + length * math.sin(snapped),
                    )
            self._line_preview = {
                "start_screen": start_screen,
                "current_screen": current_screen,
            }
            self.update()
            return
        if self.pending_rectangle and self.document:
            self._update_rectangle_selection(
                self.pending_rectangle,
                self.screen_to_pdf(event.position()),
                event.position(),
            )
            self.mark_changed(refresh_list=False)
            return
        if not self._drag or not self.document:
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        screen_point = event.position()
        pdf_point = self.screen_to_pdf(screen_point)
        modifiers = event.modifiers()
        drag = self._drag
        drag["current_screen"] = screen_point
        drag["current_pdf"] = pdf_point
        if drag["type"] == "transform_line":
            line_a = drag["start_pdf"]
            line_b = drag["current_pdf"]
            length = math.hypot(line_b[0] - line_a[0], line_b[1] - line_a[1])
            if length < 1:
                self.status_changed.emit("基準線が短すぎます。ドラッグして引き直してください")
                self.update()
                return
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                snap = float(self.config.get("rotation.shift_snap_degrees", 15))
                angle = math.degrees(
                    math.atan2(line_b[1] - line_a[1], line_b[0] - line_a[0])
                )
                snapped = math.radians(snap_angle(angle, snap))
                line_b = (
                    line_a[0] + length * math.cos(snapped),
                    line_a[1] + length * math.sin(snapped),
                )
            # 作成しただけでは実行せず、Enter押下まで引き直し可能にする。
            self.reference_line = (line_a, line_b)
            self.pending_reference_line = (line_a, line_b)
            self.status_changed.emit("基準線を作成しました。Enterで実行、ドラッグで引き直し、Escで中止")
            self.update()
            return
        if drag["type"] == "create":
            # ドラッグ中はプレビューだけ。注釈生成はマウスを離したときに1回だけ行う。
            # 以前はmouseMoveのたびに注釈を生成していた。
            self.update()
            return
        if drag["type"] == "rectangle":
            start = drag["start_pdf"]
            current = drag["current_pdf"]
            screen_distance = (drag["current_screen"] - drag["start_screen"]).manhattanLength()
            if screen_distance < 4 and not drag["additive"] and not drag["subtractive"]:
                # 空白クリックは矩形選択ではなく選択解除として扱う。
                self.selected_ids.clear()
                self.edit_mode = "size"
                self.status_changed.emit("選択を解除しました")
                self.mark_changed()
                return
            selection = Rect(
                start[0], start[1], current[0] - start[0], current[1] - start[1]
            )
            crossing = current[0] < start[0]
            found = {
                annotation.id
                for annotation in select_by_rectangle(
                    self.selectable_annotations(), selection, crossing
                )
            }
            if drag["subtractive"]:
                self.selected_ids = drag["base_selection"] - found
            elif drag["additive"]:
                self.selected_ids = drag["base_selection"] | found
            else:
                self.selected_ids = found
            self.edit_mode = "size"
            self.status_changed.emit(
                f"{'Crossing' if crossing else 'Window'}選択: {len(found)}件"
            )
        elif drag["type"] == "move":
            dx = pdf_point[0] - drag["start_pdf"][0]
            dy = pdf_point[1] - drag["start_pdf"][1]
            if abs(dx) * self.zoom + abs(dy) * self.zoom < 3 and not drag["moved"]:
                return
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                if abs(dx) >= abs(dy):
                    dy = 0.0
                else:
                    dx = 0.0
            if (
                modifiers & Qt.KeyboardModifier.ControlModifier
                and not drag["copied"]
            ):
                clones = []
                for original in drag["originals"].values():
                    clone = copy.deepcopy(original)
                    clone.id = __import__("uuid").uuid4().hex
                    clone.source_xref = None
                    clone.dirty = True
                    clone.deleted = False
                    clones.append(clone)
                self.document.annotations.extend(clones)
                drag["originals"] = {
                    clone.id: copy.deepcopy(clone) for clone in clones
                }
                self.selected_ids = {clone.id for clone in clones}
                drag["copied"] = True
            by_id = {item.id: item for item in self.document.annotations}
            for annotation_id, original in drag["originals"].items():
                annotation = by_id.get(annotation_id)
                if annotation is None:
                    continue
                annotation.rect.x = original.rect.x + dx
                annotation.rect.y = original.rect.y + dy
                annotation.points = [
                    (x + dx, y + dy) for x, y in original.points
                ]
                annotation.dirty = True
            if not drag["moved"]:
                self.editing_started.emit()
            drag["moved"] = True
        elif drag["type"] in {"resize", "angle"}:
            annotation = drag["annotation"]
            original = drag["original"]
            if drag["type"] == "angle":
                center = original.rect.center
                current_angle = math.degrees(
                    math.atan2(pdf_point[1] - center[1], pdf_point[0] - center[0])
                )
                angle = original.angle_degrees + current_angle - drag["start_angle"]
                snap = float(
                    self.config.get(
                        "rotation.shift_snap_degrees"
                        if modifiers & Qt.KeyboardModifier.ShiftModifier
                        else "rotation.snap_degrees",
                        0,
                    )
                )
                set_annotation_angle_about_center(annotation, snap_angle(angle, snap))
            else:
                # 回転している注釈でも、中心基準のローカル座標で辺を動かす。
                center = original.rect.center
                local = rotate_point(pdf_point, center, -original.angle_degrees)
                start_local = rotate_point(
                    drag["start_pdf"], center, -original.angle_degrees
                )
                dx = local[0] - start_local[0]
                dy = local[1] - start_local[1]
                rect = copy.deepcopy(original.rect)
                handle = drag["handle"]
                if "e" in handle:
                    rect.width = max(5.0, original.rect.width + dx)
                if "s" in handle:
                    rect.height = max(5.0, original.rect.height + dy)
                if "w" in handle:
                    width = max(5.0, original.rect.width - dx)
                    rect.x = original.rect.x2 - width
                    rect.width = width
                if "n" in handle:
                    height = max(5.0, original.rect.height - dy)
                    rect.y = original.rect.y2 - height
                    rect.height = height
                annotation.rect = rect
            annotation.dirty = True
            if not drag["moved"]:
                self.editing_started.emit()
            drag["moved"] = True
        self.mark_changed(refresh_list=False)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        drag = self._drag
        self._drag = None
        if drag and drag.get("type") == "shape_fit" and self.document:
            start = drag["start_pdf"]
            current = self.screen_to_pdf(event.position())
            if abs(current[0] - start[0]) < 5 or abs(current[1] - start[1]) < 5:
                self.status_changed.emit(
                    "範囲をドラッグで指定してください。全体は「全体を選択」ボタン"
                )
                self.update()
                return
            region = Rect(
                min(start[0], current[0]),
                min(start[1], current[1]),
                abs(current[0] - start[0]),
                abs(current[1] - start[1]),
            )
            kind = drag["kind"]
            self.pending_shape_fit = None
            self.run_shape_fit(region, kind)
        elif drag and drag.get("type") == "create" and self.document:
            start = drag["start_pdf"]
            current = drag["current_pdf"]
            width = abs(current[0] - start[0])
            height = abs(current[1] - start[1])
            if width < 5:
                width = float(self.config.get("annotation.new_width_pt", 180))
            if height < 5:
                height = float(self.config.get("annotation.new_height_pt", 48))
            rect = Rect(
                min(start[0], current[0]), min(start[1], current[1]), width, height
            )
            text = ""
            if drag["kind"] in {"text", "textbox"}:
                text, ok = edit_text_dialog(self, "注釈テキスト", "")
                if not ok:
                    self.pending_kind = None
                    self.update()
                    return
            self.begin_change()
            annotation = self.service.create(
                self.page_index, drag["kind"], rect, text
            )
            annotation.layer = self.document.layers.active_layer
            self.document.annotations.append(annotation)
            self.selected_ids = {annotation.id}
            self.edit_mode = "size"
            self.pending_kind = None
            self.mark_changed(annotation.rect)
        elif drag and drag.get("type") in {"move", "resize", "angle"} and drag.get("moved"):
            self.annotations_changed.emit()
            self.update()
        elif drag and drag.get("type") == "rectangle":
            distance = (
                event.position() - drag["start_screen"]
            ).manhattanLength()
            if distance < 4 and not drag.get("additive") and not drag.get("subtractive"):
                self.selected_ids.clear()
                self.edit_mode = "size"
                self.status_changed.emit("選択を解除しました")
            self.mark_changed()
        elif drag and drag.get("type") == "move" and not drag.get("moved"):
            if self.history._undo:
                self.history._undo.pop()
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                annotation = drag.get("annotation")
                if annotation is not None and drag.get("was_selected"):
                    self.selected_ids.discard(annotation.id)
            elif drag.get("was_selected"):
                self.edit_mode = "angle" if self.edit_mode == "size" else "size"
                self.status_changed.emit(
                    "角度変更モード" if self.edit_mode == "angle" else "サイズ変更モード"
                )
            self.mark_changed()
        elif drag and drag.get("type") in {"resize", "angle"} and not drag.get("moved"):
            if self.history._undo:
                self.history._undo.pop()
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if not self.document:
            return
        annotation = self._hit_annotation(self.screen_to_pdf(event.position()))
        if annotation and annotation.kind in {"text", "textbox"}:
            text, ok = edit_text_dialog(self, "注釈テキスト", annotation.text)
            if ok:
                self.begin_change()
                annotation.text = text
                annotation.dirty = True
                self.selected_ids = {annotation.id}
                self.mark_changed(annotation.rect)

    def run_shape_fit(self, region: Rect, kind: str) -> None:
        if not self.document:
            return
        try:
            candidates = ShapeDetectionService(self.config).detect(
                self.document.doc[self.page_index], region
            )
        except Exception as error:
            self.status_changed.emit(f"図形検出に失敗しました: {error}")
            return
        if not candidates:
            self.status_changed.emit("図形を検出できませんでした")
            return
        # プレビュー表示してから、選んで実行する。
        self._shape_preview = candidates
        self.repaint()
        dialog = QDialog(self)
        dialog.setWindowTitle("図形追従プレビュー")
        layout = QVBoxLayout(dialog)
        layout.addWidget(
            QLabel(f"{len(candidates)}件検出。赤い破線が候補です。選んで実行してください。")
        )
        list_widget = QListWidget()
        list_widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for index, candidate in enumerate(candidates):
            rect = candidate.rect
            list_widget.addItem(
                f"{index + 1}. {rect.width:.0f}x{rect.height:.0f}pt "
                f"位置({rect.x:.0f}, {rect.y:.0f})"
            )
        list_widget.setCurrentRow(0)
        layout.addWidget(list_widget)
        buttons = QHBoxLayout()
        chosen: list[int] = []

        def execute_selected() -> None:
            chosen.extend(
                item.row() for item in list_widget.selectedItems()
            )
            dialog.accept()

        def execute_all() -> None:
            chosen.extend(range(len(candidates)))
            dialog.accept()

        for label, callback in [
            ("選択を実行", execute_selected),
            ("全件を実行", execute_all),
            ("キャンセル", dialog.reject),
        ]:
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.setDefault(False)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self._shape_preview = []
        if not accepted or not chosen:
            self.status_changed.emit("図形追従をキャンセルしました")
            self.update()
            return
        self.begin_change()
        self.document.layers.ensure("図形")
        created = []
        for index in chosen:
            annotation = self.service.create(
                self.page_index, kind, candidates[index].rect, ""
            )
            annotation.layer = "図形"
            self.document.annotations.append(annotation)
            created.append(annotation)
        self.selected_ids = {annotation.id for annotation in created}
        self.edit_mode = "size"
        self.status_changed.emit(f"図形追従: {len(created)}件フィットしました")
        self.mark_changed()

    def start_mirror_line(self, mirror_shape: bool) -> None:
        if not self.selected_annotations():
            self.status_changed.emit("先に注釈を選択してください")
            return
        self.mirror_shape = mirror_shape
        self.transform_mode = "mirror_line"
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.transform_points.clear()
        self.pending_reference_line = None
        self.pending_reference_point = None
        self.pending_reference_line = None
        self.pending_reference_point = None
        self.status_changed.emit("クリックで基準線の始点を置いてください")

    def start_point_symmetry(self, mirror_shape: bool) -> None:
        if not self.selected_annotations():
            self.status_changed.emit("先に注釈を選択してください")
            return
        self.mirror_shape = mirror_shape
        self.transform_mode = "point_symmetry"
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.transform_points.clear()
        self.pending_reference_line = None
        self.pending_reference_point = None
        self.status_changed.emit("クリックして基準点を作成してください。Enterで実行")

    def _apply_mirror_line(
        self, line_a: tuple[float, float], line_b: tuple[float, float]
    ) -> None:
        selected = self.selected_annotations()
        if not selected:
            return
        self.begin_change()
        mirror_annotations_across_line(selected, line_a, line_b, self.mirror_shape)
        self.reference_line = None
        self.pending_reference_line = None
        self.status_changed.emit(f"基準線ミラー移動: {len(selected)}件")
        self.mark_changed()

    def _apply_point_symmetry(self, center: tuple[float, float]) -> None:
        selected = self.selected_annotations()
        if not selected:
            return
        self.begin_change()
        point_symmetry_annotations(selected, center, self.mirror_shape)
        self.reference_point = None
        self.pending_reference_point = None
        self.status_changed.emit(f"点対称移動: {len(selected)}件")
        self.mark_changed()

    def start_move_to_point(self) -> None:
        if not self.selected_annotations():
            self.status_changed.emit("先に注釈を選択してください")
            return
        self.transform_mode = "move_to_point"
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.transform_points.clear()
        self.pending_reference_line = None
        self.pending_reference_point = None
        self.status_changed.emit("クリックして移動先の基準点を作成してください。Enterで実行")

    def start_align_to_line(self) -> None:
        if not self.selected_annotations():
            self.status_changed.emit("先に注釈を選択してください")
            return
        self.transform_mode = "align_to_line"
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.transform_points.clear()
        self.pending_reference_line = None
        self.pending_reference_point = None
        self.status_changed.emit("クリックで基準線の始点を置いてください")

    def _apply_move_to_point(self, point: tuple[float, float]) -> None:
        selected = self.selected_annotations()
        if not selected:
            return
        self.begin_change()
        move_group_center_to_point(selected, point)
        self.status_changed.emit(f"基準点へ移動: {len(selected)}件")
        self.reference_point = None
        self.pending_reference_point = None
        self.mark_changed()

    def _apply_align_to_line(
        self, line_a: tuple[float, float], line_b: tuple[float, float]
    ) -> None:
        selected = self.selected_annotations()
        if not selected:
            return
        self.begin_change()
        align_group_center_to_line(selected, line_a, line_b)
        self.status_changed.emit(f"基準線へ整列: {len(selected)}件")
        self.reference_line = None
        self.pending_reference_line = None
        self.mark_changed()

    def fit_selected_text(self) -> None:
        selected = [
            annotation
            for annotation in self.selected_annotations()
            if annotation.kind in {"text", "textbox"}
        ]
        if not selected:
            return
        self.begin_change()
        padding = float(self.config.get("annotation.text_padding_pt", 4))
        for annotation in selected:
            font = QFont(annotation.font_family)
            font.setPixelSize(max(1, round(annotation.font_size_pt)))
            metrics = QFontMetricsF(font)
            lines = annotation.text.splitlines() or [""]
            text_width = max(metrics.horizontalAdvance(line) for line in lines)
            line_height = metrics.lineSpacing()
            if self.config.get("annotation.fit_width", True):
                annotation.rect.width = text_width + padding * 2 + annotation.border_width_pt * 2
            if self.config.get("annotation.fit_height", True):
                tight_height = sum(
                    metrics.tightBoundingRect(line or " ").height() for line in lines
                ) + max(0.0, metrics.leading()) * (len(lines) - 1)
                annotation.rect.height = (
                    tight_height + padding + annotation.border_width_pt * 2
                )
            annotation.dirty = True
        self.mark_changed()

    def duplicate_selected(self) -> None:
        if not self.document or not self.selected_annotations():
            return
        self.begin_change()
        offset = float(self.config.get("annotation.duplicate_offset_pt", 12))
        clones = [annotation.clone(offset) for annotation in self.selected_annotations()]
        self.document.annotations.extend(clones)
        self.selected_ids = {clone.id for clone in clones}
        self.mark_changed()

    def delete_selected(self) -> None:
        if not self.selected_annotations():
            return
        self.begin_change()
        for annotation in self.selected_annotations():
            annotation.deleted = True
            annotation.dirty = True
        self.selected_ids.clear()
        self.mark_changed()

    def undo(self) -> None:
        if not self.document:
            return
        restored = self.history.undo(self.document.annotations)
        if restored is not None:
            self.document.annotations = restored
            self.selected_ids.intersection_update(
                {annotation.id for annotation in self.current_annotations()}
            )
            self.mark_changed()

    def redo(self) -> None:
        if not self.document:
            return
        restored = self.history.redo(self.document.annotations)
        if restored is not None:
            self.document.annotations = restored
            self.mark_changed()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.transform_mode = None
            self.transform_points.clear()
            self.pending_reference_line = None
            self.pending_reference_point = None
            self.reference_line = None
            self.reference_point = None
            self.pending_kind = None
            self.pending_shape_fit = None
            self.pending_rectangle = None
            self._line_start_pdf = None
            self._line_preview = None
            self._drag = None
            self.selected_ids.clear()
            self.edit_mode = "size"
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.status_changed.emit("選択を解除しました")
            self.mark_changed()
            self.update()
            return
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.transform_mode:
            mode = self.transform_mode
            if mode in {"mirror_line", "align_to_line"} and self.pending_reference_line:
                line_a, line_b = self.pending_reference_line
                self.transform_mode = None
                self.pending_reference_line = None
                self._line_start_pdf = None
                self._line_preview = None
                self.setCursor(Qt.CursorShape.ArrowCursor)
                if mode == "mirror_line":
                    self._apply_mirror_line(line_a, line_b)
                else:
                    self._apply_align_to_line(line_a, line_b)
                return
            if mode in {"point_symmetry", "move_to_point"} and self.pending_reference_point:
                point = self.pending_reference_point
                self.transform_mode = None
                self.pending_reference_point = None
                self.setCursor(Qt.CursorShape.ArrowCursor)
                if mode == "point_symmetry":
                    self._apply_point_symmetry(point)
                else:
                    self._apply_move_to_point(point)
                return
            self.status_changed.emit("先に基準線または基準点を作成してください")
            return
        selected = self.selected_annotations()
        modifiers = event.modifiers()
        key = event.key()
        if key == Qt.Key.Key_Delete:
            self.delete_selected()
            return
        if modifiers & Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_C:
            self.clipboard = [copy.deepcopy(annotation) for annotation in selected]
            return
        if modifiers & Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_V:
            if self.document and self.clipboard:
                self.begin_change()
                offset = float(self.config.get("annotation.duplicate_offset_pt", 12))
                clones = []
                for annotation in self.clipboard:
                    clone = annotation.clone(offset)
                    clone.page_index = self.page_index
                    clones.append(clone)
                self.document.annotations.extend(clones)
                self.selected_ids = {clone.id for clone in clones}
                self.mark_changed()
            return
        if not selected:
            super().keyPressEvent(event)
            return
        directions = {
            Qt.Key.Key_Left: (-1, 0),
            Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1),
            Qt.Key.Key_Down: (0, 1),
        }
        if key in directions:
            dx, dy = directions[key]
            self.begin_change()
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                step = float(
                    self.config.get(
                        "interaction.resize_large_step_pt"
                        if modifiers & Qt.KeyboardModifier.ShiftModifier
                        else "interaction.resize_step_pt",
                        1,
                    )
                )
                for annotation in selected:
                    annotation.rect.width = max(5, annotation.rect.width + dx * step)
                    annotation.rect.height = max(5, annotation.rect.height + dy * step)
                    annotation.dirty = True
            else:
                step = float(
                    self.config.get(
                        "interaction.nudge_large_pt"
                        if modifiers & Qt.KeyboardModifier.ShiftModifier
                        else "interaction.nudge_pt",
                        1,
                    )
                )
                for annotation in selected:
                    annotation.rect.x += dx * step
                    annotation.rect.y += dy * step
                    annotation.points = [
                        (x + dx * step, y + dy * step) for x, y in annotation.points
                    ]
                    annotation.dirty = True
            self.mark_changed()
            return
        super().keyPressEvent(event)


OFFICE_THEME_COLORS = [
    "#FFFFFF", "#000000", "#E7E6E6", "#44546A", "#4472C4",
    "#ED7D31", "#A5A5A5", "#FFC000", "#5B9BD5", "#70AD47",
]
OFFICE_STANDARD_COLORS = [
    "#C00000", "#FF0000", "#FFC000", "#FFFF00", "#92D050",
    "#00B050", "#00B0F0", "#0070C0", "#002060", "#7030A0",
]


class ColorPalettePopup(QFrame):
    """Office風カラーパレット。テーマ色・標準色・その他の色。"""

    def __init__(self, parent, on_color, allow_no_fill=False, on_no_fill=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("QFrame { background: white; border: 1px solid #9CA3AF; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        if allow_no_fill:
            no_fill = QPushButton("塗りつぶしなし")
            no_fill.clicked.connect(lambda: (on_no_fill(), self.close()))
            layout.addWidget(no_fill)
        layout.addWidget(QLabel("テーマの色"))
        layout.addLayout(self._grid(OFFICE_THEME_COLORS, on_color))
        layout.addWidget(QLabel("標準の色"))
        layout.addLayout(self._grid(OFFICE_STANDARD_COLORS, on_color))
        custom = QPushButton("その他の色...")
        custom.clicked.connect(lambda: self._custom(on_color))
        layout.addWidget(custom)

    def _grid(self, colors, on_color):
        grid = QGridLayout()
        grid.setSpacing(2)
        for index, color in enumerate(colors):
            button = QPushButton()
            button.setFixedSize(20, 20)
            button.setToolTip(color)
            button.setStyleSheet(
                f"background: {color}; border: 1px solid #9CA3AF;"
            )
            button.clicked.connect(
                lambda _checked=False, c=color: (on_color(c), self.close())
            )
            grid.addWidget(button, index // 10, index % 10)
        return grid

    def _custom(self, on_color):
        color = QColorDialog.getColor(QColor("#FFFFFF"), self)
        if color.isValid():
            on_color(color.name().upper())
        self.close()


class QuickEditPanel(QFrame):
    def __init__(self, canvas: Canvas, parent: QWidget | None = None):
        super().__init__(parent)
        self.canvas = canvas
        self._suppressed_selection: frozenset[str] | None = None
        canvas.editing_started.connect(self._suppress_until_reselect)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("QFrame { background: white; border: 1px solid #9CA3AF; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        self.font_size = QDoubleSpinBox()
        self.font_size.setRange(1, 200)
        self.font_size.setSuffix(" pt")
        self.font_size.valueChanged.connect(self._font_size_changed)
        layout.addWidget(QLabel("文字"))
        layout.addWidget(self.font_size)
        self.text_color_button = QPushButton("文字色")
        self.background_button = QPushButton("塗りつぶし")
        self.border_color_button = QPushButton("枠線")
        self.text_color_button.clicked.connect(lambda: self._choose_color("text_color"))
        self.background_button.clicked.connect(lambda: self._choose_color("background_color"))
        self.border_color_button.clicked.connect(lambda: self._choose_color("border_color"))
        layout.addWidget(self.text_color_button)
        layout.addWidget(self.background_button)
        layout.addWidget(self.border_color_button)
        self.border_style = QComboBox()
        self.border_style.addItems(["none", "solid", "dashed", "dotted"])
        self.border_style.currentTextChanged.connect(self._border_style_changed)
        layout.addWidget(self.border_style)
        fit_button = QPushButton("文字にフィット")
        fit_button.clicked.connect(canvas.fit_selected_text)
        layout.addWidget(fit_button)
        duplicate_button = QPushButton("複製")
        duplicate_button.clicked.connect(canvas.duplicate_selected)
        layout.addWidget(duplicate_button)
        delete_button = QPushButton("削除")
        delete_button.clicked.connect(canvas.delete_selected)
        layout.addWidget(delete_button)
        self.hide()

    def _suppress_until_reselect(self) -> None:
        self._suppressed_selection = frozenset(self.canvas.selected_ids)
        self.hide()

    def refresh(self) -> None:
        selected = self.canvas.selected_annotations()
        if not selected:
            self._suppressed_selection = None
            self.hide()
            return
        if self._suppressed_selection is not None:
            if frozenset(self.canvas.selected_ids) == self._suppressed_selection:
                self.hide()
                return
            self._suppressed_selection = None
        first = selected[0]
        self.font_size.blockSignals(True)
        self.font_size.setValue(first.font_size_pt)
        self.font_size.blockSignals(False)
        self.border_style.blockSignals(True)
        self.border_style.setCurrentText(first.border_style)
        self.border_style.blockSignals(False)
        bounds = annotation_bounds(first)
        point = self.canvas.pdf_to_screen(bounds.x, bounds.y)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            x = max(4, min(int(point.x()), parent.width() - self.width() - 4))
            y = max(4, int(point.y()) - self.height() - 8)
            self.move(x, y)
        self.show()
        self.raise_()

    def _apply(self, updater) -> None:
        selected = self.canvas.selected_annotations()
        if not selected:
            return
        self.canvas.begin_change()
        for annotation in selected:
            updater(annotation)
            annotation.dirty = True
        self.canvas.mark_changed()

    def _font_size_changed(self, value: float) -> None:
        self._apply(lambda annotation: setattr(annotation, "font_size_pt", value))

    def _border_style_changed(self, value: str) -> None:
        self._apply(lambda annotation: setattr(annotation, "border_style", value))

    def _choose_color(self, field: str) -> None:
        selected = self.canvas.selected_annotations()
        if not selected:
            return

        def apply_color(color: str) -> None:
            def update(annotation) -> None:
                setattr(annotation, field, color)
                if field == "background_color":
                    annotation.background_transparent = False

            self._apply(update)

        def apply_no_fill() -> None:
            self._apply(
                lambda annotation: setattr(
                    annotation, "background_transparent", True
                )
            )

        button = {
            "text_color": self.text_color_button,
            "background_color": self.background_button,
            "border_color": self.border_color_button,
        }[field]
        popup = ColorPalettePopup(
            self,
            apply_color,
            allow_no_fill=field == "background_color",
            on_no_fill=apply_no_fill,
        )
        popup.move(button.mapToGlobal(button.rect().bottomLeft()))
        popup.show()


class TextResultsDialog(QDialog):
    def __init__(self, window: "MainWindow", results: list[OcrText], title: str):
        super().__init__(window)
        self.window = window
        self.results = results
        self.setWindowTitle(title)
        self.resize(720, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                f"{len(results)}件。普通のテキストエディタのように編集できます。"
                "1行が1注釈になります。"
            )
        )
        # 結果全体を1つのテキストエディタで編集する。
        self.editor = QTextEdit()
        self.editor.setPlainText("\n".join(item.text for item in results))
        self.editor.setTabChangesFocus(False)
        layout.addWidget(self.editor, 1)
        options = QHBoxLayout()
        options.addWidget(QLabel("注釈の種類"))
        self.kind_combo = QComboBox()
        self.kind_combo.addItems(["textbox", "text"])
        options.addWidget(self.kind_combo)
        options.addWidget(QLabel("出力方向"))
        self.direction_combo = QComboBox()
        self.direction_combo.addItems(["right", "below", "left", "above"])
        default_direction = str(
            window.config.get("ocr.annotation_direction", "right")
        )
        if default_direction in ["right", "below", "left", "above"]:
            self.direction_combo.setCurrentText(default_direction)
        options.addWidget(self.direction_combo)
        layout.addLayout(options)
        buttons = QHBoxLayout()
        for label, callback in [
            ("選択を注釈として生成", self._output_annotations),
            ("全件を注釈として生成", self._output_all),
            ("選択をコピー", self._copy_selected),
            ("透明テキスト層付きで書き出し", self._export_text_layer),
            ("閉じる", self.close),
        ]:
            button = QPushButton(label)
            # Enterで出力されないよう、既定ボタンにしない。出力はボタン押下のみ。
            button.setAutoDefault(False)
            button.setDefault(False)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def _editor_lines(self) -> list[tuple[int, str]]:
        """編集欄の各行を (元の結果index, 文字) で返す。"""
        lines = self.editor.toPlainText().splitlines()
        result: list[tuple[int, str]] = []
        for line_index, line in enumerate(lines):
            if not line.strip():
                continue
            source_index = min(line_index, len(self.results) - 1) if self.results else 0
            result.append((source_index, line))
        return result

    def _sync_edits(self) -> None:
        # 透明テキスト層書き出し用に、行と元の結果を対応付けて反映する。
        for source_index, line in self._editor_lines():
            if 0 <= source_index < len(self.results):
                self.results[source_index].text = line

    def _selected_results(self) -> list[OcrText]:
        cursor = self.editor.textCursor()
        if not cursor.hasSelection():
            return []
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        text = self.editor.toPlainText()
        start_line = text[:start].count("\n")
        end_line = text[:end].count("\n")
        selected = []
        for line_index, (source_index, line) in enumerate(self._editor_lines()):
            # 空行を除いた行番号と元の行番号がずれる場合があるため、
            # 選択範囲内の行を文字位置で判定する。
            pass
        # 行単位で選択範囲と重なるものを取る。
        offset = 0
        for line_index, line in enumerate(text.splitlines()):
            line_start = offset
            line_end = offset + len(line)
            offset = line_end + 1
            if not line.strip():
                continue
            if line_end >= start and line_start <= end:
                source_index = (
                    min(line_index, len(self.results) - 1) if self.results else 0
                )
                base = self.results[source_index]
                selected.append(
                    OcrText(
                        text=line,
                        rect=base.rect,
                        confidence=base.confidence,
                        source=base.source,
                    )
                )
        return selected

    def _all_results(self) -> list[OcrText]:
        text = self.editor.toPlainText()
        results = []
        for line_index, line in enumerate(text.splitlines()):
            if not line.strip():
                continue
            source_index = (
                min(line_index, len(self.results) - 1) if self.results else 0
            )
            base = self.results[source_index]
            # 元の結果より行が増えた分は、下へずらして配置する。
            extra = max(0, line_index - (len(self.results) - 1))
            rect = Rect(
                base.rect.x,
                base.rect.y + extra * (base.rect.height + 8),
                base.rect.width,
                base.rect.height,
            )
            results.append(
                OcrText(
                    text=line,
                    rect=rect,
                    confidence=base.confidence,
                    source=base.source,
                )
            )
        return results

    def _output(self, results: list[OcrText]) -> None:
        if not results or not self.window.document:
            return
        canvas = self.window.canvas
        canvas.begin_change()
        gap = float(self.window.config.get("ocr.annotation_gap_pt", 8))
        width = float(self.window.config.get("annotation.new_width_pt", 180))
        height = float(self.window.config.get("annotation.new_height_pt", 48))
        direction = self.direction_combo.currentText()
        created = []
        self.window.document.layers.ensure("OCR")
        for item in results:
            # 改行されたら、行ごとに別な注釈として出力する。
            lines = [line for line in item.text.splitlines() if line.strip()]
            if not lines:
                lines = [item.text]
            for line_index, line in enumerate(lines):
                offset_y = line_index * (height + gap)
                if direction == "right":
                    x, y = item.rect.x2 + gap, item.rect.y + offset_y
                elif direction == "below":
                    x, y = item.rect.x, item.rect.y2 + gap + offset_y
                elif direction == "left":
                    x, y = item.rect.x - gap - width, item.rect.y + offset_y
                else:
                    x, y = item.rect.x, item.rect.y - gap - height + offset_y
                annotation = canvas.service.create(
                    canvas.page_index,
                    self.kind_combo.currentText(),
                    Rect(max(0.0, x), max(0.0, y), width, height),
                    line,
                )
                annotation.layer = "OCR"
                self.window.document.annotations.append(annotation)
                created.append(annotation)
        canvas.selected_ids = {annotation.id for annotation in created}
        canvas.mark_changed()
        self.window._refresh_annotation_list()
        self.window._refresh_layer_list()
        self.window.statusBar().showMessage(f"注釈を{len(created)}件出力しました")

    def _output_annotations(self) -> None:
        self._output(self._selected_results())

    def _output_all(self) -> None:
        self._output(self._all_results())

    def _copy_selected(self) -> None:
        text = "\n".join(item.text for item in self._selected_results())
        if text:
            QApplication.clipboard().setText(text)

    def _export_text_layer(self) -> None:
        self._sync_edits()
        if not self.window.document:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "透明テキスト層付きで書き出し",
            str(
                self.window.document.path.with_name(
                    self.window.document.path.stem + "-ocr.pdf"
                )
            ),
            "PDFファイル (*.pdf)",
        )
        if not filename:
            return
        try:
            self.window.document.export_with_text_layer(
                Path(filename), self.window.canvas.page_index, self.results
            )
        except Exception as error:
            QMessageBox.critical(self, "書き出せません", str(error))
            return
        self.window.statusBar().showMessage("透明テキスト層付きPDFを書き出しました")


class MainWindow(QMainWindow):
    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.document: PdfDocument | None = None
        self.setWindowTitle("PDF注釈リーダー")
        self.resize(1200, 900)
        self.canvas = Canvas(config)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.canvas)
        self.scroll.setWidgetResizable(False)
        self.setCentralWidget(self.scroll)
        self.quick_edit = QuickEditPanel(self.canvas, self.scroll.viewport())
        self.canvas.selection_changed.connect(self._selection_changed)
        self.canvas.annotations_changed.connect(self._refresh_annotation_list)
        self.canvas.status_changed.connect(self.statusBar().showMessage)

        toolbar = QToolBar("メイン")
        self.addToolBar(toolbar)
        self._add_action(toolbar, "開く", self.open_file, QKeySequence.StandardKey.Open)
        self._add_action(toolbar, "保存", self.save_file, QKeySequence.StandardKey.Save)
        self._add_action(toolbar, "別名保存", self.save_as)
        self._add_action(toolbar, "固定版書き出し", self.export_fixed)
        toolbar.addSeparator()
        self._add_action(toolbar, "前ページ", lambda: self.change_page(-1))
        self.page_label = QLabel("0 / 0")
        toolbar.addWidget(self.page_label)
        self._add_action(toolbar, "次ページ", lambda: self.change_page(1))
        toolbar.addSeparator()
        self._add_action(toolbar, "縮小", lambda: self.change_zoom(0.8))
        self._add_action(toolbar, "拡大", lambda: self.change_zoom(1.25))
        toolbar.addSeparator()
        self._add_action(toolbar, "テキスト", lambda: self.start_create("text"))
        self._add_action(toolbar, "テキストボックス", lambda: self.start_create("textbox"))
        self._add_action(toolbar, "長方形", lambda: self.start_create("rectangle"))
        self._add_action(toolbar, "楕円", lambda: self.start_create("ellipse"))
        self._add_action(
            toolbar, "図形追従（長方形）", lambda: self.start_shape_fit("rectangle")
        )
        self._add_action(
            toolbar, "図形追従（楕円）", lambda: self.start_shape_fit("ellipse")
        )
        self._add_action(toolbar, "全体を選択", self.shape_fit_whole_page)
        toolbar.addSeparator()
        self.mirror_shape_checkbox = QCheckBox("図形もミラー")
        self.mirror_shape_checkbox.setChecked(True)
        toolbar.addWidget(self.mirror_shape_checkbox)
        self._add_action(
            toolbar,
            "基準線ミラー",
            lambda: self.canvas.start_mirror_line(self.mirror_shape_checkbox.isChecked()),
        )
        self._add_action(
            toolbar,
            "点対称",
            lambda: self.canvas.start_point_symmetry(self.mirror_shape_checkbox.isChecked()),
        )
        self._add_action(toolbar, "基準点へ移動", self.canvas.start_move_to_point)
        self._add_action(toolbar, "基準線へ整列", self.canvas.start_align_to_line)
        toolbar.addSeparator()
        self._add_action(toolbar, "文字抽出", self.extract_text)
        self._add_action(toolbar, "OCR", self.run_ocr)
        toolbar.addSeparator()
        self._add_action(toolbar, "元に戻す", self.canvas.undo, QKeySequence.StandardKey.Undo)
        self._add_action(toolbar, "やり直す", self.canvas.redo, QKeySequence.StandardKey.Redo)

        dock = QDockWidget("注釈一覧", self)
        self.annotation_list = QListWidget()
        self.annotation_list.itemClicked.connect(self._annotation_list_clicked)
        dock.setWidget(self.annotation_list)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)

        layer_dock = QDockWidget("レイヤー", self)
        layer_widget = QWidget()
        layer_layout = QVBoxLayout(layer_widget)
        self.layer_list = QListWidget()
        self.layer_list.itemClicked.connect(self._layer_clicked)
        self.layer_list.itemChanged.connect(self._layer_item_changed)
        layer_layout.addWidget(self.layer_list)
        layer_buttons = QHBoxLayout()
        for label, callback in [
            ("追加", self._add_layer),
            ("名前変更", self._rename_layer),
            ("単独表示", self._solo_layer),
            ("全表示", self._show_all_layers),
            ("ロック切替", self._toggle_layer_lock),
            ("選択を移動", self._move_selected_to_layer),
            ("削除", self._remove_layer),
        ]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            layer_buttons.addWidget(button)
        layer_layout.addLayout(layer_buttons)
        layer_dock.setWidget(layer_widget)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, layer_dock)
        self.statusBar().showMessage("PDFを開いてください")

    def _add_action(self, toolbar: QToolBar, text: str, callback, shortcut=None) -> QAction:
        action = QAction(text, self)
        action.triggered.connect(callback)
        if shortcut:
            action.setShortcut(shortcut)
        toolbar.addAction(action)
        return action

    def open_file(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "PDFを開く", "", "PDFファイル (*.pdf)"
        )
        if filename:
            self.load_file(Path(filename))

    def load_file(self, path: Path) -> None:
        try:
            document = PdfDocument(path, self.config)
        except Exception as error:
            QMessageBox.critical(self, "PDFを開けません", str(error))
            return
        if self.document:
            self.document.close()
        self.document = document
        self.canvas.set_document(document)
        self.setWindowTitle(f"PDF注釈リーダー - {path.name}")
        self._update_page_label()
        self._refresh_annotation_list()
        self._refresh_layer_list()
        message = f"{path.name} を開きました"
        if document.backup_path:
            message += f" / バックアップ: {document.backup_path.name}"
        self.statusBar().showMessage(message)

    def save_file(self) -> None:
        if not self.document:
            return
        try:
            self.document.save()
        except Exception as error:
            QMessageBox.critical(self, "保存できません", str(error))
            return
        self.canvas.refresh_page()
        self._refresh_annotation_list()
        message = "保存しました"
        if self.document.font_warning:
            message += f"（{self.document.font_warning}）"
        self.statusBar().showMessage(message)

    def save_as(self) -> None:
        if not self.document:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "別名保存", str(self.document.path), "PDFファイル (*.pdf)"
        )
        if not filename:
            return
        try:
            self.document.save(Path(filename))
        except Exception as error:
            QMessageBox.critical(self, "保存できません", str(error))
            return
        self.statusBar().showMessage("別名保存しました")

    def change_page(self, delta: int) -> None:
        if not self.document:
            return
        self.canvas.page_index = max(
            0, min(self.document.page_count - 1, self.canvas.page_index + delta)
        )
        self.canvas.selected_ids.clear()
        self.canvas.refresh_page()
        self._update_page_label()

    def change_zoom(self, factor: float) -> None:
        minimum = float(self.config.get("viewer.min_zoom", 0.1))
        maximum = float(self.config.get("viewer.max_zoom", 8.0))
        self.canvas.zoom = max(minimum, min(maximum, self.canvas.zoom * factor))
        self.canvas.refresh_page()

    def start_shape_fit(self, kind: str) -> None:
        self.canvas.pending_shape_fit = kind
        self.statusBar().showMessage(
            "範囲をドラッグで指定してください。全体は「全体を選択」ボタン"
        )

    def shape_fit_whole_page(self) -> None:
        if not self.document:
            return
        kind = self.canvas.pending_shape_fit or "rectangle"
        self.canvas.pending_shape_fit = None
        info = self.document.page_info(self.canvas.page_index)
        self.canvas.run_shape_fit(
            Rect(0, 0, info.width_pt, info.height_pt), kind
        )

    def start_create(self, kind: str) -> None:
        self.canvas.pending_kind = kind
        self.statusBar().showMessage("ページ上をクリックまたはドラッグして注釈を配置")

    def _update_page_label(self) -> None:
        if self.document:
            self.page_label.setText(
                f"{self.canvas.page_index + 1} / {self.document.page_count}"
            )

    def extract_text(self) -> None:
        if not self.document:
            return
        results = self.document.extract_text(self.canvas.page_index)
        if not results:
            QMessageBox.information(
                self,
                "文字抽出",
                "このページに既存テキスト層がありません。OCRを使ってください。",
            )
            return
        TextResultsDialog(self, results, "既存文字の抽出結果").exec()

    def run_ocr(self) -> None:
        if not self.document:
            return
        if (
            self.config.get("ocr.warn_existing_text_layer", True)
            and self.document.extract_text(self.canvas.page_index)
        ):
            answer = QMessageBox.question(
                self,
                "OCR",
                "このページには既存テキスト層があります。OCRを続けますか？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.statusBar().showMessage("OCR実行中...")
        QApplication.processEvents()
        try:
            results = self.document.ocr_page(self.canvas.page_index)
        except Exception as error:
            QMessageBox.critical(self, "OCRできません", str(error))
            return
        if not results:
            QMessageBox.information(self, "OCR", "文字を検出できませんでした。")
            return
        TextResultsDialog(self, results, "OCR結果").exec()

    def export_fixed(self) -> None:
        if not self.document:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "固定版書き出し",
            str(self.document.path.with_name(self.document.path.stem + "-fixed.pdf")),
            "PDFファイル (*.pdf)",
        )
        if not filename:
            return
        try:
            self.document.export_fixed(Path(filename))
        except Exception as error:
            QMessageBox.critical(self, "書き出せません", str(error))
            return
        self.statusBar().showMessage("固定版を書き出しました（表示中レイヤーのみ平坦化）")

    def _refresh_layer_list(self) -> None:
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        if self.document:
            for layer in self.document.layers.layers:
                mark = "● " if layer.name == self.document.layers.active_layer else "○ "
                lock = " [ロック]" if layer.locked else ""
                item = QListWidgetItem(f"{mark}{layer.name}{lock}")
                item.setData(Qt.ItemDataRole.UserRole, layer.name)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked
                )
                self.layer_list.addItem(item)
        self.layer_list.blockSignals(False)

    def _selected_layer_name(self) -> str | None:
        item = self.layer_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _layer_clicked(self, item: QListWidgetItem) -> None:
        if not self.document:
            return
        self.document.layers.active_layer = item.data(Qt.ItemDataRole.UserRole)
        self._refresh_layer_list()
        self.statusBar().showMessage(
            f"アクティブレイヤー: {self.document.layers.active_layer}"
        )

    def _layer_item_changed(self, item: QListWidgetItem) -> None:
        if not self.document:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        self.document.layers.set_visible(
            name, item.checkState() == Qt.CheckState.Checked
        )
        self.canvas.selected_ids = {
            annotation.id
            for annotation in self.canvas.selected_annotations()
            if self.document.layers.is_visible(annotation.layer)
        }
        self.canvas.update()
        self._refresh_annotation_list()

    def _add_layer(self) -> None:
        if not self.document:
            return
        name, ok = QInputDialog.getText(self, "レイヤー追加", "レイヤー名")
        if ok and name.strip():
            self.document.layers.add(name.strip())
            self._refresh_layer_list()

    def _rename_layer(self) -> None:
        if not self.document:
            return
        old = self._selected_layer_name()
        if not old:
            return
        name, ok = QInputDialog.getText(self, "レイヤー名変更", "新しい名前", text=old)
        if ok and name.strip() and self.document.layers.rename(old, name.strip()):
            for annotation in self.document.annotations:
                if annotation.layer == old:
                    annotation.layer = name.strip()
                    annotation.dirty = True
            self._refresh_layer_list()
            self._refresh_annotation_list()

    def _solo_layer(self) -> None:
        if not self.document:
            return
        name = self._selected_layer_name()
        if name:
            self.document.layers.solo(name)
            self.canvas.selected_ids.clear()
            self.canvas.update()
            self._refresh_layer_list()

    def _show_all_layers(self) -> None:
        if not self.document:
            return
        self.document.layers.show_all()
        self.canvas.update()
        self._refresh_layer_list()

    def _toggle_layer_lock(self) -> None:
        if not self.document:
            return
        name = self._selected_layer_name()
        if name:
            layer = self.document.layers.ensure(name)
            self.document.layers.set_locked(name, not layer.locked)
            self.canvas.selected_ids.clear()
            self.canvas.update()
            self._refresh_layer_list()

    def _move_selected_to_layer(self) -> None:
        if not self.document:
            return
        name = self._selected_layer_name()
        if not name:
            return
        self.canvas.begin_change()
        for annotation in self.canvas.selected_annotations():
            annotation.layer = name
            annotation.dirty = True
        self.canvas.mark_changed()
        self._refresh_annotation_list()

    def _remove_layer(self) -> None:
        if not self.document:
            return
        name = self._selected_layer_name()
        if not name:
            return
        destination = self.document.layers.remove(name)
        if destination is None:
            self.statusBar().showMessage("最後のレイヤーは削除できません")
            return
        for annotation in self.document.annotations:
            if annotation.layer == name:
                annotation.layer = destination
                annotation.dirty = True
        self.canvas.update()
        self._refresh_layer_list()
        self._refresh_annotation_list()

    def _selection_changed(self) -> None:
        self.quick_edit.refresh()
        self._update_page_label()

    def _refresh_annotation_list(self) -> None:
        self.annotation_list.setUpdatesEnabled(False)
        try:
            self._refresh_annotation_list_inner()
        finally:
            self.annotation_list.setUpdatesEnabled(True)

    def _refresh_annotation_list_inner(self) -> None:
        self.annotation_list.clear()
        if not self.document:
            return
        for annotation in self.document.annotations:
            if annotation.deleted:
                continue
            label = annotation.text.replace("\n", " ")[:30] or annotation.kind
            item = QListWidgetItem(
                f"p.{annotation.page_index + 1} [{annotation.layer}/{annotation.kind}] {label}"
            )
            item.setData(Qt.ItemDataRole.UserRole, annotation.id)
            self.annotation_list.addItem(item)

    def _annotation_list_clicked(self, item: QListWidgetItem) -> None:
        if not self.document:
            return
        annotation_id = item.data(Qt.ItemDataRole.UserRole)
        for annotation in self.document.annotations:
            if annotation.id == annotation_id:
                self.canvas.page_index = annotation.page_index
                self.canvas.selected_ids = {annotation.id}
                self.canvas.refresh_page()
                break

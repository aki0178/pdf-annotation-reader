from __future__ import annotations

from .config import Config
from .models import Annotation, Rect


class AnnotationService:
    """注釈の生成と初期書式を担当する。PDF形式やUI状態には触れない。"""

    def __init__(self, config: Config):
        self.config = config

    def create(self, page_index: int, kind: str, rect: Rect, text: str = "") -> Annotation:
        transparent = kind == "text" or bool(
            self.config.get("annotation.background_transparent", False)
        )
        return Annotation(
            page_index=page_index,
            rect=rect,
            kind=kind,
            text=text,
            font_family=str(self.config.get("annotation.font_family")),
            font_size_pt=float(self.config.get("annotation.font_size_pt")),
            text_color=str(self.config.get("annotation.text_color")),
            background_color=str(self.config.get("annotation.background_color")),
            background_transparent=transparent,
            border_color=str(self.config.get("annotation.border_color")),
            border_width_pt=float(self.config.get("annotation.border_width_pt")),
            border_style="none" if kind == "text" else str(self.config.get("annotation.border_style")),
            layer=str(self.config.get("layers.default_layer", "注釈")),
        )

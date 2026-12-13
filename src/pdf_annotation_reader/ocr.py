from __future__ import annotations

from dataclasses import dataclass

from .models import Rect


@dataclass
class OcrText:
    text: str
    rect: Rect
    confidence: float


class OcrService:
    """OCR・文字抽出モジュールの境界。

    第5段階でTesseract連携を実装する。結果データだけを返し、
    注釈生成はAnnotationService側で行う。
    """

    def recognize_page(self, page_index: int) -> list[OcrText]:
        raise NotImplementedError("OCRは第5段階で実装します")

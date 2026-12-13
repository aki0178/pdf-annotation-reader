from __future__ import annotations

from dataclasses import dataclass, field

from .models import Rect


@dataclass
class ShapeCandidate:
    rect: Rect
    points: list[tuple[float, float]] = field(default_factory=list)
    score: float = 1.0


class ShapeDetectionService:
    """図形検出・図形追従モジュールの境界。

    第6段階でベクター検出とOpenCVによる輪郭検出を実装する。
    """

    def detect(self, page_index: int, region: Rect) -> list[ShapeCandidate]:
        raise NotImplementedError("図形検出は第6段階で実装します")

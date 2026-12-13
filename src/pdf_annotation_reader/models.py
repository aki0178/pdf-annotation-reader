from __future__ import annotations

import copy
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Rect:
    """PDF座標（pt、ページ左上原点）での矩形。"""

    x: float
    y: float
    width: float
    height: float

    @property
    def x2(self) -> float:
        return self.x + self.width

    @property
    def y2(self) -> float:
        return self.y + self.height

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)

    def contains(self, px: float, py: float, tolerance: float = 0) -> bool:
        return (
            self.x - tolerance <= px <= self.x2 + tolerance
            and self.y - tolerance <= py <= self.y2 + tolerance
        )

    def intersects(self, other: "Rect") -> bool:
        return not (
            self.x2 < other.x
            or other.x2 < self.x
            or self.y2 < other.y
            or other.y2 < self.y
        )

    def contains_rect(self, other: "Rect") -> bool:
        return (
            self.x <= other.x
            and self.y <= other.y
            and self.x2 >= other.x2
            and self.y2 >= other.y2
        )

    def normalized(self) -> "Rect":
        x = min(self.x, self.x2)
        y = min(self.y, self.y2)
        return Rect(x, y, abs(self.width), abs(self.height))

    def copy(self) -> "Rect":
        return copy.deepcopy(self)


@dataclass
class Annotation:
    page_index: int
    rect: Rect
    kind: str = "textbox"  # text / textbox / rectangle / ellipse / line / polygon
    text: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    angle_degrees: float = 0.0
    font_family: str = "MS Pゴシック"
    font_size_pt: float = 12.0
    text_color: str = "#000000"
    background_color: str = "#FFFFCC"
    background_transparent: bool = False
    border_color: str = "#0000FF"
    border_width_pt: float = 1.0
    border_style: str = "solid"  # none / solid / dashed / dotted
    layer: str = "注釈"
    points: list[tuple[float, float]] = field(default_factory=list)
    source_xref: int | None = None
    dirty: bool = True
    deleted: bool = False

    def clone(self, offset_pt: float = 0) -> "Annotation":
        cloned = copy.deepcopy(self)
        cloned.id = uuid.uuid4().hex
        cloned.rect.x += offset_pt
        cloned.rect.y += offset_pt
        cloned.points = [(x + offset_pt, y + offset_pt) for x, y in self.points]
        cloned.source_xref = None
        cloned.dirty = True
        cloned.deleted = False
        return cloned

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Annotation":
        rect = data.pop("rect")
        if isinstance(rect, dict):
            data["rect"] = Rect(**rect)
        return cls(**data)

from __future__ import annotations

from dataclasses import dataclass, field

import fitz

from .config import Config
from .models import Rect


@dataclass
class ShapeCandidate:
    rect: Rect
    points: list[tuple[float, float]] = field(default_factory=list)
    score: float = 1.0


class ShapeDetectionService:
    """図形検出・図形追従モジュール。

    ベクター図面では線画パスの外接範囲を、画像では二値化した
    連結成分の外接範囲を候補として返す。UI状態は持たない。
    """

    def __init__(self, config: Config):
        self.config = config

    def detect(self, page: fitz.Page, region: Rect) -> list[ShapeCandidate]:
        candidates = self._detect_vector(page, region)
        if candidates:
            return candidates
        return self._detect_raster(page, region)

    def _with_margin(self, rect: Rect) -> Rect:
        margin = float(self.config.get("shape_detection.margin_pt", 2.0))
        return Rect(
            rect.x - margin,
            rect.y - margin,
            rect.width + margin * 2,
            rect.height + margin * 2,
        )

    def _detect_vector(self, page: fitz.Page, region: Rect) -> list[ShapeCandidate]:
        merge_distance = float(
            self.config.get("shape_detection.merge_distance_pt", 3.0)
        )
        min_area = float(self.config.get("shape_detection.min_area_pt2", 20.0))
        max_area = float(self.config.get("shape_detection.max_area_pt2", 100000.0))
        rects: list[Rect] = []
        for drawing in page.get_drawings():
            bounds = drawing.get("rect")
            if bounds is None:
                continue
            rect = Rect(
                bounds.x0,
                bounds.y0,
                max(0.0, bounds.x1 - bounds.x0),
                max(0.0, bounds.y1 - bounds.y0),
            )
            if rect.width < 1 or rect.height < 1:
                continue
            if not rect.intersects(region):
                continue
            if (
                rect.width > page.rect.width * 0.95
                and rect.height > page.rect.height * 0.95
            ):
                continue
            rects.append(rect)
        if not rects:
            return []
        groups: list[Rect] = []
        for rect in rects:
            merged = rect
            changed = True
            while changed:
                changed = False
                rest: list[Rect] = []
                for group in groups:
                    expanded = Rect(
                        group.x - merge_distance,
                        group.y - merge_distance,
                        group.width + merge_distance * 2,
                        group.height + merge_distance * 2,
                    )
                    if expanded.intersects(merged):
                        merged = Rect(
                            min(group.x, merged.x),
                            min(group.y, merged.y),
                            max(group.x2, merged.x2) - min(group.x, merged.x),
                            max(group.y2, merged.y2) - min(group.y, merged.y),
                        )
                        changed = True
                    else:
                        rest.append(group)
                groups = rest
            groups.append(merged)
        candidates = []
        for group in groups:
            area = group.width * group.height
            if area < min_area or area > max_area:
                continue
            if not group.intersects(region):
                continue
            candidates.append(ShapeCandidate(rect=self._with_margin(group)))
        candidates.sort(
            key=lambda item: item.rect.width * item.rect.height, reverse=True
        )
        return candidates

    def _detect_raster(self, page: fitz.Page, region: Rect) -> list[ShapeCandidate]:
        dpi = float(self.config.get("shape_detection.render_dpi", 300))
        threshold = int(self.config.get("shape_detection.threshold", 180))
        clip = fitz.Rect(region.x, region.y, region.x2, region.y2) & page.rect
        if clip.is_empty:
            return []
        pixmap = page.get_pixmap(
            matrix=fitz.Matrix(dpi / 72, dpi / 72), clip=clip, alpha=False
        )
        width, height = pixmap.width, pixmap.height
        samples = pixmap.samples
        channels = pixmap.n
        step = max(1, max(width, height) // 800)
        grid_w = (width + step - 1) // step
        grid_h = (height + step - 1) // step
        dark = bytearray(grid_w * grid_h)
        for gy in range(grid_h):
            y = min(height - 1, gy * step)
            row = y * width * channels
            for gx in range(grid_w):
                x = min(width - 1, gx * step)
                offset = row + x * channels
                gray = sum(samples[offset : offset + 3]) / 3
                if gray < threshold:
                    dark[gy * grid_w + gx] = 1
        visited = bytearray(grid_w * grid_h)
        candidates: list[ShapeCandidate] = []
        scale = 72.0 / dpi * step
        min_area = float(self.config.get("shape_detection.min_area_pt2", 20.0))
        for start in range(grid_w * grid_h):
            if not dark[start] or visited[start]:
                continue
            stack = [start]
            visited[start] = 1
            min_x = max_x = start % grid_w
            min_y = max_y = start // grid_w
            count = 0
            while stack:
                current = stack.pop()
                count += 1
                cx, cy = current % grid_w, current // grid_w
                min_x, max_x = min(min_x, cx), max(max_x, cx)
                min_y, max_y = min(min_y, cy), max(max_y, cy)
                for nx, ny in (
                    (cx - 1, cy),
                    (cx + 1, cy),
                    (cx, cy - 1),
                    (cx, cy + 1),
                ):
                    if 0 <= nx < grid_w and 0 <= ny < grid_h:
                        neighbor = ny * grid_w + nx
                        if dark[neighbor] and not visited[neighbor]:
                            visited[neighbor] = 1
                            stack.append(neighbor)
            rect = Rect(
                clip.x0 + min_x * scale,
                clip.y0 + min_y * scale,
                max(1.0, (max_x - min_x + 1) * scale),
                max(1.0, (max_y - min_y + 1) * scale),
            )
            if rect.width * rect.height < min_area:
                continue
            candidates.append(
                ShapeCandidate(rect=self._with_margin(rect), score=float(count))
            )
        candidates.sort(
            key=lambda item: item.rect.width * item.rect.height, reverse=True
        )
        return candidates

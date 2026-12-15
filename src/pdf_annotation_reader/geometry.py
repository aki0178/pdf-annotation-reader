from __future__ import annotations

import math

from .models import Annotation, Rect


def rotate_point(
    point: tuple[float, float], center: tuple[float, float], angle_degrees: float
) -> tuple[float, float]:
    angle = math.radians(angle_degrees)
    x, y = point
    cx, cy = center
    dx, dy = x - cx, y - cy
    return (
        cx + dx * math.cos(angle) - dy * math.sin(angle),
        cy + dx * math.sin(angle) + dy * math.cos(angle),
    )


def annotation_corners(annotation: Annotation) -> list[tuple[float, float]]:
    rect = annotation.rect
    corners = [
        (rect.x, rect.y),
        (rect.x2, rect.y),
        (rect.x2, rect.y2),
        (rect.x, rect.y2),
    ]
    if annotation.angle_degrees:
        center = rect.center
        corners = [rotate_point(point, center, annotation.angle_degrees) for point in corners]
    return corners


def annotation_bounds(annotation: Annotation) -> Rect:
    if not annotation.angle_degrees and not annotation.points:
        return annotation.rect
    corners = annotation_corners(annotation)
    xs = [point[0] for point in corners]
    ys = [point[1] for point in corners]
    return Rect(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def point_in_annotation(annotation: Annotation, px: float, py: float, tolerance: float = 0) -> bool:
    if annotation.angle_degrees:
        center = annotation.rect.center
        px, py = rotate_point((px, py), center, -annotation.angle_degrees)
    return annotation.rect.contains(px, py, tolerance)


def select_by_rectangle(
    annotations: list[Annotation], selection: Rect, crossing: bool
) -> list[Annotation]:
    selection = selection.normalized()
    selected: list[Annotation] = []
    for annotation in annotations:
        bounds = annotation_bounds(annotation)
        if crossing:
            if selection.intersects(bounds):
                selected.append(annotation)
        elif selection.contains_rect(bounds):
            selected.append(annotation)
    return selected


def snap_angle(angle_degrees: float, snap_degrees: float) -> float:
    if snap_degrees <= 0:
        return angle_degrees
    return round(angle_degrees / snap_degrees) * snap_degrees


def mirror_point_across_line(
    point: tuple[float, float],
    line_a: tuple[float, float],
    line_b: tuple[float, float],
) -> tuple[float, float]:
    ax, ay = line_a
    bx, by = line_b
    px, py = point
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return point
    t = ((px - ax) * dx + (py - ay) * dy) / length2
    projection = (ax + t * dx, ay + t * dy)
    return (2 * projection[0] - px, 2 * projection[1] - py)


def point_symmetry(
    point: tuple[float, float], center: tuple[float, float]
) -> tuple[float, float]:
    return (2 * center[0] - point[0], 2 * center[1] - point[1])


def set_annotation_angle_about_center(annotation: Annotation, angle_degrees: float) -> None:
    """対象注釈の中心を固定したまま角度だけを変更する。"""
    center = annotation.rect.center
    annotation.angle_degrees = angle_degrees % 360
    annotation.rect.x = center[0] - annotation.rect.width / 2
    annotation.rect.y = center[1] - annotation.rect.height / 2


def _move_annotation_center(annotation: Annotation, new_center: tuple[float, float]) -> None:
    old_center = annotation.rect.center
    dx = new_center[0] - old_center[0]
    dy = new_center[1] - old_center[1]
    annotation.rect.x += dx
    annotation.rect.y += dy
    annotation.points = [(x + dx, y + dy) for x, y in annotation.points]


def _reset_points_bounds(annotation: Annotation) -> None:
    if not annotation.points:
        return
    xs = [point[0] for point in annotation.points]
    ys = [point[1] for point in annotation.points]
    annotation.rect = Rect(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    annotation.angle_degrees = 0


def mirror_annotations_across_line(
    annotations: list[Annotation],
    line_a: tuple[float, float],
    line_b: tuple[float, float],
    mirror_shape: bool,
) -> None:
    """複数注釈を基準線に対してミラー移動する。

    mirror_shape=False の場合は位置だけを反転し、図形の向きは保つ。
    テキストの文字自体は鏡文字にしない。
    """
    line_angle = math.degrees(math.atan2(line_b[1] - line_a[1], line_b[0] - line_a[0]))
    for annotation in annotations:
        new_center = mirror_point_across_line(annotation.rect.center, line_a, line_b)
        if mirror_shape and annotation.kind in {"line", "polygon"} and annotation.points:
            annotation.points = [
                mirror_point_across_line(point, line_a, line_b)
                for point in annotation.points
            ]
            _reset_points_bounds(annotation)
        else:
            _move_annotation_center(annotation, new_center)
            if mirror_shape:
                annotation.angle_degrees = (2 * line_angle - annotation.angle_degrees) % 360
                if annotation.kind in {"text", "textbox", "rectangle", "ellipse"}:
                    # 文字は鏡文字にせず、読める向きへ正規化する。
                    annotation.angle_degrees %= 180
        annotation.dirty = True


def point_symmetry_annotations(
    annotations: list[Annotation],
    center: tuple[float, float],
    mirror_shape: bool,
) -> None:
    """複数注釈を基準点に対して点対称移動する。"""
    for annotation in annotations:
        new_center = point_symmetry(annotation.rect.center, center)
        if mirror_shape and annotation.kind in {"line", "polygon"} and annotation.points:
            annotation.points = [point_symmetry(point, center) for point in annotation.points]
            _reset_points_bounds(annotation)
        else:
            _move_annotation_center(annotation, new_center)
            if mirror_shape and annotation.kind not in {"text", "textbox", "rectangle", "ellipse"}:
                annotation.angle_degrees = (annotation.angle_degrees + 180) % 360
        annotation.dirty = True


def translate_annotations(
    annotations: list[Annotation], dx: float, dy: float
) -> None:
    for annotation in annotations:
        annotation.rect.x += dx
        annotation.rect.y += dy
        annotation.points = [(x + dx, y + dy) for x, y in annotation.points]
        annotation.dirty = True


def group_bounds(annotations: list[Annotation]) -> Rect:
    bounds = [annotation_bounds(annotation) for annotation in annotations]
    x = min(rect.x for rect in bounds)
    y = min(rect.y for rect in bounds)
    x2 = max(rect.x2 for rect in bounds)
    y2 = max(rect.y2 for rect in bounds)
    return Rect(x, y, x2 - x, y2 - y)


def move_group_center_to_point(
    annotations: list[Annotation], point: tuple[float, float]
) -> None:
    center = group_bounds(annotations).center
    translate_annotations(annotations, point[0] - center[0], point[1] - center[1])


def align_group_center_to_line(
    annotations: list[Annotation],
    line_a: tuple[float, float],
    line_b: tuple[float, float],
) -> None:
    center = group_bounds(annotations).center
    ax, ay = line_a
    bx, by = line_b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return
    t = ((center[0] - ax) * dx + (center[1] - ay) * dy) / length2
    projection = (ax + t * dx, ay + t * dy)
    translate_annotations(
        annotations, projection[0] - center[0], projection[1] - center[1]
    )

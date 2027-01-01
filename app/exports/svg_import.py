from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path


NUMBER_RE = re.compile(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")
COMMAND_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]")


def _numbers(text: str) -> list[float]:
    return [float(match.group(0)) for match in NUMBER_RE.finditer(text or "")]


def _parse_svg_length(value: str | None) -> float | None:
    if not value:
        return None
    match = re.match(r"\s*([-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$", value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    factors = {
        "": 25.4 / 96.0,
        "mm": 1.0,
        "cm": 10.0,
        "in": 25.4,
        "pt": 25.4 / 72.0,
        "pc": 25.4 / 6.0,
        "px": 25.4 / 96.0,
    }
    if unit not in factors:
        return None
    return number * factors[unit]


def _identity() -> tuple[float, float, float, float, float, float]:
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _multiply(
    left: tuple[float, float, float, float, float, float],
    right: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = left
    a2, b2, c2, d2, e2, f2 = right
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_matrix(
    matrix: tuple[float, float, float, float, float, float],
    point: tuple[float, float],
) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    x, y = point
    return (a * x + c * y + e, b * x + d * y + f)


def _parse_transform(value: str | None) -> tuple[float, float, float, float, float, float]:
    matrix = _identity()
    if not value:
        return matrix
    for match in re.finditer(r"([a-zA-Z]+)\s*\(([^)]*)\)", value):
        name = match.group(1).lower()
        values = _numbers(match.group(2))
        if name == "matrix" and len(values) >= 6:
            local = tuple(values[:6])
        elif name == "translate" and values:
            tx = values[0]
            ty = values[1] if len(values) > 1 else 0.0
            local = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif name == "scale" and values:
            sx = values[0]
            sy = values[1] if len(values) > 1 else sx
            local = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif name == "rotate" and values:
            angle = math.radians(values[0])
            cos_a = math.cos(angle)
            sin_a = math.sin(angle)
            cx = values[1] if len(values) > 2 else 0.0
            cy = values[2] if len(values) > 2 else 0.0
            local = (
                cos_a,
                sin_a,
                -sin_a,
                cos_a,
                cx - cos_a * cx + sin_a * cy,
                cy - sin_a * cx - cos_a * cy,
            )
        elif name == "skewx" and values:
            local = (1.0, 0.0, math.tan(math.radians(values[0])), 1.0, 0.0, 0.0)
        elif name == "skewy" and values:
            local = (1.0, math.tan(math.radians(values[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        matrix = _multiply(matrix, local)
    return matrix


def _line_point(
    current: tuple[float, float],
    target: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    return (current[0] + (target[0] - current[0]) * t, current[1] + (target[1] - current[1]) * t)


def _quad_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    u = 1.0 - t
    return (
        u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
        u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1],
    )


def _cubic_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    u = 1.0 - t
    return (
        u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
        u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1],
    )


def _arc_points(
    start: tuple[float, float],
    rx: float,
    ry: float,
    x_axis_rotation: float,
    large_arc: float,
    sweep: float,
    end: tuple[float, float],
) -> list[tuple[float, float]]:
    rx = abs(rx)
    ry = abs(ry)
    if rx <= 1e-9 or ry <= 1e-9 or start == end:
        return [end]
    phi = math.radians(x_axis_rotation)
    cos_phi = math.cos(phi)
    sin_phi = math.sin(phi)
    dx = (start[0] - end[0]) / 2.0
    dy = (start[1] - end[1]) / 2.0
    x1 = cos_phi * dx + sin_phi * dy
    y1 = -sin_phi * dx + cos_phi * dy
    lambda_value = (x1 * x1) / (rx * rx) + (y1 * y1) / (ry * ry)
    if lambda_value > 1.0:
        scale = math.sqrt(lambda_value)
        rx *= scale
        ry *= scale
    numerator = max(0.0, rx * rx * ry * ry - rx * rx * y1 * y1 - ry * ry * x1 * x1)
    denominator = rx * rx * y1 * y1 + ry * ry * x1 * x1
    coefficient = 0.0
    if denominator > 1e-12:
        coefficient = math.sqrt(numerator / denominator)
        if bool(large_arc) == bool(sweep):
            coefficient = -coefficient
    cx1 = coefficient * (rx * y1 / ry)
    cy1 = coefficient * (-ry * x1 / rx)
    cx = cos_phi * cx1 - sin_phi * cy1 + (start[0] + end[0]) / 2.0
    cy = sin_phi * cx1 + cos_phi * cy1 + (start[1] + end[1]) / 2.0

    def vector_angle(ux, uy, vx, vy):
        dot = ux * vx + uy * vy
        length = math.hypot(ux, uy) * math.hypot(vx, vy)
        if length <= 1e-12:
            return 0.0
        angle = math.acos(max(-1.0, min(1.0, dot / length)))
        if ux * vy - uy * vx < 0:
            angle = -angle
        return angle

    ux = (x1 - cx1) / rx
    uy = (y1 - cy1) / ry
    vx = (-x1 - cx1) / rx
    vy = (-y1 - cy1) / ry
    theta_start = vector_angle(1.0, 0.0, ux, uy)
    delta = vector_angle(ux, uy, vx, vy)
    if not bool(sweep) and delta > 0:
        delta -= 2 * math.pi
    elif bool(sweep) and delta < 0:
        delta += 2 * math.pi
    steps = max(4, min(64, int(abs(delta) / (math.pi / 16.0)) + 1))
    points: list[tuple[float, float]] = []
    for step in range(1, steps + 1):
        angle = theta_start + delta * step / steps
        x = cos_phi * rx * math.cos(angle) - sin_phi * ry * math.sin(angle) + cx
        y = sin_phi * rx * math.cos(angle) + cos_phi * ry * math.sin(angle) + cy
        points.append((x, y))
    points[-1] = end
    return points


def _parse_path_data(data: str) -> list[list[tuple[float, float]]]:
    tokens = re.findall(
        r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?",
        data or "",
    )
    index = 0
    command = None
    current = (0.0, 0.0)
    subpath_start = (0.0, 0.0)
    last_control: tuple[float, float] | None = None
    subpaths: list[list[tuple[float, float]]] = []
    current_points: list[tuple[float, float]] = []

    def finish_subpath():
        nonlocal current_points
        if len(current_points) >= 2:
            subpaths.append(current_points)
        current_points = []

    def read_number() -> float:
        nonlocal index
        if index >= len(tokens):
            raise ValueError("svg_path_invalid")
        token = tokens[index]
        index += 1
        return float(token)

    def has_number() -> bool:
        return index < len(tokens) and not COMMAND_RE.fullmatch(tokens[index])

    while index < len(tokens):
        token = tokens[index]
        if COMMAND_RE.fullmatch(token):
            command = token
            index += 1
        elif command is None:
            raise ValueError("svg_path_invalid")

        if command in {"M", "m"}:
            if not has_number():
                raise ValueError("svg_path_invalid")
            x = read_number()
            y = read_number()
            target = (x, y) if command == "M" else (current[0] + x, current[1] + y)
            finish_subpath()
            current = target
            subpath_start = target
            current_points = [target]
            command = "L" if command == "M" else "l"
            last_control = None
        elif command in {"L", "l"}:
            x = read_number()
            y = read_number()
            target = (x, y) if command == "L" else (current[0] + x, current[1] + y)
            current_points.append(target)
            current = target
            last_control = None
        elif command in {"H", "h"}:
            x = read_number()
            target = (x, current[1]) if command == "H" else (current[0] + x, current[1])
            current_points.append(target)
            current = target
            last_control = None
        elif command in {"V", "v"}:
            y = read_number()
            target = (current[0], y) if command == "V" else (current[0], current[1] + y)
            current_points.append(target)
            current = target
            last_control = None
        elif command in {"C", "c"}:
            x1, y1, x2, y2, x, y = (read_number() for _ in range(6))
            if command == "c":
                p1 = (current[0] + x1, current[1] + y1)
                p2 = (current[0] + x2, current[1] + y2)
                target = (current[0] + x, current[1] + y)
            else:
                p1, p2, target = (x1, y1), (x2, y2), (x, y)
            for step in range(1, 13):
                current_points.append(_cubic_point(current, p1, p2, target, step / 12.0))
            current = target
            last_control = p2
        elif command in {"S", "s"}:
            x2, y2, x, y = (read_number() for _ in range(4))
            if last_control is None:
                p1 = current
            else:
                p1 = (2 * current[0] - last_control[0], 2 * current[1] - last_control[1])
            if command == "s":
                p2 = (current[0] + x2, current[1] + y2)
                target = (current[0] + x, current[1] + y)
            else:
                p2, target = (x2, y2), (x, y)
            for step in range(1, 13):
                current_points.append(_cubic_point(current, p1, p2, target, step / 12.0))
            current = target
            last_control = p2
        elif command in {"Q", "q"}:
            x1, y1, x, y = (read_number() for _ in range(4))
            if command == "q":
                p1 = (current[0] + x1, current[1] + y1)
                target = (current[0] + x, current[1] + y)
            else:
                p1, target = (x1, y1), (x, y)
            for step in range(1, 13):
                current_points.append(_quad_point(current, p1, target, step / 12.0))
            current = target
            last_control = p1
        elif command in {"T", "t"}:
            x, y = read_number(), read_number()
            if last_control is None:
                p1 = current
            else:
                p1 = (2 * current[0] - last_control[0], 2 * current[1] - last_control[1])
            target = (x, y) if command == "T" else (current[0] + x, current[1] + y)
            for step in range(1, 13):
                current_points.append(_quad_point(current, p1, target, step / 12.0))
            current = target
            last_control = p1
        elif command in {"A", "a"}:
            rx, ry, x_axis_rotation, large_arc, sweep, x, y = (
                read_number() for _ in range(7)
            )
            target = (x, y) if command == "A" else (current[0] + x, current[1] + y)
            current_points.extend(
                _arc_points(
                    current,
                    rx,
                    ry,
                    x_axis_rotation,
                    large_arc,
                    sweep,
                    target,
                )
            )
            current = target
            last_control = None
        elif command in {"Z", "z"}:
            if current_points:
                if current_points[-1] != subpath_start:
                    current_points.append(subpath_start)
                finish_subpath()
            current = subpath_start
            last_control = None
            command = None
        else:
            raise ValueError("svg_path_invalid")
    finish_subpath()
    if not subpaths:
        raise ValueError("svg_path_invalid")
    return subpaths


def _polygon_area(points: list[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    return abs(
        sum(
            points[index][0] * points[(index + 1) % len(points)][1]
            - points[(index + 1) % len(points)][0] * points[index][1]
            for index in range(len(points))
        )
        / 2.0
    )


def _stitch_polylines(
    polylines: list[list[tuple[float, float]]],
    *,
    tolerance: float = 0.1,
) -> list[list[tuple[float, float]]]:
    remaining = [list(points) for points in polylines if len(points) >= 2]
    merged: list[list[tuple[float, float]]] = []

    def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])

    while remaining:
        chain = remaining.pop(0)
        changed = True
        while changed:
            changed = False
            if len(chain) >= 2 and distance(chain[0], chain[-1]) <= tolerance:
                break
            for index, other in enumerate(remaining):
                if distance(chain[-1], other[0]) <= tolerance:
                    chain = chain + other[1:]
                    remaining.pop(index)
                    changed = True
                    break
                if distance(chain[-1], other[-1]) <= tolerance:
                    chain = chain + list(reversed(other))[1:]
                    remaining.pop(index)
                    changed = True
                    break
                if distance(chain[0], other[-1]) <= tolerance:
                    chain = other[:-1] + chain
                    remaining.pop(index)
                    changed = True
                    break
                if distance(chain[0], other[0]) <= tolerance:
                    chain = list(reversed(other))[:-1] + chain
                    remaining.pop(index)
                    changed = True
                    break
        if len(chain) >= 3:
            if distance(chain[0], chain[-1]) <= tolerance:
                chain = chain[:-1]
            merged.append(chain)
    return merged


class SvgImportService:
    def points_mm_from_svg(self, svg_path: str | Path) -> list[tuple[float, float]]:
        path = Path(svg_path)
        if not path.is_file():
            raise ValueError("svg_file_missing")
        try:
            root = ET.fromstring(path.read_text(encoding="utf-8"))
        except (ET.ParseError, UnicodeDecodeError, OSError) as exc:
            raise ValueError("svg_not_readable") from exc

        view_box_values = _numbers(root.get("viewBox") or "")
        if len(view_box_values) < 4:
            width_attr = _parse_svg_length(root.get("width"))
            height_attr = _parse_svg_length(root.get("height"))
            if not width_attr or not height_attr:
                raise ValueError("svg_viewbox_missing")
            view_x, view_y, view_w, view_h = 0.0, 0.0, width_attr, height_attr
        else:
            view_x, view_y, view_w, view_h = view_box_values[:4]
        width_mm = _parse_svg_length(root.get("width"))
        height_mm = _parse_svg_length(root.get("height"))
        if width_mm is None:
            width_mm = view_w
        if height_mm is None:
            height_mm = view_h
        if view_w <= 0 or view_h <= 0 or width_mm <= 0 or height_mm <= 0:
            raise ValueError("svg_viewbox_missing")

        polylines: list[list[tuple[float, float]]] = []
        skip_tags = {"defs", "marker", "clippath", "mask", "pattern", "symbol"}

        def walk(element: ET.Element, parent_matrix) -> None:
            tag = element.tag.rsplit("}", 1)[-1].lower()
            if tag in skip_tags:
                return
            local = _parse_transform(element.get("transform"))
            matrix = _multiply(parent_matrix, local)
            raw_subpaths: list[list[tuple[float, float]]] = []
            if tag == "path" and element.get("d"):
                raw_subpaths = _parse_path_data(element.get("d") or "")
            elif tag in {"polygon", "polyline"} and element.get("points"):
                values = _numbers(element.get("points") or "")
                points = [(values[i], values[i + 1]) for i in range(0, len(values) - 1, 2)]
                if len(points) >= 2:
                    if tag == "polygon" and points[0] != points[-1]:
                        points.append(points[0])
                    raw_subpaths = [points]
            for subpath in raw_subpaths:
                transformed = [_apply_matrix(matrix, point) for point in subpath]
                mapped = [
                    (
                        (x - view_x) * width_mm / view_w,
                        height_mm - (y - view_y) * height_mm / view_h,
                    )
                    for x, y in transformed
                ]
                polylines.append(mapped)
            for child in element:
                walk(child, matrix)

        walk(root, _identity())
        if not polylines:
            raise ValueError("svg_path_not_found")
        candidates = _stitch_polylines(polylines)
        if not candidates:
            raise ValueError("svg_path_not_found")
        best_points = max(candidates, key=_polygon_area)
        if _polygon_area(best_points) <= 0:
            raise ValueError("svg_path_not_found")
        return best_points

from __future__ import annotations

from html import escape


def _format_number(value: float) -> str:
    number = float(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.3f}".rstrip("0").rstrip(".")


class SvgExportService:
    def empty_layout_svg(self, *, width_mm: float, height_mm: float, label: str = "") -> str:
        width = _format_number(width_mm)
        height = _format_number(height_mm)
        title = escape(label or "Layout")
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" height="{height}mm" '
            f'viewBox="0 0 {width} {height}">\n'
            f"  <title>{title}</title>\n"
            f'  <rect id="layout-border" x="0" y="0" width="{width}" height="{height}" '
            'fill="none" stroke="#000000" stroke-width="0.2"/>\n'
            "</svg>\n"
        )

    def contour_svg(self, *, geometry_data: dict, label: str = "") -> str:
        geometry_data = geometry_data or {}
        bounding_box = geometry_data.get("bounding_box_mm") or {}
        points_mm = geometry_data.get("points_mm") or []

        width_mm = bounding_box.get("width")
        height_mm = bounding_box.get("height")
        if width_mm is None or height_mm is None:
            xs = [float(point[0]) for point in points_mm] or [0.0]
            ys = [float(point[1]) for point in points_mm] or [0.0]
            width_mm = max(xs) - min(xs)
            height_mm = max(ys) - min(ys)

        width = _format_number(width_mm)
        height = _format_number(height_mm)
        title = escape(label or "Kontur")

        svg_points = [
            (_format_number(point[0]), _format_number(float(height_mm) - float(point[1])))
            for point in points_mm
        ]
        if svg_points:
            path_parts = [f"M {svg_points[0][0]} {svg_points[0][1]}"]
            path_parts.extend(f"L {x} {y}" for x, y in svg_points[1:])
            path_parts.append("Z")
            path_data = " ".join(path_parts)
        else:
            path_data = ""

        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" height="{height}mm" '
            f'viewBox="0 0 {width} {height}">\n'
            f"  <title>{title}</title>\n"
            '  <g id="manual-align-export">\n'
            f'    <path id="offset-contour" d="{path_data}" fill="none" stroke="#157347" '
            'stroke-width="0.3"/>\n'
            "  </g>\n"
            "</svg>\n"
        )

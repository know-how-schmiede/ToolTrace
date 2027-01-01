from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

import cv2
import numpy as np


@dataclass
class ContourExtractionResult:
    geometry_data: dict
    width_px: int
    height_px: int
    area_px: float
    perimeter_px: float
    width_mm: float
    height_mm: float
    area_mm2: float
    perimeter_mm: float
    warnings: list[str]


class ContourExtractionService:
    def extract_outer_contour_overlay(
        self,
        *,
        image_path: str | Path,
        mask_path: str | Path,
        output_path: str | Path,
        pixels_per_mm: float,
        aligned_output_path: str | Path | None = None,
    ) -> ContourExtractionResult:
        image = cv2.imread(str(image_path))
        mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            return self._empty_result(["image_not_readable"])
        if mask is None:
            return self._empty_result(["mask_not_readable"])

        binary = np.where(mask > 0, 255, 0).astype("uint8")
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return self._empty_result(["outer_contour_not_found"])

        outer_contour = max(contours, key=cv2.contourArea)
        area_px = float(cv2.contourArea(outer_contour))
        perimeter_px = float(cv2.arcLength(outer_contour, True))
        if area_px <= 0 or perimeter_px <= 0:
            return self._empty_result(["outer_contour_not_found"])

        filled_contour = np.zeros_like(binary)
        cv2.fillPoly(filled_contour, [outer_contour], 255)
        overlay = image.copy()
        overlay[filled_contour > 0] = (0, 0, 255)
        blended = image.copy()
        blended[filled_contour > 0] = cv2.addWeighted(overlay, 0.30, image, 0.70, 0)[filled_contour > 0]

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(output_path), blended)

        normalized = self._normalize_outer_contour(outer_contour, pixels_per_mm)
        if aligned_output_path is not None:
            self._write_aligned_preview(
                normalized["points_px"],
                normalized["width_px"],
                normalized["height_px"],
                aligned_output_path,
            )

        return ContourExtractionResult(
            geometry_data=normalized["geometry_data"],
            width_px=int(round(normalized["width_px"])),
            height_px=int(round(normalized["height_px"])),
            area_px=area_px,
            perimeter_px=perimeter_px,
            width_mm=normalized["width_mm"],
            height_mm=normalized["height_mm"],
            area_mm2=area_px / (pixels_per_mm * pixels_per_mm),
            perimeter_mm=perimeter_px / pixels_per_mm,
            warnings=[],
        )

    def _empty_result(self, warnings: list[str]) -> ContourExtractionResult:
        return ContourExtractionResult(
            geometry_data={},
            width_px=0,
            height_px=0,
            area_px=0.0,
            perimeter_px=0.0,
            width_mm=0.0,
            height_mm=0.0,
            area_mm2=0.0,
            perimeter_mm=0.0,
            warnings=warnings,
        )

    def manual_align_geometry(
        self,
        geometry_data: dict,
        *,
        edge_start: tuple[float, float],
        edge_end: tuple[float, float],
        grid_size_mm: float | None = None,
    ) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")

        dx = edge_end[0] - edge_start[0]
        dy = edge_end[1] - edge_start[1]
        if math.hypot(dx, dy) <= 0.001:
            raise ValueError("alignment_edge_required")

        angle_rad = math.atan2(dy, dx)
        rotation_rad = -angle_rad
        cos_angle = math.cos(rotation_rad)
        sin_angle = math.sin(rotation_rad)
        rotation = np.array(
            [
                [cos_angle, -sin_angle],
                [sin_angle, cos_angle],
            ],
            dtype="float32",
        )

        rotated_points = points_mm @ rotation.T
        min_x = float(rotated_points[:, 0].min())
        min_y = float(rotated_points[:, 1].min())
        normalized_points = np.column_stack(
            [
                rotated_points[:, 0] - min_x,
                rotated_points[:, 1] - min_y,
            ]
        )
        width_mm = float(normalized_points[:, 0].max())
        height_mm = float(normalized_points[:, 1].max())
        normalized_points_mm = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]

        updated = dict(geometry_data)
        updated["points_mm"] = normalized_points_mm
        updated["alignment"] = {
            "method": "user_selected_edge",
            "source_angle_deg": round(math.degrees(angle_rad), 3),
            "rotation_deg": round(math.degrees(rotation_rad), 3),
            "edge_start_mm": [round(float(edge_start[0]), 3), round(float(edge_start[1]), 3)],
            "edge_end_mm": [round(float(edge_end[0]), 3), round(float(edge_end[1]), 3)],
        }
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["source_alignment"] = geometry_data.get("alignment")
        if grid_size_mm and grid_size_mm > 0:
            updated["raster_bounding_box_mm"] = {
                "grid_size": round(float(grid_size_mm), 3),
                "width": round(math.ceil(width_mm / grid_size_mm) * grid_size_mm, 3),
                "height": round(math.ceil(height_mm / grid_size_mm) * grid_size_mm, 3),
            }
        else:
            updated.pop("raster_bounding_box_mm", None)
        return updated

    def rotate_geometry_180(self, geometry_data: dict) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        bounding_box = geometry_data.get("bounding_box_mm") or {}
        width_mm = float(bounding_box.get("width") or float(points_mm[:, 0].max()))
        height_mm = float(bounding_box.get("height") or float(points_mm[:, 1].max()))
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("contour_bounds_required")
        rotated_points = np.column_stack(
            [
                width_mm - points_mm[:, 0],
                height_mm - points_mm[:, 1],
            ]
        )
        normalized_points, new_width_mm, new_height_mm = self._normalize_points_mm(rotated_points)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(new_width_mm, 3),
            "height": round(new_height_mm, 3),
        }
        currently_rotated = bool(geometry_data.get("rotation_180"))
        updated["rotation_180"] = not currently_rotated
        updated["rotation"] = {
            "method": "rotate_180_about_bounding_box_center",
            "angle_deg": 180,
            "total_rotation_deg": 180 if not currently_rotated else 0,
        }
        return updated

    def rotate_geometry_90(self, geometry_data: dict) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        rotated_points = np.column_stack(
            [
                -points_mm[:, 1],
                points_mm[:, 0],
            ]
        )
        normalized_points, width_mm, height_mm = self._normalize_points_mm(rotated_points)
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("contour_bounds_required")
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["rotation"] = {
            "method": "rotate_90_about_bounding_box_center",
            "angle_deg": 90,
            "direction": "counter_clockwise",
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def mirror_geometry(self, geometry_data: dict, *, axis: str) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        normalized_axis = (axis or "").strip().lower()
        if normalized_axis not in {"vertical", "horizontal"}:
            raise ValueError("mirror_axis_invalid")
        bounding_box = geometry_data.get("bounding_box_mm") or {}
        width_mm = float(bounding_box.get("width") or float(points_mm[:, 0].max()))
        height_mm = float(bounding_box.get("height") or float(points_mm[:, 1].max()))
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("contour_bounds_required")
        if normalized_axis == "vertical":
            mirrored_points = np.column_stack(
                [
                    width_mm - points_mm[:, 0],
                    points_mm[:, 1],
                ]
            )
        else:
            mirrored_points = np.column_stack(
                [
                    points_mm[:, 0],
                    height_mm - points_mm[:, 1],
                ]
            )
        normalized_points, new_width_mm, new_height_mm = self._normalize_points_mm(mirrored_points)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(new_width_mm, 3),
            "height": round(new_height_mm, 3),
        }
        updated["mirror"] = {
            "method": "mirror_about_bounding_box_center",
            "axis": normalized_axis,
            "description": "left_right" if normalized_axis == "vertical" else "top_bottom",
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def _resample_closed(self, points: np.ndarray, *, spacing_mm: float = 0.5) -> np.ndarray:
        closed = np.vstack([points, points[0]])
        segments = np.linalg.norm(np.diff(closed, axis=0), axis=1)
        total = float(segments.sum())
        if total <= 1e-6:
            raise ValueError("contour_points_required")
        count = max(32, min(2000, int(math.ceil(total / max(0.05, spacing_mm)))))
        cumulative = np.concatenate([[0.0], np.cumsum(segments)])
        targets = np.linspace(0.0, total, count, endpoint=False)
        resampled = np.empty((count, 2), dtype="float32")
        segment_count = len(segments)
        for index, target in enumerate(targets):
            seg_index = int(np.searchsorted(cumulative, target, side="right") - 1)
            seg_index = min(max(seg_index, 0), segment_count - 1)
            start = float(cumulative[seg_index])
            end = float(cumulative[seg_index + 1])
            ratio = (target - start) / (end - start) if end > start else 0.0
            resampled[index] = closed[seg_index] * (1.0 - ratio) + closed[seg_index + 1] * ratio
        return resampled

    def smooth_ripples_geometry(
        self,
        geometry_data: dict,
        *,
        strength: int = 2,
        simplification_tolerance_mm: float = 0.2,
    ) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        if strength < 1 or strength > 4:
            raise ValueError("ripple_strength_invalid")
        if simplification_tolerance_mm < 0 or simplification_tolerance_mm > 10:
            raise ValueError("simplification_tolerance_invalid")

        smoothed = self._resample_closed(points_mm, spacing_mm=0.5)
        for _ in range(strength):
            smoothed = (
                np.roll(smoothed, 1, axis=0)
                + smoothed
                + np.roll(smoothed, -1, axis=0)
            ) / 3.0
        if simplification_tolerance_mm > 0:
            contour = smoothed.reshape((-1, 1, 2)).astype("float32")
            simplified = cv2.approxPolyDP(contour, simplification_tolerance_mm, True)
            if len(simplified) >= 3:
                smoothed = simplified.reshape(-1, 2).astype("float32")
        normalized_points, width_mm, height_mm = self._normalize_points_mm(smoothed)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["ripple_smoothing"] = {
            "method": "resample_moving_average_and_douglas_peucker",
            "strength": strength,
            "simplification_tolerance_mm": round(float(simplification_tolerance_mm), 3),
            "source_point_count": int(len(points_mm)),
            "result_point_count": int(len(normalized_points)),
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def symmetrize_geometry(self, geometry_data: dict, *, axis: str = "vertical") -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        axis = (axis or "vertical").strip().lower()
        if axis not in {"vertical", "horizontal", "both"}:
            raise ValueError("symmetry_axis_invalid")
        bounding_box = geometry_data.get("bounding_box_mm") or {}
        width_mm = float(bounding_box.get("width") or float(points_mm[:, 0].max()))
        height_mm = float(bounding_box.get("height") or float(points_mm[:, 1].max()))
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("contour_bounds_required")

        scale = 8.0
        padding = 2
        width_px = int(round(width_mm * scale)) + 1 + padding * 2
        height_px = int(round(height_mm * scale)) + 1 + padding * 2
        points_px = np.round(points_mm * scale + padding).astype("int32")
        mask = np.zeros((height_px, width_px), dtype=np.uint8)
        cv2.fillPoly(mask, [points_px], 255)
        if axis in {"vertical", "both"}:
            mask = cv2.bitwise_and(mask, mask[:, ::-1])
        if axis in {"horizontal", "both"}:
            mask = cv2.bitwise_and(mask, mask[::-1, :])
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            raise ValueError("symmetry_contour_not_found")
        contour = max(contours, key=cv2.contourArea)
        if len(contour) < 3:
            raise ValueError("symmetry_contour_not_found")
        approx = cv2.approxPolyDP(contour, 0.25 * scale, True)
        if len(approx) >= 3:
            contour = approx
        symmetric_points_mm = (contour.reshape(-1, 2).astype("float32") - padding) / scale
        normalized_points, new_width_mm, new_height_mm = self._normalize_points_mm(symmetric_points_mm)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(new_width_mm, 3),
            "height": round(new_height_mm, 3),
        }
        updated["symmetry"] = {
            "method": "mirror_intersection_raster",
            "axis": axis,
            "scale_px_per_mm": scale,
            "source_point_count": int(len(points_mm)),
            "result_point_count": int(len(normalized_points)),
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def straighten_geometry(self, geometry_data: dict, *, tolerance_mm: float = 1.0) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        if tolerance_mm <= 0 or tolerance_mm > 20:
            raise ValueError("straightening_tolerance_invalid")
        contour = points_mm.reshape((-1, 1, 2)).astype("float32")
        simplified = cv2.approxPolyDP(contour, tolerance_mm, True)
        if len(simplified) < 3:
            raise ValueError("straightening_failed")
        points_list = simplified.reshape(-1, 2).astype("float32").tolist()
        changed = True
        while changed and len(points_list) > 3:
            changed = False
            count = len(points_list)
            for index in range(count):
                prev_point = np.array(points_list[index - 1], dtype="float32")
                current = np.array(points_list[index], dtype="float32")
                next_point = np.array(points_list[(index + 1) % count], dtype="float32")
                segment = next_point - prev_point
                length = float(np.linalg.norm(segment))
                if length <= 1e-6:
                    points_list.pop(index)
                    changed = True
                    break
                relative = current - prev_point
                projection = float(np.dot(relative, segment) / (length * length))
                if projection <= 0.0 or projection >= 1.0:
                    continue
                distance = abs(float(segment[0] * relative[1] - segment[1] * relative[0])) / length
                if distance <= tolerance_mm * 0.5:
                    points_list.pop(index)
                    changed = True
                    break
        straightened = np.array(points_list, dtype="float32")
        normalized_points, width_mm, height_mm = self._normalize_points_mm(straightened)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["straightening"] = {
            "method": "douglas_peucker_and_collinear_merge",
            "tolerance_mm": round(float(tolerance_mm), 3),
            "source_point_count": int(len(points_mm)),
            "result_point_count": int(len(normalized_points)),
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def geometry_from_editor_points(
        self,
        geometry_data: dict,
        points_mm: list,
    ) -> tuple[dict, float, float]:
        parsed_points: list[tuple[float, float]] = []
        for raw in points_mm:
            try:
                x = float(raw[0])
                y = float(raw[1])
            except (TypeError, ValueError, IndexError):
                continue
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            point = (x, y)
            if not parsed_points or point != parsed_points[-1]:
                parsed_points.append(point)
        if len(parsed_points) > 3 and parsed_points[0] == parsed_points[-1]:
            parsed_points.pop()
        if len(parsed_points) < 3:
            raise ValueError("contour_points_required")
        points = np.array(parsed_points, dtype="float32")
        normalized_points, width_mm, height_mm = self._normalize_points_mm(points)
        x = normalized_points[:, 0]
        y = normalized_points[:, 1]
        area_mm2 = abs(float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)) / 2.0)
        perimeter_mm = float(np.sum(np.linalg.norm(np.diff(np.vstack([normalized_points, normalized_points[0]]), axis=0), axis=1)))
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(px), 3), round(float(py), 3)]
            for px, py in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["editor"] = {
            "method": "manual_svg_editor",
            "point_count": int(len(normalized_points)),
        }
        updated.pop("raster_bounding_box_mm", None)
        return updated, round(area_mm2, 3), round(perimeter_mm, 3)

    def smooth_geometry(
        self,
        geometry_data: dict,
        *,
        smoothing_level: int = 0,
        simplification_tolerance_mm: float = 0.0,
    ) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        if smoothing_level < 0 or smoothing_level > 4:
            raise ValueError("smoothing_level_invalid")
        if simplification_tolerance_mm < 0 or simplification_tolerance_mm > 10:
            raise ValueError("simplification_tolerance_invalid")

        edited_points = points_mm
        for _ in range(smoothing_level):
            edited_points = self._chaikin_closed(edited_points)

        if simplification_tolerance_mm > 0:
            contour = edited_points.reshape((-1, 1, 2)).astype("float32")
            simplified = cv2.approxPolyDP(contour, simplification_tolerance_mm, True)
            if len(simplified) >= 3:
                edited_points = simplified.reshape(-1, 2).astype("float32")

        normalized_points, width_mm, height_mm = self._normalize_points_mm(edited_points)
        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["smoothing"] = {
            "method": "chaikin_and_douglas_peucker",
            "level": smoothing_level,
            "simplification_tolerance_mm": round(float(simplification_tolerance_mm), 3),
            "source_point_count": int(len(points_mm)),
            "result_point_count": int(len(normalized_points)),
        }
        updated["source_smoothing"] = geometry_data.get("smoothing")
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def offset_geometry(
        self,
        geometry_data: dict,
        *,
        offset_mm: float,
    ) -> dict:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        if len(points_mm) < 3:
            raise ValueError("contour_points_required")
        if offset_mm <= 0 or offset_mm > 20:
            raise ValueError("offset_invalid")

        scale_px_per_mm = 8.0
        radius_px = max(1, int(math.ceil(offset_mm * scale_px_per_mm)))
        padding_px = max(32, radius_px + 16)
        points_px = (points_mm * scale_px_per_mm + padding_px).round().astype("int32")
        width_px = int(math.ceil(float(points_mm[:, 0].max()) * scale_px_per_mm)) + padding_px * 2 + radius_px * 2
        height_px = int(math.ceil(float(points_mm[:, 1].max()) * scale_px_per_mm)) + padding_px * 2 + radius_px * 2

        mask = np.zeros((height_px, width_px), dtype=np.uint8)
        cv2.fillPoly(mask, [points_px], 255)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius_px * 2 + 1, radius_px * 2 + 1))
        dilated = cv2.dilate(mask, kernel, iterations=1)
        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            raise ValueError("offset_contour_not_found")

        offset_contour = max(contours, key=cv2.contourArea).reshape(-1, 2).astype("float32")
        offset_points_mm = (offset_contour - padding_px) / scale_px_per_mm
        normalized_points, width_mm, height_mm = self._normalize_points_mm(offset_points_mm)
        if len(normalized_points) < 3:
            raise ValueError("offset_contour_not_found")

        updated = dict(geometry_data)
        updated["points_mm"] = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points
        ]
        updated["bounding_box_mm"] = {
            "x": 0.0,
            "y": 0.0,
            "width": round(width_mm, 3),
            "height": round(height_mm, 3),
        }
        updated["offset"] = {
            "method": "raster_dilate_external",
            "distance_mm": round(float(offset_mm), 3),
            "source_point_count": int(len(points_mm)),
            "result_point_count": int(len(normalized_points)),
            "scale_px_per_mm": scale_px_per_mm,
        }
        updated["source_offset"] = geometry_data.get("offset")
        updated.pop("raster_bounding_box_mm", None)
        return updated

    def write_geometry_preview(
        self,
        geometry_data: dict,
        output_path: str | Path,
        *,
        pixels_per_mm: float = 6.0,
        style: str = "filled_red",
    ) -> tuple[int, int]:
        points_mm = np.array(geometry_data.get("points_mm") or [], dtype="float32")
        bounding_box = geometry_data.get("bounding_box_mm") or {}
        width_mm = float(bounding_box.get("width") or 0)
        height_mm = float(bounding_box.get("height") or 0)
        if len(points_mm) < 3 or width_mm <= 0 or height_mm <= 0:
            raise ValueError("contour_preview_points_required")

        points_px = points_mm * pixels_per_mm
        width_px = width_mm * pixels_per_mm
        height_px = height_mm * pixels_per_mm
        self._write_aligned_preview(points_px, width_px, height_px, output_path, style=style)
        image = cv2.imread(str(output_path))
        if image is None:
            raise ValueError("contour_preview_not_written")
        return image.shape[1], image.shape[0]

    def _chaikin_closed(self, points: np.ndarray) -> np.ndarray:
        smoothed = []
        for index, current in enumerate(points):
            next_point = points[(index + 1) % len(points)]
            smoothed.append(current * 0.75 + next_point * 0.25)
            smoothed.append(current * 0.25 + next_point * 0.75)
        return np.array(smoothed, dtype="float32")

    def _normalize_points_mm(self, points: np.ndarray) -> tuple[np.ndarray, float, float]:
        min_x = float(points[:, 0].min())
        min_y = float(points[:, 1].min())
        normalized = np.column_stack(
            [
                points[:, 0] - min_x,
                points[:, 1] - min_y,
            ]
        ).astype("float32")
        width_mm = float(normalized[:, 0].max())
        height_mm = float(normalized[:, 1].max())
        return normalized, width_mm, height_mm

    def _normalize_outer_contour(self, contour: np.ndarray, pixels_per_mm: float) -> dict:
        points = contour.reshape(-1, 2).astype("float32")
        rect = cv2.minAreaRect(contour)
        box = cv2.boxPoints(rect).astype("float32")
        edges = [(box[(index + 1) % 4] - box[index]) for index in range(4)]
        longest_edge = max(edges, key=lambda edge: float(np.linalg.norm(edge)))
        raw_angle_deg = float(np.degrees(np.arctan2(longest_edge[1], longest_edge[0])))
        # Die laengste Kante ist eine ungerichtete Achse: θ und θ+180° sind
        # dieselbe Richtung. Ohne Kanonisierung auf [0, 180) kann die
        # willkuerliche Kantenrichtung zweier Ansichten zu einer
        # 180°-Verdrehung der normalisierten Konturen fuehren.
        angle_deg = raw_angle_deg % 180.0
        rotation = cv2.getRotationMatrix2D(rect[0], angle_deg, 1.0)

        homogeneous_points = np.column_stack([points, np.ones(len(points), dtype="float32")])
        rotated_points = homogeneous_points @ rotation.T
        min_x = float(rotated_points[:, 0].min())
        max_x = float(rotated_points[:, 0].max())
        min_y = float(rotated_points[:, 1].min())
        max_y = float(rotated_points[:, 1].max())
        width_px = max_x - min_x
        height_px = max_y - min_y

        normalized_points_px = np.column_stack(
            [
                rotated_points[:, 0] - min_x,
                max_y - rotated_points[:, 1],
            ]
        )
        normalized_points_mm = normalized_points_px / pixels_per_mm
        points_mm = [
            [round(float(x), 3), round(float(y), 3)]
            for x, y in normalized_points_mm
        ]

        geometry_data = {
            "type": "outer_contour",
            "coordinate_space": "tool_mm",
            "origin": "bottom_left",
            "axis": {"x": "right", "y": "up"},
            "alignment": {
                "method": "min_area_rect_long_axis",
                "source_angle_deg": round(raw_angle_deg, 3),
                "canonical_rotation_deg": round(angle_deg, 3),
            },
            "points_mm": points_mm,
            "bounding_box_mm": {
                "x": 0.0,
                "y": 0.0,
                "width": round(width_px / pixels_per_mm, 3),
                "height": round(height_px / pixels_per_mm, 3),
            },
            "source_contour_px": {
                "coordinate_space": "perspective_corrected_px",
                "points": points.astype(int).tolist(),
            },
        }

        return {
            "geometry_data": geometry_data,
            "width_px": width_px,
            "height_px": height_px,
            "width_mm": width_px / pixels_per_mm,
            "height_mm": height_px / pixels_per_mm,
            "points_px": normalized_points_px,
        }

    def _write_aligned_preview(
        self,
        points_px: np.ndarray,
        width_px: float,
        height_px: float,
        output_path: str | Path,
        *,
        style: str = "filled_red",
    ) -> None:
        margin = 32
        max_preview_side = 720
        scale = min(max_preview_side / max(width_px, 1.0), max_preview_side / max(height_px, 1.0))
        scale = max(0.5, min(scale, 6.0))
        canvas_width = int(round(width_px * scale)) + margin * 2
        canvas_height = int(round(height_px * scale)) + margin * 2
        canvas = np.full((canvas_height, canvas_width, 3), 255, dtype=np.uint8)

        preview_points = np.column_stack(
            [
                margin + points_px[:, 0] * scale,
                margin + (height_px - points_px[:, 1]) * scale,
            ]
        ).round().astype("int32")
        bbox_top_left = (margin, margin)
        bbox_bottom_right = (
            margin + int(round(width_px * scale)),
            margin + int(round(height_px * scale)),
        )

        if style == "green_outline":
            cv2.polylines(canvas, [preview_points], True, (0, 150, 0), 3, cv2.LINE_AA)
        else:
            fill_layer = canvas.copy()
            cv2.fillPoly(fill_layer, [preview_points], (0, 0, 255))
            canvas = cv2.addWeighted(fill_layer, 0.30, canvas, 0.70, 0)
            cv2.polylines(canvas, [preview_points], True, (0, 0, 180), 2, cv2.LINE_AA)
        cv2.rectangle(canvas, bbox_top_left, bbox_bottom_right, (255, 90, 0), 2, cv2.LINE_AA)

        origin = (margin, bbox_bottom_right[1])
        x_axis_end = (bbox_bottom_right[0], bbox_bottom_right[1])
        y_axis_end = (margin, margin)
        cv2.arrowedLine(canvas, origin, x_axis_end, (0, 150, 0), 2, cv2.LINE_AA, tipLength=0.04)
        cv2.arrowedLine(canvas, origin, y_axis_end, (0, 150, 0), 2, cv2.LINE_AA, tipLength=0.04)
        cv2.circle(canvas, origin, 5, (0, 120, 0), -1)

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(output_path), canvas)

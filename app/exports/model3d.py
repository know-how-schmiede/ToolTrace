from __future__ import annotations

import bisect
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from app.tools.views import VIEW_LABELS, VIEW_TYPES


class Model3DError(RuntimeError):
    pass


def _number(value: float) -> str:
    return f"{float(value):.4f}".rstrip("0").rstrip(".") or "0"


def _polygon_points(points: list[tuple[float, float]]) -> str:
    return ", ".join(f"[{_number(x)}, {_number(y)}]" for x, y in points)


def _contour_points(contour) -> list[tuple[float, float]]:
    geometry_data = getattr(contour, "geometry_data", None) or {}
    raw_points = geometry_data.get("points_mm") or []
    points: list[tuple[float, float]] = []
    for raw in raw_points:
        try:
            point = (float(raw[0]), float(raw[1]))
        except (TypeError, ValueError, IndexError):
            continue
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 3 and points[0] == points[-1]:
        points.pop()
    return points


class Model3DService:
    curve_tolerance_mm = 0.2
    line_tolerance_mm = 0.2
    corner_angle_deg = 40.0
    profile_simplification_mm = 0.2
    max_curve_tolerance_mm = 0.2

    def _clean_profile_points(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        cleaned: list[tuple[float, float]] = []
        for x, y in points:
            point = (round(float(x), 4), round(float(y), 4))
            if not cleaned or point != cleaned[-1]:
                cleaned.append(point)
        if len(cleaned) > 3 and cleaned[0] == cleaned[-1]:
            cleaned.pop()
        if len(cleaned) < 3:
            raise Model3DError("Kontur fuer Kurvenprofil enthaelt zu wenige Punkte.")
        return cleaned

    def _simplify_profile_points(
        self,
        points: list[tuple[float, float]],
        tolerance_mm: float,
    ) -> list[tuple[float, float]]:
        if tolerance_mm <= 0 or len(points) < 4:
            return points
        contour = np.array(points, dtype="float32").reshape((-1, 1, 2))
        simplified = cv2.approxPolyDP(contour, tolerance_mm, True)
        if len(simplified) < 3:
            return points
        result = [
            (round(float(x), 4), round(float(y), 4))
            for x, y in simplified.reshape(-1, 2)
        ]
        if len(result) > 3 and result[0] == result[-1]:
            result.pop()
        return result if len(result) >= 3 else points

    def _turn_angle_deg(
        self,
        previous: tuple[float, float],
        current: tuple[float, float],
        following: tuple[float, float],
    ) -> float:
        ux = current[0] - previous[0]
        uy = current[1] - previous[1]
        vx = following[0] - current[0]
        vy = following[1] - current[1]
        lengths = math.hypot(ux, uy) * math.hypot(vx, vy)
        if lengths <= 1e-12:
            return 0.0
        cosine = max(-1.0, min(1.0, (ux * vx + uy * vy) / lengths))
        return math.degrees(math.acos(cosine))

    def _line_deviation(
        self,
        points: list[tuple[float, float]],
        start: tuple[float, float],
        end: tuple[float, float],
    ) -> float:
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            return max(math.hypot(point[0] - start[0], point[1] - start[1]) for point in points)
        maximum = 0.0
        for x, y in points:
            distance = abs(dx * (y - start[1]) - dy * (x - start[0])) / length
            if distance > maximum:
                maximum = distance
        return maximum

    def _map_corners_to_source_indices(
        self,
        simplified_points: list[tuple[float, float]],
        corner_indices: list[int],
        source_points: list[tuple[float, float]],
    ) -> list[int]:
        source_count = len(source_points)
        mapped: list[int] = []
        for corner_index in corner_indices:
            corner = simplified_points[corner_index]
            nearest_index = min(
                range(source_count),
                key=lambda index: (
                    (source_points[index][0] - corner[0]) ** 2
                    + (source_points[index][1] - corner[1]) ** 2
                ),
            )
            if nearest_index not in mapped:
                mapped.append(nearest_index)
        mapped.sort()
        return mapped

    def _rdp_indices(
        self,
        points: list[tuple[float, float]],
        tolerance_mm: float,
    ) -> list[int]:
        if len(points) <= 2 or tolerance_mm <= 0:
            return list(range(len(points)))
        arr = np.array(points, dtype="float64")
        keep = {0, len(points) - 1}
        stack = [(0, len(points) - 1)]
        while stack:
            start_index, end_index = stack.pop()
            if end_index <= start_index + 1:
                continue
            start = arr[start_index]
            end = arr[end_index]
            segment = end - start
            length = float(np.linalg.norm(segment))
            if length <= 1e-12:
                distances = np.linalg.norm(arr[start_index + 1 : end_index] - start, axis=1)
            else:
                relative = arr[start_index + 1 : end_index] - start
                distances = np.abs(
                    segment[0] * relative[:, 1] - segment[1] * relative[:, 0]
                ) / length
            if len(distances) == 0:
                continue
            local_index = int(np.argmax(distances))
            if float(distances[local_index]) > tolerance_mm:
                split_index = start_index + 1 + local_index
                keep.add(split_index)
                stack.append((start_index, split_index))
                stack.append((split_index, end_index))
        return sorted(keep)

    def _distances_to_polyline(
        self,
        points: np.ndarray,
        polyline: np.ndarray,
    ) -> np.ndarray:
        points = np.asarray(points, dtype="float64")
        polyline = np.asarray(polyline, dtype="float64")
        if len(polyline) == 1:
            return np.linalg.norm(points - polyline[0], axis=1)
        starts = polyline[:-1]
        ends = polyline[1:]
        segments = ends - starts
        lengths_sq = np.sum(segments * segments, axis=1)
        lengths_sq = np.where(lengths_sq < 1e-12, 1.0, lengths_sq)
        result = np.empty(len(points), dtype="float64")
        block_size = 128
        for offset in range(0, len(points), block_size):
            block = points[offset : offset + block_size]
            relative = block[:, None, :] - starts[None, :, :]
            projection = np.clip(
                np.einsum("mnk,nk->mn", relative, segments) / lengths_sq[None, :],
                0.0,
                1.0,
            )
            nearest = starts[None, :, :] + projection[:, :, None] * segments[None, :, :]
            distances = np.linalg.norm(block[:, None, :] - nearest, axis=2)
            result[offset : offset + len(block)] = np.min(distances, axis=1)
        return result

    def _sample_bezier_segments(
        self,
        segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
        *,
        samples_per_segment: int = 10,
    ) -> np.ndarray:
        sampled: list[np.ndarray] = []
        for segment_index, (p0, p1, p2, p3) in enumerate(segments):
            t_values = np.linspace(0.0, 1.0, samples_per_segment + 1)
            if segment_index > 0:
                t_values = t_values[1:]
            u = 1.0 - t_values
            points = (
                (u ** 3)[:, None] * p0
                + (3.0 * (u ** 2) * t_values)[:, None] * p1
                + (3.0 * u * (t_values ** 2))[:, None] * p2
                + (t_values ** 3)[:, None] * p3
            )
            sampled.extend(points)
        return np.array(sampled, dtype="float64")

    def _build_hermite_segments(
        self,
        knot_points: list[np.ndarray],
        *,
        periodic: bool,
    ) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
        points = [np.asarray(point, dtype="float64") for point in knot_points]
        if periodic:
            count = len(points)
            if count < 3:
                raise Model3DError("Geschlossene Kurve benoetigt mindestens 3 Stuetzpunkte.")
            deltas = [
                math.sqrt(max(float(np.linalg.norm(points[(index + 1) % count] - points[index])), 1e-9))
                for index in range(count)
            ]
            tangents: list[np.ndarray] = []
            for index in range(count):
                previous = points[(index - 1) % count]
                current = points[index]
                following = points[(index + 1) % count]
                previous_delta = deltas[(index - 1) % count]
                next_delta = deltas[index]
                previous_slope = (current - previous) / previous_delta
                next_slope = (following - current) / next_delta
                tangents.append(
                    (previous_slope * next_delta + next_slope * previous_delta)
                    / (previous_delta + next_delta)
                )
            segments = []
            for index in range(count):
                start = points[index]
                end = points[(index + 1) % count]
                chord = end - start
                chord_length = float(np.linalg.norm(chord))
                handle_length = chord_length / 3.0
                start_direction = tangents[index]
                start_norm = float(np.linalg.norm(start_direction))
                end_direction = tangents[(index + 1) % count]
                end_norm = float(np.linalg.norm(end_direction))
                if start_norm > 1e-12:
                    control1 = start + (start_direction / start_norm) * handle_length
                else:
                    control1 = start + chord / 3.0
                if end_norm > 1e-12:
                    control2 = end - (end_direction / end_norm) * handle_length
                else:
                    control2 = end - chord / 3.0
                segments.append((start, control1, control2, end))
            return segments

        count = len(points)
        if count < 2:
            raise Model3DError("Kurve benoetigt mindestens 2 Stuetzpunkte.")
        if count == 2:
            start, end = points
            delta = end - start
            return [(start, start + delta / 3.0, start + 2.0 * delta / 3.0, end)]
        deltas = [
            math.sqrt(max(float(np.linalg.norm(points[index + 1] - points[index])), 1e-9))
            for index in range(count - 1)
        ]
        tangents = []
        for index in range(count):
            if index == 0:
                tangents.append((points[1] - points[0]) / deltas[0])
            elif index == count - 1:
                tangents.append((points[-1] - points[-2]) / deltas[-1])
            else:
                previous_delta = deltas[index - 1]
                next_delta = deltas[index]
                previous_slope = (points[index] - points[index - 1]) / previous_delta
                next_slope = (points[index + 1] - points[index]) / next_delta
                tangents.append(
                    (previous_slope * next_delta + next_slope * previous_delta)
                    / (previous_delta + next_delta)
                )
        segments = []
        for index in range(count - 1):
            start = points[index]
            end = points[index + 1]
            chord = end - start
            chord_length = float(np.linalg.norm(chord))
            handle_length = chord_length / 3.0
            start_direction = tangents[index]
            start_norm = float(np.linalg.norm(start_direction))
            end_direction = tangents[index + 1]
            end_norm = float(np.linalg.norm(end_direction))
            if start_norm > 1e-12:
                control1 = start + (start_direction / start_norm) * handle_length
            else:
                control1 = start + chord / 3.0
            if end_norm > 1e-12:
                control2 = end - (end_direction / end_norm) * handle_length
            else:
                control2 = end - chord / 3.0
            segments.append((start, control1, control2, end))
        return segments

    def _line_as_bezier(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        start_point = np.array(start, dtype="float64")
        end_point = np.array(end, dtype="float64")
        delta = end_point - start_point
        return (
            start_point,
            start_point + delta / 3.0,
            start_point + 2.0 * delta / 3.0,
            end_point,
        )

    def _point_at_position(
        self,
        points: list[np.ndarray],
        position: float,
        *,
        periodic: bool,
    ) -> np.ndarray:
        count = len(points)
        if periodic:
            position = position % count
            index = int(math.floor(position))
            fraction = position - index
            following = points[(index + 1) % count]
            return points[index] * (1.0 - fraction) + following * fraction
        position = max(0.0, min(float(count - 1), position))
        index = int(math.floor(position))
        if index >= count - 1:
            return points[-1]
        fraction = position - index
        return points[index] * (1.0 - fraction) + points[index + 1] * fraction

    def _densify_polyline(
        self,
        points: list[tuple[float, float]],
        *,
        spacing_mm: float,
        closed: bool,
    ) -> np.ndarray:
        source = [np.array(point, dtype="float64") for point in points]
        if closed:
            source = source + [source[0]]
        densified: list[np.ndarray] = [source[0]]
        for index in range(len(source) - 1):
            start = source[index]
            end = source[index + 1]
            distance = float(np.linalg.norm(end - start))
            steps = max(1, int(math.ceil(distance / max(spacing_mm, 0.05))))
            for step in range(1, steps + 1):
                densified.append(start + (end - start) * (step / steps))
        return np.array(densified, dtype="float64")

    def _chord_parameterize(self, points: np.ndarray) -> np.ndarray:
        differences = np.diff(points, axis=0)
        lengths = np.linalg.norm(differences, axis=1)
        cumulative = np.concatenate([[0.0], np.cumsum(lengths)])
        total = float(cumulative[-1])
        if total <= 1e-12:
            return np.linspace(0.0, 1.0, len(points))
        return cumulative / total

    def _generate_bezier(
        self,
        points: np.ndarray,
        parameters: np.ndarray,
        left_tangent: np.ndarray,
        right_tangent: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        start = points[0]
        end = points[-1]
        u = parameters
        one_minus = 1.0 - u
        b0 = one_minus ** 3
        b1 = 3.0 * u * (one_minus ** 2)
        b2 = 3.0 * (u ** 2) * one_minus
        b3 = u ** 3
        tmp = points - (b0[:, None] * start + b3[:, None] * end)
        c00 = float(np.sum(b1 * b1))
        c01 = float(np.sum(b1 * b2)) * float(np.dot(left_tangent, right_tangent))
        c11 = float(np.sum(b2 * b2))
        x0 = float(np.sum((b1[:, None] * tmp) * left_tangent[None, :]))
        x1 = float(np.sum((b2[:, None] * tmp) * right_tangent[None, :]))
        determinant = c00 * c11 - c01 * c01
        chord_length = float(np.linalg.norm(end - start))
        fallback = max(chord_length / 3.0, 1e-6)
        if abs(determinant) > 1e-12:
            alpha_left = (x0 * c11 - x1 * c01) / determinant
            alpha_right = (c00 * x1 - c01 * x0) / determinant
        else:
            alpha_left = fallback
            alpha_right = fallback
        max_alpha = max(chord_length * 2.0, 1e-3)
        if (not math.isfinite(alpha_left)) or alpha_left < 1e-6 or alpha_left > max_alpha:
            alpha_left = fallback
        if (not math.isfinite(alpha_right)) or alpha_right < 1e-6 or alpha_right > max_alpha:
            alpha_right = fallback
        control1 = start + left_tangent * alpha_left
        control2 = end + right_tangent * alpha_right
        return (start, control1, control2, end)

    def _bezier_and_derivatives(
        self,
        segment: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
        parameters: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        p0, p1, p2, p3 = segment
        u = parameters[:, None]
        one_minus = 1.0 - u
        point = (
            (one_minus ** 3) * p0
            + (3.0 * (one_minus ** 2) * u) * p1
            + (3.0 * one_minus * (u ** 2)) * p2
            + (u ** 3) * p3
        )
        first = (
            3.0 * (one_minus ** 2) * (p1 - p0)
            + 6.0 * one_minus * u * (p2 - p1)
            + 3.0 * (u ** 2) * (p3 - p2)
        )
        second = (
            6.0 * one_minus * (p2 - 2.0 * p1 + p0)
            + 6.0 * u * (p3 - 2.0 * p2 + p1)
        )
        return point, first, second

    def _max_bezier_error(
        self,
        points: np.ndarray,
        parameters: np.ndarray,
        segment: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    ) -> tuple[float, int]:
        generated, _, _ = self._bezier_and_derivatives(segment, parameters)
        distances = np.linalg.norm(generated - points, axis=1)
        worst_index = int(np.argmax(distances))
        return float(distances[worst_index]), worst_index

    def _fit_cubic_recursive(
        self,
        points: np.ndarray,
        left_tangent: np.ndarray,
        right_tangent: np.ndarray,
        tolerance_mm: float,
        *,
        depth: int = 0,
    ) -> list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
        if len(points) == 2:
            start = points[0]
            end = points[1]
            chord = end - start
            handle = max(float(np.linalg.norm(chord)) / 3.0, 1e-6)
            return [(start, start + left_tangent * handle, end + right_tangent * handle, end)]
        parameters = self._chord_parameterize(points)
        segment = self._generate_bezier(points, parameters, left_tangent, right_tangent)
        error, split_index = self._max_bezier_error(points, parameters, segment)
        if error <= tolerance_mm or depth >= 24:
            return [segment]
        if error <= tolerance_mm * 6.0:
            for _ in range(4):
                generated, first, second = self._bezier_and_derivatives(segment, parameters)
                difference = generated - points
                numerator = np.sum(difference * first, axis=1)
                denominator = np.sum(first * first + difference * second, axis=1)
                updated = parameters.copy()
                valid = np.abs(denominator) > 1e-12
                updated[valid] = np.clip(
                    parameters[valid] - numerator[valid] / denominator[valid],
                    0.0,
                    1.0,
                )
                updated[0] = 0.0
                updated[-1] = 1.0
                if np.any(np.diff(updated) < 0):
                    break
                parameters = updated
                segment = self._generate_bezier(points, parameters, left_tangent, right_tangent)
                error, split_index = self._max_bezier_error(points, parameters, segment)
                if error <= tolerance_mm:
                    return [segment]
        split_index = max(1, min(len(points) - 2, split_index))
        center_tangent = points[split_index - 1] - points[split_index + 1]
        center_length = float(np.linalg.norm(center_tangent))
        if center_length <= 1e-12:
            center_tangent = points[split_index - 1] - points[split_index]
            center_length = float(np.linalg.norm(center_tangent))
            if center_length <= 1e-12:
                center_tangent = np.array([1.0, 0.0])
                center_length = 1.0
        center_tangent = center_tangent / center_length
        left_segments = self._fit_cubic_recursive(
            points[: split_index + 1],
            left_tangent,
            center_tangent,
            tolerance_mm,
            depth=depth + 1,
        )
        right_segments = self._fit_cubic_recursive(
            points[split_index:],
            -center_tangent,
            right_tangent,
            tolerance_mm,
            depth=depth + 1,
        )
        return left_segments + right_segments

    def _validate_run_fit(
        self,
        segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
        source_points: list[tuple[float, float]],
        *,
        closed: bool,
    ) -> float:
        orig_points = np.array(source_points, dtype="float64")
        orig_poly = np.vstack([orig_points, orig_points[0]]) if closed else orig_points
        curve_samples = self._sample_bezier_segments(segments)
        curve_distance = self._distances_to_polyline(curve_samples, orig_poly)
        source_distance = self._distances_to_polyline(orig_points, curve_samples)
        return max(float(curve_distance.max()), float(source_distance.max()))

    def _simplify_run_points(
        self,
        source_points: list[tuple[float, float]],
        *,
        tolerance_mm: float,
        closed: bool,
    ) -> list[tuple[float, float]]:
        if tolerance_mm <= 0 or len(source_points) < 3:
            return source_points
        contour = np.array(source_points, dtype="float32").reshape((-1, 1, 2))
        simplified = cv2.approxPolyDP(contour, tolerance_mm, closed)
        minimum = 3 if closed else 2
        if len(simplified) < minimum:
            return source_points
        points = [
            (round(float(x), 4), round(float(y), 4))
            for x, y in simplified.reshape(-1, 2)
        ]
        if closed and len(points) > 3 and points[0] == points[-1]:
            points.pop()
        return points

    def _fit_polyline_run(
        self,
        source_points: list[tuple[float, float]],
        *,
        tolerance_mm: float,
        closed: bool,
    ) -> tuple[list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]], float]:
        original_points = np.array(source_points, dtype="float64")
        original_poly = (
            np.vstack([original_points, original_points[0]]) if closed else original_points
        )
        best_segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] | None = None
        best_deviation = float("inf")
        simplification_candidates = [
            min(0.12, tolerance_mm * 0.5),
            min(0.06, tolerance_mm * 0.25),
            0.0,
        ]
        seen_tolerances: set[float] = set()
        for simplification in simplification_candidates:
            simplification = round(simplification, 4)
            if simplification in seen_tolerances:
                continue
            seen_tolerances.add(simplification)
            fit_points = self._simplify_run_points(
                source_points,
                tolerance_mm=simplification,
                closed=closed,
            )
            spacing = max(0.5, min(1.5, tolerance_mm * 5.0))
            densified = self._densify_polyline(fit_points, spacing_mm=spacing, closed=closed)
            if closed:
                left_tangent = densified[1] - densified[-2]
                length = float(np.linalg.norm(left_tangent))
                left_tangent = left_tangent / length if length > 1e-12 else np.array([1.0, 0.0])
                right_tangent = -left_tangent
            else:
                left_tangent = densified[1] - densified[0]
                length = float(np.linalg.norm(left_tangent))
                left_tangent = left_tangent / length if length > 1e-12 else np.array([1.0, 0.0])
                right_tangent = densified[-2] - densified[-1]
                length = float(np.linalg.norm(right_tangent))
                right_tangent = right_tangent / length if length > 1e-12 else np.array([-1.0, 0.0])
            for factor in (0.75, 0.5, 0.3):
                segments = self._fit_cubic_recursive(
                    densified,
                    left_tangent,
                    right_tangent,
                    tolerance_mm * factor,
                )
                curve_samples = self._sample_bezier_segments(segments)
                curve_distance = self._distances_to_polyline(curve_samples, original_poly)
                source_distance = self._distances_to_polyline(original_points, curve_samples)
                deviation = max(float(curve_distance.max()), float(source_distance.max()))
                if deviation < best_deviation:
                    best_deviation = deviation
                    best_segments = segments
                if deviation <= tolerance_mm:
                    return segments, deviation
        if best_segments is None:
            raise Model3DError("Kurve konnte nicht angepasst werden.")
        return best_segments, best_deviation

    def _fit_open_run(
        self,
        source_points: list[tuple[float, float]],
        *,
        tolerance_mm: float,
        max_segments: int,
    ) -> tuple[list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]], float]:
        return self._fit_polyline_run(source_points, tolerance_mm=tolerance_mm, closed=False)

    def _fit_closed_run(
        self,
        source_points: list[tuple[float, float]],
        *,
        tolerance_mm: float,
        max_segments: int,
    ) -> tuple[list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]], float]:
        return self._fit_polyline_run(source_points, tolerance_mm=tolerance_mm, closed=True)

    def _profile_commands_from_segments(
        self,
        segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
        *,
        sketch_id: int,
    ) -> list[tuple[str, dict]]:
        max_segments_per_command = 160
        commands: list[tuple[str, dict]] = []
        for offset in range(0, len(segments), max_segments_per_command):
            chunk = segments[offset : offset + max_segments_per_command]
            control_points: list[list[float]] = [
                [round(float(segments[offset][0][0]), 4), round(float(segments[offset][0][1]), 4)]
            ]
            for _, control1, control2, end in chunk:
                control_points.append([round(float(control1[0]), 4), round(float(control1[1]), 4)])
                control_points.append([round(float(control2[0]), 4), round(float(control2[1]), 4)])
                control_points.append([round(float(end[0]), 4), round(float(end[1]), 4)])
            segment_count = len(chunk)
            knots = [0.0, 0.0, 0.0, 0.0]
            for knot_index in range(1, segment_count):
                knots.extend([float(knot_index)] * 3)
            knots.extend([float(segment_count)] * 4)
            commands.append(
                (
                    "sketch.spline.control_knots",
                    {
                        "sketch": sketch_id,
                        "degree": 3,
                        "points": control_points,
                        "knots": knots,
                    },
                )
            )
        return commands

    def build_profile_commands(
        self,
        points: list[tuple[float, float]],
        *,
        sketch_id: int,
        curve_tolerance_mm: float | None = None,
        line_tolerance_mm: float | None = None,
        corner_angle_deg: float | None = None,
        simplification_tolerance_mm: float | None = None,
    ) -> list[tuple[str, dict]]:
        source_points = self._clean_profile_points(points)
        simplification_tolerance = (
            self.profile_simplification_mm
            if simplification_tolerance_mm is None
            else simplification_tolerance_mm
        )
        simplified_points = self._simplify_profile_points(source_points, simplification_tolerance)
        curve_tolerance = self.curve_tolerance_mm if curve_tolerance_mm is None else curve_tolerance_mm
        line_tolerance = self.line_tolerance_mm if line_tolerance_mm is None else line_tolerance_mm
        corner_threshold = self.corner_angle_deg if corner_angle_deg is None else corner_angle_deg
        simplified_count = len(simplified_points)
        simplified_corner_indices = [
            index
            for index in range(simplified_count)
            if self._turn_angle_deg(
                simplified_points[index - 1],
                simplified_points[index],
                simplified_points[(index + 1) % simplified_count],
            )
            >= corner_threshold
        ]
        corner_indices = self._map_corners_to_source_indices(
            simplified_points,
            simplified_corner_indices,
            source_points,
        )
        max_deviation = 0.0
        segments: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        if len(corner_indices) <= 1:
            segments, max_deviation = self._fit_closed_run(
                source_points,
                tolerance_mm=curve_tolerance,
                max_segments=400,
            )
        else:
            count = len(source_points)
            start_offset = corner_indices[0]
            rotated = source_points[start_offset:] + source_points[:start_offset]
            rotated_corners = sorted((index - start_offset) % count for index in corner_indices)
            for corner_position, start_index in enumerate(rotated_corners):
                next_index = rotated_corners[(corner_position + 1) % len(rotated_corners)]
                if next_index <= start_index:
                    next_index += count
                run = [rotated[index % count] for index in range(start_index, next_index + 1)]
                if len(run) <= 2:
                    segments.append(self._line_as_bezier(run[0], run[-1]))
                    continue
                deviation = self._line_deviation(run[1:-1], run[0], run[-1])
                if deviation <= line_tolerance:
                    segments.append(self._line_as_bezier(run[0], run[-1]))
                    continue
                run_segments, run_deviation = self._fit_open_run(
                    run,
                    tolerance_mm=curve_tolerance,
                    max_segments=400,
                )
                segments.extend(run_segments)
                max_deviation = max(max_deviation, run_deviation)
        self.last_profile_max_deviation_mm = max_deviation
        if max_deviation > curve_tolerance + 0.001:
            raise Model3DError(
                "Die Kurvenannaeherung erreicht die geforderte Toleranz nicht "
                f"({max_deviation:.3f} mm statt {curve_tolerance:.3f} mm)."
            )
        return self._profile_commands_from_segments(segments, sketch_id=sketch_id)

    def generate(
        self,
        *,
        contours_by_view: dict[str, object],
        output_dir: str | Path,
        base_name: str = "model_3d",
    ) -> dict:
        points_by_view: dict[str, list[tuple[float, float]]] = {}
        for view_key, _ in VIEW_TYPES:
            contour = contours_by_view.get(view_key)
            if contour is None:
                continue
            points = _contour_points(contour)
            if len(points) < 3:
                raise Model3DError(
                    f"Die Kontur der {VIEW_LABELS[view_key]} enthaelt zu wenige Punkte."
                )
            points_by_view[view_key] = points
        if len(points_by_view) < 2:
            raise Model3DError(
                "Fuer einen 3D-Koerper werden mindestens zwei Ansichten mit aktiver Kontur benoetigt."
            )
        return self.generate_from_points(
            points_by_view=points_by_view,
            output_dir=output_dir,
            base_name=base_name,
        )

    def _present_views(self, points_by_view: dict[str, list[tuple[float, float]]]) -> list[str]:
        return [key for key, _ in VIEW_TYPES if key in points_by_view]

    def _extents(self, points_by_view: dict[str, list[tuple[float, float]]]) -> tuple[float, float, float]:
        x_candidates: list[float] = []
        y_candidates: list[float] = []
        z_candidates: list[float] = []
        if "top" in points_by_view:
            top = points_by_view["top"]
            x_candidates.append(max(x for x, _ in top))
            y_candidates.append(max(y for _, y in top))
        if "front" in points_by_view:
            front = points_by_view["front"]
            x_candidates.append(max(x for x, _ in front))
            z_candidates.append(max(z for _, z in front))
        if "side" in points_by_view:
            side = points_by_view["side"]
            y_candidates.append(max(y for y, _ in side))
            z_candidates.append(max(z for _, z in side))
        if not x_candidates or not y_candidates or not z_candidates:
            raise Model3DError("Die Konturen ergeben keine gueltigen 3D-Abmessungen.")
        x_extent = max(x_candidates)
        y_extent = max(y_candidates)
        z_extent = max(z_candidates)
        if x_extent <= 0 or y_extent <= 0 or z_extent <= 0:
            raise Model3DError("Die Konturen ergeben keine gueltigen 3D-Abmessungen.")
        return x_extent, y_extent, z_extent

    def build_scad_script(self, points_by_view: dict[str, list[tuple[float, float]]]) -> str:
        x_extent, y_extent, z_extent = self._extents(points_by_view)
        prisms: list[str] = []
        used_labels: list[str] = []
        if "top" in points_by_view:
            used_labels.append(VIEW_LABELS["top"])
            # Draufsicht: (x, y) in der XY-Ebene, Extrusion entlang Z.
            prisms.append(
                f"linear_extrude(height={_number(z_extent)}, convexity=10) "
                f"polygon(points=[{_polygon_points(points_by_view['top'])}]);"
            )
        if "front" in points_by_view:
            used_labels.append(VIEW_LABELS["front"])
            # Vorderansicht: (x, z) in der XZ-Ebene, Extrusion entlang Y.
            # multmatrix bildet (u, v, w) -> (x=u, y=w, z=v) ab.
            prisms.append(
                "multmatrix([[1, 0, 0, 0], [0, 0, 1, 0], [0, 1, 0, 0], [0, 0, 0, 1]]) "
                f"linear_extrude(height={_number(y_extent)}, convexity=10) "
                f"polygon(points=[{_polygon_points(points_by_view['front'])}]);"
            )
        if "side" in points_by_view:
            used_labels.append(VIEW_LABELS["side"])
            # Seitenansicht: (y, z) in der YZ-Ebene, Extrusion entlang X.
            # multmatrix bildet (u, v, w) -> (x=w, y=u, z=v) ab.
            prisms.append(
                "multmatrix([[0, 0, 1, 0], [1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 1]]) "
                f"linear_extrude(height={_number(x_extent)}, convexity=10) "
                f"polygon(points=[{_polygon_points(points_by_view['side'])}]);"
            )
        comment = "// ToolTrace: 3D-Koerper aus " + ", ".join(used_labels) + "\n"
        body = "\n".join(f"  {prism}" for prism in prisms)
        return comment + "intersection() {\n" + body + "\n}\n"

    def generate_from_points(
        self,
        *,
        points_by_view: dict[str, list[tuple[float, float]]],
        output_dir: str | Path,
        base_name: str = "model_3d",
    ) -> dict:
        for key, _ in VIEW_TYPES:
            if key in points_by_view and len(points_by_view[key]) < 3:
                raise Model3DError(f"Fuer die {VIEW_LABELS[key]} fehlt eine gueltige Kontur.")
        available = {key: pts for key, pts in points_by_view.items() if len(pts) >= 3}
        if len(available) < 2:
            raise Model3DError(
                "Fuer einen 3D-Koerper werden mindestens zwei Ansichten mit aktiver Kontur benoetigt."
            )
        points_by_view = available
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        scad_path = output_dir / f"{base_name}.scad"
        stl_path = output_dir / f"{base_name}.stl"
        scad_path.write_text(self.build_scad_script(points_by_view), encoding="utf-8")

        openscad = os.environ.get("OPENSCAD_COMMAND") or shutil.which("openscad") or "openscad"
        try:
            completed = subprocess.run(
                [
                    openscad,
                    "-o",
                    str(stl_path),
                    "--export-format",
                    "binstl",
                    str(scad_path),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except FileNotFoundError as exc:
            raise Model3DError("OpenSCAD wurde nicht gefunden und kann den 3D-Koerper nicht berechnen.") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Model3DError(f"3D-Koerper konnte nicht berechnet werden: {exc}") from exc

        if completed.returncode != 0 or not stl_path.is_file():
            message = (completed.stderr or completed.stdout or "").strip()
            raise Model3DError(
                "3D-Koerper konnte nicht berechnet werden"
                + (f": {message[:300]}" if message else ".")
            )

        metrics = self._analyze_stl(stl_path)
        if metrics["triangle_count"] <= 0 or metrics["volume_mm3"] <= 1e-6:
            try:
                stl_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise Model3DError("Der Schnitt der Ansichten ergibt keinen 3D-Koerper.")

        step_result = {"step_path": None, "step_bytes": None, "step_error": None}
        try:
            step_result.update(
                self.generate_step_from_points(
                    points_by_view=points_by_view,
                    output_dir=output_dir,
                    base_name=base_name,
                )
            )
        except Model3DError as exc:
            step_result["step_error"] = str(exc)

        return {
            "stl_path": stl_path,
            "scad_path": scad_path,
            "triangle_count": metrics["triangle_count"],
            "volume_mm3": round(metrics["volume_mm3"], 3),
            "volume_cm3": round(metrics["volume_mm3"] / 1000.0, 3),
            "bounding_box_mm": metrics["bounding_box_mm"],
            "view_point_counts": {
                key: len(points_by_view[key]) for key, _ in VIEW_TYPES if key in points_by_view
            },
            **step_result,
        }

    def generate_step_from_points(
        self,
        *,
        points_by_view: dict[str, list[tuple[float, float]]],
        output_dir: str | Path,
        base_name: str = "model_3d",
    ) -> dict:
        for key, _ in VIEW_TYPES:
            if key in points_by_view and len(points_by_view[key]) < 3:
                raise Model3DError(f"Fuer die {VIEW_LABELS[key]} fehlt eine gueltige Kontur.")
        available = {key: pts for key, pts in points_by_view.items() if len(pts) >= 3}
        if len(available) < 2:
            raise Model3DError(
                "Fuer einen 3D-Koerper werden mindestens zwei Ansichten mit aktiver Kontur benoetigt."
            )
        points_by_view = available
        x_extent, y_extent, z_extent = self._extents(points_by_view)
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        step_path = output_dir / f"{base_name}.step"
        solidcraft = (
            os.environ.get("SOLIDCRAFT_CLI_COMMAND")
            or shutil.which("solidcraft-cli")
            or "solidcraft-cli"
        )

        def rounded(points: list[tuple[float, float]]) -> list[list[float]]:
            return [[round(float(x), 4), round(float(y), 4)] for x, y in points]

        view_configs = {
            "top": {
                "plane": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 1, 0]},
                "name": "Draufsicht",
                "distance": z_extent,
                "direction": "positive",
            },
            "front": {
                "plane": {"origin": [0, 0, 0], "x_dir": [1, 0, 0], "y_dir": [0, 0, 1]},
                "name": "Vorderansicht",
                "distance": y_extent,
                "direction": "negative",
            },
            "side": {
                "plane": {"origin": [0, 0, 0], "x_dir": [0, 1, 0], "y_dir": [0, 0, 1]},
                "name": "Seitenansicht",
                "distance": x_extent,
                "direction": "positive",
            },
        }

        def build_design(*, use_curves: bool) -> tuple[bytes, float]:
            with tempfile.TemporaryDirectory(prefix="tooltrace-step-") as temp_dir:
                design_path = Path(temp_dir) / "model.sc"
                temp_step_path = Path(temp_dir) / "model.step"

                def run_cli(command: str, params: dict, *, first: bool = False, save: bool = True) -> str:
                    args = [solidcraft, "exec"]
                    if not first:
                        args.extend(["--in", str(design_path)])
                    if save:
                        args.extend(["--save", str(design_path)])
                    args.extend([command, json.dumps(params)])
                    completed = subprocess.run(
                        args,
                        capture_output=True,
                        text=True,
                        timeout=90,
                        check=False,
                    )
                    if completed.returncode != 0:
                        message = (completed.stderr or completed.stdout or "").strip()
                        raise Model3DError(
                            "STEP-Erzeugung fehlgeschlagen"
                            + (f": {message[:300]}" if message else ".")
                        )
                    return completed.stdout

                next_feature_id = 1
                first_command = True
                body_names: list[str] = []
                curve_max_deviation = 0.0
                for view_key, _ in VIEW_TYPES:
                    if view_key not in points_by_view:
                        continue
                    config = view_configs[view_key]
                    sketch_id = next_feature_id
                    next_feature_id += 1
                    run_cli(
                        "sketch.create",
                        {"plane": config["plane"], "name": config["name"]},
                        first=first_command,
                    )
                    first_command = False
                    if use_curves:
                        for profile_command, profile_params in self.build_profile_commands(
                            points_by_view[view_key],
                            sketch_id=sketch_id,
                        ):
                            run_cli(profile_command, profile_params)
                        curve_max_deviation = max(
                            curve_max_deviation,
                            float(getattr(self, "last_profile_max_deviation_mm", 0.0)),
                        )
                    else:
                        run_cli(
                            "sketch.line",
                            {
                                "sketch": sketch_id,
                                "points": rounded(points_by_view[view_key]),
                                "closed": True,
                            },
                        )
                    run_cli(
                        "solid.extrude",
                        {
                            "sketch": sketch_id,
                            "distance": round(config["distance"], 4),
                            "direction": config["direction"],
                            "operation": "new",
                        },
                    )
                    next_feature_id += 1
                    body_names.append(f"Body{len(body_names) + 1}")
                target_body = body_names[0]
                for tool_body in body_names[1:]:
                    run_cli(
                        "solid.combine",
                        {
                            "target": target_body,
                            "tools": [tool_body],
                            "operation": "intersect",
                        },
                    )
                run_cli("file.export_step", {"path": str(temp_step_path)}, save=False)
                if not temp_step_path.is_file():
                    raise Model3DError("STEP-Erzeugung hat keine Datei geschrieben.")
                data = temp_step_path.read_bytes()
                if not data.startswith(b"ISO-10303-21"):
                    raise Model3DError("Die erzeugte STEP-Datei ist ungueltig.")
                return data, curve_max_deviation

        curve_fallback_used = False
        try:
            data, curve_max_deviation = build_design(use_curves=True)
        except Model3DError as curve_error:
            try:
                data, curve_max_deviation = build_design(use_curves=False)
            except Model3DError:
                raise curve_error
            curve_fallback_used = True
        step_path.write_bytes(data)
        return {
            "step_path": step_path,
            "step_bytes": len(data),
            "curve_tolerance_mm": self.curve_tolerance_mm,
            "curve_max_deviation_mm": round(curve_max_deviation, 4),
            "curve_fallback_used": curve_fallback_used,
        }

    def _analyze_stl(self, stl_path: Path) -> dict:
        data = stl_path.read_bytes()
        vertices: list[tuple[float, float, float]] = []
        triangle_count = 0
        if len(data) >= 84:
            count = struct.unpack("<I", data[80:84])[0]
            expected_size = 84 + count * 50
            if count > 0 and len(data) >= expected_size:
                triangle_count = count
                offset = 84
                for _ in range(count):
                    values = struct.unpack_from("<12fH", data, offset)
                    offset += 50
                    vertices.extend(
                        [
                            (values[3], values[4], values[5]),
                            (values[6], values[7], values[8]),
                            (values[9], values[10], values[11]),
                        ]
                    )
        if triangle_count == 0 and data.lstrip().startswith(b"solid"):
            for line in data.decode("utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith("vertex "):
                    parts = stripped.split()
                    if len(parts) >= 4:
                        try:
                            vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
                        except ValueError:
                            continue
            triangle_count = len(vertices) // 3
            vertices = vertices[: triangle_count * 3]

        if triangle_count == 0 or not vertices:
            return {
                "triangle_count": 0,
                "volume_mm3": 0.0,
                "bounding_box_mm": {"width": 0.0, "depth": 0.0, "height": 0.0},
            }

        xs = [vertex[0] for vertex in vertices]
        ys = [vertex[1] for vertex in vertices]
        zs = [vertex[2] for vertex in vertices]
        signed_volume = 0.0
        for index in range(triangle_count):
            v0 = vertices[index * 3]
            v1 = vertices[index * 3 + 1]
            v2 = vertices[index * 3 + 2]
            cross_x = v1[1] * v2[2] - v1[2] * v2[1]
            cross_y = v1[2] * v2[0] - v1[0] * v2[2]
            cross_z = v1[0] * v2[1] - v1[1] * v2[0]
            signed_volume += (
                v0[0] * cross_x + v0[1] * cross_y + v0[2] * cross_z
            ) / 6.0
        return {
            "triangle_count": triangle_count,
            "volume_mm3": abs(signed_volume),
            "bounding_box_mm": {
                "width": round(max(xs) - min(xs), 3),
                "depth": round(max(ys) - min(ys), 3),
                "height": round(max(zs) - min(zs), 3),
            },
        }

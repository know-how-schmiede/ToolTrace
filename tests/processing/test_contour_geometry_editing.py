from __future__ import annotations

import math

import numpy as np

from app.processing.contour_extraction import ContourExtractionService


def make_wavy_geometry():
    points = [[0, 0], [20, 0], [20, 10]]
    for index in range(20):
        x = 20 - 20 * (index + 1) / 21
        points.append([round(x, 3), round(10 + 0.3 * math.sin(index * 2.0), 3)])
    points.append([0, 10])
    return {
        "type": "outer_contour",
        "coordinate_space": "tool_mm",
        "origin": "bottom_left",
        "axis": {"x": "right", "y": "up"},
        "points_mm": points,
        "bounding_box_mm": {"x": 0, "y": 0, "width": 20, "height": 10.3},
    }


def test_smooth_ripples_geometry_reduces_fine_ripples():
    geometry = make_wavy_geometry()
    smoothed = ContourExtractionService().smooth_ripples_geometry(
        geometry,
        strength=3,
        simplification_tolerance_mm=0.2,
    )
    assert smoothed["ripple_smoothing"]["strength"] == 3
    assert smoothed["ripple_smoothing"]["source_point_count"] == len(geometry["points_mm"])
    assert smoothed["ripple_smoothing"]["result_point_count"] == len(smoothed["points_mm"])
    assert len(smoothed["points_mm"]) < len(geometry["points_mm"])
    assert min(point[0] for point in smoothed["points_mm"]) >= 0
    assert min(point[1] for point in smoothed["points_mm"]) >= 0
    assert smoothed["bounding_box_mm"]["width"] > 15
    assert smoothed["bounding_box_mm"]["height"] > 8


def test_symmetrize_geometry_makes_contour_mirror_symmetric():
    geometry = {
        "points_mm": [[0, 0], [20, 0], [20, 10], [14, 10], [14, 12], [11, 12], [11, 10], [0, 10]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 20, "height": 12},
    }
    service = ContourExtractionService()
    for axis in ("vertical", "horizontal", "both"):
        result = service.symmetrize_geometry(geometry, axis=axis)
        assert result["symmetry"]["axis"] == axis
        assert result["symmetry"]["result_point_count"] >= 4
        width = result["bounding_box_mm"]["width"]
        height = result["bounding_box_mm"]["height"]
        points = np.array(result["points_mm"], dtype="float32")
        if axis in {"vertical", "both"}:
            mirrored = np.column_stack([width - points[:, 0], points[:, 1]])
            distances = [float(np.min(np.linalg.norm(points - point, axis=1))) for point in mirrored]
            assert max(distances) < 0.6
        if axis in {"horizontal", "both"}:
            mirrored = np.column_stack([points[:, 0], height - points[:, 1]])
            distances = [float(np.min(np.linalg.norm(points - point, axis=1))) for point in mirrored]
            assert max(distances) < 0.6


def test_straighten_geometry_merges_collinear_deviations():
    geometry = make_wavy_geometry()
    straightened = ContourExtractionService().straighten_geometry(geometry, tolerance_mm=1.0)
    assert straightened["straightening"]["tolerance_mm"] == 1.0
    assert len(straightened["points_mm"]) <= 6
    assert straightened["straightening"]["result_point_count"] == len(straightened["points_mm"])
    xs = [point[0] for point in straightened["points_mm"]]
    ys = [point[1] for point in straightened["points_mm"]]
    assert round(max(xs) - min(xs), 2) == 20.0
    assert round(max(ys) - min(ys), 2) == 10.0


def test_geometry_from_editor_points_normalizes_and_computes_metrics():
    geometry = {
        "points_mm": [[0, 0], [10, 0], [10, 10]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 10, "height": 10},
        "offset": {"distance_mm": 1.0},
    }
    updated, area, perimeter = ContourExtractionService().geometry_from_editor_points(
        geometry,
        [[10, 10], [110, 10], [110, 60], [10, 60], [10, 10]],
    )
    assert updated["bounding_box_mm"] == {"x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0}
    assert updated["points_mm"][0] == [0.0, 0.0]
    assert updated["editor"]["method"] == "manual_svg_editor"
    assert area == 5000.0
    assert perimeter == 300.0
    assert updated["offset"]["distance_mm"] == 1.0


def test_rotate_geometry_90_swaps_dimensions_and_rotates_points():
    geometry = {
        "points_mm": [[0, 0], [20, 0], [20, 10], [0, 10]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 20, "height": 10},
    }
    service = ContourExtractionService()
    rotated = service.rotate_geometry_90(geometry)
    assert rotated["bounding_box_mm"]["width"] == 10.0
    assert rotated["bounding_box_mm"]["height"] == 20.0
    assert rotated["rotation"]["angle_deg"] == 90
    assert sorted(rotated["points_mm"]) == sorted([[10.0, 0.0], [10.0, 20.0], [0.0, 20.0], [0.0, 0.0]])
    rotated_back = service.rotate_geometry_90(service.rotate_geometry_90(service.rotate_geometry_90(rotated)))
    assert sorted(rotated_back["points_mm"]) == sorted(geometry["points_mm"])


def test_mirror_geometry_vertical_and_horizontal():
    geometry = {
        "points_mm": [[0, 0], [20, 0], [20, 10], [5, 10], [5, 5], [0, 5]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 20, "height": 10},
    }
    service = ContourExtractionService()
    vertical = service.mirror_geometry(geometry, axis="vertical")
    assert vertical["mirror"]["axis"] == "vertical"
    assert vertical["bounding_box_mm"] == {"x": 0.0, "y": 0.0, "width": 20.0, "height": 10.0}
    assert sorted(vertical["points_mm"]) == sorted([[20.0, 0.0], [0.0, 0.0], [0.0, 10.0], [15.0, 10.0], [15.0, 5.0], [20.0, 5.0]])
    horizontal = service.mirror_geometry(geometry, axis="horizontal")
    assert horizontal["mirror"]["axis"] == "horizontal"
    assert horizontal["bounding_box_mm"] == {"x": 0.0, "y": 0.0, "width": 20.0, "height": 10.0}
    assert sorted(horizontal["points_mm"]) == sorted([[0.0, 10.0], [20.0, 10.0], [20.0, 0.0], [5.0, 0.0], [5.0, 5.0], [0.0, 5.0]])
    assert service.mirror_geometry(vertical, axis="vertical")["points_mm"] == geometry["points_mm"]

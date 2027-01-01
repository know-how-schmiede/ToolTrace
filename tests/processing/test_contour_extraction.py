from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from app.processing.contour_extraction import ContourExtractionService


def test_outer_contour_overlay_ignores_inner_artifacts(tmp_path: Path):
    image_path = tmp_path / "image.png"
    mask_path = tmp_path / "mask.png"
    overlay_path = tmp_path / "overlay.png"
    aligned_path = tmp_path / "aligned.png"

    image = np.full((100, 140, 3), 200, dtype=np.uint8)
    mask = np.zeros((100, 140), dtype=np.uint8)
    cv2.rectangle(mask, (35, 25), (105, 80), 255, -1)
    cv2.circle(mask, (70, 52), 12, 0, -1)
    cv2.rectangle(mask, (5, 5), (12, 12), 255, -1)
    cv2.imwrite(str(image_path), image)
    cv2.imwrite(str(mask_path), mask)

    result = ContourExtractionService().extract_outer_contour_overlay(
        image_path=image_path,
        mask_path=mask_path,
        output_path=overlay_path,
        pixels_per_mm=2,
        aligned_output_path=aligned_path,
    )
    overlay = cv2.imread(str(overlay_path))
    aligned = cv2.imread(str(aligned_path))

    assert result.warnings == []
    assert result.geometry_data["type"] == "outer_contour"
    assert result.geometry_data["coordinate_space"] == "tool_mm"
    assert result.geometry_data["origin"] == "bottom_left"
    assert result.geometry_data["bounding_box_mm"]["x"] == 0.0
    assert result.geometry_data["bounding_box_mm"]["y"] == 0.0
    assert result.width_mm > 30
    assert min(point[0] for point in result.geometry_data["points_mm"]) >= 0
    assert min(point[1] for point in result.geometry_data["points_mm"]) >= 0
    assert overlay[52, 70, 2] > overlay[52, 70, 0]
    assert overlay[8, 8].tolist() == [200, 200, 200]
    assert aligned is not None
    assert ((aligned[:, :, 2] > 200) & (aligned[:, :, 0] < 230)).any()


def test_outer_contour_geometry_aligns_long_axis_to_x(tmp_path: Path):
    image_path = tmp_path / "rotated-image.png"
    mask_path = tmp_path / "rotated-mask.png"
    overlay_path = tmp_path / "rotated-overlay.png"

    image = np.full((160, 160, 3), 220, dtype=np.uint8)
    mask = np.zeros((160, 160), dtype=np.uint8)
    box = cv2.boxPoints(((80, 80), (95, 24), 35)).astype(int)
    cv2.fillPoly(mask, [box], 255)
    cv2.imwrite(str(image_path), image)
    cv2.imwrite(str(mask_path), mask)

    result = ContourExtractionService().extract_outer_contour_overlay(
        image_path=image_path,
        mask_path=mask_path,
        output_path=overlay_path,
        pixels_per_mm=2,
    )

    assert result.warnings == []
    assert result.width_mm > result.height_mm
    assert result.geometry_data["bounding_box_mm"]["width"] > result.geometry_data["bounding_box_mm"]["height"]
    assert min(point[0] for point in result.geometry_data["points_mm"]) >= 0
    assert min(point[1] for point in result.geometry_data["points_mm"]) >= 0


def test_manual_alignment_rotates_selected_edge_to_x_axis():
    geometry_data = {
        "type": "outer_contour",
        "coordinate_space": "tool_mm",
        "origin": "bottom_left",
        "axis": {"x": "right", "y": "up"},
        "points_mm": [[0, 0], [10, 0], [10, 30], [0, 30]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 10, "height": 30},
        "alignment": {"method": "min_area_rect_long_axis"},
    }

    aligned = ContourExtractionService().manual_align_geometry(
        geometry_data,
        edge_start=(0, 0),
        edge_end=(0, 30),
        grid_size_mm=20,
    )

    assert aligned["alignment"]["method"] == "user_selected_edge"
    assert aligned["bounding_box_mm"]["width"] == 30
    assert aligned["bounding_box_mm"]["height"] == 10
    assert aligned["raster_bounding_box_mm"]["width"] == 40
    assert aligned["raster_bounding_box_mm"]["height"] == 20
    assert min(point[0] for point in aligned["points_mm"]) == 0
    assert min(point[1] for point in aligned["points_mm"]) == 0


def test_smooth_geometry_creates_new_simplified_points():
    geometry_data = {
        "type": "outer_contour",
        "coordinate_space": "tool_mm",
        "origin": "bottom_left",
        "axis": {"x": "right", "y": "up"},
        "points_mm": [[0, 0], [5, 1], [10, 0], [10, 10], [5, 9], [0, 10]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 10, "height": 10},
    }

    smoothed = ContourExtractionService().smooth_geometry(
        geometry_data,
        smoothing_level=1,
        simplification_tolerance_mm=0.4,
    )

    assert smoothed["smoothing"]["method"] == "chaikin_and_douglas_peucker"
    assert smoothed["smoothing"]["level"] == 1
    assert smoothed["smoothing"]["simplification_tolerance_mm"] == 0.4
    assert len(smoothed["points_mm"]) >= 3
    assert smoothed["bounding_box_mm"]["width"] > 0
    assert smoothed["bounding_box_mm"]["height"] > 0
    assert min(point[0] for point in smoothed["points_mm"]) == 0
    assert min(point[1] for point in smoothed["points_mm"]) == 0


def test_offset_geometry_expands_contour_outwards():
    geometry_data = {
        "type": "outer_contour",
        "coordinate_space": "tool_mm",
        "origin": "bottom_left",
        "axis": {"x": "right", "y": "up"},
        "points_mm": [[0, 0], [30, 0], [30, 12], [0, 12]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 30, "height": 12},
    }

    offset = ContourExtractionService().offset_geometry(geometry_data, offset_mm=2.0)

    assert offset["offset"]["method"] == "raster_dilate_external"
    assert offset["offset"]["distance_mm"] == 2.0
    assert offset["offset"]["source_point_count"] == 4
    assert offset["offset"]["result_point_count"] >= 4
    assert offset["bounding_box_mm"]["width"] > geometry_data["bounding_box_mm"]["width"]
    assert offset["bounding_box_mm"]["height"] > geometry_data["bounding_box_mm"]["height"]
    assert min(point[0] for point in offset["points_mm"]) == 0
    assert min(point[1] for point in offset["points_mm"]) == 0


def test_rotate_geometry_180_preserves_bbox_and_toggles():
    geometry_data = {
        "type": "outer_contour",
        "coordinate_space": "tool_mm",
        "origin": "bottom_left",
        "axis": {"x": "right", "y": "up"},
        "points_mm": [[0, 0], [20, 0], [20, 10], [5, 10], [5, 5], [0, 5]],
        "bounding_box_mm": {"x": 0, "y": 0, "width": 20, "height": 10},
    }

    rotated = ContourExtractionService().rotate_geometry_180(geometry_data)
    assert rotated["bounding_box_mm"]["width"] == 20
    assert rotated["bounding_box_mm"]["height"] == 10
    assert rotated["rotation_180"] is True
    assert [20, 10] in rotated["points_mm"]
    assert [15, 0] in rotated["points_mm"]

    rotated_back = ContourExtractionService().rotate_geometry_180(rotated)
    assert rotated_back["rotation_180"] is False
    assert sorted(rotated_back["points_mm"]) == sorted(geometry_data["points_mm"])


def test_long_axis_canonicalization_prevents_180_degree_flip(tmp_path: Path):
    image_path = tmp_path / "image.png"
    mask_path = tmp_path / "mask.png"
    overlay_path = tmp_path / "overlay.png"
    image = np.full((160, 160, 3), 220, dtype=np.uint8)
    mask = np.zeros((160, 160), dtype=np.uint8)
    # Asymmetric L-like shape with nearly vertical long axis.
    polygon = np.array([[50, 20], [80, 20], [80, 140], [50, 140], [50, 50], [60, 50], [60, 120], [50, 120]])
    cv2.fillPoly(mask, [polygon.astype("int32")], 255)
    cv2.imwrite(str(image_path), image)
    cv2.imwrite(str(mask_path), mask)

    result = ContourExtractionService().extract_outer_contour_overlay(
        image_path=image_path,
        mask_path=mask_path,
        output_path=overlay_path,
        pixels_per_mm=2,
    )
    assert result.warnings == []
    canonical = result.geometry_data["alignment"]["canonical_rotation_deg"]
    assert 0 <= canonical < 180

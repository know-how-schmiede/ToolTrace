from __future__ import annotations

import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.exports.cad_import import CadImportService
from app.exports.model3d import Model3DService
from app.extensions import db
from app.models import Contour, Export, ProcessingJob, SourceImage, Tool
from tests.conftest import register_and_login


def make_page_image_bytes(size: tuple[int, int] = (800, 600)) -> BytesIO:
    image = Image.new("RGB", size, "#8c8c8c")
    draw = ImageDraw.Draw(image)
    draw.rectangle((230, 60, 570, 540), fill="white", outline="black", width=4)
    draw.rectangle((350, 250, 450, 360), fill="#222222")
    image_bytes = BytesIO()
    image.save(image_bytes, format="PNG")
    image_bytes.seek(0)
    return image_bytes


def create_tool_with_image(client, name: str = "3D-Test") -> None:
    register_and_login(client)
    response = client.post(
        "/tools/new",
        data={
            "name": name,
            "category_id": "0",
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), "top.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200


def upload_view(client, tool_id: int, view_type: str, filename: str):
    return client.post(
        f"/tools/{tool_id}",
        data={
            "view_type": view_type,
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), filename),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )


def create_tool_with_three_views(client, app, name: str = "3D-Test") -> int:
    create_tool_with_image(client, name)
    with app.app_context():
        tool_id = Tool.query.filter_by(name=name).one().id
    assert upload_view(client, tool_id, "front", "front.png").status_code == 200
    assert upload_view(client, tool_id, "side", "side.png").status_code == 200
    return tool_id


def configure_cad(client, system: str, command: str = "") -> None:
    response = client.post(
        "/settings",
        data={
            "a4_width_cm": "31,3",
            "a4_height_cm": "21,5",
            "a5_width_cm": "21,5",
            "a5_height_cm": "15,8",
            "a3_width_cm": "43,0",
            "a3_height_cm": "31,3",
            "cad_system": system,
            "cad_command": command,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200


def test_each_view_has_separate_images_jobs_and_contours(client, app):
    tool_id = create_tool_with_three_views(client, app)

    with app.app_context():
        images = SourceImage.query.filter_by(tool_id=tool_id).all()
        assert sorted(image.view_type for image in images) == ["front", "side", "top"]
        jobs = ProcessingJob.query.filter_by(tool_id=tool_id).all()
        assert sorted(job.view_type for job in jobs) == ["front", "side", "top"]
        contours = Contour.query.filter_by(tool_id=tool_id, is_active=True).all()
        assert sorted(contour.view_type for contour in contours) == ["front", "side", "top"]

    front_page = client.get(f"/tools/{tool_id}?view=front")
    html = front_page.get_data(as_text=True)
    assert front_page.status_code == 200
    assert "Aktive Ansicht: Vorderansicht" in html
    assert "front.png" in html
    assert "top.png" not in html
    assert "3D-Koerper aus drei Ansichten" in html
    assert "Es genuegen auch zwei Ansichten" in html
    assert "3D-Koerper erstellen" in html


def test_editing_one_view_does_not_deactivate_other_views(client, app):
    tool_id = create_tool_with_three_views(client, app)
    with app.app_context():
        contours = {
            contour.view_type: contour
            for contour in Contour.query.filter_by(tool_id=tool_id, is_active=True).all()
        }
        top_contour_id = contours["top"].id
        front_contour_id = contours["front"].id
        side_contour_id = contours["side"].id

    smooth_response = client.post(
        f"/tools/{tool_id}/contours/{top_contour_id}/smooth",
        data={"smoothing_level": "1", "simplification_tolerance_mm": "0,2"},
        follow_redirects=True,
    )
    assert smooth_response.status_code == 200
    assert "?view=top" in smooth_response.request.full_path or "Aktive Ansicht: Draufsicht" in smooth_response.get_data(as_text=True)

    offset_response = client.post(
        f"/tools/{tool_id}/contours/{front_contour_id}/offset",
        data={"offset_mm": "1,0"},
        follow_redirects=True,
    )
    assert offset_response.status_code == 200
    assert "Aktive Ansicht: Vorderansicht" in offset_response.get_data(as_text=True)

    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).all()
        assert len(active) == 3
        by_view = {contour.view_type: contour for contour in active}
        assert by_view["top"].contour_type == "smoothed"
        assert by_view["front"].contour_type == "offset"
        assert by_view["side"].id == side_contour_id
        assert by_view["side"].contour_type == "outer_detected"


def test_model3d_requires_all_three_views(client, app):
    create_tool_with_image(client, "Nur-Draufsicht")
    with app.app_context():
        tool_id = Tool.query.filter_by(name="Nur-Draufsicht").one().id

    response = client.post(
        f"/exports/tools/{tool_id}/model3d",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "3D-Koerper konnte nicht erstellt werden" in response.get_data(as_text=True)
    with app.app_context():
        assert Export.query.filter_by(tool_id=tool_id, export_type="model_3d").count() == 0


def test_model3d_is_created_from_three_views_and_downloadable(client, app):
    tool_id = create_tool_with_three_views(client, app, "Wuerfel")

    response = client.post(
        f"/exports/tools/{tool_id}/model3d",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "3D-Koerper wurde aus Draufsicht, Vorderansicht und Seitenansicht erstellt" in html
    assert "STL herunterladen" in html
    assert "STEP herunterladen" in html
    assert "3D-Koerper an CAD uebergeben" in html

    with app.app_context():
        export = Export.query.filter_by(tool_id=tool_id, export_type="model_3d").one()
        assert export.options_json["source"] == "three_views"
        assert set(export.options_json["views"].keys()) == {"top", "front", "side"}
        assert export.options_json["triangle_count"] > 0
        assert export.options_json["volume_mm3"] > 0
        assert export.options_json["bounding_box_mm"]["width"] > 0
        assert export.options_json["bounding_box_mm"]["depth"] > 0
        assert export.options_json["bounding_box_mm"]["height"] > 0
        assert export.options_json["step_filename"].endswith(".step")
        assert export.options_json["step_error"] is None
        stored_path = Path(app.config["STORAGE_PATH"]).resolve() / export.file_path
        assert stored_path.is_file()
        assert stored_path.stat().st_size > 84
        step_path = stored_path.with_suffix(".step")
        assert step_path.is_file()
        assert step_path.read_bytes().startswith(b"ISO-10303-21")

    download = client.get(f"/exports/tools/{tool_id}/model3d.stl?view=top")
    assert download.status_code == 200
    assert download.mimetype == "model/stl"
    assert "attachment" in download.headers["Content-Disposition"]
    stl_bytes = download.get_data()
    assert len(stl_bytes) > 84
    assert stl_bytes[0:5] != b"solid" or len(stl_bytes) > 200

    step_download = client.get(f"/exports/tools/{tool_id}/model3d.step?view=top")
    assert step_download.status_code == 200
    assert step_download.mimetype == "model/step"
    assert "attachment" in step_download.headers["Content-Disposition"]
    assert step_download.get_data().startswith(b"ISO-10303-21")


def test_model3d_can_be_sent_to_configured_cad(client, app, monkeypatch):
    tool_id = create_tool_with_three_views(client, app, "CAD-3D")
    configure_cad(client, "solidcraft", "/opt/solidcraft")

    captured = {}

    def fake_import_model(self, *, user, tool, stl_path):
        captured["tool_id"] = tool.id
        captured["stl_path"] = Path(stl_path)
        captured["stl_bytes"] = Path(stl_path).read_bytes()
        return {"mode": "launch", "stl_path": str(stl_path)}

    monkeypatch.setattr(CadImportService, "import_model_stl", fake_import_model)

    response = client.post(
        f"/exports/tools/{tool_id}/model3d/cad",
        data={"return_view": "side"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "3D-Koerper wurde an SolidCraft uebergeben" in html
    assert "Aktive Ansicht: Seitenansicht" in html
    assert captured["tool_id"] == tool_id
    assert captured["stl_path"].is_file()
    assert len(captured["stl_bytes"]) > 84

    with app.app_context():
        export = Export.query.filter_by(tool_id=tool_id, export_type="model_3d").one()
        assert export.options_json["cad_system"] == "solidcraft"
        assert export.options_json["mode"] == "launch"


def test_model3d_service_intersects_three_silhouettes(tmp_path):
    class FakeContour:
        def __init__(self, points):
            self.geometry_data = {"points_mm": points}

    result = Model3DService().generate(
        contours_by_view={
            "top": FakeContour([[0, 0], [20, 0], [20, 10], [0, 10]]),
            "front": FakeContour([[0, 0], [20, 0], [20, 8], [0, 8]]),
            "side": FakeContour([[0, 0], [10, 0], [10, 8], [0, 8]]),
        },
        output_dir=tmp_path,
        base_name="box",
    )
    assert result["triangle_count"] > 0
    assert result["volume_mm3"] == 1600.0
    assert result["bounding_box_mm"] == {"width": 20.0, "depth": 10.0, "height": 8.0}
    assert Path(result["stl_path"]).is_file()
    assert Path(result["scad_path"]).is_file()
    assert result["step_error"] is None
    assert Path(result["step_path"]).is_file()
    assert Path(result["step_path"]).read_bytes().startswith(b"ISO-10303-21")


def test_custom_cad_service_launches_configured_program_with_stl(tmp_path, monkeypatch):
    fake_program = tmp_path / "fake-cad"
    fake_program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_program.chmod(0o755)
    stl_path = tmp_path / "model.stl"
    stl_path.write_bytes(b"\x00" * 100)

    calls = []

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return object()

    monkeypatch.setattr("app.exports.cad_import.subprocess.Popen", fake_popen)

    class FakeUser:
        cad_config_json = {"system": "custom", "command": str(fake_program)}

    class FakeTool:
        name = "Test"

    result = CadImportService().import_model_stl(
        user=FakeUser(),
        tool=FakeTool(),
        stl_path=stl_path,
    )
    assert result["mode"] == "launch"
    assert calls[0][0] == [str(fake_program), str(stl_path.resolve())]


def test_rotate_contour_180_fixes_view_orientation_without_affecting_other_views(client, app):
    tool_id = create_tool_with_three_views(client, app, "Dreh-Test")
    with app.app_context():
        active = {
            contour.view_type: contour
            for contour in Contour.query.filter_by(tool_id=tool_id, is_active=True).all()
        }
        top_contour_id = active["top"].id
        front_contour_id = active["front"].id
        side_contour_id = active["side"].id
        original_points = active["top"].geometry_data["points_mm"]
        width = active["top"].geometry_data["bounding_box_mm"]["width"]
        height = active["top"].geometry_data["bounding_box_mm"]["height"]

    detail_html = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert "Kontur um 180° drehen" in detail_html
    assert "180° drehen" in detail_html

    response = client.post(
        f"/tools/{tool_id}/contours/{top_contour_id}/rotate-180",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Kontur wurde um 180 Grad gedreht" in response.get_data(as_text=True)
    assert "Aktive Ansicht: Draufsicht" in response.get_data(as_text=True)

    with app.app_context():
        top_active = Contour.query.filter_by(tool_id=tool_id, view_type="top", is_active=True).one()
        assert top_active.contour_type == "rotated"
        assert top_active.parent_contour_id == top_contour_id
        assert top_active.geometry_data["rotation_180"] is True
        assert top_active.geometry_data["bounding_box_mm"]["width"] == width
        assert top_active.geometry_data["bounding_box_mm"]["height"] == height
        rotated_points = top_active.geometry_data["points_mm"]
        assert len(rotated_points) == len(original_points)
        # 180-degree rotation maps each point to (width - x, height - y).
        expected = sorted([round(width - x, 3), round(height - y, 3)] for x, y in original_points)
        assert sorted(rotated_points) == expected

        front_active = Contour.query.filter_by(tool_id=tool_id, view_type="front", is_active=True).one()
        side_active = Contour.query.filter_by(tool_id=tool_id, view_type="side", is_active=True).one()
        assert front_active.id == front_contour_id
        assert side_active.id == side_contour_id


def test_model3d_can_be_sent_to_configured_cad_as_step(client, app, monkeypatch):
    tool_id = create_tool_with_three_views(client, app, "CAD-3D-STEP")
    configure_cad(client, "solidcraft", "/opt/solidcraft")

    captured = {}
    called = {"stl": False}

    def fake_import_step(self, *, user, tool, step_path):
        captured["tool_id"] = tool.id
        captured["step_path"] = Path(step_path)
        captured["step_bytes"] = Path(step_path).read_bytes()
        return {"mode": "launch", "step_path": str(step_path)}

    def fake_import_stl(self, *, user, tool, stl_path):
        called["stl"] = True
        raise AssertionError("STL darf bei Auswahl STEP nicht verwendet werden")

    monkeypatch.setattr(CadImportService, "import_model_step", fake_import_step)
    monkeypatch.setattr(CadImportService, "import_model_stl", fake_import_stl)

    response = client.post(
        f"/exports/tools/{tool_id}/model3d/cad",
        data={"return_view": "top", "model_format": "step"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "3D-Koerper wurde an SolidCraft uebergeben (STEP)" in html
    assert 'name="model_format"' in html
    assert "STL (Mesh)" in html
    assert "STEP (Solid)" in html
    assert not called["stl"]
    assert captured["tool_id"] == tool_id
    assert captured["step_bytes"].startswith(b"ISO-10303-21")

    with app.app_context():
        export = Export.query.filter_by(tool_id=tool_id, export_type="model_3d").one()
        assert export.options_json["cad_system"] == "solidcraft"
        assert export.options_json["cad_format"] == "step"
        assert export.options_json["mode"] == "launch"


def test_model3d_cad_handoff_rejects_unknown_format(client, app):
    tool_id = create_tool_with_three_views(client, app, "CAD-Format-Test")
    configure_cad(client, "solidcraft", "/opt/solidcraft")

    response = client.post(
        f"/exports/tools/{tool_id}/model3d/cad",
        data={"return_view": "top", "model_format": "iges"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Bitte waehlen Sie STL oder STEP als Dateiformat." in response.get_data(as_text=True)
    with app.app_context():
        assert Export.query.filter_by(tool_id=tool_id, export_type="model_3d").count() == 0


def test_custom_cad_service_launches_configured_program_with_step(tmp_path, monkeypatch):
    fake_program = tmp_path / "fake-cad"
    fake_program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_program.chmod(0o755)
    step_path = tmp_path / "model.step"
    step_path.write_text("ISO-10303-21;\n", encoding="utf-8")

    calls = []

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return object()

    monkeypatch.setattr("app.exports.cad_import.subprocess.Popen", fake_popen)

    class FakeUser:
        cad_config_json = {"system": "custom", "command": str(fake_program)}

    class FakeTool:
        name = "Test"

    result = CadImportService().import_model_step(
        user=FakeUser(),
        tool=FakeTool(),
        step_path=step_path,
    )
    assert result["mode"] == "launch"
    assert result["model_format"] == "step"
    assert calls[0][0] == [str(fake_program), str(step_path.resolve())]


def test_model3d_service_works_with_two_views(tmp_path):
    class FakeContour:
        def __init__(self, points):
            self.geometry_data = {"points_mm": points}

    contours = {
        "top": FakeContour([[0, 0], [20, 0], [20, 10], [0, 10]]),
        "front": FakeContour([[0, 0], [20, 0], [20, 8], [0, 8]]),
        "side": FakeContour([[0, 0], [10, 0], [10, 8], [0, 8]]),
    }
    for name, keys in (("top_front", ("top", "front")), ("top_side", ("top", "side"))):
        result = Model3DService().generate(
            contours_by_view={key: contours[key] for key in keys},
            output_dir=tmp_path,
            base_name=name,
        )
        assert result["triangle_count"] > 0
        assert result["volume_mm3"] == 1600.0
        assert result["bounding_box_mm"] == {"width": 20.0, "depth": 10.0, "height": 8.0}
        assert set(result["view_point_counts"].keys()) == set(keys)
        assert Path(result["step_path"]).read_bytes().startswith(b"ISO-10303-21")


def test_model3d_is_created_from_top_and_front_only(client, app):
    create_tool_with_image(client, "Zwei-Ansichten")
    with app.app_context():
        tool_id = Tool.query.filter_by(name="Zwei-Ansichten").one().id
    assert upload_view(client, tool_id, "front", "front_only.png").status_code == 200

    detail = client.get(f"/tools/{tool_id}?view=top")
    assert "3D-Koerper erstellen" in detail.get_data(as_text=True)

    response = client.post(
        f"/exports/tools/{tool_id}/model3d",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "3D-Koerper wurde aus Draufsicht und Vorderansicht erstellt" in html
    assert "STL herunterladen" in html
    assert "STEP herunterladen" in html

    with app.app_context():
        export = Export.query.filter_by(tool_id=tool_id, export_type="model_3d").one()
        assert set(export.options_json["views"].keys()) == {"top", "front"}
        assert export.options_json["step_error"] is None
        assert export.options_json["triangle_count"] > 0
        assert export.options_json["volume_mm3"] > 0


def test_step_is_true_intersection_of_view_models(tmp_path):
    class FakeContour:
        def __init__(self, points):
            self.geometry_data = {"points_mm": points}

    result = Model3DService().generate(
        contours_by_view={
            "top": FakeContour([[0, 0], [20, 0], [20, 10], [0, 10]]),
            "front": FakeContour([[0, 0], [10, 0], [10, 8], [0, 8]]),
            "side": FakeContour([[0, 0], [5, 0], [5, 8], [0, 8]]),
        },
        output_dir=tmp_path,
        base_name="intersection_check",
    )
    assert result["volume_mm3"] == 400.0
    assert result["step_error"] is None
    if shutil.which("solidcraft-cli"):
        completed = subprocess.run(
            ["solidcraft-cli", "eval", "--in", str(result["step_path"])],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(completed.stdout)
        step_volume = sum(float(body["volume_mm3"]) for body in data["bodies"])
        assert abs(step_volume - 400.0) < 0.1


def test_step_uses_curves_for_round_contours(tmp_path):
    import math

    class FakeContour:
        def __init__(self, points):
            self.geometry_data = {"points_mm": points}

    circle = [
        [20 + 20 * math.cos(2 * math.pi * index / 36), 20 + 20 * math.sin(2 * math.pi * index / 36)]
        for index in range(36)
    ]
    rectangle = [[0, 0], [40, 0], [40, 10], [0, 10]]
    service = Model3DService()
    circle_commands = service.build_profile_commands(circle, sketch_id=1)
    assert len(circle_commands) == 1
    assert circle_commands[0][0] == "sketch.spline.control_knots"
    assert circle_commands[0][1]["degree"] == 3
    assert len(circle_commands[0][1]["knots"]) == len(circle_commands[0][1]["points"]) + 4
    assert service.last_profile_max_deviation_mm <= service.curve_tolerance_mm
    assert service.curve_tolerance_mm <= 0.2
    rectangle_commands = service.build_profile_commands(rectangle, sketch_id=1)
    assert all(command_name == "sketch.spline.control_knots" for command_name, _ in rectangle_commands)

    result = service.generate(
        contours_by_view={
            "top": FakeContour(circle),
            "front": FakeContour(rectangle),
            "side": FakeContour(rectangle),
        },
        output_dir=tmp_path,
        base_name="cylinder",
    )
    assert result["step_error"] is None
    if shutil.which("solidcraft-cli"):
        completed = subprocess.run(
            ["solidcraft-cli", "eval", "--in", str(result["step_path"])],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(completed.stdout)
        body = data["bodies"][0]
        assert body["face_types"].get("other", 0) >= 1
        assert body["faces"] < 20
        expected_volume = math.pi * 20 * 20 * 10
        assert abs(float(body["volume_mm3"]) - expected_volume) < expected_volume * 0.02


def test_rotate_90_and_mirror_contour_routes_create_new_versions(client, app):
    tool_id = create_tool_with_three_views(client, app, "90-Mirror-Test")
    with app.app_context():
        original = Contour.query.filter_by(tool_id=tool_id, view_type="top", is_active=True).one()
        original_id = original.id
        original_width = original.width_mm
        original_height = original.height_mm

    detail = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert "Kontur um 90° drehen" in detail
    assert "Spiegeln vertikal" in detail
    assert "Spiegeln horizontal" in detail

    rotate = client.post(
        f"/tools/{tool_id}/contours/{original_id}/rotate-90",
        follow_redirects=True,
    )
    assert rotate.status_code == 200
    assert "Kontur wurde um 90 Grad gedreht" in rotate.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, view_type="top", is_active=True).one()
        assert active.contour_type == "rotated"
        assert active.parent_contour_id == original_id
        assert abs(active.width_mm - original_height) < 0.01
        assert abs(active.height_mm - original_width) < 0.01
        rotated_id = active.id

    mirror_vertical = client.post(
        f"/tools/{tool_id}/contours/{rotated_id}/mirror-vertical",
        follow_redirects=True,
    )
    assert mirror_vertical.status_code == 200
    assert "Kontur wurde vertikal gespiegelt" in mirror_vertical.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, view_type="top", is_active=True).one()
        assert active.contour_type == "mirrored"
        assert active.parent_contour_id == rotated_id
        assert active.geometry_data["mirror"]["axis"] == "vertical"
        mirrored_id = active.id

    mirror_horizontal = client.post(
        f"/tools/{tool_id}/contours/{mirrored_id}/mirror-horizontal",
        follow_redirects=True,
    )
    assert mirror_horizontal.status_code == 200
    assert "Kontur wurde horizontal gespiegelt" in mirror_horizontal.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, view_type="top", is_active=True).one()
        assert active.contour_type == "mirrored"
        assert active.parent_contour_id == mirrored_id
        assert active.geometry_data["mirror"]["axis"] == "horizontal"

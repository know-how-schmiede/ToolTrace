from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.extensions import db
from app.models import Contour, ProcessedImage, ProcessingJob, SourceImage, Tool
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


def create_tool_with_view(client, app, name: str, view_type: str = "top", filename: str = "top.png") -> int:
    if view_type == "top":
        register_and_login(client)
        response = client.post(
            "/tools/new",
            data={
                "name": name,
                "category_id": "0",
                "background_key": "light_table_a4",
                "image": (make_page_image_bytes(), filename),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert response.status_code == 200
        with app.app_context():
            return Tool.query.filter_by(name=name).one().id
    response = client.post(
        f"/tools/{TEMPLATE_TOOL_ID}",
        data={
            "view_type": view_type,
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), filename),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200
    return TEMPLATE_TOOL_ID


TEMPLATE_TOOL_ID = 0


def test_contour_cleanup_actions_create_new_versions(client, app):
    tool_id = create_tool_with_view(client, app, "Bereinigen")
    with app.app_context():
        contour_id = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id

    detail = client.get(f"/tools/{tool_id}?view=top")
    html = detail.get_data(as_text=True)
    assert "Umriss-Editor" in html
    assert "Riffelungen glaetten" in html
    assert "Symmetrisch machen" in html
    assert "Kanten begradigen" in html
    assert "contourEditorSvg" in html

    ripple_response = client.post(
        f"/tools/{tool_id}/contours/{contour_id}/smooth-ripples",
        data={"ripple_strength": "2", "simplification_tolerance_mm": "0,2"},
        follow_redirects=True,
    )
    assert ripple_response.status_code == 200
    assert "Feine Riffelungen wurden geglaettet" in ripple_response.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "ripple_smoothed"
        assert active.parent_contour_id == contour_id
        ripple_id = active.id

    symmetry_response = client.post(
        f"/tools/{tool_id}/contours/{ripple_id}/symmetrize",
        data={"symmetry_axis": "vertical"},
        follow_redirects=True,
    )
    assert symmetry_response.status_code == 200
    assert "Kontur wurde symmetrisch gemacht" in symmetry_response.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "symmetrized"
        assert active.parent_contour_id == ripple_id
        assert active.geometry_data["symmetry"]["axis"] == "vertical"
        symmetry_id = active.id

    straighten_response = client.post(
        f"/tools/{tool_id}/contours/{symmetry_id}/straighten",
        data={"straightening_tolerance_mm": "1,0"},
        follow_redirects=True,
    )
    assert straighten_response.status_code == 200
    assert "Kanten wurden begradigt" in straighten_response.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "straightened"
        assert active.parent_contour_id == symmetry_id
        assert active.geometry_data["straightening"]["tolerance_mm"] == 1.0
        assert ProcessedImage.query.filter_by(image_type="edited_contour_preview").count() == 3


def test_contour_editor_saves_manual_points(client, app):
    tool_id = create_tool_with_view(client, app, "Editor-Test")
    with app.app_context():
        contour_id = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id

    response = client.post(
        f"/tools/{tool_id}/contours/{contour_id}/editor",
        data={"points_json": json.dumps([[10, 10], [110, 10], [110, 60], [10, 60]])},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Umriss wurde gespeichert" in response.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "edited"
        assert active.parent_contour_id == contour_id
        assert active.width_mm == 100.0
        assert active.height_mm == 50.0
        assert active.area_mm2 == 5000.0
        assert active.perimeter_mm == 300.0
        assert active.geometry_data["editor"]["method"] == "manual_svg_editor"
        assert active.geometry_data["points_mm"] == [
            [0.0, 0.0],
            [100.0, 0.0],
            [100.0, 50.0],
            [0.0, 50.0],
        ]
        preview = ProcessedImage.query.filter_by(image_type="edited_contour_preview").one()
        stored = Path(app.config["STORAGE_PATH"]).resolve() / preview.file_path
        assert stored.is_file()
        edited_contour_id = active.id

    invalid = client.post(
        f"/tools/{tool_id}/contours/{edited_contour_id}/editor",
        data={"points_json": json.dumps([[0, 0], [10, 0]])},
        follow_redirects=True,
    )
    assert invalid.status_code == 200
    assert "Der bearbeitete Umriss ist ungueltig" in invalid.get_data(as_text=True)
    with app.app_context():
        assert Contour.query.filter_by(tool_id=tool_id).count() == 2


def test_uploaded_image_can_be_deleted_for_reupload(client, app):
    tool_id = create_tool_with_view(client, app, "Bild loeschen")
    global TEMPLATE_TOOL_ID
    TEMPLATE_TOOL_ID = tool_id
    front_response = client.post(
        f"/tools/{tool_id}",
        data={
            "view_type": "front",
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), "front.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert front_response.status_code == 200

    with app.app_context():
        top_image = SourceImage.query.filter_by(tool_id=tool_id, view_type="top").one()
        top_image_id = top_image.id
        top_jobs = ProcessingJob.query.filter_by(source_image_id=top_image.id).all()
        top_job_ids = [job.id for job in top_jobs]
        top_contour_ids = [
            contour.id
            for contour in Contour.query.filter(Contour.processing_job_id.in_(top_job_ids)).all()
        ]
        top_processed = ProcessedImage.query.filter(ProcessedImage.processing_job_id.in_(top_job_ids)).all()
        top_processed_paths = [item.file_path for item in top_processed]
        top_source_path = Path(app.config["STORAGE_PATH"]).resolve() / top_image.original_path
        assert top_source_path.is_file()
        front_image_count = SourceImage.query.filter_by(tool_id=tool_id, view_type="front").count()
        front_contour_count = Contour.query.filter_by(tool_id=tool_id, view_type="front", is_active=True).count()

    detail = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert f"/tools/{tool_id}/images/{top_image_id}/delete" in detail

    response = client.post(
        f"/tools/{tool_id}/images/{top_image_id}/delete",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "wurde geloescht" in response.get_data(as_text=True)

    with app.app_context():
        assert db.session.get(SourceImage, top_image_id) is None
        assert ProcessingJob.query.filter(ProcessingJob.id.in_(top_job_ids)).count() == 0
        assert Contour.query.filter(Contour.id.in_(top_contour_ids)).count() == 0
        assert ProcessedImage.query.filter(ProcessedImage.processing_job_id.in_(top_job_ids)).count() == 0
        assert SourceImage.query.filter_by(tool_id=tool_id, view_type="front").count() == front_image_count
        assert Contour.query.filter_by(tool_id=tool_id, view_type="front", is_active=True).count() == front_contour_count
        assert not top_source_path.exists()
        storage_root = Path(app.config["STORAGE_PATH"]).resolve()
        assert all(not (storage_root / relative).exists() for relative in top_processed_paths)

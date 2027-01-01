from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.exports.svg_import import SvgImportService
from app.extensions import db
from app.models import Contour, Export, ProcessedImage, SourceImage, User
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


def create_tool(client, app, name: str = "Workflow-Test") -> int:
    register_and_login(client)
    response = client.post(
        "/tools/new",
        data={
            "name": name,
            "category_id": "0",
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), "workflow.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        from app.models import Tool

        return Tool.query.filter_by(name=name).one().id


def post_settings(client, **overrides):
    data = {
        "a4_width_cm": "31,3",
        "a4_height_cm": "21,5",
        "a5_width_cm": "21,5",
        "a5_height_cm": "15,8",
        "a3_width_cm": "43,0",
        "a3_height_cm": "31,3",
    }
    data.update(overrides)
    return client.post("/settings", data=data, follow_redirects=True)


def test_external_program_settings_are_saved_and_loaded(client, app):
    register_and_login(client)
    page = client.get("/settings")
    html = page.get_data(as_text=True)
    assert "Externe Programme" in html
    assert 'name="image_editor_command"' in html
    assert 'name="vector_editor_command"' in html

    response = post_settings(
        client,
        image_editor_command="/usr/bin/gimp",
        vector_editor_command="/usr/bin/inkscape",
    )
    assert response.status_code == 200
    assert "Einstellungen wurden gespeichert" in response.get_data(as_text=True)
    with app.app_context():
        user = User.query.filter_by(email="user@example.com").one()
        assert user.editor_config_json == {
            "image_editor": "/usr/bin/gimp",
            "vector_editor": "/usr/bin/inkscape",
        }
    loaded = client.get("/settings").get_data(as_text=True)
    assert "/usr/bin/gimp" in loaded
    assert "/usr/bin/inkscape" in loaded


def test_undo_restores_previous_contour_version(client, app):
    tool_id = create_tool(client, app, "Undo-Test")
    with app.app_context():
        original_id = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id

    smooth = client.post(
        f"/tools/{tool_id}/contours/{original_id}/smooth",
        data={"smoothing_level": "2", "simplification_tolerance_mm": "0,5"},
        follow_redirects=True,
    )
    assert smooth.status_code == 200
    with app.app_context():
        smoothed = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert smoothed.contour_type == "smoothed"
        assert smoothed.parent_contour_id == original_id
        smoothed_id = smoothed.id

    detail = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert "Letzte Aenderung rueckgaengig machen" in detail

    undo = client.post(
        f"/tools/{tool_id}/contours/{smoothed_id}/undo",
        follow_redirects=True,
    )
    assert undo.status_code == 200
    assert "Die letzte Aenderung wurde rueckgaengig gemacht" in undo.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.id == original_id
        assert active.is_active is True
        assert db.session.get(Contour, smoothed_id).is_active is False


def test_edit_and_reload_mask_overlay_and_svg_with_external_programs(client, app, monkeypatch):
    tool_id = create_tool(client, app, "Extern-Test")
    response = post_settings(
        client,
        image_editor_command="/usr/bin/gimp",
        vector_editor_command="/usr/bin/inkscape",
    )
    assert response.status_code == 200

    launches = []

    class FakeProcess:
        pass

    def fake_popen(command, **kwargs):
        launches.append((command, kwargs))
        return FakeProcess()

    monkeypatch.setattr("app.tools.external_editors.subprocess.Popen", fake_popen)

    with app.app_context():
        mask_image = ProcessedImage.query.filter_by(image_type="cleaned_mask").one()
        overlay_image = ProcessedImage.query.filter_by(image_type="contour_overlay").one()
        mask_id = mask_image.id
        overlay_id = overlay_image.id
        mask_path = Path(app.config["STORAGE_PATH"]).resolve() / mask_image.file_path
        overlay_path = Path(app.config["STORAGE_PATH"]).resolve() / overlay_image.file_path
        contour_id = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id
        original_width = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().width_mm
        assert mask_path.is_file()
        assert overlay_path.is_file()

    detail = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert "In Grafikprogramm bearbeiten" in detail
    assert "Korrekturen laden" in detail
    assert "SVG im Vektorprogramm bearbeiten" in detail
    assert "SVG-Korrekturen laden" in detail

    edit_mask = client.post(
        f"/tools/{tool_id}/processed-images/{mask_id}/edit",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert edit_mask.status_code == 200
    assert "im Grafikprogramm geoeffnet" in edit_mask.get_data(as_text=True)
    assert launches
    assert launches[-1][0] == ["/usr/bin/gimp", str(mask_path.resolve())]

    # Maske simulieren, wie sie aus dem Grafikprogramm gespeichert wurde.
    with Image.open(mask_path) as mask_img:
        size = mask_img.size
    edited_mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(edited_mask)
    draw.rectangle((size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4), fill=255)
    edited_mask.save(mask_path)

    reload_mask = client.post(
        f"/tools/{tool_id}/processed-images/{mask_id}/reload",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert reload_mask.status_code == 200
    assert "Korrigierte Werkzeugmaske wurde geladen und die Kontur neu berechnet" in reload_mask.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "mask_corrected"
        assert active.parent_contour_id == contour_id
        assert active.width_mm != original_width
        assert active.width_mm > 0
        corrected_id = active.id

    # Overlay-Bild bearbeiten und neu laden (nur Bildvorschau).
    with Image.open(overlay_path) as overlay_img:
        overlay_copy = overlay_img.copy()
    overlay_copy.save(overlay_path)
    reload_overlay = client.post(
        f"/tools/{tool_id}/processed-images/{overlay_id}/reload",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert reload_overlay.status_code == 200
    assert "Korrigiertes Bild wurde neu geladen" in reload_overlay.get_data(as_text=True)

    # SVG in Inkscape oeffnen und anschliessend veraendert laden.
    edit_svg = client.post(
        f"/tools/{tool_id}/contours/{corrected_id}/svg/edit",
        follow_redirects=True,
    )
    assert edit_svg.status_code == 200
    assert "SVG-Kontur wurde im Vektorzeichenprogramm geoeffnet" in edit_svg.get_data(as_text=True)
    svg_command = launches[-1][0]
    assert svg_command[0] == "/usr/bin/inkscape"
    svg_path = Path(svg_command[1])
    assert svg_path.is_file()
    svg_path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="40mm" viewBox="0 0 80 40">\n'
        '  <path id="offset-contour" d="M 0 40 L 80 40 L 80 0 L 0 0 Z"/>\n'
        "</svg>\n",
        encoding="utf-8",
    )
    reload_svg = client.post(
        f"/tools/{tool_id}/contours/{corrected_id}/svg/reload",
        follow_redirects=True,
    )
    assert reload_svg.status_code == 200
    assert "SVG-Kontur wurde geladen und als neue Konturversion gespeichert" in reload_svg.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "svg_edited"
        assert active.parent_contour_id == corrected_id
        assert active.width_mm == 80.0
        assert active.height_mm == 40.0
        assert active.area_mm2 == 3200.0
        assert active.perimeter_mm == 240.0
        assert active.geometry_data["svg_import"]["method"] == "external_vector_editor"
        svg_edited_id = active.id

    # Undo nimmt auch die SVG-Aenderung zurueck.
    undo = client.post(
        f"/tools/{tool_id}/contours/{svg_edited_id}/undo",
        follow_redirects=True,
    )
    assert undo.status_code == 200
    with app.app_context():
        assert Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id == corrected_id


def test_svg_import_handles_relative_commands_and_transform(tmp_path):
    svg_path = tmp_path / "edited.svg"
    svg_path.write_text(
        '<?xml version="1.0"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">\n'
        '  <g transform="translate(10,5) scale(0.5)">\n'
        '    <path d="m 0 0 l 160 0 l 0 80 l -160 0 z"/>\n'
        "  </g>\n"
        "</svg>\n",
        encoding="utf-8",
    )
    points = SvgImportService().points_mm_from_svg(svg_path)
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    assert max(xs) - min(xs) == 80.0
    assert max(ys) - min(ys) == 40.0


def test_regenerate_svgs_updates_all_files_after_mask_change(client, app):
    tool_id = create_tool(client, app, "SVG-Regenerieren")
    with app.app_context():
        old_contour = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        mask_image = ProcessedImage.query.filter_by(image_type="cleaned_mask").one()
        mask_id = mask_image.id
        mask_path = Path(app.config["STORAGE_PATH"]).resolve() / mask_image.file_path

    # Erstes SVG-Exportfile fuer die alte Kontur anlegen.
    initial_download = client.get(f"/exports/tools/{tool_id}/svg?view=top")
    assert initial_download.status_code == 200
    with app.app_context():
        old_export = Export.query.filter_by(tool_id=tool_id, export_type="svg").order_by(Export.id.desc()).first()
        old_svg_path = Path(app.config["STORAGE_PATH"]).resolve() / old_export.file_path
        old_svg_content = old_svg_path.read_text(encoding="utf-8")
        old_contour_id = old_contour.id

    # Maske aendern und neu laden.
    with Image.open(mask_path) as mask_img:
        size = mask_img.size
    edited_mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(edited_mask)
    draw.rectangle((size[0] // 3, size[1] // 3, size[0] * 2 // 3, size[1] * 2 // 3), fill=255)
    edited_mask.save(mask_path)
    reload_mask = client.post(
        f"/tools/{tool_id}/processed-images/{mask_id}/reload",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert reload_mask.status_code == 200
    with app.app_context():
        new_contour = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert new_contour.id != old_contour_id
        new_contour_id = new_contour.id

    detail = client.get(f"/tools/{tool_id}?view=top").get_data(as_text=True)
    assert "SVG-Dateien neu generieren" in detail

    regenerate = client.post(
        f"/tools/{tool_id}/contours/regenerate-svgs",
        data={"return_view": "top"},
        follow_redirects=True,
    )
    assert regenerate.status_code == 200
    assert "SVG-Dateien wurden neu generiert" in regenerate.get_data(as_text=True)

    with app.app_context():
        exports_dir = Path(app.config["STORAGE_PATH"]).resolve() / "users" / "1" / "tools" / str(tool_id) / "exports"
        active_svg_path = exports_dir / f"tool_{tool_id}_contour_{new_contour_id}.svg"
        assert active_svg_path.is_file()
        new_svg_content = active_svg_path.read_text(encoding="utf-8")
        assert new_svg_content != old_svg_content
        # Auch bereits exportierte SVG-Datei derselben Ansicht wird aktualisiert.
        assert old_svg_path.is_file()
        assert old_svg_path.read_text(encoding="utf-8") == new_svg_content
        active_export = Export.query.filter_by(
            tool_id=tool_id,
            contour_id=new_contour_id,
            export_type="svg",
        ).first()
        assert active_export is not None


def test_svg_import_supports_inkscape_multipath_and_unitless_px(tmp_path):
    svg_path = tmp_path / "inkscape_saved.svg"
    svg_path.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'width="793.7007874015749" height="1122.5196850393702" '
        'viewBox="0 0 793.7007874015749 1122.5196850393702">\n'
        '  <defs><marker id="m"><path d="M 3,-3 L -3,3"/></marker></defs>\n'
        '  <g id="layer1">\n'
        '    <path d="M 100 500 L 500 500"/>\n'
        '    <path d="M 500 500 L 500 700"/>\n'
        '    <path d="M 500 700 L 100 700"/>\n'
        '    <path d="M 100 700 L 100 500"/>\n'
        "  </g>\n"
        "</svg>\n",
        encoding="utf-8",
    )
    points = SvgImportService().points_mm_from_svg(svg_path)
    assert len(points) == 4
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    expected_width = 400 * 25.4 / 96.0
    expected_height = 200 * 25.4 / 96.0
    assert abs((max(xs) - min(xs)) - expected_width) < 0.1
    assert abs((max(ys) - min(ys)) - expected_height) < 0.1


def test_reload_svg_from_inkscape_multipath_updates_active_contour(client, app, monkeypatch):
    monkeypatch.setattr("app.tools.external_editors.subprocess.Popen", lambda *args, **kwargs: object())
    tool_id = create_tool(client, app, "Inkscape-SVG")
    with app.app_context():
        contour_id = Contour.query.filter_by(tool_id=tool_id, is_active=True).one().id
    export_response = client.post(
        f"/tools/{tool_id}/contours/{contour_id}/svg/edit",
        follow_redirects=True,
    )
    # Ohne konfiguriertes/gefundenes Programm kann der Aufruf fehlschlagen; die Datei wird trotzdem angelegt.
    assert export_response.status_code == 200
    with app.app_context():
        tool_root = Path(app.config["STORAGE_PATH"]).resolve() / "users" / "1" / "tools" / str(tool_id)
        svg_path = tool_root / "exports" / f"tool_{tool_id}_contour_{contour_id}.svg"
    svg_path.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="793.7007874015749" '
        'height="1122.5196850393702" viewBox="0 0 793.7007874015749 1122.5196850393702">\n'
        '  <defs><marker id="m"><path d="M 3,-3 L -3,3"/></marker></defs>\n'
        '  <g id="layer1">\n'
        '    <path d="M 100 500 L 400 500"/>\n'
        '    <path d="M 400 500 L 400 700"/>\n'
        '    <path d="M 400 700 L 100 700"/>\n'
        '    <path d="M 100 700 L 100 500"/>\n'
        "  </g>\n"
        "</svg>\n",
        encoding="utf-8",
    )
    reload_response = client.post(
        f"/tools/{tool_id}/contours/{contour_id}/svg/reload",
        follow_redirects=True,
    )
    assert reload_response.status_code == 200
    assert "SVG-Kontur wurde geladen" in reload_response.get_data(as_text=True)
    with app.app_context():
        active = Contour.query.filter_by(tool_id=tool_id, is_active=True).one()
        assert active.contour_type == "svg_edited"
        assert active.parent_contour_id == contour_id
        assert abs(active.width_mm - 300 * 25.4 / 96.0) < 0.1
        assert abs(active.height_mm - 200 * 25.4 / 96.0) < 0.1

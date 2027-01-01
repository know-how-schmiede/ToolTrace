from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from app.exports.cad_import import CadImportError, CadImportService, user_cad_config
from app.extensions import db
from app.models import Export, User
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


def create_tool(client, name: str = "CAD-Test") -> None:
    register_and_login(client)
    response = client.post(
        "/tools/new",
        data={
            "name": name,
            "category_id": "0",
            "background_key": "light_table_a4",
            "image": (make_page_image_bytes(), "cad.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200


def configure_cad(client, system: str, command: str = ""):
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
    return response


def test_settings_page_shows_and_saves_cad_configuration(client, app):
    register_and_login(client)

    settings_page = client.get("/settings")
    html = settings_page.get_data(as_text=True)
    assert settings_page.status_code == 200
    assert "CAD-Import" in html
    assert "MitCad" in html
    assert "SolidCraft" in html
    assert 'name="cad_system"' in html
    assert 'name="cad_command"' in html

    response = client.post(
        "/settings",
        data={
            "a4_width_cm": "31,3",
            "a4_height_cm": "21,5",
            "a5_width_cm": "21,5",
            "a5_height_cm": "15,8",
            "a3_width_cm": "43,0",
            "a3_height_cm": "31,3",
            "cad_system": "solidcraft",
            "cad_command": "/opt/solidcraft",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Einstellungen wurden gespeichert" in response.get_data(as_text=True)
    with app.app_context():
        user = User.query.filter_by(email="user@example.com").one()
        assert user.cad_config_json == {"system": "solidcraft", "command": "/opt/solidcraft"}


def test_load_to_cad_button_is_next_to_download_svg(client, app):
    create_tool(client)

    with app.app_context():
        from app.models import Tool

        tool_id = Tool.query.one().id

    detail = client.get(f"/tools/{tool_id}")
    html = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert "Download SVG" in html
    assert "Load to CAD" in html
    assert f"/exports/tools/{tool_id}/cad" in html


def test_load_to_cad_without_configuration_redirects_with_warning(client, app):
    create_tool(client)
    with app.app_context():
        from app.models import Tool

        tool_id = Tool.query.one().id

    response = client.post(
        f"/exports/tools/{tool_id}/cad",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "kein CAD-System konfiguriert" in response.get_data(as_text=True)
    with app.app_context():
        assert Export.query.filter_by(export_type="cad_import").count() == 0


def test_load_to_cad_passes_svg_to_configured_cad_and_records_export(
    client, app, monkeypatch, tmp_path
):
    create_tool(client)
    configure_cad(client, "solidcraft", "/opt/solidcraft")
    with app.app_context():
        from app.models import Contour, Tool

        tool = Tool.query.one()
        contour = Contour.query.filter_by(tool_id=tool.id, is_active=True).one()
        tool_id = tool.id
        contour_id = contour.id

    captured = {}

    def fake_import(self, *, user, tool, contour, svg_path):
        captured["user_id"] = user.id
        captured["tool_id"] = tool.id
        captured["contour_id"] = contour.id
        captured["svg_path"] = Path(svg_path)
        captured["svg_text"] = Path(svg_path).read_text(encoding="utf-8")
        return {"mode": "launch", "svg_path": str(svg_path)}

    monkeypatch.setattr(CadImportService, "import_contour_svg", fake_import)

    response = client.post(
        f"/exports/tools/{tool_id}/cad",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "SVG-Kontur wurde an SolidCraft uebergeben" in response.get_data(as_text=True)
    assert captured["svg_path"].is_file()
    assert '<svg xmlns="http://www.w3.org/2000/svg"' in captured["svg_text"]
    assert captured["contour_id"] == contour_id

    with app.app_context():
        export = Export.query.filter_by(export_type="cad_import").one()
        assert export.tool_id == tool_id
        assert export.contour_id == contour_id
        assert export.filename.endswith(".svg")
        assert export.options_json["cad_system"] == "solidcraft"
        assert export.options_json["mode"] == "launch"
        assert export.options_json["source"] == "manual_align_view"
        stored_path = Path(app.config["STORAGE_PATH"]).resolve() / export.file_path
        assert stored_path.is_file()


def test_load_to_cad_failure_shows_error_and_does_not_record_import(client, app, monkeypatch):
    create_tool(client)
    configure_cad(client, "mitcad", "/opt/mitcad")
    with app.app_context():
        from app.models import Tool

        tool_id = Tool.query.one().id

    def failing_import(self, *, user, tool, contour, svg_path):
        raise CadImportError("Testfehler beim Import")

    monkeypatch.setattr(CadImportService, "import_contour_svg", failing_import)

    response = client.post(
        f"/exports/tools/{tool_id}/cad",
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "CAD-Import fehlgeschlagen: Testfehler beim Import" in html
    with app.app_context():
        assert Export.query.filter_by(export_type="cad_import").count() == 0


def test_custom_cad_service_launches_configured_program_with_svg(tmp_path, monkeypatch):
    fake_program = tmp_path / "fake-cad"
    fake_program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_program.chmod(0o755)
    svg_path = tmp_path / "contour.svg"
    svg_path.write_text("<svg/>", encoding="utf-8")

    calls = []

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return object()

    monkeypatch.setattr("app.exports.cad_import.subprocess.Popen", fake_popen)

    class FakeUser:
        cad_config_json = {"system": "custom", "command": str(fake_program)}

    class FakeTool:
        name = "Test"

    class FakeContour:
        geometry_data = {"points_mm": [[0, 0], [10, 0], [10, 10]]}

    result = CadImportService().import_contour_svg(
        user=FakeUser(),
        tool=FakeTool(),
        contour=FakeContour(),
        svg_path=svg_path,
    )

    assert result["mode"] == "launch"
    assert calls
    command, kwargs = calls[0]
    assert command == [str(fake_program), str(svg_path.resolve())]
    assert kwargs["start_new_session"] is True


def test_user_cad_config_normalizes_unknown_system():
    class FakeUser:
        cad_config_json = {"system": "unbekannt", "command": "  /bin/true  "}

    assert user_cad_config(FakeUser()) == {"system": "none", "command": "/bin/true"}

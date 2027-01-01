from __future__ import annotations

from io import BytesIO
from pathlib import Path

from flask import Blueprint, current_app, flash, redirect, request, send_file, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.exports.cad_import import (
    CAD_SYSTEM_LABELS,
    CadImportError,
    CadImportService,
    user_cad_config,
)
from app.exports.model3d import Model3DError, Model3DService
from app.exports.svg_export import SvgExportService
from app.models import Contour, Export
from app.tools.services import StorageService, ToolService
from app.tools.views import DEFAULT_VIEW, VIEW_LABELS, VIEW_TYPES, normalize_view

bp = Blueprint("exports", __name__, url_prefix="/exports")


def _active_contour_for_view(tool, view_type: str):
    return (
        Contour.query.filter_by(tool_id=tool.id, view_type=view_type, is_active=True)
        .order_by(Contour.created_at.desc())
        .first_or_404()
    )


def _active_contours_by_view(tool) -> dict[str, Contour]:
    contours: dict[str, Contour] = {}
    for view_key, _ in VIEW_TYPES:
        contour = (
            Contour.query.filter_by(tool_id=tool.id, view_type=view_key, is_active=True)
            .order_by(Contour.created_at.desc())
            .first()
        )
        if contour is not None:
            contours[view_key] = contour
    return contours


def _prepare_tool_svg_export(tool, view_type: str = DEFAULT_VIEW):
    contour = _active_contour_for_view(tool, view_type)
    svg = SvgExportService().contour_svg(geometry_data=contour.geometry_data or {}, label=tool.name)
    storage_service = StorageService()
    tool_root = storage_service.ensure_tool_directories(tool.user_id, tool.id)
    filename = f"tool_{tool.id}_contour_{contour.id}.svg"
    export_path = tool_root / "exports" / filename
    export_path.write_text(svg, encoding="utf-8")
    return {
        "contour": contour,
        "svg": svg,
        "filename": filename,
        "export_path": export_path,
        "storage_service": storage_service,
        "view_type": view_type,
    }


def _create_tool_model3d_export(tool):
    contours = _active_contours_by_view(tool)
    storage_service = StorageService()
    tool_root = storage_service.ensure_tool_directories(tool.user_id, tool.id)
    result = Model3DService().generate(
        contours_by_view=contours,
        output_dir=tool_root / "exports",
        base_name=f"tool_{tool.id}_model_3d",
    )
    top_contour = contours.get("top")
    options = {
        "source": "three_views",
        "views": {
            view_key: {
                "contour_id": contour.id,
                "contour_type": contour.contour_type,
                "width_mm": contour.width_mm,
                "height_mm": contour.height_mm,
            }
            for view_key, contour in contours.items()
        },
        "bounding_box_mm": result["bounding_box_mm"],
        "volume_mm3": result["volume_mm3"],
        "volume_cm3": result["volume_cm3"],
        "triangle_count": result["triangle_count"],
        "view_point_counts": result["view_point_counts"],
        "step_filename": Path(result["step_path"]).name if result.get("step_path") else None,
        "step_bytes": result.get("step_bytes"),
        "step_error": result.get("step_error"),
        "curve_tolerance_mm": result.get("curve_tolerance_mm"),
        "curve_max_deviation_mm": result.get("curve_max_deviation_mm"),
    }
    export = Export(
        tool_id=tool.id,
        contour_id=top_contour.id if top_contour is not None else None,
        user_id=current_user.id,
        export_type="model_3d",
        file_path=storage_service.relative_to_storage(result["stl_path"]),
        filename=Path(result["stl_path"]).name,
        options_json=options,
    )
    db.session.add(export)
    db.session.commit()
    return export, result


@bp.get("/tools/<int:tool_id>/svg")
@login_required
def download_tool_svg(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    view_type = normalize_view(request.args.get("view"))
    prepared = _prepare_tool_svg_export(tool, view_type)
    contour = prepared["contour"]
    svg = prepared["svg"]
    export_path = prepared["export_path"]

    export = Export(
        tool_id=tool.id,
        contour_id=contour.id,
        user_id=current_user.id,
        export_type="svg",
        file_path=prepared["storage_service"].relative_to_storage(export_path),
        filename=prepared["filename"],
        options_json={
            "source": "manual_align_view",
            "contour_type": contour.contour_type,
            "view_type": view_type,
        },
    )
    db.session.add(export)
    db.session.commit()

    return send_file(
        BytesIO(svg.encode("utf-8")),
        mimetype="image/svg+xml",
        as_attachment=True,
        download_name=prepared["filename"],
    )


@bp.post("/tools/<int:tool_id>/cad")
@login_required
def load_tool_svg_to_cad(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    view_type = normalize_view(request.form.get("view_type") or request.args.get("view"))
    config = user_cad_config(current_user)
    if config["system"] == "none":
        flash(
            "Es ist kein CAD-System konfiguriert. Bitte waehlen Sie in den Einstellungen ein CAD aus.",
            "warning",
        )
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))

    prepared = _prepare_tool_svg_export(tool, view_type)
    contour = prepared["contour"]
    export_path = prepared["export_path"]
    storage_service = prepared["storage_service"]
    try:
        result = CadImportService().import_contour_svg(
            user=current_user,
            tool=tool,
            contour=contour,
            svg_path=export_path,
        )
    except CadImportError as exc:
        flash(f"CAD-Import fehlgeschlagen: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))

    options = {
        "source": "manual_align_view",
        "contour_type": contour.contour_type,
        "view_type": view_type,
        "cad_system": config["system"],
        **(result or {}),
    }
    export = Export(
        tool_id=tool.id,
        contour_id=contour.id,
        user_id=current_user.id,
        export_type="cad_import",
        file_path=storage_service.relative_to_storage(export_path),
        filename=prepared["filename"],
        options_json=options,
    )
    db.session.add(export)
    db.session.commit()
    label = CAD_SYSTEM_LABELS.get(config["system"], config["system"])
    flash(f"SVG-Kontur wurde an {label} uebergeben.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.post("/tools/<int:tool_id>/model3d")
@login_required
def create_tool_model3d(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    return_view = normalize_view(
        request.form.get("return_view") or request.form.get("view_type") or request.args.get("view")
    )
    try:
        export, result = _create_tool_model3d_export(tool)
    except Model3DError as exc:
        db.session.rollback()
        flash(f"3D-Koerper konnte nicht erstellt werden: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    bbox = result["bounding_box_mm"]
    used_views = [
        view_key
        for view_key, _ in VIEW_TYPES
        if view_key in ((export.options_json or {}).get("views") or {})
    ]
    labels = [VIEW_LABELS[view_key] for view_key in used_views]
    if len(labels) == 3:
        views_text = "Draufsicht, Vorderansicht und Seitenansicht"
    elif len(labels) == 2:
        views_text = f"{labels[0]} und {labels[1]}"
    else:
        views_text = ", ".join(labels)
    flash(
        f"3D-Koerper wurde aus {views_text} erstellt "
        f"({bbox['width']:.1f} x {bbox['depth']:.1f} x {bbox['height']:.1f} mm, "
        f"{result['volume_cm3']:.2f} cm³, {result['triangle_count']} Dreiecke).",
        "success",
    )
    return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))


@bp.get("/tools/<int:tool_id>/model3d.stl")
@login_required
def download_tool_model3d(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    return_view = normalize_view(request.args.get("view"))
    try:
        _, result = _create_tool_model3d_export(tool)
    except Model3DError as exc:
        db.session.rollback()
        flash(f"3D-Koerper konnte nicht erstellt werden: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    stl_path = Path(result["stl_path"])
    return send_file(
        stl_path,
        mimetype="model/stl",
        as_attachment=True,
        download_name=stl_path.name,
    )


@bp.get("/tools/<int:tool_id>/model3d.step")
@login_required
def download_tool_model3d_step(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    return_view = normalize_view(request.args.get("view"))
    try:
        _, result = _create_tool_model3d_export(tool)
    except Model3DError as exc:
        db.session.rollback()
        flash(f"3D-Koerper konnte nicht erstellt werden: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    step_path = result.get("step_path")
    if not step_path:
        flash(
            "STEP-Datei konnte nicht erstellt werden"
            + (f": {result.get('step_error')}" if result.get("step_error") else "."),
            "danger",
        )
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    step_path = Path(step_path)
    return send_file(
        step_path,
        mimetype="model/step",
        as_attachment=True,
        download_name=step_path.name,
    )


@bp.post("/tools/<int:tool_id>/model3d/cad")
@login_required
def load_tool_model3d_to_cad(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    return_view = normalize_view(
        request.form.get("return_view") or request.form.get("view_type") or request.args.get("view")
    )
    config = user_cad_config(current_user)
    if config["system"] == "none":
        flash(
            "Es ist kein CAD-System konfiguriert. Bitte waehlen Sie in den Einstellungen ein CAD aus.",
            "warning",
        )
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    file_format = (request.form.get("model_format") or request.args.get("format") or "stl").strip().lower()
    if file_format == "stp":
        file_format = "step"
    if file_format not in {"stl", "step"}:
        flash("Bitte waehlen Sie STL oder STEP als Dateiformat.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    try:
        export, result = _create_tool_model3d_export(tool)
    except Model3DError as exc:
        db.session.rollback()
        flash(f"3D-Koerper konnte nicht erstellt werden: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    if file_format == "step":
        step_path = result.get("step_path")
        if not step_path:
            flash(
                "STEP-Datei konnte nicht erstellt werden"
                + (f": {result.get('step_error')}" if result.get("step_error") else "."),
                "danger",
            )
            return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
        try:
            cad_result = CadImportService().import_model_step(
                user=current_user,
                tool=tool,
                step_path=Path(step_path),
            )
        except CadImportError as exc:
            flash(f"CAD-Import fehlgeschlagen: {exc}", "danger")
            return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    else:
        try:
            cad_result = CadImportService().import_model_stl(
                user=current_user,
                tool=tool,
                stl_path=Path(result["stl_path"]),
            )
        except CadImportError as exc:
            flash(f"CAD-Import fehlgeschlagen: {exc}", "danger")
            return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))
    export.options_json = {
        **(export.options_json or {}),
        "cad_system": config["system"],
        "cad_format": file_format,
        **(cad_result or {}),
    }
    db.session.commit()
    label = CAD_SYSTEM_LABELS.get(config["system"], config["system"])
    flash(f"3D-Koerper wurde an {label} uebergeben ({file_format.upper()}).", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))

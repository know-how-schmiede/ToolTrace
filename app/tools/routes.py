from __future__ import annotations

import json

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from pathlib import Path
from PIL import Image, UnidentifiedImageError
from werkzeug.utils import secure_filename

from app.exports.svg_export import SvgExportService
from app.exports.svg_import import SvgImportService
from app.extensions import db
from app.models import Contour, Export, ProcessedImage, ProcessingJob, SourceImage, Tool, ToolCategory
from app.processing.contour_extraction import ContourExtractionService
from app.processing.pipeline import ToolProcessingPipeline

from .backgrounds import background_choices_for_user, selected_background_for_user
from .forms import ToolForm, UploadImageForm
from .external_editors import ExternalEditorError, ExternalEditorService
from .services import StorageService, ToolService, UploadService, image_resolution_warning
from .views import DEFAULT_VIEW, VIEW_LABELS, VIEW_TYPES, normalize_view

bp = Blueprint("tools", __name__, url_prefix="/tools", template_folder="templates")


@bp.before_app_request
def seed_default_categories_once():
    if not getattr(seed_default_categories_once, "_done", False):
        ToolService().ensure_default_categories()
        seed_default_categories_once._done = True


def populate_categories(form: ToolForm) -> None:
    categories = ToolCategory.query.order_by(ToolCategory.name.asc()).all()
    form.category_id.choices = [(0, "Keine Kategorie")] + [(category.id, category.name) for category in categories]


def populate_backgrounds(form: ToolForm | UploadImageForm) -> None:
    form.background_key.choices = background_choices_for_user(current_user)


def default_tool_name_from_upload(filename: str | None) -> str:
    safe_name = secure_filename(filename or "")
    stem = Path(safe_name).stem.strip()
    return stem[:180] or "Unbenanntes Werkzeug"


def preview_match_for_active_contour(contour: Contour) -> tuple[str, str] | None:
    if contour.contour_type == "manual_aligned":
        return "manual_aligned_contour_preview", f"manual_aligned_contour_{contour.id}.png"
    if contour.contour_type == "offset":
        return "offset_contour_preview", f"offset_contour_{contour.id}.png"
    if contour.contour_type == "mask_corrected":
        return "aligned_outer_contour_preview", f"aligned_outer_contour_job_{contour.processing_job_id}.png"
    if contour.contour_type in {
        "smoothed",
        "rotated",
        "symmetrized",
        "straightened",
        "ripple_smoothed",
        "edited",
        "svg_edited",
        "mirrored",
    }:
        return "edited_contour_preview", f"edited_contour_{contour.id}.png"
    return None


def _store_derived_contour(
    *,
    tool: Tool,
    parent_contour: Contour,
    geometry_data: dict,
    contour_type: str,
    flash_message: str,
    area_mm2: float | None = None,
    perimeter_mm: float | None = None,
    rotation_deg: float | None = None,
):
    bounding_box = geometry_data["bounding_box_mm"]
    Contour.query.filter_by(
        tool_id=tool.id,
        view_type=parent_contour.view_type,
        is_active=True,
    ).update({"is_active": False})
    derived = Contour(
        tool_id=tool.id,
        view_type=parent_contour.view_type,
        processing_job_id=parent_contour.processing_job_id,
        parent_contour_id=parent_contour.id,
        version=parent_contour.version + 1,
        contour_type=contour_type,
        geometry_data=geometry_data,
        width_mm=bounding_box["width"],
        height_mm=bounding_box["height"],
        area_mm2=parent_contour.area_mm2 if area_mm2 is None else area_mm2,
        perimeter_mm=parent_contour.perimeter_mm if perimeter_mm is None else perimeter_mm,
        rotation_deg=parent_contour.rotation_deg if rotation_deg is None else rotation_deg,
        is_active=True,
    )
    db.session.add(derived)
    db.session.flush()

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    preview_path = (
        StorageService().tool_root(tool.user_id, tool.id)
        / "contours"
        / f"edited_contour_{derived.id}.png"
    )
    preview_style = (
        "green_outline"
        if (geometry_data or {}).get("offset") or (parent_contour.geometry_data or {}).get("offset")
        else "filled_red"
    )
    preview_width, preview_height = ContourExtractionService().write_geometry_preview(
        geometry_data,
        preview_path,
        style=preview_style,
    )
    db.session.add(
        ProcessedImage(
            processing_job_id=parent_contour.processing_job_id,
            image_type="edited_contour_preview",
            file_path=preview_path.relative_to(storage_root).as_posix(),
            width_px=preview_width,
            height_px=preview_height,
        )
    )
    db.session.commit()
    flash(flash_message, "success")
    return redirect(
        url_for(
            "tools.detail",
            tool_id=tool.id,
            view=normalize_view(parent_contour.view_type),
        )
    )


def _ensure_contour_svg_file(tool: Tool, contour: Contour) -> Path:
    svg = SvgExportService().contour_svg(geometry_data=contour.geometry_data or {}, label=tool.name)
    filename = f"tool_{tool.id}_contour_{contour.id}.svg"
    tool_root = StorageService().ensure_tool_directories(tool.user_id, tool.id)
    svg_path = tool_root / "exports" / filename
    svg_path.write_text(svg, encoding="utf-8")
    return svg_path


def _svg_export_files_for_view(tool: Tool, view_type: str) -> list[Path]:
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    tool_exports = StorageService().tool_root(tool.user_id, tool.id) / "exports"
    paths: list[Path] = []
    for export in Export.query.filter_by(tool_id=tool.id).order_by(Export.id.asc()).all():
        if not (export.filename or "").lower().endswith(".svg"):
            continue
        options = export.options_json or {}
        export_view = normalize_view(options.get("view_type") or DEFAULT_VIEW)
        if export_view != view_type:
            continue
        candidate = (storage_root / export.file_path).resolve()
        if storage_root not in candidate.parents or not candidate.is_file():
            continue
        try:
            candidate.relative_to(tool_exports.resolve())
        except ValueError:
            continue
        if candidate not in paths:
            paths.append(candidate)
    return paths


def _processed_image_for_tool_or_404(tool: Tool, processed_image_id: int) -> ProcessedImage:
    return (
        ProcessedImage.query.join(ProcessedImage.processing_job)
        .filter(
            ProcessedImage.id == processed_image_id,
            ProcessedImage.processing_job.has(tool_id=tool.id),
        )
        .first_or_404()
    )


def _reprocess_corrected_mask(tool: Tool, mask_image: ProcessedImage) -> Contour:
    job = mask_image.processing_job
    if job is None or job.tool_id != tool.id:
        raise ValueError("mask_job_missing")
    corrected = (
        ProcessedImage.query.filter_by(
            processing_job_id=job.id,
            image_type="perspective_corrected",
        )
        .order_by(ProcessedImage.created_at.desc())
        .first()
    )
    if corrected is None:
        raise ValueError("perspective_image_missing")
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    corrected_path = (storage_root / corrected.file_path).resolve()
    mask_path = (storage_root / mask_image.file_path).resolve()
    if storage_root not in corrected_path.parents or not corrected_path.is_file():
        raise ValueError("perspective_image_missing")
    if storage_root not in mask_path.parents or not mask_path.is_file():
        raise ValueError("mask_image_missing")

    overlay_image = ProcessedImage.query.filter_by(
        processing_job_id=job.id,
        image_type="contour_overlay",
    ).first()
    aligned_image = ProcessedImage.query.filter_by(
        processing_job_id=job.id,
        image_type="aligned_outer_contour_preview",
    ).first()
    tool_root = StorageService().tool_root(tool.user_id, tool.id)
    overlay_path = (
        (storage_root / overlay_image.file_path).resolve()
        if overlay_image is not None
        else tool_root / "contours" / f"outer_contour_overlay_job_{job.id}.png"
    )
    aligned_path = (
        (storage_root / aligned_image.file_path).resolve()
        if aligned_image is not None
        else tool_root / "contours" / f"aligned_outer_contour_job_{job.id}.png"
    )
    pixels_per_mm = float(current_app.config["PROCESSING_PIXELS_PER_MM"])
    result = ContourExtractionService().extract_outer_contour_overlay(
        image_path=corrected_path,
        mask_path=mask_path,
        output_path=overlay_path,
        pixels_per_mm=pixels_per_mm,
        aligned_output_path=aligned_path,
    )
    if result.warnings:
        raise ValueError(",".join(result.warnings))

    if overlay_image is not None:
        overlay_image.width_px = corrected.width_px
        overlay_image.height_px = corrected.height_px
    else:
        db.session.add(
            ProcessedImage(
                processing_job_id=job.id,
                image_type="contour_overlay",
                file_path=overlay_path.relative_to(storage_root).as_posix(),
                width_px=corrected.width_px,
                height_px=corrected.height_px,
            )
        )
    if aligned_image is not None:
        aligned_image.width_px = result.width_px
        aligned_image.height_px = result.height_px
    else:
        db.session.add(
            ProcessedImage(
                processing_job_id=job.id,
                image_type="aligned_outer_contour_preview",
                file_path=aligned_path.relative_to(storage_root).as_posix(),
                width_px=result.width_px,
                height_px=result.height_px,
            )
        )

    view_type = normalize_view(job.view_type)
    previous = (
        Contour.query.filter_by(tool_id=tool.id, view_type=view_type, is_active=True)
        .order_by(Contour.created_at.desc())
        .first()
    )
    if previous is not None:
        previous.is_active = False
    new_contour = Contour(
        tool_id=tool.id,
        view_type=view_type,
        processing_job_id=job.id,
        parent_contour_id=previous.id if previous is not None else None,
        version=(previous.version + 1) if previous is not None else 1,
        contour_type="mask_corrected",
        geometry_data=result.geometry_data,
        width_mm=result.width_mm,
        height_mm=result.height_mm,
        area_mm2=result.area_mm2,
        perimeter_mm=result.perimeter_mm,
        is_active=True,
    )
    db.session.add(new_contour)
    db.session.commit()
    return new_contour


@bp.get("/")
@login_required
def index():
    query = Tool.query.filter_by(user_id=current_user.id)
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    if q:
        query = query.filter(Tool.name.ilike(f"%{q}%"))
    if status:
        query = query.filter_by(status=status)
    tools = query.order_by(Tool.updated_at.desc()).all()
    manual_preview_by_tool_id = {}
    if tools:
        tool_ids = [tool.id for tool in tools]
        active_contours = (
            Contour.query.filter(Contour.tool_id.in_(tool_ids), Contour.is_active.is_(True))
            .order_by(Contour.created_at.desc())
            .all()
        )
        active_preview_targets = {}
        for contour in active_contours:
            preview_match = preview_match_for_active_contour(contour)
            if preview_match is None:
                continue
            if contour.tool_id not in active_preview_targets or contour.view_type == DEFAULT_VIEW:
                active_preview_targets[contour.tool_id] = preview_match
        previews = (
            ProcessedImage.query.join(ProcessedImage.processing_job)
            .filter(
                ProcessedImage.image_type.in_(
                    ["manual_aligned_contour_preview", "edited_contour_preview", "offset_contour_preview"]
                ),
                ProcessedImage.processing_job.has(ProcessingJob.tool_id.in_(tool_ids)),
            )
            .order_by(ProcessedImage.created_at.desc())
            .all()
        )
        for preview in previews:
            tool_id = preview.processing_job.tool_id
            target = active_preview_targets.get(tool_id)
            if target and preview.image_type == target[0] and preview.file_path.endswith(target[1]):
                manual_preview_by_tool_id[tool_id] = preview
    return render_template(
        "tools/index.html",
        tools=tools,
        q=q,
        status=status,
        manual_preview_by_tool_id=manual_preview_by_tool_id,
    )


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    form = ToolForm()
    populate_categories(form)
    populate_backgrounds(form)
    if form.validate_on_submit():
        category_id = form.category_id.data or None
        upload = form.image.data
        tool_name = form.name.data.strip() if form.name.data else default_tool_name_from_upload(upload.filename)
        tool = ToolService().create_tool(
            current_user.id,
            {
                "name": tool_name,
                "category_id": category_id,
                "purpose": form.purpose.data.strip() if form.purpose.data else "",
                "manufacturer": form.manufacturer.data or None,
                "model": form.model.data or None,
                "inventory_number": form.inventory_number.data or None,
                "storage_location": form.storage_location.data or None,
                "description": form.description.data or None,
            },
        )
        try:
            background = selected_background_for_user(current_user, form.background_key.data)
            image = UploadService().save_source_image(
                tool=tool,
                upload=upload,
                background=background,
                view_type=DEFAULT_VIEW,
            )
            job = ToolProcessingPipeline().enqueue_placeholder(tool=tool, source_image=image, user_id=current_user.id)
            ToolProcessingPipeline().run(job.id)
        except ValueError as exc:
            db.session.rollback()
            db.session.delete(tool)
            db.session.commit()
            flash(f"Das Werkzeug wurde nicht gespeichert: {exc}", "danger")
            return render_template("tools/new.html", form=form)
        warning = image_resolution_warning(image)
        if warning:
            flash(warning, "warning")
        flash("Werkzeug wurde angelegt und das Bild wurde hochgeladen.", "success")
        return redirect(url_for("tools.detail", tool_id=tool.id))
    return render_template("tools/new.html", form=form)


def _previews_for_view(tool_id: int, view_type: str, image_type: str) -> list[ProcessedImage]:
    return (
        ProcessedImage.query.join(ProcessedImage.processing_job)
        .filter(
            ProcessedImage.image_type == image_type,
            ProcessedImage.processing_job.has(tool_id=tool_id, view_type=view_type),
        )
        .order_by(ProcessedImage.created_at.desc())
        .all()
    )


@bp.route("/<int:tool_id>", methods=["GET", "POST"])
@login_required
def detail(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    requested_view = request.form.get("view_type") if request.method == "POST" else request.args.get("view")
    if not requested_view:
        requested_view = request.args.get("view")
    active_view = normalize_view(requested_view)
    upload_form = UploadImageForm()
    populate_backgrounds(upload_form)
    upload_form.view_type.data = active_view
    if upload_form.validate_on_submit():
        upload_view = normalize_view(upload_form.view_type.data or active_view)
        try:
            background = selected_background_for_user(current_user, upload_form.background_key.data)
            image = UploadService().save_source_image(
                tool=tool,
                upload=upload_form.image.data,
                background=background,
                view_type=upload_view,
            )
            job = ToolProcessingPipeline().enqueue_placeholder(tool=tool, source_image=image, user_id=current_user.id)
            ToolProcessingPipeline().run(job.id)
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
        else:
            warning = image_resolution_warning(image)
            if warning:
                flash(warning, "warning")
            flash(
                f"Bild wurde hochgeladen. Die Verarbeitung fuer {VIEW_LABELS[upload_view]} ist abgeschlossen.",
                "success",
            )
            return redirect(url_for("tools.detail", tool_id=tool.id, view=upload_view))
    page_previews = _previews_for_view(tool.id, active_view, "page_detected")
    perspective_previews = _previews_for_view(tool.id, active_view, "perspective_corrected")
    mask_previews = _previews_for_view(tool.id, active_view, "cleaned_mask")
    contour_previews = _previews_for_view(tool.id, active_view, "contour_overlay")
    aligned_contour_previews = _previews_for_view(tool.id, active_view, "aligned_contour_preview")
    active_contour = (
        Contour.query.filter_by(tool_id=tool.id, view_type=active_view, is_active=True)
        .order_by(Contour.created_at.desc())
        .first()
    )
    active_contour_preview = None
    if active_contour and (preview_target := preview_match_for_active_contour(active_contour)) is not None:
        active_contour_preview = (
            ProcessedImage.query.join(ProcessedImage.processing_job)
            .filter(
                ProcessedImage.image_type == preview_target[0],
                ProcessedImage.file_path.endswith(preview_target[1]),
                ProcessedImage.processing_job.has(tool_id=tool.id, view_type=active_view),
            )
            .order_by(ProcessedImage.created_at.desc())
            .first()
        )
    active_contours = (
        Contour.query.filter_by(tool_id=tool.id, is_active=True)
        .order_by(Contour.created_at.desc())
        .all()
    )
    view_contours: dict[str, Contour] = {}
    for contour in active_contours:
        view_contours.setdefault(contour.view_type, contour)
    can_create_model3d = len(view_contours) >= 2
    model3d_export = (
        Export.query.filter_by(tool_id=tool.id, export_type="model_3d")
        .order_by(Export.created_at.desc())
        .first()
    )
    view_source_images = [image for image in tool.source_images if image.view_type == active_view]
    view_processing_jobs = [job for job in tool.processing_jobs if job.view_type == active_view]
    return render_template(
        "tools/detail.html",
        tool=tool,
        upload_form=upload_form,
        page_previews=page_previews,
        perspective_previews=perspective_previews,
        mask_previews=mask_previews,
        contour_previews=contour_previews,
        aligned_contour_previews=aligned_contour_previews,
        active_contour=active_contour,
        active_contour_preview=active_contour_preview,
        active_view=active_view,
        active_view_label=VIEW_LABELS[active_view],
        view_types=VIEW_TYPES,
        view_labels=VIEW_LABELS,
        view_contours=view_contours,
        can_create_model3d=can_create_model3d,
        model3d_export=model3d_export,
        view_source_images=view_source_images,
        view_processing_jobs=view_processing_jobs,
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/manual-align")
@login_required
def manual_align_contour(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        edge_start = (float(request.form.get("edge_start_x_mm", "")), float(request.form.get("edge_start_y_mm", "")))
        edge_end = (float(request.form.get("edge_end_x_mm", "")), float(request.form.get("edge_end_y_mm", "")))
        grid_size_raw = (request.form.get("grid_size_mm") or "").strip().replace(",", ".")
        grid_size_mm = float(grid_size_raw) if grid_size_raw else None
        if grid_size_mm is not None and grid_size_mm <= 0:
            raise ValueError("grid_size_invalid")
        geometry_data = ContourExtractionService().manual_align_geometry(
            contour.geometry_data or {},
            edge_start=edge_start,
            edge_end=edge_end,
            grid_size_mm=grid_size_mm,
        )
    except (TypeError, ValueError):
        flash("Bitte waehlen Sie zwei unterschiedliche Punkte auf einer Kante und ein gueltiges Rastermass.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))

    bounding_box = geometry_data["bounding_box_mm"]
    Contour.query.filter_by(tool_id=tool.id, view_type=contour.view_type, is_active=True).update({"is_active": False})
    manual_contour = Contour(
        tool_id=tool.id,
        view_type=contour.view_type,
        processing_job_id=contour.processing_job_id,
        parent_contour_id=contour.id,
        version=contour.version + 1,
        contour_type="manual_aligned",
        geometry_data=geometry_data,
        width_mm=bounding_box["width"],
        height_mm=bounding_box["height"],
        area_mm2=contour.area_mm2,
        perimeter_mm=contour.perimeter_mm,
        rotation_deg=geometry_data["alignment"]["rotation_deg"],
        is_active=True,
    )
    db.session.add(manual_contour)
    db.session.flush()

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    preview_path = (
        StorageService().tool_root(tool.user_id, tool.id)
        / "contours"
        / f"manual_aligned_contour_{manual_contour.id}.png"
    )
    preview_width, preview_height = ContourExtractionService().write_geometry_preview(
        geometry_data,
        preview_path,
    )
    db.session.add(
        ProcessedImage(
            processing_job_id=contour.processing_job_id,
            image_type="manual_aligned_contour_preview",
            file_path=preview_path.relative_to(storage_root).as_posix(),
            width_px=preview_width,
            height_px=preview_height,
        )
    )
    db.session.commit()
    flash("Kontur wurde anhand der gewaehlten Kante ausgerichtet.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/smooth")
@login_required
def smooth_contour(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        smoothing_level = int(request.form.get("smoothing_level", "0"))
        tolerance_raw = (request.form.get("simplification_tolerance_mm") or "0").strip().replace(",", ".")
        simplification_tolerance_mm = float(tolerance_raw)
        geometry_data = ContourExtractionService().smooth_geometry(
            contour.geometry_data or {},
            smoothing_level=smoothing_level,
            simplification_tolerance_mm=simplification_tolerance_mm,
        )
    except (TypeError, ValueError):
        flash("Bitte waehlen Sie eine gueltige Glaettung und Vereinfachungstoleranz.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))

    bounding_box = geometry_data["bounding_box_mm"]
    Contour.query.filter_by(tool_id=tool.id, view_type=contour.view_type, is_active=True).update({"is_active": False})
    edited_contour = Contour(
        tool_id=tool.id,
        view_type=contour.view_type,
        processing_job_id=contour.processing_job_id,
        parent_contour_id=contour.id,
        version=contour.version + 1,
        contour_type="smoothed",
        geometry_data=geometry_data,
        width_mm=bounding_box["width"],
        height_mm=bounding_box["height"],
        area_mm2=contour.area_mm2,
        perimeter_mm=contour.perimeter_mm,
        rotation_deg=contour.rotation_deg,
        is_active=True,
    )
    db.session.add(edited_contour)
    db.session.flush()

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    preview_path = (
        StorageService().tool_root(tool.user_id, tool.id)
        / "contours"
        / f"edited_contour_{edited_contour.id}.png"
    )
    preview_width, preview_height = ContourExtractionService().write_geometry_preview(geometry_data, preview_path)
    db.session.add(
        ProcessedImage(
            processing_job_id=contour.processing_job_id,
            image_type="edited_contour_preview",
            file_path=preview_path.relative_to(storage_root).as_posix(),
            width_px=preview_width,
            height_px=preview_height,
        )
    )
    db.session.commit()
    flash("Kontur wurde geglaettet und als neue Version gespeichert.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/rotate-180")
@login_required
def rotate_contour_180(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        geometry_data = ContourExtractionService().rotate_geometry_180(contour.geometry_data or {})
    except (TypeError, ValueError):
        flash("Die Kontur konnte nicht um 180 Grad gedreht werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))

    bounding_box = geometry_data["bounding_box_mm"]
    Contour.query.filter_by(tool_id=tool.id, view_type=contour.view_type, is_active=True).update(
        {"is_active": False}
    )
    rotated_contour = Contour(
        tool_id=tool.id,
        view_type=contour.view_type,
        processing_job_id=contour.processing_job_id,
        parent_contour_id=contour.id,
        version=contour.version + 1,
        contour_type="rotated",
        geometry_data=geometry_data,
        width_mm=bounding_box["width"],
        height_mm=bounding_box["height"],
        area_mm2=contour.area_mm2,
        perimeter_mm=contour.perimeter_mm,
        rotation_deg=(contour.rotation_deg + 180.0) % 360.0,
        is_active=True,
    )
    db.session.add(rotated_contour)
    db.session.flush()

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    preview_path = (
        StorageService().tool_root(tool.user_id, tool.id)
        / "contours"
        / f"edited_contour_{rotated_contour.id}.png"
    )
    preview_style = "green_outline" if contour.geometry_data.get("offset") else "filled_red"
    preview_width, preview_height = ContourExtractionService().write_geometry_preview(
        geometry_data,
        preview_path,
        style=preview_style,
    )
    db.session.add(
        ProcessedImage(
            processing_job_id=contour.processing_job_id,
            image_type="edited_contour_preview",
            file_path=preview_path.relative_to(storage_root).as_posix(),
            width_px=preview_width,
            height_px=preview_height,
        )
    )
    db.session.commit()
    flash(
        "Kontur wurde um 180 Grad gedreht. Bitte 3D-Koerper neu erstellen, falls er bereits erzeugt wurde.",
        "success",
    )
    return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/rotate-90")
@login_required
def rotate_contour_90(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        geometry_data = ContourExtractionService().rotate_geometry_90(contour.geometry_data or {})
    except (TypeError, ValueError):
        flash("Die Kontur konnte nicht um 90 Grad gedreht werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="rotated",
        flash_message="Kontur wurde um 90 Grad gedreht.",
        rotation_deg=(contour.rotation_deg + 90.0) % 360.0,
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/mirror-vertical")
@login_required
def mirror_contour_vertical(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        geometry_data = ContourExtractionService().mirror_geometry(
            contour.geometry_data or {},
            axis="vertical",
        )
    except (TypeError, ValueError):
        flash("Die Kontur konnte nicht vertikal gespiegelt werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="mirrored",
        flash_message="Kontur wurde vertikal gespiegelt (links/rechts).",
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/mirror-horizontal")
@login_required
def mirror_contour_horizontal(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        geometry_data = ContourExtractionService().mirror_geometry(
            contour.geometry_data or {},
            axis="horizontal",
        )
    except (TypeError, ValueError):
        flash("Die Kontur konnte nicht horizontal gespiegelt werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="mirrored",
        flash_message="Kontur wurde horizontal gespiegelt (oben/unten).",
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/smooth-ripples")
@login_required
def smooth_contour_ripples(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        strength = int(request.form.get("ripple_strength", "2"))
        tolerance_raw = (request.form.get("simplification_tolerance_mm") or "0,2").strip().replace(",", ".")
        tolerance = float(tolerance_raw)
        geometry_data = ContourExtractionService().smooth_ripples_geometry(
            contour.geometry_data or {},
            strength=strength,
            simplification_tolerance_mm=tolerance,
        )
    except (TypeError, ValueError):
        flash("Bitte waehlen Sie eine gueltige Glaettungsstaerke und Toleranz.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="ripple_smoothed",
        flash_message="Feine Riffelungen wurden geglaettet.",
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/symmetrize")
@login_required
def symmetrize_contour(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        axis = (request.form.get("symmetry_axis") or "vertical").strip().lower()
        geometry_data = ContourExtractionService().symmetrize_geometry(
            contour.geometry_data or {},
            axis=axis,
        )
    except (TypeError, ValueError):
        flash("Kontur konnte nicht symmetrisch gemacht werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="symmetrized",
        flash_message="Kontur wurde symmetrisch gemacht.",
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/straighten")
@login_required
def straighten_contour(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        tolerance_raw = (request.form.get("straightening_tolerance_mm") or "1,0").strip().replace(",", ".")
        tolerance = float(tolerance_raw)
        geometry_data = ContourExtractionService().straighten_geometry(
            contour.geometry_data or {},
            tolerance_mm=tolerance,
        )
    except (TypeError, ValueError):
        flash("Bitte geben Sie eine gueltige Begradigungstoleranz ein.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="straightened",
        flash_message="Kanten wurden begradigt und Flaechen vereinheitlicht.",
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/editor")
@login_required
def save_contour_editor(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        points = json.loads(request.form.get("points_json") or "[]")
        if not isinstance(points, list):
            raise ValueError("points_required")
        geometry_data, area_mm2, perimeter_mm = ContourExtractionService().geometry_from_editor_points(
            contour.geometry_data or {},
            points,
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        flash("Der bearbeitete Umriss ist ungueltig.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="edited",
        flash_message="Umriss wurde gespeichert.",
        area_mm2=area_mm2,
        perimeter_mm=perimeter_mm,
    )


@bp.post("/<int:tool_id>/contours/<int:contour_id>/offset")
@login_required
def offset_contour(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    try:
        offset_raw = (request.form.get("offset_mm") or "").strip().replace(",", ".")
        offset_mm = float(offset_raw)
        geometry_data = ContourExtractionService().offset_geometry(
            contour.geometry_data or {},
            offset_mm=offset_mm,
        )
    except (TypeError, ValueError):
        flash("Bitte waehlen Sie einen gueltigen Versatz nach aussen.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))

    bounding_box = geometry_data["bounding_box_mm"]
    Contour.query.filter_by(tool_id=tool.id, view_type=contour.view_type, is_active=True).update({"is_active": False})
    offset_contour = Contour(
        tool_id=tool.id,
        view_type=contour.view_type,
        processing_job_id=contour.processing_job_id,
        parent_contour_id=contour.id,
        version=contour.version + 1,
        contour_type="offset",
        geometry_data=geometry_data,
        width_mm=bounding_box["width"],
        height_mm=bounding_box["height"],
        area_mm2=contour.area_mm2,
        perimeter_mm=contour.perimeter_mm,
        rotation_deg=contour.rotation_deg,
        is_active=True,
    )
    db.session.add(offset_contour)
    db.session.flush()

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    preview_path = (
        StorageService().tool_root(tool.user_id, tool.id)
        / "contours"
        / f"offset_contour_{offset_contour.id}.png"
    )
    preview_width, preview_height = ContourExtractionService().write_geometry_preview(
        geometry_data,
        preview_path,
        style="green_outline",
    )
    db.session.add(
        ProcessedImage(
            processing_job_id=contour.processing_job_id,
            image_type="offset_contour_preview",
            file_path=preview_path.relative_to(storage_root).as_posix(),
            width_px=preview_width,
            height_px=preview_height,
        )
    )
    db.session.commit()
    flash("Versatzkontur wurde nach aussen erzeugt und als neue Version gespeichert.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/reset-smoothing")
@login_required
def reset_smoothing(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    if contour.contour_type != "smoothed" or not contour.parent_contour_id:
        flash("Fuer diese Kontur gibt es keine Glaettung, die zurueckgenommen werden kann.", "warning")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))

    reset_target = Contour.query.filter_by(id=contour.parent_contour_id, tool_id=tool.id).first_or_404()
    while reset_target.contour_type == "smoothed" and reset_target.parent_contour_id:
        reset_target = Contour.query.filter_by(id=reset_target.parent_contour_id, tool_id=tool.id).first_or_404()

    contour.is_active = False
    reset_target.is_active = True
    db.session.commit()
    flash("Glaettung und Vereinfachung wurden zurueckgenommen.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=normalize_view(contour.view_type)))


@bp.post("/<int:tool_id>/delete")
@login_required
def delete(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    tool_name = tool.name
    try:
        ToolService().delete_tool(tool)
    except ValueError as exc:
        db.session.rollback()
        flash(f"Werkzeug konnte nicht geloescht werden: {exc}", "danger")
        return redirect(url_for("tools.detail", tool_id=tool_id))
    flash(f"Werkzeug \"{tool_name}\" und alle zugehoerigen Dateien wurden geloescht.", "success")
    return redirect(url_for("tools.index"))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/undo")
@login_required
def undo_contour_change(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    view_type = normalize_view(contour.view_type)
    if not contour.parent_contour_id:
        flash("Fuer diese Kontur gibt es keine vorherige Version, die zurueckgenommen werden kann.", "warning")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    parent = Contour.query.filter_by(id=contour.parent_contour_id, tool_id=tool.id).first_or_404()
    contour.is_active = False
    parent.is_active = True
    db.session.commit()
    flash("Die letzte Aenderung wurde rueckgaengig gemacht.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.post("/<int:tool_id>/contours/regenerate-svgs")
@login_required
def regenerate_tool_svgs(tool_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    return_view = normalize_view(request.form.get("return_view") or request.args.get("view"))
    active_by_view: dict[str, Contour] = {}
    for view_key, _ in VIEW_TYPES:
        contour = (
            Contour.query.filter_by(tool_id=tool.id, view_type=view_key, is_active=True)
            .order_by(Contour.created_at.desc())
            .first()
        )
        if contour is not None:
            active_by_view[view_key] = contour
    if not active_by_view:
        flash("Es gibt keine aktive Kontur, aus der SVG-Dateien erzeugt werden koennen.", "warning")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))

    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    tool_root = StorageService().ensure_tool_directories(tool.user_id, tool.id)
    exports_dir = (tool_root / "exports").resolve()
    regenerated_labels: list[str] = []
    written_files: set[Path] = set()
    svg_exporter = SvgExportService()
    for view_key, _ in VIEW_TYPES:
        contour = active_by_view.get(view_key)
        if contour is None:
            continue
        svg = svg_exporter.contour_svg(geometry_data=contour.geometry_data or {}, label=tool.name)
        active_path = (exports_dir / f"tool_{tool.id}_contour_{contour.id}.svg").resolve()
        active_path.write_text(svg, encoding="utf-8")
        written_files.add(active_path)
        for existing_path in _svg_export_files_for_view(tool, view_key):
            existing_path.write_text(svg, encoding="utf-8")
            written_files.add(existing_path)
        existing_export = Export.query.filter_by(
            tool_id=tool.id,
            contour_id=contour.id,
            export_type="svg",
            filename=active_path.name,
        ).first()
        if existing_export is None:
            db.session.add(
                Export(
                    tool_id=tool.id,
                    contour_id=contour.id,
                    user_id=current_user.id,
                    export_type="svg",
                    file_path=StorageService().relative_to_storage(active_path),
                    filename=active_path.name,
                    options_json={
                        "source": "regenerate_svgs",
                        "contour_type": contour.contour_type,
                        "view_type": view_key,
                    },
                )
            )
        regenerated_labels.append(VIEW_LABELS[view_key])
    db.session.commit()
    flash(
        "SVG-Dateien wurden neu generiert ("
        + ", ".join(regenerated_labels)
        + f"; {len(written_files)} Datei(en)).",
        "success",
    )
    return redirect(url_for("tools.detail", tool_id=tool.id, view=return_view))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/svg/edit")
@login_required
def edit_contour_svg_external(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    view_type = normalize_view(contour.view_type)
    try:
        svg_path = _ensure_contour_svg_file(tool, contour)
        ExternalEditorService().launch_vector_editor(user=current_user, file_path=svg_path)
    except (ExternalEditorError, OSError) as exc:
        flash(f"Vektorzeichenprogramm konnte nicht gestartet werden: {exc}", "danger")
    else:
        flash(
            "SVG-Kontur wurde im Vektorzeichenprogramm geoeffnet. Nach dem Speichern bitte 'SVG-Korrekturen laden' anklicken.",
            "success",
        )
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.post("/<int:tool_id>/contours/<int:contour_id>/svg/reload")
@login_required
def reload_contour_svg_external(tool_id: int, contour_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    contour = Contour.query.filter_by(id=contour_id, tool_id=tool.id, is_active=True).first_or_404()
    view_type = normalize_view(contour.view_type)
    tool_root = StorageService().ensure_tool_directories(tool.user_id, tool.id)
    active_svg_path = tool_root / "exports" / f"tool_{tool.id}_contour_{contour.id}.svg"
    candidates = _svg_export_files_for_view(tool, view_type)
    if active_svg_path.is_file() and active_svg_path not in candidates:
        candidates.append(active_svg_path)
    if not candidates:
        flash("Es wurde keine SVG-Konturdatei gefunden. Bitte zuerst die SVG-Dateien neu generieren.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    svg_path = max(candidates, key=lambda candidate: candidate.stat().st_mtime)
    try:
        points = SvgImportService().points_mm_from_svg(svg_path)
        geometry_data, area_mm2, perimeter_mm = ContourExtractionService().geometry_from_editor_points(
            contour.geometry_data or {},
            points,
        )
        geometry_data["svg_import"] = {
            "method": "external_vector_editor",
            "source_filename": svg_path.name,
            "point_count": len(points),
        }
    except (ValueError, OSError):
        flash("Die gespeicherte SVG-Kontur konnte nicht geladen werden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    return _store_derived_contour(
        tool=tool,
        parent_contour=contour,
        geometry_data=geometry_data,
        contour_type="svg_edited",
        flash_message="SVG-Kontur wurde geladen und als neue Konturversion gespeichert.",
        area_mm2=area_mm2,
        perimeter_mm=perimeter_mm,
    )


@bp.post("/<int:tool_id>/processed-images/<int:processed_image_id>/edit")
@login_required
def edit_processed_image_external(tool_id: int, processed_image_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    image = _processed_image_for_tool_or_404(tool, processed_image_id)
    if image.image_type not in {"cleaned_mask", "contour_overlay"}:
        abort(404)
    view_type = normalize_view(image.processing_job.view_type)
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    image_path = (storage_root / image.file_path).resolve()
    if storage_root not in image_path.parents or not image_path.is_file():
        flash("Das zu bearbeitende Bild wurde nicht gefunden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    try:
        ExternalEditorService().launch_image_editor(user=current_user, file_path=image_path)
    except (ExternalEditorError, OSError) as exc:
        flash(f"Grafikprogramm konnte nicht gestartet werden: {exc}", "danger")
    else:
        flash(
            "Bild wurde im Grafikprogramm geoeffnet. Nach dem Speichern bitte 'Korrekturen laden' anklicken.",
            "success",
        )
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.post("/<int:tool_id>/processed-images/<int:processed_image_id>/reload")
@login_required
def reload_processed_image(tool_id: int, processed_image_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    image = _processed_image_for_tool_or_404(tool, processed_image_id)
    if image.image_type not in {"cleaned_mask", "contour_overlay"}:
        abort(404)
    view_type = normalize_view(image.processing_job.view_type)
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    image_path = (storage_root / image.file_path).resolve()
    if storage_root not in image_path.parents or not image_path.is_file():
        flash("Die gespeicherte Bilddatei wurde nicht gefunden.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    try:
        with Image.open(image_path) as checked_image:
            checked_image.verify()
    except (UnidentifiedImageError, OSError):
        flash("Die gespeicherte Bilddatei ist kein gueltiges Bild.", "danger")
        return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))
    if image.image_type == "cleaned_mask":
        try:
            _reprocess_corrected_mask(tool, image)
        except (TypeError, ValueError) as exc:
            db.session.rollback()
            flash(f"Korrigierte Maske konnte nicht ausgewertet werden: {exc}", "danger")
        else:
            flash("Korrigierte Werkzeugmaske wurde geladen und die Kontur neu berechnet.", "success")
    else:
        flash("Korrigiertes Bild wurde neu geladen.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.post("/<int:tool_id>/images/<int:image_id>/delete")
@login_required
def delete_source_image(tool_id: int, image_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    image = SourceImage.query.filter_by(id=image_id, tool_id=tool.id).first_or_404()
    view_type = normalize_view(image.view_type)
    filename = image.original_filename
    try:
        ToolService().delete_source_image(tool, image)
    except (TypeError, ValueError) as exc:
        db.session.rollback()
        flash(f"Bild konnte nicht geloescht werden: {exc}", "danger")
    else:
        flash(f"Bild \"{filename}\" wurde geloescht.", "success")
    return redirect(url_for("tools.detail", tool_id=tool.id, view=view_type))


@bp.get("/<int:tool_id>/images/<int:image_id>")
@login_required
def source_image(tool_id: int, image_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    image = SourceImage.query.filter_by(id=image_id, tool_id=tool.id).first_or_404()
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    image_path = (storage_root / image.original_path).resolve()
    if storage_root not in image_path.parents:
        abort(404)
    if not image_path.is_file():
        abort(404)
    return send_file(image_path, mimetype=image.mime_type, max_age=3600)


@bp.get("/<int:tool_id>/processed-images/<int:processed_image_id>")
@login_required
def processed_image(tool_id: int, processed_image_id: int):
    tool = ToolService().user_tool_or_404(current_user.id, tool_id)
    image = (
        ProcessedImage.query.join(ProcessedImage.processing_job)
        .filter(ProcessedImage.id == processed_image_id, ProcessedImage.processing_job.has(tool_id=tool.id))
        .first_or_404()
    )
    storage_root = Path(current_app.config["STORAGE_PATH"]).resolve()
    image_path = (storage_root / image.file_path).resolve()
    if storage_root not in image_path.parents:
        abort(404)
    if not image_path.is_file():
        abort(404)
    return send_file(image_path, mimetype="image/png", max_age=0)

from __future__ import annotations

from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


tool_tag_assignments = db.Table(
    "tool_tag_assignments",
    db.Column("tool_id", db.Integer, db.ForeignKey("tools.id"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tool_tags.id"), primary_key=True),
)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), nullable=False, unique=True, index=True)
    username = db.Column(db.String(80), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    first_name = db.Column(db.String(120))
    last_name = db.Column(db.String(120))
    role = db.Column(db.String(40), nullable=False, default="user")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    last_login_at = db.Column(db.DateTime(timezone=True))
    background_presets_json = db.Column(db.JSON)
    cad_config_json = db.Column(db.JSON)
    editor_config_json = db.Column(db.JSON)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class ToolCategory(db.Model):
    __tablename__ = "tool_categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    description = db.Column(db.Text)
    parent_id = db.Column(db.Integer, db.ForeignKey("tool_categories.id"))
    is_global = db.Column(db.Boolean, nullable=False, default=True)
    owner_user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Tool(db.Model):
    __tablename__ = "tools"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("tool_categories.id"))
    name = db.Column(db.String(180), nullable=False)
    purpose = db.Column(db.String(255), nullable=False, default="")
    manufacturer = db.Column(db.String(180))
    model = db.Column(db.String(180))
    article_number = db.Column(db.String(120))
    serial_number = db.Column(db.String(120))
    inventory_number = db.Column(db.String(120))
    description = db.Column(db.Text)
    notes = db.Column(db.Text)
    storage_location = db.Column(db.String(255))
    status = db.Column(db.String(40), nullable=False, default="draft", index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    archived_at = db.Column(db.DateTime(timezone=True))

    user = db.relationship("User")
    category = db.relationship("ToolCategory")
    source_images = db.relationship(
        "SourceImage",
        back_populates="tool",
        cascade="all, delete-orphan",
        order_by="SourceImage.id",
    )
    processing_jobs = db.relationship(
        "ProcessingJob",
        back_populates="tool",
        cascade="all, delete-orphan",
        order_by="ProcessingJob.id",
    )
    contours = db.relationship(
        "Contour",
        back_populates="tool",
        cascade="all, delete-orphan",
        order_by="Contour.id",
    )
    exports = db.relationship(
        "Export",
        back_populates="tool",
        cascade="all, delete-orphan",
        order_by="Export.id",
    )
    layouts = db.relationship(
        "Layout",
        back_populates="tool",
        cascade="all, delete-orphan",
        order_by="Layout.id",
    )
    tags = db.relationship("ToolTag", secondary=tool_tag_assignments)


class ToolTag(db.Model):
    __tablename__ = "tool_tags"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_tool_tag_user_name"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)


class SourceImage(db.Model):
    __tablename__ = "source_images"

    id = db.Column(db.Integer, primary_key=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tools.id"), nullable=False, index=True)
    view_type = db.Column(db.String(20), nullable=False, default="top", server_default="top")
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(255), nullable=False)
    original_path = db.Column(db.String(500), nullable=False)
    preview_path = db.Column(db.String(500))
    mime_type = db.Column(db.String(120), nullable=False)
    file_size = db.Column(db.Integer, nullable=False)
    width_px = db.Column(db.Integer, nullable=False)
    height_px = db.Column(db.Integer, nullable=False)
    orientation = db.Column(db.String(40))
    blur_score = db.Column(db.Float)
    brightness_score = db.Column(db.Float)
    contrast_score = db.Column(db.Float)
    page_detection_score = db.Column(db.Float)
    segmentation_score = db.Column(db.Float)
    uploaded_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    background_key = db.Column(db.String(80))
    background_name = db.Column(db.String(120))
    background_width_mm = db.Column(db.Float)
    background_height_mm = db.Column(db.Float)

    tool = db.relationship("Tool", back_populates="source_images")
    processing_jobs = db.relationship("ProcessingJob", back_populates="source_image")


class ProcessingJob(db.Model):
    __tablename__ = "processing_jobs"

    id = db.Column(db.Integer, primary_key=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tools.id"), nullable=False, index=True)
    view_type = db.Column(db.String(20), nullable=False, default="top", server_default="top")
    source_image_id = db.Column(db.Integer, db.ForeignKey("source_images.id"))
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    status = db.Column(db.String(40), nullable=False, default="queued")
    current_step = db.Column(db.String(80), nullable=False, default="validate_image")
    progress_percent = db.Column(db.Integer, nullable=False, default=0)
    error_code = db.Column(db.String(80))
    error_message = db.Column(db.Text)
    started_at = db.Column(db.DateTime(timezone=True))
    finished_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    tool = db.relationship("Tool", back_populates="processing_jobs")
    source_image = db.relationship("SourceImage", back_populates="processing_jobs")
    processed_images = db.relationship(
        "ProcessedImage",
        back_populates="processing_job",
        cascade="all, delete-orphan",
        order_by="ProcessedImage.id",
    )


class ProcessedImage(db.Model):
    __tablename__ = "processed_images"

    id = db.Column(db.Integer, primary_key=True)
    processing_job_id = db.Column(
        db.Integer, db.ForeignKey("processing_jobs.id"), nullable=False, index=True
    )
    image_type = db.Column(db.String(80), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    width_px = db.Column(db.Integer)
    height_px = db.Column(db.Integer)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    processing_job = db.relationship("ProcessingJob", back_populates="processed_images")


class Contour(db.Model):
    __tablename__ = "contours"

    id = db.Column(db.Integer, primary_key=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tools.id"), nullable=False, index=True)
    view_type = db.Column(db.String(20), nullable=False, default="top", server_default="top")
    processing_job_id = db.Column(db.Integer, db.ForeignKey("processing_jobs.id"))
    parent_contour_id = db.Column(db.Integer, db.ForeignKey("contours.id"))
    version = db.Column(db.Integer, nullable=False, default=1)
    contour_type = db.Column(db.String(80), nullable=False)
    geometry_data = db.Column(db.JSON)
    geometry_format = db.Column(db.String(40), nullable=False, default="json")
    width_mm = db.Column(db.Float)
    height_mm = db.Column(db.Float)
    area_mm2 = db.Column(db.Float)
    perimeter_mm = db.Column(db.Float)
    rotation_deg = db.Column(db.Float, nullable=False, default=0.0)
    is_active = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    tool = db.relationship("Tool", back_populates="contours")


class ContourSettings(db.Model):
    __tablename__ = "contour_settings"

    id = db.Column(db.Integer, primary_key=True)
    contour_id = db.Column(db.Integer, db.ForeignKey("contours.id"), nullable=False, unique=True)
    threshold_method = db.Column(db.String(80))
    threshold_value = db.Column(db.Float)
    smoothing_value = db.Column(db.Float)
    simplification_tolerance_mm = db.Column(db.Float)
    minimum_area_mm2 = db.Column(db.Float)
    close_gap_size = db.Column(db.Integer)
    remove_small_objects = db.Column(db.Boolean, nullable=False, default=True)
    include_inner_contours = db.Column(db.Boolean, nullable=False, default=False)
    offset_mm = db.Column(db.Float, nullable=False, default=0.0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Layout(db.Model):
    __tablename__ = "layouts"

    id = db.Column(db.Integer, primary_key=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tools.id"), nullable=False, index=True)
    contour_id = db.Column(db.Integer, db.ForeignKey("contours.id"))
    name = db.Column(db.String(180), nullable=False)
    layout_type = db.Column(db.String(80), nullable=False)
    width_mm = db.Column(db.Float)
    height_mm = db.Column(db.Float)
    grid_size_x = db.Column(db.Integer)
    grid_size_y = db.Column(db.Integer)
    grid_unit_mm = db.Column(db.Float)
    margin_left_mm = db.Column(db.Float, nullable=False, default=0.0)
    margin_right_mm = db.Column(db.Float, nullable=False, default=0.0)
    margin_top_mm = db.Column(db.Float, nullable=False, default=0.0)
    margin_bottom_mm = db.Column(db.Float, nullable=False, default=0.0)
    contour_offset_x_mm = db.Column(db.Float, nullable=False, default=0.0)
    contour_offset_y_mm = db.Column(db.Float, nullable=False, default=0.0)
    contour_rotation_deg = db.Column(db.Float, nullable=False, default=0.0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    tool = db.relationship("Tool", back_populates="layouts")


class Export(db.Model):
    __tablename__ = "exports"

    id = db.Column(db.Integer, primary_key=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tools.id"), nullable=False, index=True)
    contour_id = db.Column(db.Integer, db.ForeignKey("contours.id"))
    layout_id = db.Column(db.Integer, db.ForeignKey("layouts.id"))
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    export_type = db.Column(db.String(40), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    options_json = db.Column(db.JSON)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    tool = db.relationship("Tool", back_populates="exports")
    contour = db.relationship("Contour")
    layout = db.relationship("Layout")
    user = db.relationship("User")


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    action = db.Column(db.String(120), nullable=False, index=True)
    entity_type = db.Column(db.String(120))
    entity_id = db.Column(db.Integer)
    details_json = db.Column(db.JSON)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

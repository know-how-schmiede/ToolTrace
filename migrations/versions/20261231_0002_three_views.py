"""three orthographic views per tool

Revision ID: 20261231_0002
Revises: 20261231_0001
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = "20261231_0002"
down_revision = "20261231_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "source_images",
        sa.Column("view_type", sa.String(length=20), nullable=False, server_default="top"),
    )
    op.add_column(
        "processing_jobs",
        sa.Column("view_type", sa.String(length=20), nullable=False, server_default="top"),
    )
    op.add_column(
        "contours",
        sa.Column("view_type", sa.String(length=20), nullable=False, server_default="top"),
    )


def downgrade():
    op.drop_column("contours", "view_type")
    op.drop_column("processing_jobs", "view_type")
    op.drop_column("source_images", "view_type")

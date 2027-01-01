"""CAD configuration for SVG import

Revision ID: 20261231_0001
Revises: 20260705_0001
Create Date: 2026-12-31
"""
from alembic import op
import sqlalchemy as sa

revision = "20261231_0001"
down_revision = "20260705_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("cad_config_json", sa.JSON()))


def downgrade():
    op.drop_column("users", "cad_config_json")

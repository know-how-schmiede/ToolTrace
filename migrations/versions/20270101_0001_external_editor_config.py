"""external editor configuration for images and SVG contours

Revision ID: 20270101_0001
Revises: 20261231_0002
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "20270101_0001"
down_revision = "20261231_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("editor_config_json", sa.JSON()))


def downgrade():
    op.drop_column("users", "editor_config_json")

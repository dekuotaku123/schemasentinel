"""expand: add users.email_address next to users.email (release 1 of 2)

Revision ID: 0002_add_email_address
Revises: 0001_baseline
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_add_email_address"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("email_address", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "email_address")

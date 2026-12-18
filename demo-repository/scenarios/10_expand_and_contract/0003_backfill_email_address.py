"""backfill users.email_address from users.email (the old column stays in place and in use)

Revision ID: 0003_backfill_email_address
Revises: 0002_add_email_address
"""

from alembic import op

revision = "0003_backfill_email_address"
down_revision = "0002_add_email_address"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE users SET email_address = email WHERE email_address IS NULL")


def downgrade() -> None:
    pass

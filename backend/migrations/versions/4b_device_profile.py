"""Add nullable display metadata to authorized devices (no backfill)."""
import sqlalchemy as sa
from alembic import op

revision = "4b_device_profile"
down_revision = "4a_payment_release"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("authorized_devices", sa.Column("device_type", sa.String(16), nullable=True))
    op.add_column("authorized_devices", sa.Column("browser_name", sa.String(16), nullable=True))
    op.add_column("authorized_devices", sa.Column("nickname", sa.String(40), nullable=True))

def downgrade():
    raise RuntimeError("Preserve device display metadata; restore a compatible application instead")

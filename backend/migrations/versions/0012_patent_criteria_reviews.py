"""Add immutable expert findings; legacy approvals remain unassessed."""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("markush_reviews", sa.Column("criteria_reviews", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("markush_reviews", "criteria_reviews")

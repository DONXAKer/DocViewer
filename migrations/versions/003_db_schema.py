import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.add_column("projects", sa.Column("db_schema", sa.String, nullable=True))


def downgrade():
    op.drop_column("projects", "db_schema")

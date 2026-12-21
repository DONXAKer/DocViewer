import sqlalchemy as sa
from alembic import op

revision = "001"
down_revision = None


def upgrade():
    for name in ("versions", "previews"):
        columns = (
            [
                sa.Column(
                    "revision", sa.Integer, primary_key=True, autoincrement=False
                ),
                sa.Column("created", sa.String, nullable=False),
            ]
            if name == "versions"
            else [
                sa.Column("token", sa.String, primary_key=True),
                sa.Column("expires", sa.Integer, nullable=False),
                sa.Column("base", sa.Integer, nullable=False),
            ]
        )
        op.create_table(
            name,
            *columns,
            *(
                sa.Column(key, sa.JSON, nullable=False)
                for key in ("docs", "model", "changes")
            ),
        )


def downgrade():
    op.drop_table("previews")
    op.drop_table("versions")

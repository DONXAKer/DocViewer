import os

from sqlalchemy import (
    JSON,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
)

engine = create_engine(os.getenv("DATABASE_URL", "sqlite:///docviewer.db"))
metadata = MetaData()
versions = Table(
    "versions",
    metadata,
    Column("revision", Integer, primary_key=True, autoincrement=False),
    Column("created", String, nullable=False),
    Column("docs", JSON, nullable=False),
    Column("model", JSON, nullable=False),
    Column("changes", JSON, nullable=False),
)
previews = Table(
    "previews",
    metadata,
    Column("token", String, primary_key=True),
    Column("expires", Integer, nullable=False),
    Column("base", Integer, nullable=False),
    Column("docs", JSON, nullable=False),
    Column("model", JSON, nullable=False),
    Column("changes", JSON, nullable=False),
)


def latest(conn):
    row = (
        conn.execute(select(versions).order_by(versions.c.revision.desc()).limit(1))
        .mappings()
        .first()
    )
    return row or {
        "revision": 0,
        "docs": {},
        "model": {"nodes": [], "edges": [], "warnings": []},
    }


projects = Table(
    "projects",
    metadata,
    Column("id", String, primary_key=True),
    Column("name", String, unique=True, nullable=False),
    Column("folder", String, nullable=False),
    Column("db_schema", String),
    Column("revision", Integer, nullable=False),
    Column("updated", String, nullable=False),
    Column("model", JSON, nullable=False),
    Column("files", JSON, nullable=False),
)

from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Column, MetaData, Table, Uuid
from sqlalchemy.dialects import postgresql

from app.infrastructure.database.base import Base
from app.infrastructure.database.vectors import VECTOR

BACKEND = Path(__file__).resolve().parents[2]


def test_metadata_naming_and_vector_type() -> None:
    assert not Base.metadata.tables
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    table = Table(
        "example",
        metadata,
        Column("tenant_id", Uuid, primary_key=True),
        Column("id", Uuid, primary_key=True),
    )
    dialect = postgresql.dialect()
    assert table.primary_key.name == "pk_example"
    assert dialect.ischema_names["vector"] is VECTOR
    assert VECTOR().compile(dialect=dialect) == "VECTOR"
    assert VECTOR(3).compile(dialect=dialect) == "VECTOR(3)"


def test_alembic_revision_and_offline_upgrade_downgrade() -> None:
    output = StringIO()
    config = Config(str(BACKEND / "alembic.ini"), output_buffer=output)
    assert ScriptDirectory.from_config(config).get_heads() == ["20261202_01"]
    command.upgrade(config, "head", sql=True)
    upgrade = output.getvalue()
    assert "pg_available_extensions" in upgrade
    assert "CREATE EXTENSION vector" in upgrade
    assert "CREATE TABLE alembic_version" in upgrade

    output.seek(0)
    output.truncate()
    command.downgrade(config, "head:base", sql=True)
    assert "DROP EXTENSION vector RESTRICT" in output.getvalue()

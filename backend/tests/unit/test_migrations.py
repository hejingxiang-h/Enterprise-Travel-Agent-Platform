from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Column, MetaData, Table, Uuid
from sqlalchemy.dialects import postgresql

import app.harness.models  # noqa: F401
import app.harness.outbox  # noqa: F401
from app.infrastructure.database.base import Base
from app.infrastructure.database.vectors import VECTOR

BACKEND = Path(__file__).resolve().parents[2]


def test_metadata_naming_and_vector_type() -> None:
    assert set(Base.metadata.tables) == {
        "tenants",
        "users",
        "agents",
        "agent_sessions",
        "agent_tasks",
        "agent_task_events",
        "outbox_events",
    }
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
    assert ScriptDirectory.from_config(config).get_heads() == ["20261203_03"]
    command.upgrade(config, "head", sql=True)
    upgrade = output.getvalue()
    assert "pg_available_extensions" in upgrade
    assert "CREATE EXTENSION vector" in upgrade
    assert "CREATE TABLE alembic_version" in upgrade
    assert "ALTER TABLE agent_tasks FORCE ROW LEVEL SECURITY" in upgrade
    assert "ALTER TABLE outbox_events FORCE ROW LEVEL SECURITY" in upgrade
    assert "UNIQUE (tenant_id, actor_id, command_id)" in upgrade

    output.seek(0)
    output.truncate()
    command.downgrade(config, "head:base", sql=True)
    assert "DROP EXTENSION" not in output.getvalue()

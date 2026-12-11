"""通过统一 Settings 和异步 SQLAlchemy 运行 Alembic。"""

import asyncio
from typing import Any

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

import app.harness.models  # noqa: F401
import app.harness.outbox  # noqa: F401
import app.harness.publish_attempt  # noqa: F401
import app.workers.execution_approval_models  # noqa: F401
import app.workers.execution_authority_models  # noqa: F401
import app.workers.execution_consumption_models  # noqa: F401
import app.workers.execution_decision_models  # noqa: F401
import app.workers.execution_proof_key_models  # noqa: F401
import app.workers.execution_proof_models  # noqa: F401
import app.workers.idempotency_models  # noqa: F401
import app.workers.isolated_dispatch_models  # noqa: F401
import app.workers.operation_intent_models  # noqa: F401
import app.workers.permit_command_models  # noqa: F401
import app.workers.receipt_models  # noqa: F401
import app.workers.restricted_write_models  # noqa: F401
import app.workers.side_effect_models  # noqa: F401
import app.workers.trusted_request_models  # noqa: F401
from app.config import Settings
from app.infrastructure.database.base import Base
from app.infrastructure.database.vectors import VECTOR

# 业务模块迁移引入模型时，在这里显式导入对应模型以填充 metadata。
target_metadata = Base.metadata


def render_item(kind: str, value: object, autogen_context: Any) -> str | bool:
    """让自动生成的 vector 列声明包含可解析的类型导入。"""
    if kind == "type" and isinstance(value, VECTOR):
        autogen_context.imports.add("from pgvector.sqlalchemy import VECTOR")
        return f"VECTOR({value.dim!r})" if value.dim is not None else "VECTOR()"
    return False


def include_name(name: str | None, kind: str, parents: dict[str, str]) -> bool:
    """仅比较项目跟踪的表，避免误生成删除其他系统表的迁移。"""
    if kind == "table":
        return parents["schema_qualified_table_name"] in target_metadata.tables
    return True


def run_migrations_offline() -> None:
    """生成待审查的 PostgreSQL SQL，无需连接参数。"""
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        transactional_ddl=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_configured_migrations(connection: Connection) -> None:
    """在已连接的迁移会话内比较 Metadata 并执行变更。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_name=include_name,
        render_item=render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """使用独立迁移身份和一次性连接，迁移后关闭连接。"""
    settings = Settings()
    url = settings.postgres_url(migration=True)
    if url is None:
        raise RuntimeError("DATABASE_MIGRATION_URL is required for online migrations")

    # 不把 URL 写入 Alembic ini，既避免凭据泄露也不受百分号转义影响。
    engine = create_async_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={"timeout": settings.database_connect_timeout},
        hide_parameters=True,
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_configured_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

"""隔离部署中的 PostgreSQL 权限和连接恢复验收任务。"""

import asyncio
import os
import socket
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.infrastructure.database.session import DatabaseUnavailable, create_database
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction
from app.infrastructure.redis_client import create_sync_redis
from app.workers.task_base import PlatformTask


class DatabaseProbeInput(BaseModel):
    """仅接受验收标识和断连开关，租户上下文由 Worker 本地生成。"""

    model_config = ConfigDict(extra="forbid")
    business_id: UUID
    disconnect: bool = False


async def _verify(settings: Settings, probe: DatabaseProbeInput) -> dict[str, object]:
    database = create_database(settings)
    tenant_sql = text("SELECT nullif(current_setting('app.tenant_id', true), '')")
    evidence: dict[str, object] = {}
    try:
        await asyncio.to_thread(socket.getaddrinfo, "postgres", 5432)
        evidence["dns"] = True
        evidence["migration_config_present"] = "DATABASE_MIGRATION_URL" in os.environ
        async with database.session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT current_user, 1, pg_has_role('app_migrator', 'MEMBER'), "
                        "has_schema_privilege('app_migrator', 'public', 'CREATE'), "
                        "has_table_privilege('public.alembic_version', 'SELECT')"
                    )
                )
            ).one()
            evidence.update(
                zip(
                    (
                        "role",
                        "select_one",
                        "migrator_member",
                        "migrator_can_create",
                        "migration_read",
                    ),
                    row,
                    strict=True,
                )
            )
        # 每次在独立事务中验证，意外成功时也会回滚，不保留测试表。
        for label, sql in {
            "public_ddl": f"CREATE TABLE public.probe_{probe.business_id.hex} (id int)",
            "temp_ddl": f"CREATE TEMP TABLE probe_{probe.business_id.hex} (id int)",
            "set_migrator_role": "SET LOCAL ROLE app_migrator",
        }.items():
            try:
                async with database.session() as session:
                    await session.execute(text(sql))
            except DBAPIError as exc:
                evidence[label] = getattr(exc.orig, "sqlstate", None)
            else:
                evidence[label] = "unexpected_success"

        backend_pid = None
        for _ in range(2):
            async with database.session() as session:
                tenant = AuthenticatedTenant(uuid4())
                async with tenant_transaction(session, tenant):
                    assert await session.scalar(tenant_sql) == str(tenant.tenant_id)
                    pid = await session.scalar(text("SELECT pg_backend_pid()"))
                    assert backend_pid is None or backend_pid == pid
                    backend_pid = pid
                    # 同时模拟意外留下会话级值，验证连接池归还钩子会清除。
                    await session.execute(
                        text("SELECT set_config('app.tenant_id', :tenant, false)"),
                        {"tenant": str(tenant.tenant_id)},
                    )
            async with database.session() as session:
                assert await session.scalar(tenant_sql) is None
                assert await session.scalar(text("SELECT pg_backend_pid()")) == backend_pid
        evidence["tenant_reset_same_connection"] = True

        if probe.disconnect:
            try:
                async with database.session() as session:
                    await session.execute(
                        text("SELECT set_config('application_name', :name, true)"),
                        {"name": f"probe_{probe.business_id.hex}"},
                    )
                    pid = await session.scalar(text("SELECT pg_backend_pid()"))
                    with create_sync_redis(settings) as client:
                        client.set(f"deployment:db:{probe.business_id}", pid, ex=60)
                    await session.execute(text("SELECT pg_sleep(7)"))
            except DatabaseUnavailable:
                evidence["disconnect_code"] = "DATABASE_CONNECTION_LOST"
            evidence["pool_checked_out"] = database.engine.pool.checkedout()
            evidence["reconnected"] = await database.ping()
        return evidence
    finally:
        await database.close()


def database_probe(self: PlatformTask, **payload: object) -> dict[str, object]:
    """在 Prefork 子进程内创建并释放探针专用的引擎。"""
    return self.execute_tracked(
        lambda: asyncio.run(
            _verify(self.app.platform_settings, DatabaseProbeInput.model_validate(payload))
        )
    )

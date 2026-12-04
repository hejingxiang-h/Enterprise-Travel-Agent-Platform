"""在隔离 Compose 容器内只输出公开身份及布尔验收结果。"""

import asyncio
import os
import socket
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

import asyncpg

_DATABASE_KEYS = {
    "DATABASE_URL",
    "DATABASE_MIGRATION_URL",
    "RELAY_DATABASE_URL",
    "WORKER_ENTRY_DATABASE_URL",
    "COMPOSE_APP_RUNTIME_PASSWORD",
    "COMPOSE_APP_MIGRATOR_PASSWORD",
    "COMPOSE_POSTGRES_PASSWORD",
    "COMPOSE_RELAY_DB_PASSWORD",
    "PGPASSWORD",
    "PGPASSFILE",
    "POSTGRES_PASSWORD",
}


def live_environment(module: bytes, process: bytes | None = None) -> dict[str, str]:
    """读取实际服务进程，不把容器 exec 的环境误当作启动环境。"""
    candidates = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            command = (entry / "cmdline").read_bytes().split(b"\0")
            if command[1:3] == [b"-m", module] and (process is None or process in command):
                candidates.append(entry)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    if not candidates:
        raise AssertionError("Expected running service process was not found")
    environments = []
    for entry in candidates:
        try:
            raw = (entry / "environ").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        environments.append(
            dict(item.decode().split("=", 1) for item in raw.split(b"\0") if b"=" in item)
        )
    assert environments
    if module == b"app.workers":
        assert all(not _DATABASE_KEYS.intersection(env) for env in environments)
        print(
            f"PROCESS role={process.decode()} matching_processes={len(environments)} db_env_absent"
        )
    return environments[0]


def check_redis_service(mode: str) -> None:
    from app.infrastructure.redis_client import create_sync_redis
    from app.workers.celery_app import create_celery_app

    env = live_environment(b"app.workers", mode.encode())
    assert not _DATABASE_KEYS.intersection(os.environ)
    for key in (
        "REDIS_URL",
        "CELERY_BROKER_URL",
        "CELERY_RESULT_BACKEND",
        "CELERY_DEPLOYMENT_PROBE",
    ):
        if key in env:
            os.environ[key] = env[key]
    with create_celery_app() as app:
        assert app.platform_settings.database_url is None
        assert app.platform_settings.database_migration_url is None
        with create_sync_redis(app.platform_settings) as client:
            assert client.ping()
        if mode == "worker":
            assert "system.deployment_database_probe" in app.tasks
            task = app.send_task("system.health_check", kwargs={"probe": "redis"})
            result = task.get(timeout=25)
            assert result["status"] == "SUCCESS" and result["data"]["redis"] == "available"
            try:
                socket.getaddrinfo("postgres", 5432)
            except socket.gaierror:
                print("WORKER postgres_service_dns_unavailable")
            else:
                raise AssertionError("Redis-only Worker can resolve PostgreSQL")
            print("WORKER defaults_have_no_database; redis_task=SUCCESS; legacy_probe_flag_enabled")
        else:
            print("BEAT running; Redis available; database config absent")


def check_relay() -> None:
    from sqlalchemy.engine import make_url

    env = live_environment(b"app.harness.relay_main")
    assert not (set(env) & (_DATABASE_KEYS - {"RELAY_DATABASE_URL"}))
    assert make_url(env["RELAY_DATABASE_URL"]).username == "relay_service"
    with urlopen("http://127.0.0.1:9091/ready", timeout=4) as reply:
        assert reply.status == 200
    print("RELAY configured_role=relay_service ready=200")


async def check_backend() -> None:
    from pydantic import SecretStr
    from sqlalchemy import text

    from app.config import Settings
    from app.harness.contracts import TaskPrincipal
    from app.harness.task_manager import TaskManager
    from app.infrastructure.database.session import create_database

    env = live_environment(b"app.main")
    assert not (_DATABASE_KEYS - {"DATABASE_URL"}).intersection(env)
    with urlopen("http://127.0.0.1:8000/api/v1/health/ready", timeout=4) as response:
        assert response.status == 200
    request = Request(
        "http://127.0.0.1:8000/api/v1/tasks?tenant_id=10000000-0000-0000-0000-000000000001",
        headers={"X-Tenant-ID": "10000000-0000-0000-0000-000000000001"},
    )
    try:
        urlopen(request, timeout=4)
    except HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError("Unauthenticated task request did not reject")
    db = create_database(Settings(_env_file=None, database_url=SecretStr(env["DATABASE_URL"])))
    try:
        async with db.session() as session:
            assert await session.scalar(text("SELECT session_user")) == "app_runtime"
        async with db.session() as session:
            # 测试替身仅提供受控 TaskPrincipal；数据库和用例均为实际实现。
            tenant = UUID("10000000-0000-0000-0000-000000000001")
            actor = UUID("10000000-0000-0000-0000-000000000002")
            task = UUID("10000000-0000-0000-0000-000000000005")
            manager = TaskManager(session, TaskPrincipal(tenant, actor, frozenset({"tasks:read"})))
            assert (await manager.get(task)).id == task
        print(
            "BACKEND ready=200 unauthenticated_tasks=401 actual_role=app_runtime trusted_task=read"
        )
    finally:
        await db.close()


async def check_dispatch() -> None:
    """在数据库网络内使用现存专用登录实测，普通 Worker 不接收该凭据。"""
    conn = await asyncpg.connect(
        user="worker_dispatch_service",
        database=os.environ["COMPOSE_DB_NAME"],
        host="postgres",
        password=os.environ["RUNTIME_AUDIT_DISPATCH_PASSWORD"],
    )
    try:
        assert await conn.fetchval("SELECT session_user") == "worker_dispatch_service"
        for statement in (
            "SELECT id FROM public.agent_tasks",
            "SET ROLE app_runtime",
            "SET ROLE app_migrator",
        ):
            try:
                await conn.execute(statement)
            except asyncpg.InsufficientPrivilegeError as exc:
                assert exc.sqlstate == "42501"
            else:
                raise AssertionError("Dedicated login allowed a forbidden statement")
        print("DISPATCH actual_role=worker_dispatch_service task_select_and_set_role_denied=42501")
    finally:
        await conn.close()


if __name__ == "__main__":
    operation = sys.argv[1]
    if operation in {"worker", "beat"}:
        check_redis_service(operation)
    elif operation == "relay":
        check_relay()
    elif operation == "backend":
        asyncio.run(check_backend())
    elif operation == "dispatch":
        asyncio.run(check_dispatch())
    else:
        raise SystemExit("Unknown verification target")

"""在当前开发栈验证迁移、数据库备份与 Redis 持久化。"""

import os
import subprocess
import time
from urllib.parse import quote
from uuid import uuid4

from postgres_backup import ROOT, backup, postgres, restore


def compose(*args: str, **options: object) -> str:
    """执行当前 Compose 项目的验收操作。"""
    return subprocess.check_output(
        ["docker", "compose", *args], cwd=ROOT, encoding="utf-8", **options
    ).strip()


def sql(database: str, statement: str) -> str:
    """执行隔离验收数据库的查询或夹具脚本。"""
    return postgres(
        "psql",
        "-XAt",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        statement,
        capture_output=True,
        text=True,
    ).stdout.strip()


def wait_postgres() -> None:
    """等待 PostgreSQL 重启后再次接收认证连接。"""
    for _ in range(30):
        try:
            if sql("postgres", "SELECT 1") == "1":
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(1)
    raise RuntimeError("PostgreSQL did not recover")


def verify_postgres() -> None:
    """分别验证预装和迁移创建扩展，再核对备份与恢复。"""
    database = compose("exec", "-T", "postgres", "printenv", "POSTGRES_DB")
    extension = "SELECT extversion FROM pg_extension WHERE extname='vector'"
    assert sql(database, extension).startswith("0.8.")
    compose("run", "--rm", "--no-deps", "migrate", "alembic", "upgrade", "head")
    assert sql(database, "SELECT version_num FROM alembic_version") == "20261202_01"
    roles = sql(
        database,
        """
        SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
        FROM pg_roles WHERE rolname IN ('app_runtime','app_migrator') ORDER BY rolname
    """,
    )
    assert roles.splitlines() == ["app_migrator|f|f|f|f", "app_runtime|f|f|f|f"]
    print(
        "PostgreSQL="
        + sql(database, "SHOW server_version")
        + " pgvector="
        + sql(database, extension)
        + " preinstalled migration=OK",
        flush=True,
    )

    suffix = uuid4().hex[:10]
    source = "backup_probe_" + suffix
    target = "restore_test_" + suffix
    postgres("createdb", "-U", "postgres", "--template=template0", source)
    # 仅在独立验收库验证未预装扩展的升级路径，凭据经子进程环境传递。
    password = compose("exec", "-T", "postgres", "printenv", "POSTGRES_PASSWORD").rstrip("\r\n")
    migration_url = f"postgresql+asyncpg://postgres:{quote(password, safe='')}@postgres/{source}"
    env = {
        **os.environ,
        "DATABASE_MIGRATION_URL": migration_url,
    }
    migration_args = (
        "run",
        "--rm",
        "--no-deps",
        "-e",
        "DATABASE_MIGRATION_URL",
        "-e",
        "COMPOSE_APP_MIGRATOR_PASSWORD=",
        "migrate",
        "alembic",
    )
    assert sql(source, extension) == ""
    compose(*migration_args, "upgrade", "head", env=env)
    assert sql(source, extension).startswith("0.8.")
    sql(
        source,
        "CREATE TABLE backup_fixture (id int PRIMARY KEY, embedding vector(3));"
        "INSERT INTO backup_fixture VALUES (1,'[1,2,3]')",
    )
    compose(*migration_args, "downgrade", "base", env=env)
    assert sql(source, extension).startswith("0.8.")
    assert sql(source, "SELECT embedding FROM backup_fixture") == "[1,2,3]"
    compose(*migration_args, "upgrade", "head", env=env)
    path = backup(source, ROOT / "deploy/compose/backups")
    restore(path, target)
    assert sql(target, "SELECT embedding FROM backup_fixture") == "[1,2,3]"
    assert sql(target, extension) == sql(source, extension)
    compose("restart", "postgres")
    wait_postgres()
    assert sql(target, "SELECT embedding FROM backup_fixture") == "[1,2,3]"
    print(
        f"migration-created extension, downgrade, backup/restore, restart=OK ({path.name})",
        flush=True,
    )


def verify_redis() -> None:
    """验证 AOF 重启，并以 RDB 快照启动独立 Unix 套接字实例。"""
    key = "deployment:persistence:" + uuid4().hex
    auth = 'export REDISCLI_AUTH="$COMPOSE_REDIS_PASSWORD"; '
    compose(
        "exec",
        "-T",
        "redis",
        "sh",
        "-ec",
        auth + f"redis-cli SET {key} retained; redis-cli SAVE",
    )
    time.sleep(1.2)
    compose("restart", "redis")
    for _ in range(25):
        value = compose(
            "exec",
            "-T",
            "redis",
            "sh",
            "-ec",
            auth + f"redis-cli GET {key} 2>/dev/null || true",
        )
        if value == "retained":
            break
        time.sleep(1)
    else:
        raise RuntimeError("Redis AOF value was not recovered")
    logs = compose("logs", "--no-color", "redis")
    if "DB loaded from append only file" not in logs:
        raise RuntimeError("Redis did not report loading the AOF")
    compose(
        "exec",
        "-T",
        "redis",
        "sh",
        "-ec",
        f"""
        dir=$(mktemp -d)
        trap 'redis-cli -s "$dir/probe.sock" shutdown nosave >/dev/null 2>&1 || true' EXIT
        cp /data/dump.rdb "$dir/dump.rdb"
        redis-server --port 0 --unixsocket "$dir/probe.sock" --dir "$dir" \
            --appendonly no --save "" --daemonize yes --pidfile "$dir/probe.pid"
        for attempt in 1 2 3 4 5; do
            value=$(redis-cli -s "$dir/probe.sock" GET {key} 2>/dev/null || true)
            [ "$value" != "retained" ] || exit 0
            sleep 1
        done
        exit 1
        """,
    )
    compose("exec", "-T", "redis", "sh", "-ec", auth + f"redis-cli DEL {key}")
    print("Redis AOF restart and isolated RDB restore=OK", flush=True)


if __name__ == "__main__":
    verify_postgres()
    verify_redis()

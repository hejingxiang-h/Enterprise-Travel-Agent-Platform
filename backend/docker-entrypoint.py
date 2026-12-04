"""由部署环境构造服务连接串，再用 exec 将信号传给目标进程。"""

import os
import sys
from urllib.parse import quote

_DATABASE_ENV = frozenset(
    {
        "DATABASE_URL",
        "DATABASE_MIGRATION_URL",
        "RELAY_DATABASE_URL",
        "WORKER_ENTRY_DATABASE_URL",
        "COMPOSE_APP_RUNTIME_PASSWORD",
        "COMPOSE_APP_MIGRATOR_PASSWORD",
        "COMPOSE_POSTGRES_PASSWORD",
        "COMPOSE_RELAY_DB_PASSWORD",
        "POSTGRES_PASSWORD",
        "POSTGRES_PASSWORD_FILE",
        "PGPASSWORD",
        "PGPASSFILE",
        "PGSERVICE",
        "PGSERVICEFILE",
    }
)


def main() -> None:
    """仅在提供对应容器凭据时设置连接串。"""
    args = sys.argv[1:]
    worker_command = args[:3] in (
        ["python", "-m", "app.workers"],
        ["python", "-m", "app.workers.deployment_health"],
    )
    if worker_command or os.environ.get("COMPOSE_DATABASE_DISABLED") == "true":
        # 配置错误时拒绝启动，避免只清理子进程而容器仍保存数据库凭据。
        if any(
            name.upper() in _DATABASE_ENV
            or (name.upper().endswith("_FILE") and name.upper()[:-5] in _DATABASE_ENV)
            for name in os.environ
        ):
            raise SystemExit("Database credentials are forbidden in the Redis-only service")
    for role, variable in (
        ("app_runtime", "DATABASE_URL"),
        ("app_migrator", "DATABASE_MIGRATION_URL"),
    ):
        key = "COMPOSE_" + role.upper() + "_PASSWORD"
        if password := os.environ.pop(key, None):
            database = quote(os.environ["COMPOSE_DB_NAME"], safe="")
            os.environ[variable] = (
                f"postgresql+asyncpg://{role}:{quote(password, safe='')}@postgres/{database}"
            )

    if password := os.environ.pop("COMPOSE_REDIS_PASSWORD", None):
        for index, variable in enumerate(
            ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND")
        ):
            os.environ[variable] = f"redis://:{quote(password, safe='')}@redis:6379/{index}"

    # Relay 使用独立登录身份。缺少专用密码时保持未配置，不回退到其他连接串。
    if password := os.environ.pop("COMPOSE_RELAY_DB_PASSWORD", None):
        database = quote(os.environ["COMPOSE_DB_NAME"], safe="")
        os.environ["RELAY_DATABASE_URL"] = (
            f"postgresql+asyncpg://relay_service:{quote(password, safe='')}@postgres/{database}"
        )
        if broker := os.environ.pop("CELERY_BROKER_URL", None):
            os.environ["RELAY_BROKER_URL"] = broker

    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()

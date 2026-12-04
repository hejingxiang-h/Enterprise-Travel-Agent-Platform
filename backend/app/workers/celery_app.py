import ssl

from celery import Celery

from app.config import Settings
from app.workers.task_base import PlatformTask

SYSTEM_QUEUE = "travel.system"
HEALTH_TASK = "system.health_check"


def create_celery_app(settings: Settings | None = None) -> Celery:
    """创建使用 Redis 的 Celery 应用，导入 FastAPI 时不会启动后台进程。"""
    settings = settings if settings is not None else Settings(_env_file=None)
    if settings.database_url is not None or settings.database_migration_url is not None:
        raise ValueError("Redis-only Celery requires no PostgreSQL credentials")
    if settings.redis_url is None:
        raise ValueError("REDIS_URL is required by system.health_check")
    if settings.celery_broker_url is None or settings.celery_result_backend is None:
        raise ValueError("CELERY_BROKER_URL and CELERY_RESULT_BACKEND are required")
    broker = settings.celery_broker_url.get_secret_value()
    backend = settings.celery_result_backend.get_secret_value()
    app = Celery(
        "enterprise-travel",
        broker=broker,
        backend=backend,
        task_cls=PlatformTask,
        set_as_current=False,
    )
    # 不将 Settings 写入 Celery conf，避免诊断配置时携带其他服务凭据。
    app.platform_settings = settings
    app.conf.update(
        accept_content=["json"],
        result_accept_content=["json"],
        task_serializer="json",
        result_serializer="json",
        enable_utc=True,
        timezone="UTC",
        task_default_queue=SYSTEM_QUEUE,
        task_routes={HEALTH_TASK: {"queue": SYSTEM_QUEUE}},
        task_track_started=True,
        task_acks_late=True,
        task_acks_on_failure_or_timeout=True,
        task_reject_on_worker_lost=False,
        worker_prefetch_multiplier=1,
        worker_deduplicate_successful_tasks=True,
        worker_hijack_root_logger=False,
        worker_redirect_stdouts=False,
        result_expires=settings.celery_result_expires,
        task_soft_time_limit=10,
        task_time_limit=15,
        broker_connection_retry_on_startup=True,
        broker_connection_retry=True,
        broker_connection_max_retries=5,
        broker_pool_limit=settings.redis_max_connections,
        broker_transport_options={
            "visibility_timeout": settings.celery_visibility_timeout,
            "socket_connect_timeout": settings.redis_connect_timeout,
            "socket_timeout": settings.redis_socket_timeout,
            "max_retries": 3,
        },
        result_backend_transport_options={"visibility_timeout": settings.celery_visibility_timeout},
        visibility_timeout=settings.celery_visibility_timeout,
        redis_socket_connect_timeout=settings.redis_connect_timeout,
        redis_socket_timeout=settings.redis_socket_timeout,
        redis_max_connections=settings.redis_max_connections,
        result_backend_always_retry=True,
        result_backend_max_retries=3,
        task_publish_retry_policy={"max_retries": 2, "interval_start": 0, "interval_step": 0.2},
        beat_schedule_filename=".celery/beat",
        beat_schedule={
            "system-redis-health": {
                "task": HEALTH_TASK,
                "schedule": float(settings.celery_health_interval),
                "options": {"expires": settings.celery_health_interval},
            }
        },
    )
    if broker.startswith("rediss://"):
        app.conf.broker_use_ssl = {"ssl_cert_reqs": ssl.CERT_REQUIRED, "ssl_check_hostname": True}
    if backend.startswith("rediss://"):
        app.conf.redis_backend_use_ssl = {
            "ssl_cert_reqs": ssl.CERT_REQUIRED,
            "ssl_check_hostname": True,
        }
    app.autodiscover_tasks(["app.workers"], force=True)
    if settings.celery_deployment_probe and settings.app_env != "production":
        from app.workers.deployment_database_probe import database_probe
        from app.workers.deployment_probe import recovery_probe

        app.task(bind=True, name="system.deployment_probe")(recovery_probe)
        app.task(bind=True, name="system.deployment_probe_requeue", reject_on_worker_lost=True)(
            recovery_probe
        )
        app.task(bind=True, name="system.deployment_database_probe")(database_probe)
    return app

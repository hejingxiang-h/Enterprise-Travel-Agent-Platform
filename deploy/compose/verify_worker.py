"""实测独立 Compose Worker 的重投、超时和优雅停止。"""

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
TASK_NAME = "system.deployment_probe"


def compose(*args: str) -> str:
    """运行当前本地 Compose 项目的命令。"""
    return subprocess.check_output(
        ["docker", "compose", *args],
        text=True,
        cwd=ROOT,
        encoding="utf-8",
    ).strip()


def query(source: str) -> object:
    """由 backend 容器查询任务结果，使测试不需要公开 Redis 端口。"""
    program = (
        "import json; from app.workers.celery_app import create_celery_app; "
        "from app.infrastructure.redis_client import create_sync_redis; "
        "app = create_celery_app(); redis = create_sync_redis(app.platform_settings); " + source
    )
    return json.loads(
        compose(
            "exec",
            "-T",
            "backend",
            "python",
            "/app/docker-entrypoint.py",
            "python",
            "-c",
            program,
        )
    )


def publish(
    business_id: str, seconds: int, limits: str = "", *, ignore_soft_timeout: bool = False
) -> str:
    """投递测试任务并返回实际 Celery ID。"""
    return query(
        f"task = app.send_task({TASK_NAME!r}, kwargs={{'business_id': {business_id!r}, "
        f"'seconds': {seconds}, 'ignore_soft_timeout': {ignore_soft_timeout!r}}}{limits}); "
        "print(json.dumps(task.id))"
    )


def result(task_id: str) -> dict:
    """获取短期运输状态和脱敏结果。"""
    return query(
        f"r = app.AsyncResult({task_id!r}); "
        "print(json.dumps({'state': r.state, 'result': r.result}, default=str))"
    )


def wait_for[T](check: Callable[[], T], timeout: int = 45) -> T:
    """轮询真实状态，避免依赖固定等待时间判断是否执行。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if data := check():
            return data
        time.sleep(0.6)
    raise RuntimeError("Timed out waiting for worker evidence")


def wait_started(business_id: str) -> None:
    """等待 Redis 验收计数，证明任务已被子进程实际执行。"""
    wait_for(
        lambda: query(f"print(json.dumps(int(redis.get('deployment:probe:{business_id}') or 0)))")
    )


def wait_result(task_id: str, state: str, timeout: int = 45) -> dict:
    """返回达到指定技术状态时的原始结果。"""

    def matches() -> dict | None:
        data = result(task_id)
        return data if data["state"] == state else None

    return wait_for(matches, timeout)


def wait_worker() -> None:
    """等待实际 Worker 健康探针通过。"""
    wait_for(
        lambda: (
            '"Health":"healthy"' in compose("ps", "--format", "json", "worker").replace(" ", "")
        ),
    )


def main() -> None:
    """运行三项实验，验收期间需用隔离开发环境启用探针。"""
    info = compose("logs", "--no-color", "worker")
    if "worker@" not in info:
        raise RuntimeError("Start the Compose worker before running this test")
    identity = str(uuid4())
    task_id = publish(identity, 8)
    wait_started(identity)
    compose("kill", "--signal", "SIGKILL", "worker")
    compose("start", "worker")
    recovered = wait_result(task_id, "SUCCESS", 155)["result"]
    assert recovered["task_id"] == task_id
    assert recovered["data"] == {"business_id": identity, "attempts": 2}
    print(
        f"redelivery=SUCCESS celery_id={task_id} business_id={identity} attempts=2",
        flush=True,
    )

    soft_id = publish(str(uuid4()), 10, ", soft_time_limit=2, time_limit=7")
    assert wait_result(soft_id, "FAILURE")["result"] == "EXECUTION_TIMEOUT"
    hard_id = publish(
        str(uuid4()), 10, ", soft_time_limit=1, time_limit=3", ignore_soft_timeout=True
    )
    assert "TimeLimitExceeded" in wait_result(hard_id, "FAILURE")["result"]
    print("soft_timeout=EXECUTION_TIMEOUT hard_timeout=TimeLimitExceeded", flush=True)

    identity = str(uuid4())
    task_id = publish(identity, 5)
    wait_started(identity)
    compose("stop", "worker")
    stopped = wait_result(task_id, "SUCCESS")["result"]
    assert stopped["data"] == {"business_id": identity, "attempts": 1}
    compose("start", "worker")
    wait_worker()
    print("graceful_shutdown=SUCCESS attempts=1", flush=True)


if __name__ == "__main__":
    main()

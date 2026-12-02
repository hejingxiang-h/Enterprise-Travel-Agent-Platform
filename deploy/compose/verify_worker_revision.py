"""在隔离 Compose 环境验证 Worker 数据库权限和单个 Prefork 子进程故障。"""

import subprocess
from uuid import uuid4

from verify_worker import ROOT, compose, query, wait_for, wait_result, wait_worker


def publish(name: str, **payload: object) -> str:
    """投递仅含验收数据的消息，返回 Celery ID。"""
    return query(f"print(json.dumps(app.send_task({name!r}, kwargs={payload!r}).id))")


def cleanup(task_id: str, *keys: str) -> None:
    """只清理本次验收生成的结果和 Redis 计数。"""
    query(
        f"redis.delete(*{keys!r}); app.AsyncResult({task_id!r}).forget(); print('null')"
    )


def verify_database() -> None:
    """终止带有本次验收标记的 PostgreSQL 会话并验证权限及连接池恢复。"""
    identity = uuid4()
    key = f"deployment:db:{identity}"
    task_id = publish(
        "system.deployment_database_probe", business_id=str(identity), disconnect=True
    )
    try:
        pid = wait_for(
            lambda: query(f"print(json.dumps(int(redis.get({key!r}) or 0)))")
        )
        terminated = compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-X",
            "-U",
            "postgres",
            "-d",
            "travel",
            "-Atc",
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid={int(pid)} "
            f"AND usename='app_runtime' AND application_name='probe_{identity.hex}'",
        )
        assert terminated == "t", terminated
        evidence = wait_result(task_id, "SUCCESS")["result"]["data"]
        assert evidence == {
            "dns": True,
            "role": "app_runtime",
            "select_one": 1,
            "migration_config_present": False,
            "migrator_member": False,
            "migrator_can_create": True,
            "migration_read": False,
            "public_ddl": "42501",
            "temp_ddl": "42501",
            "set_migrator_role": "42501",
            "tenant_reset_same_connection": True,
            "disconnect_code": "DATABASE_CONNECTION_LOST",
            "pool_checked_out": 0,
            "reconnected": True,
        }, evidence
        print(f"database celery_id={task_id} evidence={evidence}", flush=True)
    finally:
        cleanup(task_id, key)


def verify_prefork(requeue: bool) -> None:
    """终止验收任务对应的子进程，检查主进程、投递 ID、计数和接单恢复。"""
    identity = str(uuid4())
    key = f"deployment:probe:{identity}"
    process_key = f"{key}:process"
    worker = compose("ps", "-q", "worker")
    task_id = publish(
        "system.deployment_probe_requeue" if requeue else "system.deployment_probe",
        business_id=identity,
        seconds=8,
    )
    try:
        marker = wait_for(
            lambda: query(
                f"print(json.dumps((redis.get({process_key!r}) or b'').decode()))"
            )
        )
        child, parent = map(int, marker.split(":"))
        program = (
            "from pathlib import Path; import os, signal; "
            f"p={parent}; c={child}; "
            "assert c > 1 and p > 1 and c != p; "
            "assert b'app.workers' in Path(f'/proc/{p}/cmdline').read_bytes(); "
            "assert int(Path(f'/proc/{c}/stat').read_text().rsplit(')',1)[1].split()[1]) == p; "
            "os.kill(c, signal.SIGKILL)"
        )
        compose("exec", "-T", "worker", "python", "-c", program)
        state = "SUCCESS" if requeue else "FAILURE"
        outcome = wait_result(task_id, state)["result"]
        attempts = query(f"print(json.dumps(int(redis.get({key!r}))))")
        assert attempts == (2 if requeue else 1)
        if requeue:
            assert outcome["task_id"] == task_id
            assert outcome["data"] == {"business_id": identity, "attempts": 2}
            new_marker = query(
                f"print(json.dumps(redis.get({process_key!r}).decode()))"
            )
            replacement, same_parent = map(int, new_marker.split(":"))
            assert replacement != child and same_parent == parent
        else:
            assert "Worker exited prematurely" in outcome, outcome
        assert compose("ps", "-q", "worker") == worker
        compose(
            "exec", "-T", "worker", "python", "-c", f"import os; os.kill({parent}, 0)"
        )
        health_id = publish("system.health_check")
        try:
            wait_result(health_id, "SUCCESS")
        finally:
            query(f"app.AsyncResult({health_id!r}).forget(); print('null')")
        print(
            f"requeue={requeue} state={state} celery_id={task_id} business_id={identity} "
            f"child={child} parent={parent} attempts={attempts} health={health_id}:SUCCESS",
            flush=True,
        )
    finally:
        cleanup(task_id, key, process_key)


if __name__ == "__main__":
    # 先校验配置，避免在服务拓扑有误时注入故障。
    subprocess.run(["docker", "compose", "config", "--quiet"], cwd=ROOT, check=True)
    wait_worker()
    verify_database()
    verify_prefork(False)
    verify_prefork(True)

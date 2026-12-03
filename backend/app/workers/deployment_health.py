"""供 Compose 检查 Worker 的实际响应和 Beat 的调度状态。"""

import os
import sys
from pathlib import Path


def main() -> int:
    """退出码 0 表示指定进程通过检查。"""
    if sys.argv[1] == "worker":
        from app.workers.celery_app import create_celery_app

        with create_celery_app() as app:
            return (
                0
                if app.control.ping(destination=[f"worker@{os.environ['HOSTNAME']}"], timeout=3)
                else 1
            )
    try:
        pid = int(Path(".celery/beat.pid").read_text())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        running = b"app.workers" in cmdline and b"beat" in cmdline
        state = any(
            path.is_file() and path.suffix != ".pid" for path in Path(".celery").glob("beat*")
        )
        return 0 if running and state else 1
    except (ValueError, OSError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""在本地 Compose PostgreSQL 中导出逻辑备份或恢复到全新数据库。"""

import argparse
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


def postgres(*args: str, **options: object) -> subprocess.CompletedProcess:
    """连接本机 Compose 容器内的管理套接字，避免在命令行传递口令。"""
    return subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", *args],
        cwd=ROOT,
        check=True,
        **options,
    )


def backup(database: str, directory: Path) -> Path:
    """生成 UTC 时间戳命名的备份及包含扩展版本的元数据。"""
    timestamp = datetime.now(UTC)
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{database}-{timestamp:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    target = directory / f"{stem}.dump"
    temporary = directory / f"{stem}.partial"
    metadata = postgres(
        "psql",
        "-XAt",
        "-U",
        "postgres",
        "-d",
        database,
        "-c",
        "SELECT json_build_object('postgresql', current_setting('server_version'), "
        "'pgvector', (SELECT extversion FROM pg_extension WHERE extname='vector'))",
        capture_output=True,
        text=True,
    )
    try:
        with temporary.open("xb") as stream:
            postgres(
                "pg_dump",
                "-U",
                "postgres",
                "--format=custom",
                "-d",
                database,
                stdout=stream,
            )
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)
    target.with_suffix(".json").write_text(
        json.dumps(
            {
                "database": database,
                "backup_utc": timestamp.isoformat(),
                **json.loads(metadata.stdout),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def restore(archive: Path, database: str) -> None:
    """只创建并恢复一个新的验收数据库，既有名称会由 createdb 拒绝。"""
    with archive.open("rb") as stream:
        postgres("createdb", "-U", "postgres", "--template=template0", database)
        postgres(
            "pg_restore",
            "-U",
            "postgres",
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            "-d",
            database,
            stdin=stream,
        )


def main() -> None:
    """解析本地备份与隔离恢复操作。"""
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    dump = actions.add_parser("backup")
    dump.add_argument("database")
    dump.add_argument("--directory", type=Path, default=ROOT / "deploy/compose/backups")
    recovery = actions.add_parser("restore-test")
    recovery.add_argument("database")
    recovery.add_argument("archive", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", args.database):
        parser.error("Use a simple PostgreSQL database identifier")
    if args.action == "backup":
        print(backup(args.database, args.directory))
    elif args.database.startswith("restore_test_"):
        restore(args.archive, args.database)
    else:
        parser.error("Restore targets must start with restore_test_")


if __name__ == "__main__":
    main()

"""命令规范化及跨并发请求的原始回执恢复。"""

import hashlib
import json
from datetime import UTC
from uuid import UUID

from app.core.errors import BusinessError
from app.harness.contracts import CommandReceipt, CreateTask, TaskCommand
from app.harness.repository import TaskRepository


async def prepare_command(
    repository: TaskRepository, action: str, target: UUID | None, command: TaskCommand
) -> tuple[str, CommandReceipt | None]:
    """摘要只含稳定业务参数。锁定命令作用域后再检查持久回执。"""
    body = command.model_dump(mode="json")
    if isinstance(command, CreateTask):
        body["deadline"] = command.deadline.astimezone(UTC).isoformat()
    payload = {"action": action, "task_id": str(target) if target else None, "input": body}
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    await repository.lock_command(command.command_id)
    previous = await repository.receipt(command.command_id)
    if previous is None:
        return fingerprint, None
    if previous.request_hash != fingerprint:
        raise BusinessError(40903, "Command ID already used for another request", status_code=409)
    return fingerprint, CommandReceipt.model_validate(previous.event_payload["receipt"])

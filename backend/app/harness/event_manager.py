"""持久化事件与原始命令回执，不记录原始请求或凭据。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import CommandReceipt, TaskCommand, TaskPrincipal, TaskView
from app.harness.models import AgentTask, AgentTaskEvent
from app.harness.state_machine import TaskState


async def append_event(
    session: AsyncSession,
    principal: TaskPrincipal,
    task: AgentTask,
    command: TaskCommand,
    request_hash: str,
    previous: TaskState | None,
    event_type: str,
) -> CommandReceipt:
    """任务 CAS 版本同时分配事件序号。事件失败会回滚同事务的状态。"""
    from uuid import uuid4

    receipt = CommandReceipt(
        command_id=command.command_id,
        event_sequence=task.version,
        event_type=event_type,
        task=TaskView.model_validate(task),
    )
    session.add(
        AgentTaskEvent(
            tenant_id=principal.tenant_id,
            id=uuid4(),
            task_id=task.id,
            actor_id=principal.actor_id,
            command_id=command.command_id,
            request_hash=request_hash,
            event_sequence=task.version,
            event_type=event_type,
            previous_status=previous,
            current_status=task.status,
            event_payload={"receipt": receipt.model_dump(mode="json")},
        )
    )
    await session.flush()
    return receipt

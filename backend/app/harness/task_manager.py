"""任务内核用例。事务包含租户上下文、状态和回执。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BusinessError
from app.harness.command_handler import prepare_command
from app.harness.contracts import (
    CommandReceipt,
    CreateTask,
    EventView,
    TaskCommand,
    TaskPage,
    TaskPrincipal,
    TaskView,
)
from app.harness.event_manager import append_event
from app.harness.models import Agent, AgentSession, AgentTask, Tenant, User
from app.harness.outbox import OutboxRepository
from app.harness.repository import TaskRepository
from app.harness.state_machine import TaskAction, TaskState, decide
from app.infrastructure.database.tenant_context import AuthenticatedTenant, tenant_transaction


class TaskManager:
    """独立于 HTTP 的任务应用服务。"""

    def __init__(self, session: AsyncSession, principal: TaskPrincipal) -> None:
        self.session = session
        self.principal = principal
        self.repo = TaskRepository(session, principal)
        self.context = AuthenticatedTenant(principal.tenant_id)

    async def _authorize(self, scope: str) -> None:
        if scope not in self.principal.scopes:
            raise BusinessError(40301, "Task permission denied", status_code=403)
        active = await self.session.scalar(
            select(User.id)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(
                User.tenant_id == self.principal.tenant_id,
                User.id == self.principal.actor_id,
                User.status == "ACTIVE",
                Tenant.status == "ACTIVE",
            )
        )
        if active is None:
            raise BusinessError(40301, "Task permission denied", status_code=403)

    async def _task(self, task_id: UUID) -> AgentTask:
        task = await self.repo.get(task_id)
        if task is None:
            raise BusinessError(40401, "Task not found", status_code=404)
        return task

    def _conflict(self, task: AgentTask) -> BusinessError:
        return BusinessError(
            40901,
            "Task version conflict",
            status_code=409,
            data={"version": task.version, "status": task.status},
        )

    async def create(self, command: CreateTask) -> CommandReceipt:
        """原子写入任务、事件、命令回执及首次派发意图。"""
        async with tenant_transaction(self.session, self.context):
            await self._authorize("tasks:write")
            fingerprint, replay = await prepare_command(self.repo, "create", None, command)
            if replay is not None:
                return replay
            now = datetime.now(UTC)
            if command.deadline <= now:
                raise BusinessError(42201, "Deadline must be in the future", status_code=422)
            agent = await self.session.scalar(
                select(Agent).where(
                    Agent.tenant_id == self.principal.tenant_id,
                    Agent.id == command.agent_id,
                    Agent.status == "PUBLISHED",
                )
            )
            owned = await self.session.get(
                AgentSession, (self.principal.tenant_id, command.session_id)
            )
            if (
                agent is None
                or owned is None
                or owned.user_id != self.principal.actor_id
                or owned.status != "ACTIVE"
                or (owned.expires_at and owned.expires_at <= now)
            ):
                raise BusinessError(40402, "Task references not available", status_code=404)
            task_id = uuid4()
            task = AgentTask(
                tenant_id=self.principal.tenant_id,
                id=task_id,
                session_id=command.session_id,
                agent_id=agent.id,
                actor_id=self.principal.actor_id,
                thread_id=f"{self.principal.tenant_id}:{task_id}",
                status=TaskState.PENDING,
                version=1,
                deadline=command.deadline,
                input_ref=command.input_ref,
                version_snapshot={"agent_version": agent.version, "graph_ref": agent.graph_ref},
            )
            self.session.add(task)
            await self.session.flush()
            receipt = await append_event(
                self.session, self.principal, task, command, fingerprint, None, "CREATED"
            )
            await OutboxRepository(self.session).add_task_created(task)
            return receipt

    async def execute(
        self, task_id: UUID, action: TaskAction, command: TaskCommand
    ) -> CommandReceipt:
        """在授权、幂等和状态机判定后提交原子 CAS。"""
        async with tenant_transaction(self.session, self.context):
            await self._authorize("tasks:write")
            fingerprint, replay = await prepare_command(self.repo, action, task_id, command)
            if replay is not None:
                return replay
            task = await self._task(task_id)
            if task.version != command.expected_version:
                raise self._conflict(task)
            previous = TaskState(task.status)
            decision = decide(
                action,
                previous,
                has_started=task.fence > 0,
                expired=task.deadline <= datetime.now(UTC),
            )
            updated = await self.repo.apply(
                task_id,
                command.expected_version,
                decision.state,
                cancel=action == TaskAction.CANCEL,
            )
            if updated is None:
                raise self._conflict(await self._task(task_id))
            return await append_event(
                self.session,
                self.principal,
                updated,
                command,
                fingerprint,
                previous,
                decision.event,
            )

    async def get(self, task_id: UUID) -> TaskView:
        """查询当前主体任务。"""
        async with tenant_transaction(self.session, self.context):
            await self._authorize("tasks:read")
            return TaskView.model_validate(await self._task(task_id))

    async def list_tasks(
        self, limit: int, cursor: UUID | None, status: TaskState | None
    ) -> TaskPage:
        """返回已授权任务的有限查询结果。"""
        async with tenant_transaction(self.session, self.context):
            await self._authorize("tasks:read")
            rows = await self.repo.page(limit, cursor, status)
            return TaskPage(
                items=[TaskView.model_validate(row) for row in rows[:limit]],
                next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            )

    async def history(self, task_id: UUID, after: int, limit: int) -> list[EventView]:
        """查询已授权任务的最小历史视图。"""
        async with tenant_transaction(self.session, self.context):
            await self._authorize("tasks:read")
            await self._task(task_id)
            return [
                EventView.model_validate(row)
                for row in await self.repo.events(task_id, after, limit)
            ]

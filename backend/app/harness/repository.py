"""任务查询和带租户、版本条件的 PostgreSQL 写入。"""

from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.harness.contracts import TaskPrincipal, TaskState
from app.harness.models import AgentTask, AgentTaskEvent


class TaskRepository:
    """仅由事务内的 Task Manager 构造，查询始终附带租户及所有者。"""

    def __init__(self, session: AsyncSession, principal: TaskPrincipal) -> None:
        self.session = session
        self.principal = principal

    def _scope(self) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
        return (
            AgentTask.tenant_id == self.principal.tenant_id,
            AgentTask.actor_id == self.principal.actor_id,
        )

    async def get(self, task_id: UUID) -> AgentTask | None:
        """读取租户内的主体自有任务。"""
        return await self.session.scalar(
            select(AgentTask)
            .where(*self._scope(), AgentTask.id == task_id)
            .execution_options(populate_existing=True)
        )

    async def page(
        self, limit: int, cursor: UUID | None, status: TaskState | None
    ) -> list[AgentTask]:
        """按不可变主键分页，读取额外一条用于判断下一页。"""
        statement = select(AgentTask).where(*self._scope())
        if cursor is not None:
            statement = statement.where(AgentTask.id > cursor)
        if status is not None:
            statement = statement.where(AgentTask.status == status)
        return list(await self.session.scalars(statement.order_by(AgentTask.id).limit(limit + 1)))

    async def lock_command(self, command_id: UUID) -> None:
        """同命令先串行化以复用原回执。唯一约束仍是最终数据保护。"""
        key = f"{self.principal.tenant_id}:{self.principal.actor_id}:{command_id}"
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )

    async def receipt(self, command_id: UUID) -> AgentTaskEvent | None:
        """只从当前真实主体对应的命令作用域读取回执。"""
        return await self.session.scalar(
            select(AgentTaskEvent).where(
                AgentTaskEvent.tenant_id == self.principal.tenant_id,
                AgentTaskEvent.actor_id == self.principal.actor_id,
                AgentTaskEvent.command_id == command_id,
            )
        )

    async def events(self, task_id: UUID, after: int, limit: int) -> list[AgentTaskEvent]:
        """读取调用方已授权任务的追加式历史。"""
        return list(
            await self.session.scalars(
                select(AgentTaskEvent)
                .where(
                    AgentTaskEvent.tenant_id == self.principal.tenant_id,
                    AgentTaskEvent.task_id == task_id,
                    AgentTaskEvent.event_sequence > after,
                )
                .order_by(AgentTaskEvent.event_sequence)
                .limit(limit)
            )
        )

    async def apply(
        self, task_id: UUID, expected_version: int, state: TaskState, *, cancel: bool
    ) -> AgentTask | None:
        """RETURNING 缺行即 CAS 未命中。数据库原子递增，不覆盖其它命令。"""
        values = {"status": state, "version": AgentTask.version + 1, "updated_at": func.now()}
        if cancel:
            values["cancel_requested"] = True
        return await self.session.scalar(
            update(AgentTask)
            .where(*self._scope(), AgentTask.id == task_id, AgentTask.version == expected_version)
            .values(**values)
            .returning(AgentTask)
            .execution_options(populate_existing=True)
        )

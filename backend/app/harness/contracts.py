"""任务内核的可信身份、命令及查询契约。"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.harness.state_machine import TaskState


@dataclass(frozen=True)
class TaskPrincipal:
    """信任边界提供的认证主体，禁止通过 HTTP 参数构造。"""

    tenant_id: UUID
    actor_id: UUID
    scopes: frozenset[str]


class TaskCommand(BaseModel):
    """写入必须携带幂等键、期望版本和原因。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    command_id: UUID
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=500)


class CreateTask(TaskCommand):
    """首次创建使用期望版本 0，输入仅为业务资源引用。"""

    expected_version: int = Field(ge=0, le=0)
    session_id: UUID
    agent_id: UUID
    input_ref: str = Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9:_./-]+$")
    deadline: AwareDatetime


class TaskView(BaseModel):
    """调用方可读取的状态快照。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID
    session_id: UUID
    agent_id: UUID
    status: TaskState
    version: int
    deadline: datetime
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime


class TaskPage(BaseModel):
    """由不可变 ID 排序的游标分页。"""

    items: list[TaskView]
    next_cursor: UUID | None = None


class CommandReceipt(BaseModel):
    """记录提交时的快照，以便任务后续推进后仍能准确重放回执。"""

    command_id: UUID
    event_sequence: int
    event_type: str
    task: TaskView


class EventView(BaseModel):
    """最小任务事件视图，省略请求摘要和内部载荷。"""

    model_config = ConfigDict(from_attributes=True)
    event_sequence: int
    actor_id: UUID | None
    command_id: UUID | None
    event_type: str
    previous_status: TaskState | None
    current_status: TaskState
    created_at: datetime

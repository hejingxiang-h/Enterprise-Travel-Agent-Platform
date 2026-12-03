"""任务状态图与 3.2 命令前置条件。"""

from dataclasses import dataclass
from enum import StrEnum

from app.core.errors import BusinessError


class TaskState(StrEnum):
    """V1.2 任务状态。"""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    VALIDATING = "VALIDATING"
    WAITING_USER = "WAITING_USER"
    WAITING_TOOL = "WAITING_TOOL"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    PAUSED = "PAUSED"
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


_TRANSITIONS = {
    TaskState.PENDING: {"RUNNING", "CANCELLED", "FAILED"},
    TaskState.RUNNING: {
        "VALIDATING",
        "WAITING_USER",
        "WAITING_TOOL",
        "WAITING_APPROVAL",
        "PAUSED",
        "CANCELLING",
        "FAILED",
        "REJECTED",
    },
    TaskState.VALIDATING: {"RUNNING", "COMPLETED", "REJECTED", "FAILED", "CANCELLING"},
    TaskState.WAITING_USER: {"RUNNING", "CANCELLING", "FAILED"},
    TaskState.WAITING_TOOL: {"RUNNING", "CANCELLING", "FAILED"},
    TaskState.WAITING_APPROVAL: {"RUNNING", "REJECTED", "FAILED", "CANCELLING"},
    TaskState.PAUSED: {"RUNNING", "CANCELLING", "FAILED"},
    TaskState.CANCELLING: {"CANCELLED"},
}


class TaskAction(StrEnum):
    """3.2 可对既有任务提交的命令。"""

    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"


@dataclass(frozen=True)
class Decision:
    """当前命令可写入的状态及持久意图。"""

    state: TaskState
    event: str


def decide(action: TaskAction, state: TaskState, *, has_started: bool, expired: bool) -> Decision:
    """暂停与恢复只记录意图，等待后续阶段的安全点和可信执行权。"""
    if action == TaskAction.PAUSE and state == TaskState.RUNNING and not expired:
        return Decision(state, "PAUSE_REQUESTED")
    if action == TaskAction.RESUME and state == TaskState.PAUSED and not expired:
        # 其它等待态还需要可信补充、工具回执或审批证据，公开接口不能伪造。
        return Decision(state, "RESUME_REQUESTED")
    if action == TaskAction.CANCEL:
        target = (
            TaskState.CANCELLED
            if state == TaskState.PENDING and not has_started
            else (TaskState.CANCELLING)
        )
        if target in _TRANSITIONS.get(state, set()):
            return Decision(
                target, "CANCELLED" if target == TaskState.CANCELLED else "CANCEL_REQUESTED"
            )
    raise BusinessError(40902, "Task does not allow this command", status_code=409)

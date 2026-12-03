"""校验阶段 3.2 可受理的状态命令。"""

import pytest

from app.core.errors import BusinessError
from app.harness.models import TASK_STATES
from app.harness.state_machine import TaskAction, TaskState, decide


def test_database_and_domain_state_sets_agree() -> None:
    assert set(TASK_STATES) == {state.value for state in TaskState}


@pytest.mark.parametrize(
    ("action", "state", "target", "event"),
    [
        (TaskAction.PAUSE, TaskState.RUNNING, TaskState.RUNNING, "PAUSE_REQUESTED"),
        (TaskAction.RESUME, TaskState.PAUSED, TaskState.PAUSED, "RESUME_REQUESTED"),
        (TaskAction.CANCEL, TaskState.PENDING, TaskState.CANCELLED, "CANCELLED"),
        (TaskAction.CANCEL, TaskState.WAITING_APPROVAL, TaskState.CANCELLING, "CANCEL_REQUESTED"),
    ],
)
def test_supported_commands(
    action: TaskAction, state: TaskState, target: TaskState, event: str
) -> None:
    decision = decide(action, state, has_started=False, expired=False)
    assert (decision.state, decision.event) == (target, event)


def test_no_public_resume_from_approval_or_expired_state() -> None:
    with pytest.raises(BusinessError):
        decide(TaskAction.RESUME, TaskState.WAITING_APPROVAL, has_started=True, expired=False)
    with pytest.raises(BusinessError):
        decide(TaskAction.RESUME, TaskState.PAUSED, has_started=True, expired=True)


@pytest.mark.parametrize("action", list(TaskAction))
@pytest.mark.parametrize(
    "terminal",
    [TaskState.COMPLETED, TaskState.CANCELLED, TaskState.REJECTED, TaskState.FAILED],
)
def test_no_outgoing_terminal_commands(action: TaskAction, terminal: TaskState) -> None:
    with pytest.raises(BusinessError):
        decide(action, terminal, has_started=True, expired=False)

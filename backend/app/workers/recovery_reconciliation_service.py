"""协调受限数据库事务与只读供方证据查询。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.workers.recovery_observation_repository import (
    ObservationTarget,
    RecoveryObservationRepository,
)


@dataclass(frozen=True, slots=True)
class ReconciliationObservation:
    """初始调查与新证据采纳的持久审计序号。"""

    initial_sequence: int
    followup_sequence: int | None


async def investigate_observation(
    repository: RecoveryObservationRepository,
    target: ObservationTarget,
    *,
    version: int,
    query_and_register: Callable[[], Awaitable[ObservationTarget | None]],
) -> ReconciliationObservation | None:
    """先提交调查领取，再查单；可信新事实使用其独立待办和处理回执。"""
    initial = await repository.read_receipt(target)
    if initial is not None:
        # 历史回执只是已提交事实的读回，不能重新授权查询或后续动作。
        return ReconciliationObservation(initial, None)
    claim = await repository.claim(target)
    if claim is None:
        return None
    # 受信内部适配器执行只读查询与验签登记。这里已经释放领取事务的所有锁。
    followup = await query_and_register()
    if followup is not None and (
        (followup.tenant, followup.task, followup.ledger)
        != (target.tenant, target.task, target.ledger)
        or followup.observation == target.observation
    ):
        raise ValueError("Unexpected follow-up observation scope")
    initial = await repository.adopt(target, claim=claim, version=version)
    if followup is None:
        return ReconciliationObservation(initial, None)
    next_claim = await repository.claim(followup)
    if next_claim is None:
        return ReconciliationObservation(initial, await repository.read_receipt(followup))
    sequence = await repository.adopt(followup, claim=next_claim, version=initial)
    return ReconciliationObservation(initial, sequence)

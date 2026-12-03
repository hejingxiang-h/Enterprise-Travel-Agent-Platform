"""Redis 故障由 Relay 实例独立熔断，避免持续领取并耗尽事件预算。"""

from collections.abc import Awaitable, Callable
from time import monotonic


class RelayBreaker:
    """过冷却时间后只允许一次探测，探测成功才恢复领取。"""

    def __init__(self, cooldown: float = 5, *, clock: Callable[[], float] = monotonic) -> None:
        self._cooldown = cooldown
        self._clock = clock
        self._blocked_until: float | None = None
        self._probing = False
        self._generation = 0

    @property
    def is_open(self) -> bool:
        """为监控返回当前熔断状态。"""
        return self._blocked_until is not None

    def trip(self) -> None:
        """阻断新领取，清除并发探测可能持有的旧代观察。"""
        self._generation += 1
        self._blocked_until = self._clock() + self._cooldown

    async def allows_claim(self, probe: Callable[[], Awaitable[bool]]) -> bool:
        """熔断时不接收新工作。半开只用于不含业务副作用的探测。"""
        if self._blocked_until is None:
            return True
        if self._probing or self._clock() < self._blocked_until:
            return False
        generation = self._generation
        self._probing = True
        try:
            healthy = await probe()
            if generation != self._generation:
                return False
            if healthy:
                self._blocked_until = None
                return True
            self.trip()
            return False
        finally:
            self._probing = False

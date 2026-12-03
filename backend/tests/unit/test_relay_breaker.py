"""用可控时钟核对实例熔断、半开和恢复节奏。"""

import asyncio

import pytest

from app.harness.relay_breaker import RelayBreaker


@pytest.mark.anyio
async def test_breaker_admits_only_one_half_open_probe():
    now = 0.0
    breakpoint = asyncio.Event()
    entered = asyncio.Event()

    async def probe() -> bool:
        entered.set()
        await breakpoint.wait()
        return True

    breaker = RelayBreaker(clock=lambda: now)
    assert await breaker.allows_claim(probe)
    breaker.trip()
    assert not await breaker.allows_claim(probe)
    assert not entered.is_set()
    now = 5.0
    task = asyncio.create_task(breaker.allows_claim(probe))
    await entered.wait()
    assert not await breaker.allows_claim(probe)
    breakpoint.set()
    assert await task
    assert not breaker.is_open

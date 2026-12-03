"""只在隔离 Compose 中装配测试屏障，再运行真实 Relay 入口。"""

import asyncio
import os
import runpy
from contextlib import suppress
from pathlib import Path

from app.harness.relay_publisher import PreparedPublish, PublishResult
from app.harness.relay_repository import RelayRepository
from app.harness.relay_runner import RelayRunner

case = os.environ["RELAY_SHUTDOWN_CASE"]
stage = os.environ["RELAY_SHUTDOWN_STAGE"]
directory = Path("/relay-shutdown")


async def barrier(label):
    """暂停在已提交边界。此处不持有 DB 连接或事务。"""
    if stage != label:
        return
    (directory / f"{case}.reached").touch()
    while not (directory / f"{case}.release").exists():
        await asyncio.sleep(0.02)


claim = RelayRepository.claim
reserve = RelayRepository.reserve
send = PreparedPublish.send
run = RelayRunner.run


async def after_claim(self, *args, **kwargs):
    result = await claim(self, *args, **kwargs)
    if result:
        await barrier("claimed")
    return result


async def after_reserve(self, *args, **kwargs):
    result = await reserve(self, *args, **kwargs)
    if result:
        await barrier("reserved")
    return result


async def after_send(self, *args, **kwargs):
    # STARTED 已提交且数据库调用的超时范围已退出。部署超时现在决定是否强制终止。
    await barrier("started")
    result = await send(self, *args, **kwargs)
    if result[0] is PublishResult.PUBLISHED:
        await barrier("received")
        await barrier("confirming")
    return result


async def watch_signal(self, stop):
    async def observe_stop():
        await stop.wait()
        (directory / f"{case}.sigterm").touch()

    witness = asyncio.create_task(observe_stop())
    try:
        await run(self, stop)
    finally:
        witness.cancel()
        with suppress(asyncio.CancelledError):
            await witness


RelayRepository.claim = after_claim
RelayRepository.reserve = after_reserve
PreparedPublish.send = after_send
RelayRunner.run = watch_signal
runpy.run_module("app.harness.relay_main", run_name="__main__")

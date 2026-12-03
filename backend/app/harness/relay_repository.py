"""专用 Relay 数据库端口。任何 Broker 操作都在端口返回后执行。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class RelayClaim(BaseModel):
    """数据库已提交的一代领取，令牌不得进入普通日志。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    event_id: UUID
    claim_token: UUID
    claim_until: datetime
    payload: dict[str, str | int]
    recovered: bool


class RelayRepository:
    """使用 Relay 服务身份的连接池，提交后才向调用者交付领取结果。"""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def claim(self, instance_id: str, limit: int) -> list[RelayClaim]:
        """短事务领取，任意异常回滚当前批次并归还连接。"""
        async with self._engine.begin() as connection:
            result = await connection.execute(
                text(
                    "SELECT tenant_id,event_id,claim_token,claim_until,payload,recovered "
                    "FROM relay_api.claim_outbox(:instance,:limit)"
                ),
                {"instance": instance_id, "limit": limit},
            )
            claims = [RelayClaim.model_validate(row) for row in result.mappings()]
        return claims

    async def stats(self) -> list[tuple[str, int, float | None]]:
        """读取仅包含全局数量和积压年龄的受限聚合。"""
        async with self._engine.connect() as connection:
            result = await connection.execute(text("SELECT * FROM relay_api.outbox_stats()"))
            return [tuple(row) for row in result]

    async def manual_requeue_total(self) -> int:
        """统计已提交人工重排，幂等重放不会增加计数。"""
        async with self._engine.connect() as connection:
            count = await connection.scalar(text("SELECT relay_api.manual_requeue_total()"))
            return int(count)

    async def is_republish(self, claim: RelayClaim, instance_id: str) -> bool:
        """以历史预约判断当前调用是否为重发尝试，不推断 Broker 重复。"""
        async with self._engine.begin() as connection:
            return bool(
                await connection.scalar(
                    text("SELECT relay_api.prior_dispatch(:tenant,:event,:token,:instance)"),
                    {
                        "tenant": claim.tenant_id,
                        "event": claim.event_id,
                        "token": claim.claim_token,
                        "instance": instance_id,
                    },
                )
            )

    async def reserve(self, claim: RelayClaim, instance_id: str) -> UUID | None:
        """将未跨发送边界的预约持久化，返回值为该代唯一预约标识。"""
        async with self._engine.begin() as connection:
            return await connection.scalar(
                text("SELECT relay_api.reserve_publish(:tenant,:event,:token,:instance)"),
                {
                    "tenant": claim.tenant_id,
                    "event": claim.event_id,
                    "token": claim.claim_token,
                    "instance": instance_id,
                },
            )

    async def start(self, claim: RelayClaim, instance_id: str, attempt_id: UUID) -> bool:
        """把调用边界写成 STARTED，提交后才交付一次性许可。"""
        async with self._engine.begin() as connection:
            return bool(
                await connection.scalar(
                    text(
                        "SELECT relay_api.start_publish(:tenant,:event,:token,:instance,:attempt)"
                    ),
                    {
                        "tenant": claim.tenant_id,
                        "event": claim.event_id,
                        "token": claim.claim_token,
                        "instance": instance_id,
                        "attempt": attempt_id,
                    },
                )
            )

    async def finalize(
        self,
        claim: RelayClaim,
        instance_id: str,
        attempt_id: UUID,
        result: str,
        error_code: str | None,
        *,
        retry: bool = False,
    ) -> bool:
        """只确认原预约，提交失败后的复查不会重新发送 Redis 命令。"""
        async with self._engine.begin() as connection:
            return bool(
                await connection.scalar(
                    text(
                        "SELECT relay_api.finalize_publish(:tenant,:event,:token,:instance,"
                        ":attempt,:result,:error,:retry)"
                    ),
                    {
                        "tenant": claim.tenant_id,
                        "event": claim.event_id,
                        "token": claim.claim_token,
                        "instance": instance_id,
                        "attempt": attempt_id,
                        "result": result,
                        "error": error_code,
                        "retry": retry,
                    },
                )
            )

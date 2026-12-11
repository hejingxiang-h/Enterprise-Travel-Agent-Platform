"""隔离发送服务，数据库提交后才发起 HTTP。"""

import asyncio
import hashlib
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.workers.isolated_booking_http import BookingObservation, send_mock_booking


async def dispatch_booking(
    sessions: async_sessionmaker[AsyncSession],
    *,
    tenant: UUID,
    task: UUID,
    proof: UUID,
    wire: bytes,
    port: int,
    secret: bytes,
    receipt_key: Ed25519PublicKey,
    timeout: float = 2.0,
) -> BookingObservation | None:
    """一次领取，无资格时直接结束，提交结果未知时也不会执行 HTTP。"""
    binding = dict(tenant=tenant, task=task, proof=proof)
    digest = hashlib.sha256(wire).digest()
    tenant_context = text("SELECT set_config('app.tenant_id',:tenant,true)")
    async with sessions.begin() as db:
        await db.execute(tenant_context, {"tenant": str(tenant)})
        rows = await db.execute(
            text("SELECT * FROM isolated_dispatch_api.claim(:tenant,:task,:proof,:digest)"),
            binding | {"digest": digest},
        )
        claim = rows.mappings().one_or_none()
    if claim is None:
        return None
    observation = await asyncio.to_thread(
        send_mock_booking,
        port=port,
        secret=secret,
        receipt_key=receipt_key,
        account=claim["provider_account"],
        operation=claim["operation_id"],
        wire=wire,
        expected_digest=digest,
        timeout=timeout,
    )
    async with sessions.begin() as db:
        await db.execute(tenant_context, {"tenant": str(tenant)})
        await db.execute(
            text(
                "SELECT isolated_dispatch_api.observe("
                ":tenant,:task,:proof,:send_id,:outcome,:reference)"
            ),
            binding
            | dict(
                send_id=claim["send_id"],
                outcome=observation.outcome,
                reference=UUID(observation.reference) if observation.reference else None,
            ),
        )
    return observation

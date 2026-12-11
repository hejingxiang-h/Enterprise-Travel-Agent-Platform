"""18 → 19 → head 的关联历史快照，只允许隔离验收库。"""

import asyncio
import hashlib
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from test_postgresql_engineering_baseline import baseline_tasks, connect_as, seed_attempt

_HISTORY = (
    "tenants",
    "agent_tasks",
    "worker_operation_intents",
    "worker_idempotency_keys",
    "worker_side_effects",
    "worker_gateway_principals",
    "worker_gateway_leases",
    "worker_side_effect_attempts",
    "worker_side_effect_events",
    "worker_intent_task_grants",
    "outbox_events",
    "worker_receipts",
)
_AUTH = ("worker_recovery_principals", "worker_recovery_task_grants")


async def _snapshots(conn, tables):
    for table in tables:
        legacy = (
            " - ARRAY['task_id','command_permit_id','legacy_without_command']"
            if table == "worker_side_effect_attempts"
            else ""
        )
        # 表名是测试代码中的固定枚举。排序后的整行指纹覆盖主键、字段、外键列。
        rows = await conn.fetch(
            f"SELECT (to_jsonb(t){legacy})::text AS row FROM public.{table} t ORDER BY 1"
        )
        assert rows, table
        digest = hashlib.sha256("\n".join(row["row"] for row in rows).encode()).hexdigest()
        print(f"{table} count={len(rows)} sha256={digest}")


async def main(step: str) -> None:
    """在每条前向迁移之后重取相同历史表的指纹。"""
    async with connect_as("postgres") as conn:
        version = await conn.fetchval("SELECT version_num FROM public.alembic_version")
        if step == "seed18":
            assert version == "20261203_18"
            (tenant, task), _ = await baseline_tasks.__wrapped__()
            await conn.execute(
                "UPDATE public.agent_tasks SET status='RUNNING',lease_until=now()+interval '1h' "
                "WHERE tenant_id=$1 AND id=$2",
                tenant,
                task,
            )
            ledger, _ = await seed_attempt(conn, tenant, task)
            await conn.execute(
                """INSERT INTO public.worker_side_effect_events
                  (tenant_id,ledger_id,sequence,new_status,event_type,actor_role,observed_at)
                VALUES ($1,$2,1,'PENDING','CREATED','SYSTEM',clock_timestamp())""",
                tenant,
                ledger,
            )
            await conn.execute(
                "INSERT INTO public.worker_intent_task_grants VALUES ('baseline_reader',$1,$2)",
                tenant,
                task,
            )
        elif step == "seed19":
            assert version == "20261203_19"
            await conn.execute(
                """WITH parent AS (
                  SELECT tenant_id,id FROM public.agent_tasks ORDER BY tenant_id,id LIMIT 1
                ), principal AS (
                  INSERT INTO public.worker_recovery_principals
                  (login_name,tenant_id,recovery_id,credential_version,status,expires_at)
                  SELECT 'history_recovery',tenant_id,gen_random_uuid(),1,'ACTIVE',
                         now()+interval '1 hour' FROM parent RETURNING tenant_id,recovery_id
                )
                INSERT INTO public.worker_recovery_task_grants
                 (tenant_id,recovery_id,task_id,grant_version,authorization_id,purposes,status,
                  issued_by,issued_at,not_before,expires_at)
                SELECT principal.tenant_id,recovery_id,parent.id,1,gen_random_uuid(),
                  ARRAY['ANALYZE'],'ACTIVE',gen_random_uuid(),now(),now(),now()+interval '1 hour'
                FROM principal JOIN parent USING(tenant_id)"""
            )
        elif step == "head":
            assert version == ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
            assert await conn.fetchval("SELECT count(*) FROM public.worker_permit_commands") == 0
            assert (
                await conn.fetchval("""
                SELECT bool_and(a.legacy_without_command AND a.command_permit_id IS NULL
                  AND a.task_id=l.task_id)
                FROM public.worker_side_effect_attempts a JOIN public.worker_side_effects l
                ON (l.tenant_id,l.id)=(a.tenant_id,a.ledger_id)
            """)
                is True
            )
        else:
            raise ValueError("unknown history step")
        await _snapshots(conn, _HISTORY)
        if step != "seed18":
            await _snapshots(conn, _AUTH)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))

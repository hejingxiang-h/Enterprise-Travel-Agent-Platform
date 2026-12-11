"""子进程故障注入，完成事务写入后等待测试调用方强制终止。"""

import asyncio
import os
import sys
from uuid import UUID

import asyncpg


async def main() -> None:
    """只允许测试 runner 的回环 PostgreSQL 环境。"""
    login, tenant, task, ledger, observation, claim, version = sys.argv[1:]
    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=int(os.environ["PG_BASELINE_PORT"]),
        database="relay_test_baseline",
        user=login,
        password=os.environ["PG_BASELINE_PASSWORD"],
        timeout=5,
    )
    try:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id',$1,true)", tenant)
            result = await conn.fetchval(
                "SELECT recovery_observation_api.adopt($1,$2,$3,$4,$5,$6)",
                UUID(tenant),
                UUID(task),
                UUID(ledger),
                UUID(observation),
                int(claim),
                int(version),
            )
            assert result == int(version) + 1
            print("UNCOMMITTED", flush=True)
            await asyncio.sleep(20)
            raise RuntimeError("Parent did not terminate fault injection process")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())

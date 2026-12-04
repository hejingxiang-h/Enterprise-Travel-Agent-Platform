# Mock 数据迁移清单

| 来源 | 本阶段处理 |
| --- | --- |
| 新台账集成用例的供应商/连接器样例 | 已集中至 travel/side_effect.json |
| frontend/src/features/dashboard/DashboardPage.vue | 既有界面演示，待前端阶段将显示样例迁移到测试/开发装配 |
| backend/tests/integration/test_http.py、test_worker_idempotency_postgres.py | 后续按领域迁移可复用的请求样例，原断言保留 |
| Relay/Receipt 的数据库夹具、连接故障注入与并发屏障 | 测试机制，保留在真实 PostgreSQL 测试代码 |
| 台账登记和 Attempt 只读回归 | 台账请求复用 travel/side_effect.json，按独立 Schema 验证；Attempt 历史行和租约由隔离 PostgreSQL 测试夹具构造 |

# Mock 数据迁移清单

| 来源 | 本阶段处理 |
| --- | --- |
| 新台账集成用例的供应商/连接器样例 | 已集中至 travel/side_effect.json |
| frontend/src/features/dashboard/DashboardPage.vue | 既有界面演示，待前端阶段将显示样例迁移到测试/开发装配 |
| backend/tests/integration/test_http.py、test_worker_idempotency_postgres.py | 后续按领域迁移可复用的请求样例，原断言保留 |
| Relay/Receipt 的数据库夹具、连接故障注入与并发屏障 | 测试机制，保留在真实 PostgreSQL 测试代码 |
| 台账登记和 Attempt 只读回归 | 台账请求复用 travel/side_effect.json，按独立 Schema 验证；Attempt 历史行和租约由隔离 PostgreSQL 测试夹具构造 |

## B.2.2.2-4.2-PRE

新增 execution_authorization_vectors.json 及独立 schema（版本 1），包含正常向量与两个篡改向量。未迁移、删除或覆盖已有 fixture。真实执行审批、签名及数据库权限仍需隔离集成验收。

## B.2.2.2-4.2-A

增加 mock-travel 隔离请求的可执行 golden vector 和独立 Schema，保留 PRE 向量作为原设计静态参考。数据库夹具和随机 HMAC Key 只在测试建立。

## B.2.2.2-4.2-BC

新增 `travel/execution_proof_v1.json` 和同名 Schema。固定签名向量仅覆盖密码学契约，未经审批或登记，不作为数据库授权事实。

## B.2.2.2-4

新增 `travel/execution_authority_fixture.json` 和同名 Schema。预算、角色、报价、预订参数及政策用于隔离数据库和策略单测；不替换既有 quote 向量。生产代码只经受限入口读取已登记事实。

## Evidence + Recovery

| 夹具域 | 版本 | 用途 |
| --- | --- | --- |
| `evidence/query_inconclusive.json` | v1 | 无足够权威结果的观察 |
| `recovery/observation_retry.json` | v1 | 瞬时退避和缺证转人工 |
| `reconciliation/provider_scenarios.json` | v1 | HTTP 响应丢失及持久封存拒绝 |
| `manual_approval/late_confirmation.json` | v1 | 人工批准的原因代码 |

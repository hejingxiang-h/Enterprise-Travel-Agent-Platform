# PHASE 3.3-C.2 消费回执技术验收

## 本次实现

- Receipt ORM、受限 Repository 与应用事务服务。重复消息返回原回执，四个生命周期状态通过状态机和数据库 CAS 管理。
- 迁移 `20261203_12` 新建回执、专用登录租户映射和完成证据表。全局唯一事件 ID、租户复合外键、时间和状态 CHECK、RLS 与 FORCE RLS 构成数据库约束。
- `relay_api.apply_receipt` 在 Outbox 行锁内重新校验事件资格及任务绑定，登记或推进回执。`relay_api.read_receipt` 查询租户回执。`relay_api.require_receipt_tenant` 核对登录身份与事务租户。
- 新增 `worker_receipt_writer` 受限角色组。专用登录只有受限接口的执行权限。Locator 保持独立只读身份。
- 服务在事务提交或回滚后清理 ContextVar。结构化日志记录安全 ID、状态转换、错误码和耗时，Prometheus 文本指标不使用租户或事件标签。

[实现设计和 DDL 索引](../architecture/harness/WORKER_RECEIPT_DESIGN.md) · [锁顺序审计](PHASE3_3_C_2_LOCK_ORDER_AUDIT.md) · [数据库迁移](../../backend/migrations/versions/20261203_12_worker_receipts.py)

## 验收证据

复跑命令为 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -WorkerEntry -WorkerReceipt`。脚本使用独立 PostgreSQL 16.15、pgvector 0.8.6 与 Redis 8.4.0 测试容器，数据库名为 `relay_test_verify`。

| 检查 | 证据 |
| --- | --- |
| 全量回归与历史失败 | [Pytest 日志](PHASE3_3_C_2_EVIDENCE/pytest.log) |
| 两个和十个 Worker 竞争、旧状态拒绝及锁等待 | [Receipt 专项 PostgreSQL 日志](PHASE3_3_C_2_EVIDENCE/receipt-postgresql.log) |
| RLS、FORCE RLS、真实角色、跨租户读写拒绝、唯一/FK/CHECK、回滚及连接失败后的恢复 | [Receipt 专项 PostgreSQL 日志](PHASE3_3_C_2_EVIDENCE/receipt-postgresql.log) |
| 历史重复 ID 防护、完整迁移链及 11 与 12 往返 | [迁移日志](PHASE3_3_C_2_EVIDENCE/migration.log) |
| Ruff lint 和格式检查 | [Ruff 日志](PHASE3_3_C_2_EVIDENCE/ruff.log) |
| 隔离环境完整验证 | [最终运行日志](PHASE3_3_C_2_EVIDENCE/final-run.log) |

首轮日志保留 3 项失败。两项并发测试轮询了事务内缓存的 PostgreSQL 活动快照，导致锁等待观测超时。元数据测试仍使用上一阶段的 ORM 清单。修订后轮询刷新统计快照，另外用 `pg_blocking_pids` 确认真实阻塞，并同步更新元数据断言。

## 修改范围与 Git

新增回执模型、Repository、应用服务、版本 12 Migration、单元和 PostgreSQL 集成测试、设计、审计和本报告。更新 Worker 模块规范、Alembic Metadata 注册、迁移测试、角色初始化 SQL 和隔离验收脚本。根目录 `AGENTS.md` 的既有本地修改及历史阶段归档属于原有工作树。评审包保存 Git Status、范围内 Git Diff、测试日志和 SHA-256 清单。

## 3.3-C.3 交接及风险

正式队列目前保持关闭。后续 Runtime 需提供来自真实执行提交的完成证据及受控写入身份，并补齐 Task CAS、业务幂等、Worker 回收、PROCESSING 超时恢复和无回执补偿。现有完成路径使用隔离夹具的证据。当前仅保存每个事件的一条回执及各阶段时间，不提供单独的转换流水。生产部署需由管理员预置专用登录、最小角色成员关系和租户绑定，再执行迁移。回执记录成功只代表消费被登记。

技术评审包位于项目根目录 `PHASE3_3_C_2_REVIEW_PACKAGE.zip`，保留本阶段源代码、迁移、测试、证据和验收文档。本阶段等待人工验收，未提交或推送 Git。

## 验收结论

最终全量 Pytest 为 **133 passed**，其中 Receipt 单元测试 16 项。最终运行记录了 2 Worker 与 10 Worker 的真实 Outbox 锁等待，且每组均只有一笔首次登记和一次成功的状态 CAS。迁移从既有版本 11 升级到 12 的往返已在隔离库验证。Ruff lint、格式及 `git diff --check` 通过。

C.2 的 PostgreSQL 测试通过应用服务调用真实 Locator 和回执事务，连接故障测试验证连接失败后重新登记。隔离 Celery 消费回归仍验证 C.1 入口。正式队列接入与长运行 Worker 的恢复仍待后续验收。

## 最终技术验收补充

- 新增 [Migration 13](../../backend/migrations/versions/20261203_13_receipt_completion_evidence.py)，将回执完成证据绑定到同租户、同事件的证据记录，拒绝删除已被引用的证据。原有非完成状态支持空引用。Migration 12 与上次评审包逐字节一致。
- 分别验证受限函数和真实外键。新增集成测试用隔离数据库直接触发 FK，覆盖证据缺失、跨租户引用、合法引用、删除拒绝及空引用。另一个集成测试使用同租户同数据库登录装配两个 Worker 实例，验证 B 无法推进 A 已持有的回执，也无法经正常状态接口传入 A 的 worker_id。
- 执行实例 UUID 用于 CAS 匹配。数据库认证与租户边界使用专用登录及 RLS。直接调用受限函数的凭据持有人仍可提供已知实例 UUID，所以 Runtime 与凭据分发属于信任边界。租户角色和授权保持原样。
- Receipt 指标已能在各实例内渲染。测试验证 Worker A 和 B 的转换计数相互独立。实际采集延期到 C.3 的 Runtime 装配，计划复用现有 `EntryMetrics` 的实例快照写入和采集，无需新 Prometheus 服务。指标无租户或事件标签。

[最终补充运行日志](PHASE3_3_C_2_EVIDENCE/final-supplement.log) · [设计与权限边界](../architecture/harness/WORKER_RECEIPT_DESIGN.md) · [锁顺序复查](PHASE3_3_C_2_LOCK_ORDER_AUDIT.md)

最终复验为 **135 passed**，按测试标识核对，原有 133 项全部保留。Receipt PostgreSQL 专项 **8 passed**，包括 2 Worker、10 Worker 的锁等待证据和真实 RLS。隔离环境执行迁移 13 升级、降级至 12、重新升级至 13。Ruff lint、格式和 `git diff --check` 均通过。原阶段复验结果与失败记录保留在日志中。复验完成后仍待人工验收。

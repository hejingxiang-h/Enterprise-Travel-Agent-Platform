# PHASE 3.3-A Transactional Outbox 验收

## 设计、实现与验证状态

- **DESIGNED**：按 Harness V1.2 保持任务状态与派发状态独立，Task、创建事件、命令回执和第一次派发意图同事务持久化。
- **IMPLEMENTED**：Outbox ORM、写入仓储、Task Manager 接入及 PostgreSQL 迁移已落地。Runtime 只登记 PENDING。Relay 派发、跨租户扫描、领取状态转换、业务 Worker、Lease、Fencing 与自动恢复尚未实现。
- **TESTED / VERIFIED**：在独立 Compose PostgreSQL 数据库上执行全量回归和故障注入，并完成既有本地数据库升级。生产派发仍待实现与验收。

## 实际文件

| 类型 | 文件 | 职责 |
| --- | --- | --- |
| 新增 | `backend/app/harness/outbox.py` | Outbox ORM、状态、数据库形状约束和只登记首次意图的仓储 |
| 新增 | `backend/migrations/versions/20261203_03_transactional_outbox.py` | 表、外键、唯一约束、索引、RLS、最小权限及空表降级 |
| 修改 | `backend/app/harness/task_manager.py`、`backend/migrations/env.py` | 接入同事务写入，登记 Alembic Metadata |
| 修改 | `backend/tests/integration/test_task_kernel_postgres.py`、`backend/tests/unit/test_migrations.py` | 新增四个真实数据库测试实例与迁移断言，保留历史测试 |
| 修改 | `deploy/compose/verify_task_kernel.ps1` | 扩展可复现的隔离库迁移循环、现有测试及目录证据 |
| 修改 | `docs/architecture/harness/EXECUTION_LIFECYCLE.md`、`HARNESS_ER_DIAGRAM.md`、`docs/database/DATA_DICTIONARY.md` | 同步实施边界与物理字段 |
| 新增 | 本报告及 `docs/reviews/PHASE3_3_A_EVIDENCE/` | 实际执行日志、数据库目录和既有数据库升级证据 |

## 数据库、写入边界与消息契约

`outbox_events` 使用 `(tenant_id,id)` 复合 PK、到租户及任务的 FK、`UNIQUE(tenant_id,event_key)`。聚合类型为 TASK 时，聚合 ID 必须等于同租户 task_id。初始事件键由数据库检查为 `task.created:<task-id>`，不同事件 ID 仍无法绕过第一份意图的唯一性。记录保存事件版本、载荷、状态、发布时间、尝试次数、错误码、领取者、截止和令牌。创建和最早可用时间由 PostgreSQL 生成，待发、领取到期和发布查询各有租户前置部分索引，任务关联有独立索引。

创建流程复用 Task Manager 的 `tenant_transaction`。可信主体校验后，Command Handler 串行化同命令并比较摘要。首次请求写 PENDING Task、CREATED 事件和原始回执，再通过同一个 AsyncSession INSERT Outbox，最后由外层事务提交。相同命令返回原快照，同键异参返回 409。事件表命令唯一约束与 Outbox 事件键唯一约束共同保护并发。无网络发布动作发生在这一事务中，避免事务回滚后留下已发消息。

Payload 由数据库约束限制为 `event_id`、`event_type`、`aggregate_type`、`aggregate_id` 和 `schema_version` 五个字段，值与数据行一致。它既不携带敏感内容，也不授予身份。未来 Worker 按可信派发记录数据库回读任务和权限，不能据消息使用租户、主体、权限、预算、状态或审批信息。

`app_migrator` 为所有者，`app_runtime` 无超级用户和 BYPASSRLS。ENABLE 与 FORCE RLS 实际启用，可信事务上下文控制读取与插入，缺上下文默认拒绝。运行角色只能 SELECT 和插入九个业务列，不能写入领取状态、伪造数据库时间、更新或删除。未来跨租户扫描须采用专用最小权限身份及受控查询入口。

## Outbox 派发状态契约

| 状态 | 允许后续行为 | 完成阶段 |
| --- | --- | --- |
| PENDING | 到期后可被 Relay 原子领取并进入 PUBLISHING。失败可按 DB 时间计算带抖动的有界退避后回到 PENDING | 3.3-A 可写初始状态。调度留到 3.3-B |
| PUBLISHING | 必须有领取者、到期和令牌。领取未过期时其他 Relay 不得领取。超时后重新认领并更新令牌；旧令牌不得更新结果 | 3.3-A 约束字段形状。领取以事务行锁、SKIP LOCKED 及令牌 CAS 实现于 3.3-B |
| PUBLISHED | Broker 确认后以当前令牌提交发布时间并清除领取字段。普通扫描跳过它，已发布未处理由后续受控对账补偿 | 3.3-B 及后续验收 |
| FAILED | 永久错误或重试耗尽，保留结构化错误码并升级人工。授权重排前应核验下游是否已处理，沿用同一事件 ID | 3.3-B 及后续验收 |

数据库已约束状态与时间、领取字段的一致性，3.3-A 不暴露状态更新入口。发送、Broker 确认和数据库标记不构成原子操作；崩溃后允许消息重复，消费者去重仍是后续验收要求。

## 实测与复跑

2026-12-03 12:52（UTC+8），Compose PostgreSQL 16.15、Linux/Python 3.13.12。运行 `deploy/compose/verify_task_kernel.ps1 -EvidenceDirectory <目录>`。脚本使用隔离测试库和真实 app_runtime，运行 Alembic、Pytest、Ruff 与数据库系统目录核验。

| 实测项 | 实际结果 |
| --- | --- |
| 全量 Pytest | 67 通过、0 失败、0 跳过。含原 3.2 的 63 项 |
| 并发、重复命令、异参及数据库去重 | 并发与重放保留同一回执，Task、Event、Outbox 各 1 行。异参拒绝，独立重复插入触发 SQLSTATE 23505 |
| Task 或 Outbox 写入失败 | PostgreSQL BEFORE INSERT 注入错误。失败后 Task、Event、Outbox 均为 0 行，同命令重试后各 1 行 |
| Outbox 插入后提交失败 | 延迟约束触发器在 commit 时失败。事务内已写的 Task、Event、Outbox 全部回滚，原命令可重新执行 |
| RLS 与最小权限 | 其他租户及无上下文不可读，越权插入和运行角色更新被 42501 拒绝。真实目录证实 RLS/FORCE 及字段权限 |
| Alembic | 空测试库分别降至 `20261203_02`、`20261202_01` 再升级，`alembic check` 无差异。含派发意图时拒绝降级。既有 `travel` 库从 `20261203_02` 升级至 `20261203_03`，升级前任务数为 0 |
| Ruff 与 Git | `ruff check .`、`ruff format --check .`、`git diff --check` 通过 |

全量回归无未通过项。实施中的 Ruff 长行问题已修正。 [Pytest、Ruff、迁移日志](PHASE3_3_A_EVIDENCE/integration.log) · [PostgreSQL 目录验证](PHASE3_3_A_EVIDENCE/postgresql.log) · [既有应用库升级](PHASE3_3_A_EVIDENCE/existing-database.log)

## 风险、3.3-B 建议与 Git

3.3-B 优先设计系统服务身份、窄权限扫描和领取代次。逐项测试重复领取、领取超时、Broker 确认后崩溃、旧令牌写回和有界退避。任务消费前仍需读取可信数据库上下文。现阶段不为历史任务自动补发，生产身份提供方仍是正式集成阻断项。

`main` 与 `origin/main` 同步，基线 `34fd2e9`。既有 `AGENTS.md` 编辑与 3.2 验收包保留。阶段变更留在工作区，未提交 Git，等待人工验收，未进入 3.3-B。

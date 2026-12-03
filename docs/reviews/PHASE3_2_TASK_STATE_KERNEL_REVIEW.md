# PHASE 3.2 任务状态内核技术验收

## 范围与状态

- **DESIGNED**：沿用 3.1 V1.2 的 Task 状态图、可信身份、复合键、命令作用域和事务边界。恢复命令只保存意图；暂停等待 Runtime 安全点。不存在 Worker 派发、Outbox Relay、Saver 或业务外发。
- **IMPLEMENTED**：实现任务创建、读取、分页、暂停/恢复意图、取消和内部事件查询。API 以受信认证适配器注入的主体为准，默认拒绝。项目未有正式身份供应端，本阶段通过验收夹具注入已认证主体，不接收客户端身份 Header。
- **TESTED / VERIFIED**：真实执行的证据见本文测试结果和验收包。未接入真实身份提供方，不做生产级验证结论。

## 文件、调用关系与权限

| 类型 | 文件 | 职责 |
| --- | --- | --- |
| 新增 | `backend/app/harness/task_manager.py` | 事务、授权、任务用例和 CAS 冲突处理 |
| 新增 | `backend/app/harness/state_machine.py` | 原状态/命令/前置条件判定，生成合法转换或同状态意图事件 |
| 新增 | `backend/app/harness/command_handler.py` | 请求规范化、租户命令作用域及原始回执 |
| 新增 | `backend/app/harness/repository.py` | 主体限定查询、条件 UPDATE/RETURNING 及事务级命令锁 |
| 新增 | `backend/app/harness/event_manager.py` | 同事务追加事件并保存回执。版本递增分配任务内序号 |
| 新增 | `backend/app/harness/contracts.py`、`models.py` | Pydantic 命令与响应、可信主体；SQLAlchemy ORM 关系 |
| 新增 | `backend/app/api/tasks.py` | 六个 HTTP 接口、统一响应与 Request ID。认证适配器边界预留，未接入 Trace |
| 新增 | `backend/migrations/versions/20261203_02_task_kernel.py` | PostgreSQL 内核迁移、RLS、权限与空表降级保护 |
| 修改 | `backend/app/api/router.py`、`backend/app/core/errors.py`、`backend/migrations/env.py` | 注册 Router，允许 CAS 冲突返回授权状态版本，登记 Metadata |
| 修改 | `backend/app/infrastructure/database/session.py` | 丢弃断线时进入非法协议状态的 asyncpg 连接，返回统一数据库连接错误 |
| 新增 | `backend/tests/integration/test_task_kernel_postgres.py`、`backend/tests/unit/test_task_state_machine.py` | PostgreSQL 与 API 真实集成、状态约束 |
| 修改 | `backend/tests/unit/test_migrations.py` | 保留向量及原迁移验证，新增迁移头、Metadata、RLS 及命令约束断言 |
| 新增 | `deploy/compose/verify_task_kernel.ps1` | 隔离验收库、依赖镜像、迁移循环、测试和系统目录证据，最后清理测试库 |
| 复用 | Session 工厂、`tenant_transaction`、Lifespan、统一异常与响应 | 独立请求 Session，事务级 GUC，连接池资源清理 |

Router 只验证数据契约并传给 Task Manager。Manager 从可信主体设置租户上下文，检查权限、账号/租户有效性及任务归属。Command Handler 先用事务级锁串行化相同命令，再读取原始回执。命令约束提供数据库最终防线。已授权任务通过状态机后，由 Repository 固定租户、主体、任务和期望版本执行 UPDATE/RETURNING。CAS 未命中时只对有权读取任务的主体返回最新版本和状态。Event Manager 以任务版本为序号写同一事务回执。事件原文包含最小快照，原因进入命令摘要，不保存用户自由文本或完整输入。

## 数据库与 API

新增任务内核所需六表 `tenants`、`users`、`agents`、`agent_sessions`、`agent_tasks`、`agent_task_events`。租户根为单列 UUID，其余为 `(tenant_id,id)` 复合主键。引用主体、Agent、会话、前序任务和事件归属均带租户键。表启用 RLS/FORCE RLS。运行角色不是表所有者，目录只读，任务允许读/写、事件只允许读/追加，无 DELETE 权限。空内核可降级，已有记录时拒绝降级，避免丢数据。保留策略沿用 3.1 设计：任务终态后按租户配置归档，待恢复、对账或审计的记录继续保留。本阶段没有自动删除作业。

| HTTP | 路径 | 结果 |
| --- | --- | --- |
| POST | `/api/v1/tasks` | 201，初始 PENDING 与原始命令回执 |
| GET | `/api/v1/tasks/{task_id}` | 200，授权快照。跨租户及不可见任务 404 |
| GET | `/api/v1/tasks` | 200，按不可变 UUID 排序的游标分页及状态过滤 |
| POST | `/api/v1/tasks/{task_id}/pause` | 200，RUNNING 状态下记录暂停意图 |
| POST | `/api/v1/tasks/{task_id}/resume` | 200，PAUSED 状态下记录恢复意图，状态保持 PAUSED |
| POST | `/api/v1/tasks/{task_id}/cancel` | 200，未开始任务进入 CANCELLED，执行或等待态进入 CANCELLING |

错误包括无可信主体 401、无权限 403、非法输入 422、命令键冲突和 CAS 冲突 409。事件历史由 Task Manager 提供内部查询，保留六个公开接口的约定。

## 测试、风险与 Git

按照 `deploy/compose/verify_task_kernel.ps1 -EvidenceDirectory <目录>` 复跑。该脚本使用现有 Compose PostgreSQL，在同实例创建并清理独立数据库。DBA 预置 pgvector，升级、降级和再升级由迁移角色执行。完整日志、请求响应样例、数据库目录输出以及失败尝试由验收包提供。

| 项目 | 环境与命令 | 实测结果 |
| --- | --- | --- |
| 3.2-A 既有应用数据库升级 | Compose PostgreSQL 16.15，迁移容器执行 `alembic upgrade head` 和 `alembic current` | `travel` 从 `20261202_01` 到 `20261203_02`。任务及事件表的 RLS/FORCE 均为 true，所有者 app_migrator |
| 3.2-A 空应用库及降级 | 隔离库，执行 `alembic upgrade head`、`alembic downgrade 20261202_01`、再次升级、`alembic check` | 空应用库迁移循环通过，无 Metadata 差异。向已写入测试数据的库发出 downgrade 时被保护拒绝，版本仍为 `20261203_02` |
| 3.2-B/C 全量 Pytest | 2026-12-03 09:26（UTC+8），Linux 容器 Python 3.13.12、真实 PostgreSQL 16.15，`python -m pytest -ra -s` | 61 通过、0 失败、0 跳过 |
| 真实 CAS 与命令去重 | 并发协程使用两条独立数据库连接，两方均读取版本 1 | 只一方成功，另一方收到 40901 及版本 2。重复创建返回同一回执，末态事件序号只有 1、2。直接重复插入命令触发 SQLSTATE 23505 |
| 真实 RLS 与复合引用 | app_runtime，真实 SELECT/INSERT/UPDATE/DELETE、跨租户访问、复用 GUC、连接终止 | 缺少租户上下文时不可读，跨租户写及未授予 DELETE 返回 42501，跨租户 FK 返回 23503。相同 task UUID 在不同租户独立可见。断连归一化，池可重新连接 |
| 实际 API 与回滚 | HTTPX ASGITransport 运行真实 FastAPI 应用，数据库为 PostgreSQL | 创建、查询、分页和取消通过。伪造身份、非法暂停、同键异参及跨租户访问被拒绝。暂停/恢复意图在服务层实测。事件追加后注入 SQL 错误时，状态和事件同事务回滚，同一请求可重试 |
| 代码质量 | 同容器 `ruff check .`、`ruff format --check .`、工作区 `git diff --check` | 通过。前端无变化，TypeScript 检查不适用 |

失败尝试保留在包中。第一次是未将执行目录加入 Pytest 导入路径，第二次是 Task Manager 方法名遮蔽内置类型注解。第三次暴露断连竞态导致 asyncpg 协议错误，修复为丢弃异常连接。第四次业务测试全通过，但 Windows 管道尾部 CR 导致 Ruff 格式命令的路径解析失败。修复后重新运行完整流程，最终无失败。

风险包括生产身份来源尚待接入、租户 RLS 不防御共享运行角色完全失陷、暂停和恢复只有持久意图、预算和执行 fence 未落地。测试中的状态布置仅用于制造运行态和已暂停态，不开放生产状态写入接口。

工作分支 `main`，既有 `AGENTS.md` 本地编辑保留。本阶段不创建 Git 提交，等待人工技术验收，不进入 3.3。

## 补充技术验收与后续边界

### 生产身份接入

可信身份适配器接收认证上下文，验证凭据有效性和撤销状态，将已认证主体映射为有效账号，校验所选租户的成员关系及任务权限。适配器只在验证成功后经服务端请求状态提供 `TaskPrincipal(tenant_id, actor_id, scopes)`。任务层继续验证账号、租户、操作权限和任务所有者。客户端字段、Header 或未验证的声明都不能构造 TaskPrincipal。未接入适配器或无法验证主体时，六个任务 API 默认返回 401。测试依赖覆盖只在隔离的测试应用内使用。

正式接入是生产集成阻断项。依赖全项目路线图的身份和权限工作，在 Harness 3.8 的集成验收前接通并验证真实凭据、成员关系与撤销，无需在本次补充验收中引入身份供应商。

### 输入引用

`input_ref` 是不可信资源引用。3.2 格式校验后持久化引用，未解析或读取资源。3.4 Runtime 在读取前必须通过受控解析器，以可信 `tenant_id`、`actor_id` 重新验证资源归属及读取权限。恢复和回放也需重新授权。跨租户或无权限引用、引用变更及撤权后拒绝读取作为 3.4 的待实现负向安全测试。该场景需要真实资源解析器，不能用格式校验通过代替授权验证。

### 事件和命令审计

当前 `event_sequence` 使用成功提交后的 `task.version`，创建事件从 1 开始。3.3 延续该规则：所有追加到任务事件流的系统事件和无状态变更事件，统一通过带租户、任务和预期版本的 CAS 增加任务版本，在同一事务内按新版本追加事件。CAS 冲突后读取最新状态并重新判定。Relay 的投递尝试和遥测单独记录，可以不增加任务版本。当前不另设序号。若 3.8 压测证明需解耦审计流和任务版本，在该阶段提出单独评审后再实施。

当前 `reason` 只参与命令摘要。建议 3.3 为需要审计的状态或系统决定增加受控枚举 `reason_code`，便于查询和区分重试、暂停、撤销原因。只有枚举不足以解释决定时才保存由服务端生成、经脱敏且限长的 `reason_summary`。自由文本不得原样存入事件。Trace ID 归入 3.8 可观测性待办。

### 分页与 Outbox 后续要求

当前查询会应用租户、操作者与权限过滤，UUID 游标只定位排序位置。生产集成验收前应采用绑定租户、操作者及规范化查询过滤条件的服务端游标，并对跨作用域重放作负向测试。3.3 需把 Task 创建、创建事件和首发 Outbox 意图写在同一个事务。扫描 PENDING 可辅助查缺和恢复，不能替代事务 Outbox、投递确认、重扫与消费者的幂等处理。

### 补充自检范围

只在 `backend/tests/integration/test_task_kernel_postgres.py` 增加用例。HTTP 用例使用项目的 FastAPI 应用及 ASGITransport，运行中和已暂停状态由隔离数据库的测试夹具模拟。RLS 用例在 app_runtime 会话中直接用任务 ID 查表，不带租户过滤。原有跨租户 INSERT、UPDATE、FK、API、命令幂等和 CAS 测试保留。

工作区既有 `AGENTS.md` 修改不属于本次补充修订，保持原样。源码变更范围仅为测试文件，报告、验收目录和 ZIP 同步更新。3.3 尚未开始。

| 补充测试 | 实际结果 |
| --- | --- |
| FastAPI HTTP 成功路径 | pause 返回 200、PAUSE_REQUESTED。模拟安全点后 resume 返回 200、RESUME_REQUESTED，重新查询仍为 PAUSED。另一执行中任务 cancel 返回 200、CANCEL_REQUESTED，重新查询为 CANCELLING |
| PostgreSQL RLS SELECT | app_runtime 使用相同 task_id 和 SQL。企业 A 的可信事务读到任务，企业 B 的可信事务返回 0 行。SQL 不使用 Repository 或租户过滤 |
| 全量回归 | 2026-12-03 09:42（UTC+8），Python 3.13.12 与 PostgreSQL 16.15，`python -m pytest -ra -s` 得到 63 通过、0 失败、0 跳过。原 CAS、命令去重、多租户和失败回滚测试均通过 |
| Ruff 与迁移回归 | `ruff check .`、`ruff format --check .` 通过。隔离库升级、空库降级、再升级及有数据降级保护均通过，迁移文件未修改 |

全量执行记录为验收包中的 `test_results/supplement-integration.log`，原始全量日志及四次历史失败记录仍随包提供。

# PHASE 3.3-C.1 Worker 消费入口验收

## 最终补充

隔离探针启动时先核对可信测试 IP 和端口白名单，再读取 Redis `INFO server` 验证独立配置的 `run_id`。缺少隔离身份、地址不允许、Redis 身份不符或探测失败均拒绝启动。测试从专用 Docker 容器控制面获取期望身份，避免使用待验证的 URL 自行建立信任。原生产 Celery 配置、队列和数据库迁移未改变。

新增 `backend/app/workers/entry_broker.py`、`backend/app/workers/AGENTS.md` 和 Broker 门禁单元测试。更新隔离入口、真实 Redis/Celery 集成测试与验收脚本。Worker 规范已与根及 backend 的最小权限、RLS、受控事务及 Harness 阶段边界核对，未发现冲突。

C.1 的 ContextVar 在 `validate_delivery` 返回前清理。C.2 必须从可信 `LocatedEvent` 重新建立受控执行作用域，在同一租户事务内创建 Receipt、复核资格、提交或回滚，并在退出时清理。数据库角色、RLS 和事务继续承担授权，`AuthenticatedTenant` 不能由外部调用方构造后当作权限凭证。详见 [交接契约](../architecture/harness/WORKER_RUNTIME_DESIGN.md#33-c2-tenantcontext-交接)。

## 交付范围

已实现隔离 Worker 的消息校验、Locator 身份验证、受信租户绑定、短生命周期上下文及指标。设计及契约说明见 [Worker Runtime 设计](../architecture/harness/WORKER_RUNTIME_DESIGN.md)。

| 边界 | 实现 |
| --- | --- |
| 消息 | 复用 3.3-B EventMessage 五字段模型。只允许 JSON、固定隔离路由和既有 event_id。Celery ID 与 event_id 完全一致 |
| 数据库 | `worker_dispatch_service` 建立只读事务，核对 session_user、current_user、特权及成员关系后才调用 `dispatch_api.resolve_outbox(uuid)` |
| 定位 | 使用全局事件唯一键，核对 Locator 最小字段、资格、业务任务 ID、类型、版本和本实例受信租户绑定。其他租户不进入本实例的上下文 |
| 生命周期 | ContextVar 在 finally 中使用 token 清理。Solo 入口每条消息独立事件循环，NullPool 不跨任务复用连接 |
| 拒绝 | 输入错误、权限错误、短期数据库故障和配置未就绪分开。默认业务执行入口拒绝，隔离验证只记录 validated_only |
| 可观测 | 安全事件 ID、服务器生成 trace_id、工作进程实例、分类和时延。指标为原子写入的 Prometheus 文本快照，没有租户和事件标签 |

仅注册 `harness.relay_test` 并监听 `travel.harness.relay_test`。隔离开关和 `relay_test_` 数据库前缀为启动门槛。隔离队列的传输确认只用于验收，本入口没有将消息标记为业务任务 COMPLETED。正式队列、3.3-B 的 Celery ACK 与 Publisher 保持原状态。

## 验收证据

验收使用真实 PostgreSQL 16.15、pgvector 0.8.6、Redis 8.4.0 和 Celery 5.6.3。现有项目 PostgreSQL 容器只读查询到 Migration `20261203_03`，没有升级。复用 `20261203_11` 的一次性验收库验证全部 3.3-B 迁移、角色及权限，未新增 Migration 或权限。基线 `main` 为 `8bf14ea`。

- [全量 Pytest](PHASE3_3_C_1_EVIDENCE/pytest.log) 与 [Ruff](PHASE3_3_C_1_EVIDENCE/ruff.log)。
- [Worker PostgreSQL 专项](PHASE3_3_C_1_EVIDENCE/worker-postgresql.log) 与 [真实数据库角色目录](PHASE3_3_C_1_EVIDENCE/postgresql.log)。
- [Worker Celery/Redis 专项](PHASE3_3_C_1_EVIDENCE/worker-celery.log) 与 [3.3-B Redis 回归](PHASE3_3_C_1_EVIDENCE/redis.log)。
- [迁移验证](PHASE3_3_C_1_EVIDENCE/migration.log) 保留历史重复事件 ID 阻断的预期错误及实际升降级输出。

复现命令为 `tests/verify-phase3-3-b.ps1 -WorkerEntry`。脚本在独立容器运行原 3.3-B 验收并将本轮证据放入独立目录。

| 检查 | 实测结论 |
| --- | --- |
| 全量 Pytest | **111 passed**。保留原有 104 项，新增 6 项 Broker 配置单测和 1 项真实 Redis 实例门禁用例 |
| PostgreSQL Worker 专项 | **1 passed**。真实专用身份、普通 Runtime/Relay/操作员拒绝、表级直接写入拒绝、最小投影、无记录与跨租户拒绝通过 |
| Redis/Celery Worker 专项 | **2 passed**。容器控制面提供的真实实例 ID 允许启动，缺失或不匹配时拒绝。Relay Publisher 两次发送同一事件 ID，隔离消费仅完成入口验证。伪造字段、ID、外租户和未注册任务拒绝；定位不可用也未产生业务变化 |
| Broker 配置单测 | **6 passed**。匹配端点和实例通过，生产域名、空名单、缺失身份和 URL 参数覆盖在连接前拒绝，实例不符拒绝启动 |
| 指标和日志安全 | 实测导出计数及定位时间；结构化日志关联事件。伪造任务 ID 和未注册任务正文不出现在进程日志 |
| 3.3-B Redis 专项回归 | **3 passed**。原发布配置及不确定结果分类保持有效 |
| Ruff 与迁移 | lint、格式检查通过。一次性库复验 03 → 11 → 03 → 11，真实角色和 FORCE RLS 检查通过 |

## 变更文件

- 入口与启动位于 `backend/app/workers/consumer.py` 和 `entry_probe.py`，Broker 门禁位于 `entry_broker.py`。
- 契约、Locator、ContextVar 和错误见 `event_envelope.py`、`entry_identity.py`、`entry_context.py`、`entry_errors.py`。
- 测试位于 `backend/tests/unit/test_worker_entry.py`、`backend/tests/unit/test_worker_entry_broker.py` 和 `backend/tests/integration/test_worker_entry_postgres.py`。原 B 阶段脚本通过独立的 Worker 验收开关执行本阶段验证。
- 文档新增本报告及架构设计。Git 快照、变更清单和关键 diff 随评审 ZIP。

## 风险、未通过项和 3.3-C.2 交接

Locator 本身是基础设施的全局查找能力。隔离 Worker 通过部署侧绑定的单租户限制消费上下文。生产多租户路由与身份绑定方式及 Receipt 写入权限需在后续阶段明确。ContextVar 在当前任务中重置，后续阶段不得让携带此上下文的子任务逃逸其受控生命周期。当前指标文件适用于 solo 隔离进程，多进程采集留待生产部署设计。

下一阶段需要以可信定位对象建立 Receipt，使用受控的租户事务和既定锁顺序重新核对事件和接收资格。当前未实现 Receipt、业务幂等、Task CAS、补偿或自动重试闭环。

未提交、未推送 Git。保留既有 AGENTS.md 编辑和旧阶段本地归档。正式业务队列继续关闭。

评审 ZIP 为 `PHASE3_3_C_1_REVIEW_PACKAGE.zip`。随包包含实际源码、测试、前置迁移及角色 SQL、证据、Git 状态和 SHA-256 清单。

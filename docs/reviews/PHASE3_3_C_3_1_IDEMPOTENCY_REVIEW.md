# PHASE 3.3-C.3.1 幂等键注册中心验收

## 实施内容

- 使用可信业务操作 UUID、租户、操作类型及作用域确定性重建版本化幂等键。任务 ID、事件 ID、回执 ID 与幂等键承担独立职责。数据库仅持久化摘要。
- 请求指纹使用类型明确的 Canonical JSON 和 HMAC-SHA256。保留密钥版本与算法版本，重试优先使用已有登记的版本。轮换后保留旧密钥以支持验证。
- Migration 14 新建注册记录、登录租户绑定及受限数据库函数。唯一键为 `(tenant_id, operation_type, operation_scope, key_digest)`。租户、Task 与 Outbox 外键保留真实归属，RLS 与 FORCE RLS 同时生效。
- Registry 服务统一事务、检测参数冲突、区分过期退休与临时故障，并记录低基数指标和脱敏日志。重复请求返回原登记。过期和退休后拒绝使用旧键，不释放去重占位。
- 完全独立于 Receipt 状态推进及副作用执行。没有修改已验收的迁移 12、13。

[架构设计](../architecture/harness/IDEMPOTENCY_KEY_REGISTRY_DESIGN.md) · [锁顺序审计](PHASE3_3_C_3_1_LOCK_ORDER_AUDIT.md) · [Migration 14](../../backend/migrations/versions/20261203_14_worker_idempotency_keys.py)

## 证据与复现

执行 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -WorkerEntry -WorkerReceipt -IdempotencyRegistry`。使用 PostgreSQL 16.15、pgvector 0.8.6 和 Redis 8.4.0 隔离容器。

| 验证场景 | 证据 |
| --- | --- |
| 全量回归与 Docker 隔离启动 | [最终运行日志](PHASE3_3_C_3_1_EVIDENCE/final-run.log) |
| 2、10、100 并发、指纹冲突、RLS、实际角色、唯一约束、会话终止与重连 | [PostgreSQL 专项](PHASE3_3_C_3_1_EVIDENCE/idempotency-postgresql.log) |
| 完整迁移链与 13、14 往返 | [迁移日志](PHASE3_3_C_3_1_EVIDENCE/migration.log) |
| Lint 与格式 | [Ruff 日志](PHASE3_3_C_3_1_EVIDENCE/ruff.log) |

首次验证的角色初始化 SQL 有一处逗号位置错误，修正后重新运行。保留首次失败日志。历史 Outbox 重复 ID 防护测试中的预期拒绝仍保留。
[首次初始化失败](PHASE3_3_C_3_1_EVIDENCE/initial-bootstrap-failure.log)

## Git 与交接

主分支保持原提交点。注册中心相关代码、ORM、迁移、测试、独立角色 SQL、Worker 开发规范及验收脚本在工作树待验收。根 AGENTS.md 的原有本地修改和旧归档保持原状。完整变更文件清单、Git 状态和范围内 Diff 已收入评审包。

C.3.2 需要令业务动作持久分配并复用操作 UUID，建立可信参数契约及密钥装配，再结合 Registry 的结果设计副作用记录。本阶段仅允许登记，不证明外部操作执行成功。现有长周期登记与关联 Task、Outbox 的外键约束会阻止删除对应历史父行，归档设计必须先处理该依赖。正式业务队列保持关闭，采集端点尚未装配。未提交或推送 Git。

## 最终验收结果

全量 Pytest **151 passed**。按测试标识核对，原有 135 项全部保留，新增 16 项。2、10、100 个并发请求均只登记一条数据库记录，分别产生 1、9、99 个重复结果。真实 SQL 验证唯一冲突 SQLSTATE 23505、FORCE RLS、角色拒绝、跨租户同摘要不冲突，以及终止 PostgreSQL 会话后的事务回滚与重新登记。迁移 13 → 14 → 13 → 14 已跑通，另有测试验证带有真实 C.2 回执行的 13 → 14 升级保留回执与 Outbox 绑定。Ruff lint、格式、Git diff 检查通过。

默认登记有效期采用 90 天。范围内拒绝过期和退休键，保留记录以阻断旧请求重放。受信 Runtime 需要持久化操作 UUID 并从受控配置装配指纹密钥，接入前须保留验证活跃登记所需的历史密钥。等待人工验收。

## 二次整改复验

真实源码已补齐两处遗漏。Migration 14 的 lookup 函数、授权签名与 Repository 调用均增加 `p_task`。查询及退休匹配 `owner_task_id`，错误 Task 返回空结果。登记冲突读取同样核对 Task。测试创建同租户两个真实 Task，验证 A 可读取并退休，B 无权查询或退休，A 原记录不被改变。

降级前锁定注册表，在同一事务内建立仅供当前迁移角色判空的策略。非空时报 SQLSTATE 55000，Migration 保留 14，记录、唯一约束、RLS、函数及 ACL 均保持。空表时执行 14 → 13 → 14，验证对象及权限恢复。历史 Migration 12、13 保持原样。已应用旧稿 14 的数据库需要另行升级 `lookup_key` 签名及函数实现，替换迁移文件不会自动执行新定义。

[二次整改完整日志](PHASE3_3_C_3_1_EVIDENCE/second-correction.log) · [PostgreSQL 专项](PHASE3_3_C_3_1_EVIDENCE/idempotency-postgresql.log)

首轮二次整改回归的空表往返用例在未重新配置租户映射时尝试写入，收到预期的权限拒绝，但测试当时错误期待直接成功。修订后的测试明确验证升级恢复结构和 ACL、未绑定时默认拒绝、以及管理员重配绑定后能够写入。
[首轮复验失败记录](PHASE3_3_C_3_1_EVIDENCE/second-correction-initial.log)

最终全量 Pytest **153 passed**，按测试标识核对保留原 151 项并新增 2 项。真实 PostgreSQL 专项 **9 passed**，验证两个整改项及 2、10、100 并发与跨租户场景。Ruff lint、格式和 Git diff 检查通过。更新后的评审包保留本轮及此前的实际失败与通过日志。当前工作树待人工验收。

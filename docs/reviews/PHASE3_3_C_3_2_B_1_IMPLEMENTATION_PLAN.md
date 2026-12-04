# PHASE 3.3-C.3.2-B.1 ORM 与 Migration 15 实施计划

基线为主分支已验收第四轮设计和 Migration 14。保留工作区既有 AGENTS.md 和旧阶段材料。范围为持久化、约束及权限底座，后续阶段才提供状态入口和 Gateway 执行器。

| 实施顺序 | ORM 映射 |
| --- | --- |
| 1 | WorkerOperationIntent 映射 worker_operation_intents。租户、Task、源事件、操作 ID、Registry 绑定与前驱均为 UUID。槽位、类型、作用域、参数及授权引用用 text。不可变摘要用 bytea，算法和密钥版本用 smallint，修订及参数快照版本用 bigint。created_at 为 timestamptz |
| 2 | WorkerSideEffect 映射 worker_side_effects。归属 UUID、版本和代次 bigint、契约和外部引用 text。业务状态为受 CHECK 约束的 text，时间用 timestamptz |
| 3 | WorkerSideEffectAttempt 和 WorkerSideEffectEvent 分别映射执行代次与追加审计。Permit、实例和 Trace 等定位用 UUID，fence 与序号用 bigint，角色、结果及证据引用用 text，时间用 timestamptz |
| 4 | WorkerGatewayPrincipal 和 WorkerGatewayLease 映射同租户独立实例及租约。login_name 用 PostgreSQL name，身份 UUID，凭据版本和 fence bigint，时间 timestamptz |
| 5 | 注册 Alembic Metadata，添加独立 revision 20261203_15，依赖 20261203_14 |

DDL 先验证 Migration 14 具备已验收的查找签名及 Task 归属检查，再依 Outbox → Receipt → Registry 锁定父表。在同一事务临时给迁移所有者预检读策略，扫描 Receipt 和 Registry 的 Task/Event 归属，历史空 Registry 事件保留。若发现错误则只报分类计数并整体回滚。无误后撤销临时策略，添加三组具名完整 UNIQUE，补充 Receipt 与 Registry 的同 Task FK。随后按 Intent、Ledger、Principal、Lease、Attempt、Event 顺序建表，建立约束、索引、RLS 和 FORCE RLS。降级须验证六张新表均为空，采用同事务临时可见性，先删子表再撤掉父表增量外键与唯一约束。

角色初始化 SQL 仅新增主体配置管理组和 Gateway 执行资格组，均 NOLOGIN 和 NOBYPASSRLS。迁移所有者只承载 DDL。普通运行角色与 PUBLIC 没有六张新表的直接权限。主体配置组只可读取、插入及更新撤销字段，不能改已绑定租户和实例。业务函数所有者、受限业务函数及授权留待后续，因此本轮不授予任何 Gateway 执行能力。

## 最终补充整改 · 源事件约束映射

本轮修订未验收的 Migration 15。已读取本机持久 PostgreSQL 的 Alembic 版本：travel 为 20261203_03，backup_probe 与 restore_test 为 20261202_01，postgres 无版本表。远程仅有截至 2cb3a67 的 main，本地 Migration 15 未跟踪；既有 15 执行证据来自随验收销毁的隔离库。未发现共享使用记录，其他开发者的私有数据库无法独立核查。持久库只读查询后恢复原停止状态。

| 约束 | 列映射和行为 |
| --- | --- |
| uq_worker_idem_tenant_owner_task_event_id | Registry 完整 UNIQUE (tenant_id, owner_task_id, owner_event_id, id)，原 Task 级 UNIQUE 保留 |
| fk_operation_intents_registry_event | Intent (tenant_id, task_id, origin_event_id, registry_id) → Registry (tenant_id, owner_task_id, owner_event_id, id)，ON DELETE RESTRICT。保留原 Task 级 FK 与部分唯一索引。MATCH SIMPLE 允许 registry_id 为空 |
| uq_operation_intents_event_registry_target | Intent 完整 UNIQUE (tenant_id, task_id, origin_event_id, operation_id, registry_id)，原四列完整 UNIQUE 保留 |
| fk_side_effects_intent | Ledger (tenant_id, task_id, event_id, operation_id, idempotency_key_id) → Intent (tenant_id, task_id, origin_event_id, operation_id, registry_id)，ON DELETE RESTRICT。保留原 Registry、Task、Receipt 和 Outbox FK |

历史 Registry 有空源 Event 时可继续读取及退休，但不能绑定到带非空 origin_event_id 的 Intent。Migration 15 预检在同事务统计空来源，并拒绝非空来源与 Task 不一致的数据，无任何历史数据补写。所有新增外键目标均为完整 UNIQUE，复合列顺序以此表为准。

# Business Side Effect Ledger · ER 图与迁移草案

本页定义逻辑类型和约束。现有父表按真实 schema 引用，下面新增表、索引及权限均为草案。

```mermaid
erDiagram
    AGENT_TASKS ||--o{ OUTBOX_EVENTS : "tenant_id + task_id"
    OUTBOX_EVENTS ||--o| WORKER_RECEIPTS : "tenant_id + task_id + event_id"
    AGENT_TASKS ||--o{ WORKER_IDEMPOTENCY_KEYS : "tenant_id + owner_task_id"
    OUTBOX_EVENTS o|--o{ WORKER_IDEMPOTENCY_KEYS : "tenant_id + owner_task_id + owner_event_id"
    AGENT_TASKS ||--o{ WORKER_OPERATION_INTENTS : "tenant_id + task_id"
    OUTBOX_EVENTS ||--o{ WORKER_OPERATION_INTENTS : "tenant_id + task_id + origin_event_id"
    WORKER_OPERATION_INTENTS o|--o| WORKER_IDEMPOTENCY_KEYS : "verified binding after registration"
    WORKER_OPERATION_INTENTS ||--o| WORKER_SIDE_EFFECTS : "tenant_id + task_id + operation_id"
    WORKER_IDEMPOTENCY_KEYS ||--o| WORKER_SIDE_EFFECTS : "tenant_id + task_id + key_id"
    AGENT_TASKS ||--o{ WORKER_SIDE_EFFECTS : "tenant_id + task_id"
    OUTBOX_EVENTS ||--o{ WORKER_SIDE_EFFECTS : "tenant_id + task_id + event_id"
    WORKER_RECEIPTS ||--o{ WORKER_SIDE_EFFECTS : "tenant_id + task_id + event_id + receipt_id"
    WORKER_SIDE_EFFECTS o|--o{ WORKER_SIDE_EFFECTS : "same task parent"
    TENANTS ||--o{ WORKER_GATEWAY_PRINCIPALS : "tenant_id"
    WORKER_GATEWAY_PRINCIPALS ||--o{ WORKER_GATEWAY_LEASES : "tenant_id + gateway_id"
    WORKER_SIDE_EFFECTS ||--o| WORKER_GATEWAY_LEASES : "tenant_id + ledger_id"
    WORKER_GATEWAY_LEASES ||--o{ WORKER_SIDE_EFFECT_ATTEMPTS : "tenant_id + ledger_id"
    WORKER_GATEWAY_PRINCIPALS ||--o{ WORKER_SIDE_EFFECT_ATTEMPTS : "tenant_id + gateway_id"
    WORKER_SIDE_EFFECTS ||--o{ WORKER_SIDE_EFFECT_EVENTS : "tenant_id + ledger_id"
```

## 字段字典

| 表及字段 | 类型 | 规则 |
| --- | --- | --- |
| Ledger 归属 | tenant_id、id、task_id、event_id、receipt_id、idempotency_key_id、operation_id 为 UUID NOT NULL；parent_id UUID NULL | 主键 (tenant_id,id)。origin event/receipt 锚定首次授权，重复投递或后继 Run 不改原来源。本阶段仅覆盖已有可信 Receipt 的 Worker 路径 |
| effect_type、provider、provider_account_ref、connector_version | 受控 text，非空 | 固定契约与账号边界。账号引用不含凭据。本地审批未调用外部系统时无需供应商 Ledger |
| effect_status、version | 受控 text、bigint，非空 | 状态见状态机。version 初始 1，每次持久业务变更递增；审计序号采用同一版本 |
| current_generation | bigint NOT NULL | 初始 0；每次授权代次单调递增。只凭 Ledger 读取状态，不复用旧许可 |
| provider_contract_version | 受控版本引用，非空 | 固定于意图。供应商幂等键单独保存在 Attempt 的受控引用中，是否可换由 [Provider 契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md) 决定 |
| external_reference、external_status | 受控引用及枚举 text，可空 | 最多一个可信外部根引用。SUCCEEDED 要有经核验的证据事件，允许某些供应商只提供权威请求回执 |
| created_at、updated_at、started_at、completed_at | timestamptz | 前两者非空。started_at 为首个实际许可消费时间；completed_at 表示当前成功、取消或确认失败的判定时间，批准重试时清空，历史见事件 |
| last_error_code、next_reconcile_at | 固定 text / timestamptz，可空 | 不存自由文本。只为 UNKNOWN 或 RECONCILIATION_REQUIRED 设对账时间 |
| Attempt 的 tenant_id、ledger_id、generation、permit_id | UUID、UUID、bigint、UUID，非空 | 主键 (tenant_id,ledger_id,generation)。permit_id 在租户内唯一。没有独立 attempt_count，代次数可由记录推导 |
| Attempt 的 gateway_id、task_fence、gateway_fence | UUID、bigint、bigint，非空 | 用稳定租约主键引用权威 Gateway Lease，另保存不可变实例和双 fence 快照。代次与许可能力由受限函数验证 |
| Attempt 的 permit_state、reserved_at、lease_until、dispatch_authorized_at、closed_at、close_reason | 枚举和 timestamptz | RESERVED、AUTHORIZED、CLOSED。数据库时间判定。只有 AUTHORIZED/CLOSED 可能持有消费时间，CLOSED 可来自未发送的预约撤销 |
| Attempt 的 provider_request_id、provider_key_ref、provider_key_epoch | 受控引用和 bigint | request ID 跨代次可变；幂等键按契约处理。无供应商幂等能力时后两者均为空 |
| Event 的 tenant_id、ledger_id、sequence、generation | UUID、UUID、bigint、bigint | 主键 (tenant_id,ledger_id,sequence)；generation 可空，无代次的登记与处置可追加事件；有代次时复合引用 Attempt |
| Event 的 previous_status、new_status、event_type、actor/role、trace_id、observed_at、recorded_at | 受控字段 | 状态、操作者与两种时间可审计。历史追加，允许记录不触发状态变更的观测 |
| Event 的 evidence_kind、evidence_ref、reason_code、observation_id | 受控类型及安全引用，可空 | 供应商可信证据、人工依据和去重标识；原始响应及敏感参数不落库。已处理观测 ID 在 Ledger 内唯一 |

operation_type、operation_scope、request_fingerprint、算法与密钥版本均通过 Registry 读取，不重复存。请求实体或审批参数快照从权威业务端口取回并重校验。外发模型只传经校验的参数。Event 中的 generation 与 Ledger 的 current_generation 不保证相同，迟到的可信观测必须保留原代次。

## 外键、索引与约束

- Ledger 的 (tenant_id,idempotency_key_id) 唯一，保证一个操作最多一条 Ledger。复合外键 (tenant_id,task_id,idempotency_key_id) 引用 Registry 的 (tenant_id,owner_task_id,id)，同时约束所有者。新 Intent 绑定时要求 Registry.owner_event_id 非空且等于 Intent.origin_event_id，Ledger.event_id 也须核对为同一源事件。已有空来源 Registry 保留历史，不能自动绑定。后续投递可触发读取或恢复，不能重绑 origin。
- 直接引用 Task (tenant_id,id)。Ledger 的 (tenant_id,task_id,event_id) 引用 Outbox (tenant_id,task_id,id)，(tenant_id,task_id,event_id,receipt_id) 引用 Receipt (tenant_id,task_id,event_id,id)。Registry、Outbox 和 Receipt 的上述精确列集合当前没有对应的完整 UNIQUE。Migration 15 显式新增，以数据库强制同 Task / Event 归属。可选父关系使用同 Task 的 (tenant_id,task_id,parent_id) 并拒绝自引用；第一版仅允许引用已存在父记录，父 ID 写入后不可改，避免循环。
- 所有历史业务引用使用 ON DELETE RESTRICT。可空父引用使用默认 MATCH SIMPLE。证据定位用受控引用类型，不因证据留存变化自动置空。Attempt 及 Event 的复合引用保证租户一致。Ledger 不需要额外全局唯一 id。
- CHECK 约束严格限定状态及错误码、版本正数、时间先后、终态时间和对账时间适用状态。SUCCEEDED 的权威证据、当前 Attempt 代次、许可唯一消费和合法转换横跨多行，由同事务受限函数验证并原子追加审计，不能仅用 CHECK。
- Attempt 部分唯一约束 `UNIQUE(tenant_id,ledger_id) WHERE permit_state IN ('RESERVED','AUTHORIZED')` 约束同时有效的许可行。将旧许可标为 CLOSED 仅停止新消费，不能撤回实际外发能力。按对账状态建 `(tenant_id,next_reconcile_at,id)` 部分索引；按 Task 建 `(tenant_id,task_id,created_at,id)`；按关联的 event_id、receipt_id 建租户前缀反查索引。主键覆盖尝试和审计的时序查询。外部引用检索与账号范围限制如需要单独评审，不能用外部引用唯一性推断同一订单必来自同一动作。

## Migration 计划

拟定 revision `20261203_15`，down_revision `20261203_14`。迁移前确认既有数据库运行已验收的 Migration 14 函数签名及 Task 归属保护，不仅核对版本号。旧稿 14 已落库的环境须先完成单独评审的修正路径，不覆盖历史 12、13、14。角色由管理员预配；随后新增目标 UNIQUE、操作意图表、三张 Ledger 表、Gateway Lease 表、Gateway 身份映射表、RLS/FORCE RLS、索引和受限函数。运行身份不能自授权。旧数据不回填 Ledger、旧 Task/Receipt/Outbox/Registry 行值不改；额外父表索引的锁和扫描成本在有规模数据的隔离库预估，再确定在线建索引策略和失败清理。

降级仅在 Ledger、Attempt、Event、操作意图、Gateway Lease 与身份映射表均为空时允许。在同一事务锁定写入口和表，使用仅限迁移角色的事务内可见性检查真实行，避免 FORCE RLS 隐藏数据或并发写入。在非空时拒绝并回滚全部 DDL。空表时按引用逆序撤销函数、表、索引及本迁移增设的目标 UNIQUE。使用隔离环境验证含既有 C.3.1 数据的升级、非空降级拒绝与空表往返。线上历史转换与角色预配不在本阶段执行。

## 操作意图绑定补充

拟新增 `worker_operation_intents`，主键 `(tenant_id,operation_id)`，唯一槽位修订 `(tenant_id,task_id,action_slot,intent_revision)`，另以 `(tenant_id,task_id,operation_id)` 作复合外键目标。保存不可变的槽位、修订、操作类型与作用域、key_version、版本化指纹、参数快照版本、受控参数引用、创建时间和可空 registry_id；引用同租户 Task。登记成功后通过 `(tenant_id,task_id,registry_id)` 引用 Registry `(tenant_id,owner_task_id,id)`。非空 registry_id 受租户内部分唯一索引保护，因此同一登记不能绑定两个意图。

Ledger 复合引用 `(tenant_id,task_id,operation_id,idempotency_key_id)` → 意图 `(tenant_id,task_id,operation_id,registry_id)` 的 UNIQUE 目标，要求两条记录确实指向同一 Registry，而非仅属同一个 Task。绑定一经提交即不可变，与 Ledger 创建同事务建立。意图、Ledger、Registry 的必要归属引用使用 RESTRICT。所有新表默认拒绝并应用 FORCE RLS。直接修改 Registry 14 既有字段、签名和生成算法不在本阶段。

## Migration 15 约束草案（第三轮）

下表全部为拟定约束，未创建或执行 DDL。引用现有表的复合目标以其真实 Migration 和 ORM 核查，现有较短的主键或单列 UNIQUE 不代替新 FK 的精确列集合。

| 父表或新表 | 完整约束目标及用途 |
| --- | --- |
| agent_tasks | 已有 PK (tenant_id,id)，供 Intent 和 Ledger 的 Task FK |
| worker_idempotency_keys | 新增完整 UNIQUE (tenant_id,owner_task_id,id)，供 Intent 及 Ledger 的 Registry FK；保留既有作用域唯一键 |
| outbox_events | 新增完整 UNIQUE (tenant_id,task_id,id)，供 Ledger 的源 Event FK；保留既有 PK、全局 id 唯一键和租户事件键 |
| worker_receipts | 新增完整 UNIQUE (tenant_id,task_id,event_id,id)，供 Ledger 的 Receipt FK；保留既有 PK、全局 event_id 唯一键及 Migration 13 证据外键 |
| worker_operation_intents | PK (tenant_id,operation_id)；完整 UNIQUE (tenant_id,task_id,action_slot,intent_revision)；完整 UNIQUE (tenant_id,task_id,operation_id)，供同任务前驱引用；完整 UNIQUE (tenant_id,task_id,operation_id,registry_id)，作为 Ledger 复合 FK 目标；另设部分唯一索引 (tenant_id,registry_id) WHERE registry_id IS NOT NULL，只限制一个 Registry 不能绑定两个意图 |
| worker_side_effects | PK (tenant_id,id)；完整 UNIQUE (tenant_id,idempotency_key_id)；完整 UNIQUE (tenant_id,task_id,id)，供同 Task 父 Ledger；复合 FK (tenant_id,task_id,operation_id,idempotency_key_id) 精确指向 Intent 的四列完整 UNIQUE |
| worker_gateway_leases | PK 和 Ledger FK 均为 (tenant_id,ledger_id)，约束 fence ≥ 1、时间顺序和释放状态 |
| worker_side_effect_attempts | PK (tenant_id,ledger_id,generation)；UNIQUE (tenant_id,permit_id)；部分唯一索引 (tenant_id,ledger_id) WHERE permit_state IN ('RESERVED','AUTHORIZED')；以 (tenant_id,ledger_id) 引用 Lease，间接绑定同一 Ledger；保留双 fence 快照 |
| worker_side_effect_events | PK (tenant_id,ledger_id,sequence)；同 Ledger 内非空 observation_id 唯一；(tenant_id,ledger_id) 引用 Ledger，可选 generation 通过复合 FK 引用 Attempt |
| worker_gateway_principals | PK (login_name)，全局 UNIQUE (gateway_id)，完整 UNIQUE (tenant_id,gateway_id) 供 Lease FK；tenant_id 引用 tenants(id)。状态、版本和时间受 CHECK 约束，FORCE RLS，运行账户不写映射 |

Intent 的完整四列 UNIQUE 不带 WHERE，是 PostgreSQL 外键目标。两列部分唯一索引仍允许未绑定的 Intent 并阻止不同已绑定 Intent 共享 Registry，不能承担参照完整性。Ledger 的四个引用列均 NOT NULL，确保不会通过 MATCH SIMPLE 跳过归属检查。Intent 中可空 registry_id 在未登记时合法。历史前驱仅允许同任务同槽位，修订递增与授权前驱一致由受限入口验证。

Intent 指纹列为 `request_fingerprint bytea NOT NULL`，长度 CHECK 为 32 字节；`fingerprint_version smallint`、`fingerprint_key_version smallint`、`parameter_snapshot_version bigint`、`intent_revision bigint` 均 NOT NULL 且大于 0。保存受控快照定位、不可变授权引用与可空的 supersedes_operation_id。已绑定的 Registry 不可改；授权、修订、指纹与快照版本由写入接口保证不可覆盖。所有新业务表启用 FORCE RLS，禁止运行登录直接 DML。“三列目标列”与“四列目标列”均使用完整、非延迟唯一约束。以上为静态可引用性核对，实际创建 FK 与负向数据库测试留待实现阶段。

## 第四轮 · Migration 15 具名约束清单

以下均为拟建约束，无 DDL 执行。所有新 FK 使用 ON DELETE RESTRICT、ON UPDATE NO ACTION、NOT DEFERRABLE、MATCH SIMPLE。新业务关联列非空，Intent.registry_id、前驱/父关系、Event.generation 及旧 Registry.owner_event_id 沿用可空语义。既有外键与删除行为保持原样。

| 新完整唯一目标 | 表与列顺序 |
| --- | --- |
| uq_outbox_events_tenant_task_id | outbox_events (tenant_id, task_id, id) |
| uq_worker_receipts_tenant_task_event_id | worker_receipts (tenant_id, task_id, event_id, id) |
| uq_worker_idem_tenant_owner_task_id | worker_idempotency_keys (tenant_id, owner_task_id, id) |
| uq_operation_intents_slot_revision | worker_operation_intents (tenant_id, task_id, action_slot, intent_revision) |
| uq_operation_intents_tenant_task_operation | worker_operation_intents (tenant_id, task_id, operation_id) |
| uq_operation_intents_registry_target | worker_operation_intents (tenant_id, task_id, operation_id, registry_id) |
| uq_side_effects_registry | worker_side_effects (tenant_id, idempotency_key_id) |
| uq_side_effects_tenant_task_id | worker_side_effects (tenant_id, task_id, id) |
| uq_gateway_principals_gateway_id | worker_gateway_principals (gateway_id) |
| uq_gateway_principals_tenant_gateway | worker_gateway_principals (tenant_id, gateway_id) |
| uq_side_effect_attempts_permit | worker_side_effect_attempts (tenant_id, permit_id) |

新主键为 pk_operation_intents (tenant_id, operation_id)、pk_side_effects (tenant_id, id)、pk_gateway_principals (login_name)、pk_gateway_leases (tenant_id, ledger_id)、pk_side_effect_attempts (tenant_id, ledger_id, generation)、pk_side_effect_events (tenant_id, ledger_id, sequence)。部分唯一索引 ux_operation_intents_registry_bound (tenant_id, registry_id) WHERE registry_id IS NOT NULL、ux_side_effect_attempts_live (tenant_id, ledger_id) WHERE permit_state IN (RESERVED, AUTHORIZED)、ux_side_effect_events_observation (tenant_id, ledger_id, observation_id) WHERE observation_id IS NOT NULL，仅用于业务去重，均不是 FK 目标。

| 外键名 | 来源表及列顺序 | 目标表及列顺序 |
| --- | --- | --- |
| fk_worker_receipts_outbox_task | worker_receipts (tenant_id, task_id, event_id) | outbox_events (tenant_id, task_id, id) |
| fk_worker_idem_outbox_task | worker_idempotency_keys (tenant_id, owner_task_id, owner_event_id) | outbox_events (tenant_id, task_id, id) |
| fk_operation_intents_task | worker_operation_intents (tenant_id, task_id) | agent_tasks (tenant_id, id) |
| fk_operation_intents_origin | worker_operation_intents (tenant_id, task_id, origin_event_id) | outbox_events (tenant_id, task_id, id) |
| fk_operation_intents_registry | worker_operation_intents (tenant_id, task_id, registry_id) | worker_idempotency_keys (tenant_id, owner_task_id, id) |
| fk_operation_intents_predecessor | worker_operation_intents (tenant_id, task_id, supersedes_operation_id) | worker_operation_intents (tenant_id, task_id, operation_id) |
| fk_side_effects_task | worker_side_effects (tenant_id, task_id) | agent_tasks (tenant_id, id) |
| fk_side_effects_origin | worker_side_effects (tenant_id, task_id, event_id) | outbox_events (tenant_id, task_id, id) |
| fk_side_effects_receipt_task | worker_side_effects (tenant_id, task_id, event_id, receipt_id) | worker_receipts (tenant_id, task_id, event_id, id) |
| fk_side_effects_registry | worker_side_effects (tenant_id, task_id, idempotency_key_id) | worker_idempotency_keys (tenant_id, owner_task_id, id) |
| fk_side_effects_intent | worker_side_effects (tenant_id, task_id, operation_id, idempotency_key_id) | worker_operation_intents (tenant_id, task_id, operation_id, registry_id) |
| fk_side_effects_parent | worker_side_effects (tenant_id, task_id, parent_id) | worker_side_effects (tenant_id, task_id, id) |
| fk_gateway_principals_tenant | worker_gateway_principals (tenant_id) | tenants (id) |
| fk_gateway_leases_ledger | worker_gateway_leases (tenant_id, ledger_id) | worker_side_effects (tenant_id, id) |
| fk_gateway_leases_principal | worker_gateway_leases (tenant_id, gateway_id) | worker_gateway_principals (tenant_id, gateway_id) |
| fk_side_effect_attempts_lease | worker_side_effect_attempts (tenant_id, ledger_id) | worker_gateway_leases (tenant_id, ledger_id) |
| fk_side_effect_attempts_principal | worker_side_effect_attempts (tenant_id, gateway_id) | worker_gateway_principals (tenant_id, gateway_id) |
| fk_side_effect_events_ledger | worker_side_effect_events (tenant_id, ledger_id) | worker_side_effects (tenant_id, id) |
| fk_side_effect_events_attempt | worker_side_effect_events (tenant_id, ledger_id, generation) | worker_side_effect_attempts (tenant_id, ledger_id, generation) |

Registry 增加同 Task 的 Outbox FK，约束后续的真实事件归属，也覆盖不经 Ledger 的 Registry 写入。历史空 owner_event_id 因 MATCH SIMPLE 仍可读取与退休。新绑定要求明确非空来源，受限函数在持锁下验证 owner_event_id 等于不可变 origin_event_id。两者都受独立 FK 保护，且权限禁止改源/重绑。避免为同源相等再对 Registry 增建四列唯一索引。退休只改 retired_at，保留所有历史引用，不释放部分唯一键。CHECK 沿用以上各字段组合，并补充主体 status 枚举、credential_version > 0、created_at < expires_at、REVOKED 与 revoked_at 非空等价、撤销时间不早于创建。

## 历史兼容与失败处理

Migration 12 的受限登记路径在 Outbox 行锁下检查 task_id，但这不是历史全量数据证据。现阶段仅核对代码，未查询任何数据库，历史不一致数量待实测。实施在迁移事务内用有明确迁移可见性的角色及事务内临时检查策略扫描真实行，禁止在缺有效租户可见性时把零行报告为一致。

扫描 Receipt：按 (tenant_id,event_id) 左连接 Outbox，查找目标缺失、Outbox task_id 为空或 Receipt.task_id 与 Outbox.task_id IS DISTINCT FROM 的记录。扫描 Registry：对 owner_event_id 非空的行按租户和事件左连接，检查目标缺失、Outbox task_id 为空或 owner_task_id IS DISTINCT FROM；同时记录空来源数量留作兼容观察。迁移先冻结相关写入并按全局顺序取得目标表锁，在同一事务完成预检、UNIQUE 与 FK 验证，避免预检与约束落地之间有新错误数据。不允许正式上线保留未经验证的外键。

任何异常均拒绝迁移、报告分类计数和受控定位 ID，全体 DDL 及临时策略回滚，保持版本 14。不得把迁移脚本当修复工具直接改历史 Task、删除 Receipt 或将错误 Registry 来源置空。确需修复的个案在原始审计证据下单独审批，再重跑预检。Migration 15 的空表降级先撤销新表和引用，再移除新加在 Receipt/Registry 上的 FK，最后删除新增父表 UNIQUE，保留 12–14 原约束。

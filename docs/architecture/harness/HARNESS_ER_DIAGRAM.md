# Harness 核心数据模型

阶段 3.1 的增量设计覆盖现有 V1.2 数据模型。下表新增/扩展字段均待后续迁移设计和实现。保留现有 [ER 图](../../database/ER_DIAGRAM.md) 和 [数据字典](../../database/DATA_DICTIONARY.md) 的领域关系。图中连线均为租户业务或租户发布数据的 `(tenant_id, foreign_id)` → `(tenant_id, id)`。租户业务表采用复合主键 `(tenant_id,id)`、租户唯一约束、默认拒绝 RLS 和 FORCE RLS。普通业务索引优先以前置 `tenant_id` 支持租户查询。跨租户调度索引仅服务于窄权限调度入口。引用带任务归属的对象时，增加 `(tenant_id,task_id,id)` 唯一目标或等效复合 FK。版本单调递增，租约代次建议 bigint。

## 全局目录与租户发布

| 目录 | 全局目录 | 租户发布或自定义 |
| --- | --- | --- |
| Agent | 平台内置图制品、发布摘要与兼容声明 | `agents` 保留租户发布版本、启用范围、配置与授权。可绑定内置制品，后续允许经审核的租户自定义制品 |
| Tool Registry | 平台内置工具定义及 Schema 版本 | `tool_registry` 保留租户启用的工具和已审查自定义工具的版本。凭据引用、授权、配额归本租户 |
| Model Registry | 模型提供商、公开能力、模型标识与版本 | 租户绑定模型版本、访问策略、配额与密钥引用，可登记批准的私有模型 |
| Skill Registry | 平台发布的可复用 Skill 定义及版本 | 租户可启用或发布经审核的自定义 Skill 版本，使用本租户的能力绑定 |

全局目录由平台发布，逻辑主键为全局制品 `id`，可用 `(code,version)` 全局唯一，以便跨租户稳定定位同一不可变发布。全局记录无需 `tenant_id`，只保存共享定义和引用，禁止保存租户私有快照或凭据。全局目录可由制品目录实现，物理形态及租户自定义发布时间待验证。图中 `agents`、`tool_registry` 均指同租户发布/绑定记录，任务与工具凭证固定引用该记录。租户发布引用全局制品时用显式全局引用，授权仍通过租户绑定，禁止引用其他租户发布记录。

~~~mermaid
erDiagram
    AGENTS {
        uuid tenant_id PK
        uuid id PK
        text code
        int version
    }
    AGENT_TASKS {
        uuid tenant_id PK
        uuid id PK
        text thread_id
        uuid actor_id FK
    }
    AGENT_TASK_EVENTS {
        uuid tenant_id PK
        uuid id PK
        uuid task_id FK
        uuid actor_id FK
        uuid command_id
        bigint event_sequence
    }
    MEMORIES {
        uuid tenant_id PK
        uuid id PK
        text kind
        text scope_key
    }
    TOOL_EXECUTIONS {
        uuid tenant_id PK
        uuid id PK
        text operation_key
        text provider_idempotency_key
    }
    APPROVAL_INTENTS {
        uuid tenant_id PK
        uuid id PK
        text intent_key
    }
    APPROVALS {
        uuid tenant_id PK
        uuid id PK
        uuid approval_intent_id FK
        int approval_sequence
    }
    OUTBOX_EVENTS {
        uuid tenant_id PK
        uuid id PK
        text event_key
    }
    USERS |o--o{ AGENT_TASK_EVENTS : actor_id
    AGENTS ||--o{ AGENT_TASKS : agent_id
    AGENT_SESSIONS ||--o{ AGENT_TASKS : session_id
    AGENT_TASKS ||--o{ AGENT_TASK_EVENTS : task_id
    AGENT_TASKS ||--o{ AGENT_RUNS : task_id
    AGENT_RUNS o|--o{ AGENT_RUNS : previous_run_id
    AGENT_RUNS ||--o{ AGENT_RUN_EVENTS : run_id
    AGENT_TASKS ||--o{ AGENT_CHECKPOINTS : task_id
    AGENT_RUNS ||--o{ AGENT_CHECKPOINTS : run_id
    AGENT_TASKS o|--o{ MEMORIES : task_id
    AGENT_SESSIONS o|--o{ MEMORIES : session_id
    AGENT_RUNS ||--o{ AGENT_TOOL_CALLS : run_id
    AGENT_TASKS ||--o{ AGENT_TOOL_CALLS : task_id
    TOOL_EXECUTIONS o|--o{ AGENT_TOOL_CALLS : execution_id
    AGENT_TASKS ||--o{ TOOL_EXECUTIONS : task_id
    TOOL_REGISTRY ||--o{ TOOL_EXECUTIONS : tool_id
    AGENT_TASKS o|--o{ APPROVAL_INTENTS : task_id
    APPROVAL_INTENTS ||--o{ APPROVALS : approval_intent_id
    APPROVALS o|--o{ TOOL_EXECUTIONS : approval_id
    AGENT_TASKS o|--o{ OUTBOX_EVENTS : task_id
    AGENT_TASKS ||--o{ AGENT_RECOVERY_RECORDS : task_id
    AGENT_RUNS o|--o{ AGENT_RECOVERY_RECORDS : run_id
    TOOL_EXECUTIONS o|--o{ AGENT_RECOVERY_RECORDS : execution_id
    AGENT_CHECKPOINTS o|--o{ AGENT_RECOVERY_RECORDS : checkpoint_id
~~~

`execution_id` 可引用同租户其他任务创建的稳定操作凭证，FK 仅确定同租户归属。复用前还必须比对 `tenant_id`、`operation_key`、`intent_hash` 和版本化业务对象标识，并验证当前调用者、当前任务及用途对凭证与结果的读取权限。条件缺失或冲突时拒绝并审计，待定结果转对账。审批步骤已有申请、费用等来源关系。Saver 内部节点 ID 与应用外键分别建模。

图中省略的用户、角色、追踪、注册、订单和审批领域引用，同样使用 `(tenant_id, foreign_id)` 引用目标的 `(tenant_id,id)`。同一任务的 Run 前序、Run 事件、Tool Call、Checkpoint 和恢复关联另外匹配 `task_id`。Checkpoint 父链使用下表的命名空间复合键。跨任务执行凭证保留前述例外，只允许同租户授权复用。输入、结果和制品等外部引用由相应受控服务校验归属。每张租户表的租户列直接引用 `tenants.id`。

## 表、约束和维护

所有行使用 `created_at timestamptz`，可变记录另使用 `updated_at timestamptz`。追加事件只用创建时间并禁止普通更新。下表的保留期限是建议值，正式期限由租户合同、法律保留和对账窗口共同确定。删除顺序以仍在执行、待对账、审批证据和审计引用优先，不从任务级联删除业务凭证。归档保留验证所需引用与合规最小字段。

| 表及独立理由 | 字段及引用 | 唯一键和查询索引 | 保留与敏感数据 |
| --- | --- | --- | --- |
| `agents`，租户 Agent 发布目录 | code、version、graph_ref、制品摘要及 schema_version、状态 | `UNIQUE(tenant_id, code, version)`，索引 status+code | 活动任务及允许恢复时保留制品，保存引用和摘要 |
| `agent_sessions`，区分会话与任务期限 | user_id→users、状态、expires_at | user_id+created_at、expires_at | 会话到期后清理可删除上下文，默认建议 30 天 |
| `agent_tasks`，业务事实根与执行权 | session_id、agent_id、actor_id→users、status、version、fence、lease_owner、lease_until、deadline、thread_id、版本锁、输入结果引用、预算、取消标记。previous_task_id 可选，同租户自引用 | `UNIQUE(tenant_id, thread_id)`，状态+期限、状态+租约、session_id+created_at。创建命令去重由 agent_task_events 负责 | 活动保留，终态建议 180 天后归档，业务引用而非明文上下文 |
| `agent_task_events`，任务追加历史与命令回执 | task_id、event_sequence、prev/current 状态、事件、actor_id→users、可空 trace_id→traces。命令事件含 command_id、请求摘要和回执引用 | `UNIQUE(tenant_id, task_id, event_sequence)`、`UNIQUE(tenant_id, actor_id, command_id)`。命令事件 actor_id 必填，系统事件可无 actor_id 和 command_id。索引 task_id+created_at | 与任务历史同策略，在允许重试期保留命令指纹及回执，事件仅保存脱敏引用 |
| `agent_runs`，保存多次执行及版本边界 | task_id、previous_run_id、run_sequence、state、version、开始/结束/期限、制品及上下文清单、trace ID、候选结果引用 | 唯一 task_id+run_sequence，活动态的 task_id 部分唯一，task_id+created_at | 建议同任务，密钥和原始 Prompt 禁入 |
| `agent_run_events`，追加运行和节点证据 | task_id、run_id、event_sequence、状态、节点、关联 Span、模型/Prompt 版本、用量及安全原因 | 唯一 run_id+event_sequence，run_id+created_at | 脱敏明细建议 90 天，状态和必要证据依审计要求归档 |
| `agent_checkpoints`，应用恢复目录 | task_id、run_id、namespace、实际 Saver checkpoint_id、可空 parent_checkpoint_id、graph_version、schema_version、serializer_version、writer_fence、directory_status、published_at 可空 | 唯一 (tenant_id, task_id, namespace, checkpoint_id)，(tenant_id, task_id, namespace, parent_checkpoint_id) 引用同线程目录父项，索引 task_id+namespace+created_at、run_id+created_at | 活动与可恢复任务必留，终态后建议 30 天且过对账窗口才清理。目录不保存图 State |
| `memories`，按访问域管理生命周期 | user_id→users、可空 session_id、task_id、kind、scope_key、来源及加密内容引用、expires_at、删除标记 | `UNIQUE(tenant_id, kind, scope_key)`，user_id+kind+expires_at、task_id+created_at | 按记忆分类保留，敏感数据加密并支持授权撤回、清理及审计 |
| `agent_tool_calls`，每次逻辑调用与凭证分离 | task_id、run_id、call_sequence、tool_id→tool_registry、可空 execution_id、状态/version、参数摘要、attempts、trace/span、next_attempt_at、结果引用 | 唯一 run_id+call_sequence，run_id+created_at、状态+next_attempt_at | 诊断建议 90 天，账本与审计按更长窗口独立保留 |
| `tool_executions`，跨调用的副作用幂等账本 | 首发 task_id、tool_id、approval_id、order_id→travel_orders 可空、operation_key、intent_hash、业务主体引用、状态与版本、Gateway 执行租约和代次、provider_idempotency_key、供应商引用、回执引用 | `UNIQUE(tenant_id, operation_key)`，状态+执行期限、业务对象+created_at | 至少覆盖供应商幂等窗口、重投、补偿与审计。超期保留键墓碑及最小摘要 |
| `approval_intents`，多步骤的不可变动作边界 | 可空 task_id、requester_id→users、intent_key/hash、风险、动作、参数快照密文引用、审批版本、业务对象及版本、报价标识与独立截止、工具版本、策略快照、supersedes_id→approval_intents | `UNIQUE(tenant_id, intent_key)`，task_id+created_at、supersedes_id | 审计期限独立配置。审批决定与写入许可分别保存，参数仅经授权解密 |
| `approvals`，独立权限与决定 | approval_intent_id、task_id 可空、approval_sequence、指定人→users 或角色→roles、actor_id→users、状态与版本、期限、决定时间和理由 | `UNIQUE(tenant_id, approval_intent_id, approval_sequence)`，状态+expires_at、审批人+状态 | 与审批意图同策略，限制理由及个人数据访问 |
| `outbox_events`，事务意图及可扫描发布记录 | task_id 可空、聚合类型与 ID、event_key、kind、schema_version、payload、status、available_at、published_at、claimed_by、claim_until、claim_token、publish_attempts、last_error_code。消费证据留后续实现 | `UNIQUE(tenant_id, event_key)`，待发与领取到期部分索引分别使用 available_at 和 claim_until，已发布使用 published_at | 处理完成并过重复投递窗口后归档，载荷只留引用 |
| `agent_recovery_records`，恢复与对账的可审计工作项 | task_id、可空 run_id/execution_id/checkpoint_id、action_key、trigger/reason、old/new fence、状态、version、证据、尝试和下次扫描时间 | 唯一 action_key，状态+next_attempt_at、task_id+created_at | 随业务操作审计窗口保留，供应商查询原文仅用受控引用 |

## 候选合并决策

| 候选实体 | 对应位置与选择 |
| --- | --- |
| agent_definitions / agent_versions | 复用 `agents` 的 code+version。阶段内无独立定义对象生命周期，后续如需跨发布授权才评估拆分 |
| agent_execution_contexts | Run 存版本化最小清单，任务固定业务引用，恢复数据由 Saver 保存。避免额外复制个人信息 |
| agent_memory_records | 复用 `memories`，三个作用域用 kind 和授权对应 |
| agent_approvals | 复用 `approval_intents` 与 `approvals`，保留审批组件的领域边界 |
| agent_idempotency_records | 工具副作用复用 `tool_executions`。非工具领域写入使用该领域自己的租户操作凭证，Harness 保存引用 |
| agent_execution_leases | Task 行内保存同一执行权，跨任务操作由 `tool_executions` 的代次保护 |
| agent_outbox_events | 复用 `outbox_events`，按事件 kind 和 schema 版本注册 |
| agent_execution_metrics | 汇总指标经 OTel/Prometheus，审计需要的调用用量保留在运行事件，避免双写趋势数据 |

## Saver 存储、业务关联和约束界面

### 关键约束与许可凭证

- `agents` 使用 `UNIQUE(tenant_id, code, version)`，`tool_executions` 使用 `UNIQUE(tenant_id, operation_key)`，`outbox_events` 使用 `UNIQUE(tenant_id, event_key)`，`agent_tasks` 使用 `UNIQUE(tenant_id, thread_id)`。
- `agent_task_events` 使用 `UNIQUE(tenant_id, actor_id, command_id)`，`command_id` 非空时 `actor_id` 必填。系统事件保留 NULL 命令键，按 PostgreSQL 默认 NULL 不等语义保留多条。约束示例见 [数据字典](../../database/DATA_DICTIONARY.md)。
- `approval_intents` 使用 `UNIQUE(tenant_id, intent_key)`。该键只用于本租户动作去重，无全局唯一要求。
- `memories` 使用 `UNIQUE(tenant_id, kind, scope_key)`。scope_key 由服务端编码作用域主体、用途和记忆条目标识，分别绑定会话、用户或任务。不同所有者可持有各自同名条目。
- `approvals` 使用 `UNIQUE(tenant_id, approval_intent_id, approval_sequence)`。外部执行许可写入 `tool_executions` 对应执行代次，记录许可标识、审批意图和版本、对象版本、摘要、报价截止、工具版本、actor、fence、发放/到期/授权派发时间。已发生的申请审批只是该许可的依据之一。

### 目录发布状态

用 `PENDING`、`PUBLISHED`、`QUARANTINED` 表达登记状态，移除含混的 `resume_state`。只有 `PUBLISHED` 可被恢复选用。目录可先写 `PENDING`，但 `checkpoint_id` 必须来自受控 Saver 写入计划并与实际返回值精确匹配。子项发布前核验真实父检查点与同线程目录。两侧不完整时按 [生命周期中的对齐及清理规则](EXECUTION_LIFECYCLE.md#崩溃接管与对账) 处理。

PostgreSQL Saver 将快照、通道值和待写缓冲分别表述为 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes` 等物理结构。若原生主键不含 tenant_id，物理 thread 键必须在该 Saver 存储内全局分隔，由服务端为 `(tenant_id, task_id, thread_id)` 建立不可歧义映射，以防不同租户的同名 thread 被原生表合并。物理键不能替代授权，目录中业务 thread 仍使用租户内唯一。应用目录的 task/run 外键解释业务归属，Saver 内部节点任务 ID 与 agent_tasks.id 无关。读、列表、写入、待写和管理入口均按 [Saver 安全验收](SECURITY_AND_TENANT_ISOLATION.md#saver-安全验收) 校验，并依据锁定版核实真实字段和 DDL。独立 schema 提供部署边界，默认方案采用受控适配层实现租户与同事务 fence 校验。原生入口无法满足时须用受控适配器或物理租户隔离。 [PostgreSQL Saver 实现](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)

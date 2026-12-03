# Harness 核心数据模型

阶段 3.1 的增量设计覆盖现有 V1.2 数据模型。下表新增/扩展字段均待后续迁移设计和实现。保留现有 [ER 图](../../database/ER_DIAGRAM.md) 和 [数据字典](../../database/DATA_DICTIONARY.md) 的领域关系。图中的每条应用内部连线均为 `(tenant_id, foreign_id)` → `(tenant_id, id)`，连线旁标出业务外键。租户本身通过 tenant_id 引用 tenants。表中唯一键和普通索引均默认前置 tenant_id。全部应用业务表使用复合主键 `(tenant_id,id)`，执行默认拒绝 RLS 和 FORCE RLS。引用带任务归属的对象时，增加 `(tenant_id,task_id,id)` 唯一目标并校验任务归属。版本字段使用单调递增整数，租约代次建议 bigint。

~~~mermaid
erDiagram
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

`execution_id` 可引用同租户其他任务创建的稳定操作凭证，按业务对象及意图授权复用。此处不强制归属同一任务。审批步骤已有申请、费用等来源关系，图仅展示 Harness 子图。Saver 实体的参考物理结构见下文，图中没有把 Saver 的节点 ID 当成应用外键。

## 表、约束和维护

所有行使用 `created_at timestamptz`，可变记录另使用 `updated_at timestamptz`。追加事件只用创建时间并禁止普通更新。下表的保留期限是建议值，正式期限由租户合同、法律保留和对账窗口共同确定。删除顺序以仍在执行、待对账、审批证据和审计引用优先，不从任务级联删除业务凭证。归档保留验证所需引用与合规最小字段。

| 表及独立理由 | 字段及引用 | 唯一键和查询索引 | 保留与敏感数据 |
| --- | --- | --- | --- |
| `agents`，复用 Agent 发布目录 | code、version、graph_ref、制品摘要及 schema_version、状态 | 唯一 code+version，索引 status+code | 活动任务及允许恢复时保留制品，保存引用和摘要 |
| `agent_sessions`，区分会话与任务期限 | user_id→users、状态、expires_at | user_id+created_at、expires_at | 会话到期后清理可删除上下文，默认建议 30 天 |
| `agent_tasks`，业务事实根与执行权 | session_id、agent_id、actor_id→users、status、version、fence、lease_owner、lease_until、deadline、thread_id、版本锁、输入结果引用、预算、取消标记；可用 previous_task_id 关联重提 | 唯一 thread_id、授权入口 dedup key（若适用），状态+期限、状态+租约、session_id+created_at | 活动保留，终态建议 180 天后归档，业务引用而非明文上下文 |
| `agent_task_events`，任务追加历史 | task_id、event_sequence、prev/current 状态、事件、操作者→users、可空 trace 引用 | 唯一 task_id+event_sequence，task_id+created_at | 与任务历史同策略，事件仅结构化原因和脱敏引用 |
| `agent_runs`，保存多次执行及版本边界 | task_id、previous_run_id、run_sequence、state、version、开始/结束/期限、制品及上下文清单、trace ID、候选结果引用 | 唯一 task_id+run_sequence，活动态的 task_id 部分唯一，task_id+created_at | 建议同任务，密钥和原始 Prompt 禁入 |
| `agent_run_events`，追加运行和节点证据 | task_id、run_id、event_sequence、状态、节点、关联 Span、模型/Prompt 版本、用量及安全原因 | 唯一 run_id+event_sequence，run_id+created_at | 脱敏明细建议 90 天，状态和必要证据依审计要求归档 |
| `agent_checkpoints`，应用恢复目录 | task_id、run_id、namespace、checkpoint_key、可空 parent_key、graph_version、schema_version、serializer_version、writer_fence、resume_state | 唯一 task_id+namespace+checkpoint_key，task_id+namespace+created_at、run_id+created_at | 活动与可恢复任务必留，终态后建议 30 天且过对账窗口才清理，引用不含完整图状态 |
| `memories`，按访问域管理生命周期 | user_id→users、可空 session_id、task_id、kind、scope_key、来源及加密内容引用、expires_at、删除标记 | 唯一 kind+scope_key，user_id+kind+expires_at、task_id+created_at | 按记忆分类保留，敏感数据加密并支持授权撤回、清理及审计 |
| `agent_tool_calls`，每次逻辑调用与凭证分离 | task_id、run_id、call_sequence、tool_id→tool_registry、可空 execution_id、状态/version、参数摘要、attempts、trace/span、next_attempt_at、结果引用 | 唯一 run_id+call_sequence，run_id+created_at、状态+next_attempt_at | 诊断建议 90 天，账本与审计按更长窗口独立保留 |
| `tool_executions`，跨调用的副作用幂等账本 | 首发 task_id、tool_id、approval_id、order_id→travel_orders 可空、operation_key、intent_hash、业务主体引用、状态与版本、执行代次与期限、供应商引用、回执引用 | 唯一 operation_key，状态+执行期限、业务对象+created_at | 至少覆盖供应商幂等窗口、重投、补偿与审计。超期保留键墓碑及最小摘要 |
| `approval_intents`，多步骤的不可变动作边界 | 可空 task_id、requester_id→users、intent_key/hash、风险、动作、参数快照密文引用、版本、策略快照、报价有效期、supersedes_id | 唯一 intent_key，task_id+created_at、supersedes_id | 审计期限独立配置。参数按授权解密，禁止进入图和外部遥测 |
| `approvals`，独立权限与决定 | approval_intent_id、task_id 可空、审批序号、指定人→users 或角色→roles、actor_id→users、状态与版本、期限、决定时间和理由 | 唯一 approval_intent_id+approval_sequence，状态+expires_at、审批人+状态 | 与审批意图同策略，限制理由及个人数据访问 |
| `outbox_events`，事务意图及可扫描发布记录 | task_id 可空、event_key、命令版本及引用、available_at、published_at、claim_until、claim_token、publish_attempts、可空消费证据 | 唯一 event_key，待发队列部分索引 available_at+claim_until，已发未处理索引 published_at | 处理完成并过重复投递窗口后归档，载荷只留引用 |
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

PostgreSQL Saver 将快照、通道值和待写缓冲分别表述为 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes` 等物理结构。键由 thread、namespace、检查点与内部运行节点等组成，具体 DDL、异步实现、恢复及版本兼容要在锁定版本后验证。应用目录的 task/run 外键解释业务归属，Saver 原生内部节点任务 ID 与 agent_tasks.id 无关。应用以租户内稳定 thread 定位并绑定数据库映射，按指定目录 ID 读取。对应用元数据、实际 Saver 存储以及读、写、列表和待写操作均需验证租户与写入代次，独立 schema 仅是部署边界。默认方案为带租户保护和同事务 fence 校验的适配层。若原生 Saver 路径无法满足同事务检查，禁止将其直接用于共享租户库，改用能强制约束的适配器或物理租户隔离。 [PostgreSQL Saver 实现](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)

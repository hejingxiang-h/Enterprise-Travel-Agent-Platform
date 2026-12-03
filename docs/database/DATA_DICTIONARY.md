# 数据字典

本设计定义逻辑表、约束与索引。物理迁移在开发阶段验证。

## 通用字段与约束

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| id | UUID | 租户表复合主键的一部分，tenants 的单列主键 |
| tenant_id | UUID | 除 tenants 外非空，外键到 tenants.id |
| created_at | TIMESTAMPTZ | 创建时间 |
| updated_at | TIMESTAMPTZ | 可变记录最后更新时间，追加型表可省略 |

每张租户表使用 PRIMARY KEY (tenant_id, id)。下文的租户表之间外键均由 (tenant_id, 字段) 引用 (tenant_id, id)。除注明可空字段外默认非空。所有租户内唯一索引均包含 tenant_id，索引定义默认以 tenant_id 为前缀，! 表示唯一，GIN 索引按词项建立并结合租户过滤。为未覆盖的外键字段补租户前缀索引。金额和币种联存，金额检查非负并校验币种及小数精度。工作流状态用受约束枚举值。预算行用锁或版本控制原子更新占用与核销。

RLS 默认拒绝，API、Worker 与 Checkpointer 从可信身份在事务内绑定 tenant 上下文，连接池归还前防止上下文泄漏。运行角色非表所有者且无 BYPASSRLS，运维与迁移角色分离。平台内置注册定义在租户开通时复制到租户作用域。审计和管理操作均按授权作用域执行。

## 组织与差旅业务

### tenants

租户。使用通用及外键索引。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| name | text | 名称 |  |
| status | text | 状态 |  |

### users

账号。查询索引为 `!subject`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| subject | text | 身份源主体 |  |
| status | text | 状态 |  |

### departments

部门。使用通用及外键索引。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| parent_id | uuid | 上级部门 | departments.id |
| name | text | 名称 |  |

### employees

员工档案。查询索引为 `!employee_no`、`!user_id`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| user_id | uuid | 关联账号可空 | users.id |
| department_id | uuid | 所属部门 | departments.id |
| grade | text | 职级 |  |
| employee_no | text | 工号 |  |

### roles

角色。查询索引为 `!code`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| code | text | 角色代码 |  |
| name | text | 名称 |  |

### permissions

权限定义。查询索引为 `!code`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| code | text | 权限代码 |  |
| resource_type | text | 资源类别 |  |

### user_roles

角色授予。查询索引为 `user_id,role_id`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| user_id | uuid | 被授权账号 | users.id |
| role_id | uuid | 授予角色 | roles.id |
| department_id | uuid | 部门范围可空 | departments.id |
| expires_at | timestamptz | 过期时间可空 |  |

### role_permissions

角色权限。查询索引为 `!role_id,permission_id`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| role_id | uuid | 角色 | roles.id |
| permission_id | uuid | 权限 | permissions.id |

### travel_policies

政策版本。查询索引为 `!code,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| code | text | 逻辑政策键 |  |
| version | int | 发布版本 |  |
| status | text | 状态 |  |
| effective_from | timestamptz | 生效时间 |  |
| effective_to | timestamptz | 失效时间可空 |  |

### policy_rules

结构化规则。查询索引为 `policy_id,priority`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| policy_id | uuid | 政策版本 | travel_policies.id |
| document_id | uuid | 证据文档可空 | knowledge_documents.id |
| selector | jsonb | 受众和行程适用条件 |  |
| priority | int | 规则优先级 |  |
| limit_amount | numeric(18,4) | 阈值 |  |
| currency | char(3) | 币种 |  |
| kind | text | 规则类型 |  |

### travel_requests

差旅申请。查询索引为 `employee_id,status`。增加候选键 `UNIQUE (tenant_id, id, budget_id)`，供流水引用。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| employee_id | uuid | 出行员工 | employees.id |
| policy_id | uuid | 核算政策版本可空 | travel_policies.id |
| status | text | 申请状态 |  |
| version | int | 并发版本 |  |
| itinerary | jsonb | 结构化行程 |  |
| estimated_amount | numeric(18,4) | 预计成本 |  |
| currency | char(3) | 币种 |  |
| rule_snapshot | jsonb | 核算规则及输入输出 |  |
| budget_id | uuid | 预算额度可空 | travel_budgets.id |

### travel_budgets

预算额度。查询索引为 `!department_id,period_start,currency`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| department_id | uuid | 预算所属部门 | departments.id |
| period_start | date | 预算周期起始 |  |
| period_end | date | 预算周期结束 |  |
| limit_amount | numeric(18,4) | 额度 |  |
| reserved_amount | numeric(18,4) | 已占用 |  |
| spent_amount | numeric(18,4) | 已核销 |  |
| currency | char(3) | 币种 |  |

### travel_budget_transactions

预算追加账本。唯一 (tenant_id, idempotency_key)，查询 (tenant_id, budget_id, created_at)。通过三列外键绑定同租户同预算的申请，币种须匹配预算。预算行加锁并在同一事务内更新余额、写入账本。同键不同参数返回冲突。核销在已有占用内转移余额，可用额可能保持不变。调整、退款以追加记录保留原交易。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| budget_id | uuid | 预算 | travel_budgets.id |
| travel_request_id | uuid | 申请 | travel_requests.id |
| transaction_type | text | 占用、释放、核销、调整或退款 |  |
| amount | numeric(18,4) | 变动绝对额 |  |
| currency | char(3) | 预算币种 |  |
| before_amount | numeric(18,4) | 变动前可用额 |  |
| after_amount | numeric(18,4) | 变动后可用额 |  |
| idempotency_key | text | 业务幂等键 |  |
| operator_id | uuid | 操作主体 | users.id |

### exchange_rates

不可变汇率历史。唯一 (tenant_id, base_currency, quote_currency, effective_at, source, version)。按业务时点查询最近已生效记录并按配置选择来源和版本。更正新增版本，申请核算快照记录所用汇率 ID、原金额、换算值及舍入策略。汇率大于零，缺失进入人工处理。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| base_currency | char(3) | 源币种 |  |
| quote_currency | char(3) | 目标币种 |  |
| exchange_rate | numeric(28,12) | 每单位源币种对应目标币种的数量 |  |
| effective_at | timestamptz | 生效时间 |  |
| source | text | 来源 |  |
| version | int | 来源修订号 |  |

### travel_orders

差旅订单。查询索引为 `!provider,provider_ref`、`request_id,status`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| request_id | uuid | 关联申请 | travel_requests.id |
| provider | text | 供应商标识 |  |
| provider_ref | text | 供应商订单号可空 |  |
| status | text | 订单状态 |  |
| kind | text | 订单种类 |  |
| amount | numeric(18,4) | 订单金额 |  |
| currency | char(3) | 币种 |  |
| quote_snapshot | jsonb | 已确认报价及过期时间 |  |

### travel_expenses

差旅费用。查询索引为 `request_id,status`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| request_id | uuid | 关联申请 | travel_requests.id |
| order_id | uuid | 可选订单 | travel_orders.id |
| amount | numeric(18,4) | 费用金额 |  |
| currency | char(3) | 币种 |  |
| status | text | 审核状态 |  |
| incurred_on | date | 发生日期 |  |

### approval_intents

待审批动作。唯一 (tenant_id, intent_key)。参数、报价、动作或锁定版本变化时新建意图，旧意图标记失效，由 Gateway 比对当前意图及摘要。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| intent_key | text | 审批意图键 |  |
| intent_hash | text | 规范化参数及版本摘要 |  |
| action_type | text | 审批动作 |  |
| requester_id | uuid | 动作发起人 | users.id |
| approval_policy_snapshot | jsonb | 策略和所需步骤快照 |  |
| supersedes_id | uuid | 上次审批意图可空 | approval_intents.id |
| superseded_at | timestamptz | 被替代的时间可空 |  |

### approvals

多级审批步骤。唯一 (tenant_id, approval_intent_id, approval_sequence)，索引 `status,expires_at`。原意图键归入 approval_intents，步骤号由 approval_sequence 表达。至少指定用户或角色之一，两者同时配置则同时满足，actor_id 记录实际决策人。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| request_id | uuid | 申请可空 | travel_requests.id |
| task_id | uuid | 任务可空 | agent_tasks.id |
| expense_id | uuid | 费用可空 | travel_expenses.id |
| actor_id | uuid | 决定者可空 | users.id |
| approval_intent_id | uuid | 审批意图 | approval_intents.id |
| approver_user_id | uuid | 指定审批人可空 | users.id |
| approver_role_id | uuid | 指定角色可空 | roles.id |
| approval_policy_snapshot | jsonb | 该步骤授权策略快照 |  |
| approval_sequence | int | 步骤顺序，从 1 开始 |  |
| action_type | text | 与意图一致的动作 |  |
| intent_hash | text | 动作参数和版本摘要 |  |
| status | text | 决定 |  |
| expires_at | timestamptz | 审批到期 |  |
| decided_at | timestamptz | 决定时间可空 |  |
| reason | text | 理由可空 |  |

## Agent 运行数据

阶段 3.1 对 Run、Tool Call、恢复记录及相关租户约束的增量设计见 [Harness 数据模型](../architecture/harness/HARNESS_ER_DIAGRAM.md)。本文保留阶段一基线，物理迁移以分阶段评审后为准。

### agents

租户 Agent 发布版本。使用 `UNIQUE(tenant_id, code, version)`。平台全局制品独立引用。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| code | text | Agent 标识 |  |
| version | int | 发布版本 |  |
| graph_ref | text | 图制品引用 |  |
| status | text | 发布状态 |  |

### agent_sessions

Agent 会话。查询索引为 `user_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| user_id | uuid | 会话所有者 | users.id |
| status | text | 状态 |  |
| expires_at | timestamptz | 清理期限可空 |  |

### agent_tasks

Agent 任务。使用 `UNIQUE(tenant_id, thread_id)`。查询索引优先前置 tenant_id，例如 `tenant_id,status,lease_until`、`tenant_id,session_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| session_id | uuid | 会话 | agent_sessions.id |
| agent_id | uuid | 固定 Agent 版本 | agents.id |
| actor_id | uuid | 发起主体 | users.id |
| thread_id | text | 租户内稳定的图线程标识 |  |
| status | text | 任务状态 |  |
| version | int | CAS 版本 |  |
| fence | bigint | 租约代次 |  |
| lease_until | timestamptz | 租约截止可空 |  |
| deadline | timestamptz | 任务截止 |  |
| version_snapshot | jsonb | 可执行版本及配置 |  |
| input_ref | text | 输入引用 |  |
| result_ref | text | 结果引用可空 |  |
| counters | jsonb | 累计预算和进度 |  |
| cancel_requested | bool | 取消请求 |  |

### agent_task_events

任务生命周期事件。使用 `UNIQUE(tenant_id, task_id, event_sequence)` 与 `UNIQUE(tenant_id, actor_id, command_id)`。命令事件须记录 actor_id 和 command_id，系统事件可以没有 command_id。创建、状态迁移和决定执行的事件与任务 CAS 更新及必要的 Outbox 在同一事务追加。无状态变更事件前后状态相同。按序号重建历史，audit_logs 继续保留治理事件。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 任务 | agent_tasks.id |
| event_type | text | 创建、迁移、恢复、重试、取消请求或终止等 |  |
| previous_status | text | 变更前状态，创建时可空 |  |
| current_status | text | 提交后的状态 |  |
| event_payload | jsonb | 脱敏原因及关联引用 |  |
| actor_id | uuid | 可信命令主体或事件操作者。无主体的系统事件可空 | users.id |
| command_id | uuid | 命令重放标识，非命令事件可空 |  |
| trace_id | uuid | 可用时关联链路，可空 | traces.id |
| event_sequence | bigint | 任务内递增序号 |  |

### agent_checkpoints

应用侧检查点目录，只保存定位、版本与发布状态。图快照、通道版本和待处理写入由 Saver 保存。使用 `UNIQUE(tenant_id, task_id, namespace, checkpoint_id)`，同线程父记录以 `(tenant_id, task_id, namespace, parent_checkpoint_id)` 复合外键关联。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 任务与线程来源 | agent_tasks.id |
| namespace | text | 图命名空间 |  |
| checkpoint_id | text | 实际 Saver 检查点标识 |  |
| parent_checkpoint_id | text | 同任务命名空间内父检查点，可空 | agent_checkpoints.checkpoint_id |
| graph_version | int | 图版本 |  |
| directory_status | text | PENDING、PUBLISHED 或 QUARANTINED |  |

### memories

Agent 记忆。使用 `UNIQUE(tenant_id, kind, scope_key)`。查询索引为 `tenant_id,user_id,kind,expires_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| user_id | uuid | 所有者 | users.id |
| session_id | uuid | 会话可空 | agent_sessions.id |
| task_id | uuid | 任务可空 | agent_tasks.id |
| kind | text | 短期长期或工作记忆 |  |
| scope_key | text | 由可信服务根据作用域主体、用途和条目标识编码 |  |
| payload | jsonb | 摘要或引用 |  |
| expires_at | timestamptz | 到期时间可空 |  |

### tool_executions

工具执行凭证。使用 `UNIQUE(tenant_id, operation_key)`，查询索引为 `tenant_id,status,created_at`。供应商支持幂等时固定供应商幂等键，同一业务意图的重试、恢复和后继 Run 沿用该键。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 首发任务 | agent_tasks.id |
| tool_id | uuid | 实际工具版本 | tool_registry.id |
| order_id | uuid | 关联订单可空 | travel_orders.id |
| approval_id | uuid | 审批步骤记录可空 | approvals.id |
| operation_key | text | 稳定幂等键 |  |
| provider_idempotency_key | text | 供应商支持时固定的幂等键，可空 |  |
| intent_hash | text | 参数摘要 |  |
| status | text | 执行结果 |  |
| attempts | int | 累计尝试 |  |
| provider_ref | text | 外部确认标识可空 |  |
| receipt_ref | text | 回执引用可空 |  |

### tool_routing_records

一次路由决策的诊断记录。索引 (tenant_id, task_id, created_at)。选中时工具名、版本与同租户定义一致，未选中时三字段均为空。候选快照只接受已授权目录生成的数据。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 任务 | agent_tasks.id |
| trace_id | uuid | 追踪索引可空 | traces.id |
| user_intent | text | 脱敏后的意图分类 |  |
| candidate_tools | jsonb | 候选工具和版本快照 |  |
| rerank_scores | jsonb | 按工具及版本保存得分、排名与评分版本 |  |
| selected_tool | text | 最终提议工具可空 |  |
| selected_version | int | 对应版本可空 |  |
| selected_tool_id | uuid | 实际注册定义可空 | tool_registry.id |
| selection_reason | text | 决策原因或失败分类 |  |

### skill_executions

Skill 执行。查询索引为 `task_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 归属任务 | agent_tasks.id |
| skill_id | uuid | Skill 版本 | skill_registry.id |
| status | text | 执行状态 |  |
| result | jsonb | 结果及工具执行引用 |  |

### outbox_events

持久派发记录。使用 `UNIQUE(tenant_id, event_key)`。跨租户调度扫描另受窄权限入口约束。

3.3-A 使用数据库时间生成 created_at 和 available_at。待发、领取到期和已发布分别使用租户前置部分索引。运行角色只可读取及写入本租户初始意图，派发元数据由数据库默认值初始化。Relay 领取及更新权限待 3.3-B。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 目标任务可空 | agent_tasks.id |
| event_key | text | 去重键 |  |
| kind | text | 事件类型 |  |
| payload | jsonb | 事件版本及目标引用 |  |
| aggregate_type | text | 聚合类型，本阶段为 TASK |  |
| aggregate_id | uuid | 聚合标识，TASK 须与 task_id 一致 |  |
| schema_version | int | 事件契约版本，初次派发为 1 |  |
| status | text | PENDING、PUBLISHING、PUBLISHED 或 FAILED |  |
| available_at | timestamptz | 下次投递时间 |  |
| published_at | timestamptz | 发布确认可空 |  |
| publish_attempts | int | 已记录的发布尝试次数，默认 0 |  |
| last_error_code | text | 可空结构化发布错误码 |  |
| claimed_by | text | 可空 Relay 实例标识 |  |
| claim_until | timestamptz | 可空领取截止时间 |  |
| claim_token | uuid | 可空领取令牌 |  |

## 注册中心

### mcp_servers

MCP 服务版本。查询索引为 `!code,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| code | text | 服务名 |  |
| version | int | 配置版本 |  |
| endpoint | text | 已审核地址 |  |
| transport | text | 传输协议 |  |
| secret_ref | text | 凭据引用可空 |  |
| status | text | 发布状态 |  |
| health | jsonb | 最近健康状态 |  |

### tool_registry

Tool 版本。查询索引为 `!name,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| name | text | 工具名 |  |
| version | int | 契约版本 |  |
| category | text | 分类 |  |
| description | text | 描述 |  |
| input_schema | jsonb | 输入契约 |  |
| output_schema | jsonb | 输出契约 |  |
| permission_id | uuid | 调用权限 | permissions.id |
| risk | text | 风险等级 |  |
| timeout_ms | int | 超时 |  |
| retry_policy | jsonb | 重试策略 |  |
| idempotency | jsonb | 幂等策略 |  |
| handler_ref | text | 处理器标识 |  |
| mcp_server_id | uuid | 远程服务版本可空 | mcp_servers.id |
| status | text | 发布状态 |  |

### skill_registry

Skill 版本。查询索引为 `!name,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| name | text | Skill 名称 |  |
| version | int | 版本 |  |
| category | text | 分类 |  |
| permission_id | uuid | 执行权限 | permissions.id |
| input_schema | jsonb | 输入契约 |  |
| output_schema | jsonb | 输出契约 |  |
| dependencies | jsonb | 经验证的工具版本范围 |  |
| definition | jsonb | 审核的步骤 |  |
| status | text | 发布状态 |  |

### model_registry

Model 版本。查询索引为 `!provider,name,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| provider | text | 供应方 |  |
| name | text | 模型标识 |  |
| version | text | 配置快照版本 |  |
| config | jsonb | 能力窗口价格和路由配置 |  |
| secret_ref | text | 凭据引用 |  |
| status | text | 发布状态 |  |
| embedding_dimension | int | 随模型版本发布的正整数维度，非 Embedding 模型可空 |  |

### prompt_versions

Prompt 版本。查询索引为 `!name,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| name | text | 模板名 |  |
| version | int | 发布版本 |  |
| template | text | 模板内容 |  |
| content_hash | text | 内容摘要 |  |
| status | text | 发布状态 |  |

## 知识库

### knowledge_documents

知识文档版本。查询索引为 `!document_key,version`、`status,effective_from`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| policy_id | uuid | 关联政策可空 | travel_policies.id |
| document_key | text | 逻辑文档键 |  |
| version | int | 文档版本 |  |
| title | text | 标题 |  |
| source_uri | text | 来源 |  |
| blob_ref | text | 私有原件引用 |  |
| content_hash | text | 文件校验和 |  |
| acl | jsonb | 资源受众 |  |
| effective_from | timestamptz | 生效时间 |  |
| effective_to | timestamptz | 失效时间可空 |  |
| active_index_version | text | 查询索引版本可空 |  |
| status | text | 接入及发布状态 |  |

### document_processing_jobs

异步文档处理运行。唯一 (tenant_id, document_id, index_version)，索引 (tenant_id, status, updated_at)。解析及 OCR 进展属于任务，当前可检索版本由文档指针确定。Chunk 数、原件信息和文本从源表读取。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| document_id | uuid | 文档版本 | knowledge_documents.id |
| parser_version | text | 解析流水线版本 |  |
| index_version | text | 目标索引版本 |  |
| embedding_model_id | uuid | 固定的 Embedding 模型版本 | model_registry.id |
| embedding_dimension | int | 对应模型版本的维度 |  |
| status | text | 任务状态 |  |
| ocr_status | text | 未需求、待执行、运行、成功或失败 |  |
| error_category | text | 最近失败分类可空 |  |
| retry_count | int | 累计重试 |  |
| quality_result | jsonb | 置信度、验收和人工复核结果可空 |  |
| publish_status | text | 未发布、发布失败或发布成功 |  |

### document_chunks

文档片段。查询索引为 `!document_id,index_version,ordinal`、`GIN(lexemes)`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| document_id | uuid | 文档版本 | knowledge_documents.id |
| embedding_model_id | uuid | 向量模型版本 | model_registry.id |
| index_version | text | 索引版本 |  |
| ordinal | int | 片段序号 |  |
| locator | jsonb | 页码及表格坐标 |  |
| text | text | 片段正文 |  |
| content_hash | text | 片段摘要 |  |
| lexemes | tsvector | 文本索引 |  |
| embedding | vector | 非空，实际维度须等于 embedding_dimension |  |
| embedding_dimension | int | 正整数，与处理任务绑定 |  |

### rag_retrievals

检索记录。查询索引为 `task_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| task_id | uuid | 运行任务可空 | agent_tasks.id |
| trace_id | uuid | 追踪可空 | traces.id |
| query_hash | text | 请求摘要 |  |
| result_refs | jsonb | 证据定位排名和过滤摘要 |  |
| index_version | text | 索引版本 |  |

## 可观测性与审计

### traces

链路索引。查询索引为 `!otel_trace_id`、`task_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| otel_trace_id | char(32) | 传播的 OTel 标识 |  |
| task_id | uuid | 任务可空 | agent_tasks.id |
| actor_id | uuid | 主体可空 | users.id |
| status | text | 链路结果 |  |
| ended_at | timestamptz | 结束时间可空 |  |

### spans

链路片段索引。查询索引为 `!trace_id,otel_span_id`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| trace_id | uuid | 链路索引 | traces.id |
| parent_id | uuid | 父片段可空 | spans.id |
| otel_span_id | char(16) | OTel 片段标识 |  |
| model_id | uuid | 模型版本可空 | model_registry.id |
| prompt_id | uuid | Prompt 版本可空 | prompt_versions.id |
| kind | text | 片段类型 |  |
| duration_ms | bigint | 耗时 |  |
| attributes | jsonb | 脱敏计量和链接 |  |

### audit_logs

审计事件。查询索引为 `task_id,created_at`、`resource_ref,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| actor_id | uuid | 操作主体可空 | users.id |
| task_id | uuid | 关联任务可空 | agent_tasks.id |
| event_type | text | 事件类型 |  |
| resource_ref | text | 资源类型和标识 |  |
| decision | text | 决策结果 |  |
| detail | jsonb | 脱敏状态变更 |  |

## 评测

### evaluation_datasets

评测集版本。查询索引为 `!name,version`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| name | text | 数据集名称 |  |
| version | int | 版本 |  |
| status | text | 发布状态 |  |

### evaluation_cases

评测用例。查询索引为 `!dataset_id,case_key`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| dataset_id | uuid | 数据集版本 | evaluation_datasets.id |
| case_key | text | 用例键 |  |
| fixture | jsonb | 脱敏输入与预期 |  |
| rubric | jsonb | 断言与量表 |  |

### evaluation_runs

评测运行。查询索引为 `dataset_id,created_at`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| dataset_id | uuid | 数据集 | evaluation_datasets.id |
| baseline_id | uuid | 对照运行可空 | evaluation_runs.id |
| status | text | 运行状态 |  |
| snapshot | jsonb | 版本与基线 |  |
| summary | jsonb | 聚合结果 |  |

### evaluation_results

单用例结果。查询索引为 `!run_id,case_id`。

| 字段 | 类型 | 含义 | 引用 |
| --- | --- | --- | --- |
| run_id | uuid | 评测运行 | evaluation_runs.id |
| case_id | uuid | 评测用例 | evaluation_cases.id |
| task_id | uuid | 同租户运行任务可空 | agent_tasks.id |
| score | jsonb | 得分与断言 |  |
| review | jsonb | 人工评审可空 |  |

## 预算与向量约束

流水的申请和预算 ID 均非空。三列外键要求申请已绑定同一租户的同一预算，预算独立外键保证预算归属。已有流水时，禁止删除对应申请、预算或直接改绑预算。追加流水保留历史。 [PostgreSQL 复合外键文档](https://www.postgresql.org/docs/current/ddl-constraints.html#DDL-CONSTRAINTS-FK)

处理任务锁定文档、索引版本、模型版本及维度，Chunk 通过复合外键继承此组合，并用 vector_dims 检查实际维度。模型发布后维度不可更改。精确检索与任何向量索引按 `(tenant_id, index_version, embedding_model_id, embedding_dimension)` 隔离，同维度的不同模型版本也各用独立索引。查询使用该索引对应的模型及维度，结合授权和发布指针过滤。后续 HNSW 可按这组键建立部分索引，在索引表达式中转换为固定的 `vector(n)`，或采用独立分区。模型或维度替换走新索引版本、回填、回归和发布指针切换。具体维度待模型选型。 [pgvector 维度与索引说明](https://github.com/pgvector/pgvector#can-i-store-vectors-with-different-dimensions-in-the-same-column)

租户表的 `!` 简写均展开为 `UNIQUE (tenant_id, …)`。显式候选键和主键遵循同一规则，租户根表独立使用 id。

## PostgreSQL 约束示例

以下 SQL 以已存在相应列和主键的逻辑表为前提，供迁移设计和集成验收使用。

~~~sql
ALTER TABLE employees
    ADD CONSTRAINT employees_department_fk
    FOREIGN KEY (tenant_id, department_id) REFERENCES departments (tenant_id, id);

ALTER TABLE travel_orders
    ADD CONSTRAINT travel_orders_request_fk
    FOREIGN KEY (tenant_id, request_id) REFERENCES travel_requests (tenant_id, id);

ALTER TABLE document_chunks
    ADD CONSTRAINT document_chunks_document_fk
    FOREIGN KEY (tenant_id, document_id) REFERENCES knowledge_documents (tenant_id, id);

ALTER TABLE agents ADD CONSTRAINT agents_tenant_code_version_uk
    UNIQUE (tenant_id, code, version);
ALTER TABLE agent_tasks ADD CONSTRAINT agent_tasks_thread_uk
    UNIQUE (tenant_id, thread_id);
ALTER TABLE agent_task_events
    ADD CONSTRAINT agent_task_events_actor_fk
    FOREIGN KEY (tenant_id, actor_id) REFERENCES users (tenant_id, id),
    ADD CONSTRAINT agent_task_events_sequence_uk UNIQUE (tenant_id, task_id, event_sequence),
    ADD CONSTRAINT agent_task_events_command_uk UNIQUE (tenant_id, actor_id, command_id),
    ADD CONSTRAINT agent_task_events_command_actor_ck CHECK (command_id IS NULL OR actor_id IS NOT NULL);
ALTER TABLE memories ADD CONSTRAINT memories_scope_uk
    UNIQUE (tenant_id, kind, scope_key);
ALTER TABLE agent_checkpoints
    ADD CONSTRAINT agent_checkpoints_saver_uk UNIQUE (tenant_id, task_id, namespace, checkpoint_id),
    ADD CONSTRAINT agent_checkpoints_parent_fk FOREIGN KEY (tenant_id, task_id, namespace, parent_checkpoint_id)
        REFERENCES agent_checkpoints (tenant_id, task_id, namespace, checkpoint_id);
ALTER TABLE outbox_events ADD CONSTRAINT outbox_events_key_uk
    UNIQUE (tenant_id, event_key);
ALTER TABLE tool_executions ADD CONSTRAINT tool_executions_operation_uk
    UNIQUE (tenant_id, operation_key);
ALTER TABLE approval_intents ADD CONSTRAINT approval_intents_key_uk
    UNIQUE (tenant_id, intent_key);
ALTER TABLE approvals ADD CONSTRAINT approvals_sequence_uk
    UNIQUE (tenant_id, approval_intent_id, approval_sequence);
ALTER TABLE approvals ADD CONSTRAINT approvals_assignee_ck
    CHECK (approval_sequence > 0 AND
        (approver_user_id IS NOT NULL OR approver_role_id IS NOT NULL));
ALTER TABLE travel_budget_transactions ADD CONSTRAINT budget_transactions_key_uk
    UNIQUE (tenant_id, idempotency_key);

ALTER TABLE travel_requests ADD CONSTRAINT travel_requests_budget_binding_uk
    UNIQUE (tenant_id, id, budget_id);
ALTER TABLE travel_budget_transactions
    ALTER COLUMN travel_request_id SET NOT NULL,
    ALTER COLUMN budget_id SET NOT NULL,
    ADD CONSTRAINT budget_transactions_request_budget_fk
        FOREIGN KEY (tenant_id, travel_request_id, budget_id)
        REFERENCES travel_requests (tenant_id, id, budget_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    ADD CONSTRAINT budget_transactions_budget_fk
        FOREIGN KEY (tenant_id, budget_id) REFERENCES travel_budgets (tenant_id, id)
        ON DELETE RESTRICT;

ALTER TABLE model_registry
    ADD CHECK (embedding_dimension > 0),
    ADD UNIQUE (tenant_id, id, embedding_dimension);
ALTER TABLE document_processing_jobs
    ALTER COLUMN embedding_model_id SET NOT NULL,
    ALTER COLUMN embedding_dimension SET NOT NULL,
    ADD FOREIGN KEY (tenant_id, embedding_model_id, embedding_dimension)
        REFERENCES model_registry (tenant_id, id, embedding_dimension),
    ADD UNIQUE (tenant_id, document_id, index_version, embedding_model_id, embedding_dimension);
ALTER TABLE document_chunks
    ALTER COLUMN embedding SET NOT NULL,
    ALTER COLUMN embedding_model_id SET NOT NULL,
    ALTER COLUMN embedding_dimension SET NOT NULL,
    ADD CHECK (embedding_dimension > 0 AND vector_dims(embedding) = embedding_dimension),
    ADD FOREIGN KEY (tenant_id, document_id, index_version, embedding_model_id, embedding_dimension)
        REFERENCES document_processing_jobs
            (tenant_id, document_id, index_version, embedding_model_id, embedding_dimension);

ALTER TABLE travel_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE travel_orders FORCE ROW LEVEL SECURITY;
CREATE POLICY travel_orders_tenant_policy ON travel_orders TO app_runtime
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
~~~

运行角色通过参数化调用 set_config('app.tenant_id', 已验证的租户 UUID, true) 在事务内绑定租户。缺失或空上下文拒绝访问。每次事务重新绑定，回池前回滚未完成事务并清理会话状态，任何写路径禁止设置会话级租户值。Worker 消息只作定位提示，从受限派发记录验证任务归属，再按真实租户开事务。Checkpointer 对读取、待处理写入、列表和删除使用相同边界；若 Saver 自有连接无法继承上下文，适配器必须在该连接的事务内独立绑定或采用经评审的隔离存储，具体实现待验证。连接池复用、跨租户复合 FK 和缺失上下文均需负向用例。

## 生命周期和一致性

- 业务及审计记录按租户的法规和财务保留期保留。组织和账号先停用，策略按版本下线。审计追加写，撤销和补偿记录后续事件。
- Agent Task 终态后分层清理检查点、工具敏感负载和记忆。活跃任务、人工等待和未决订单受保留保护。终态前检查悬挂副作用。已发布 Outbox 在重投窗口后清理，生产者和消费者按事件键去重。
- Agent Checkpoint 表保存应用恢复目录，图状态由 PostgreSQL Saver 持久化。安装版本的物理表及租户边界待验证，线程由 task ID 派生。Saver 每条访问路径均须校验可信租户、线程归属及图版本，具体物理实现待验证。完整的任务历史写 agent_task_events，治理审计继续写 audit_logs。
- 知识文档先撤销可见性再清除索引和原件。历史证据保留允许公开的定位摘要。Trace/Span 表保存可关联索引，遥测后端保存详细载荷。清理 Trace 前解除可选的历史引用。
- 冻结发布版本供运行追溯。外部引用、审批、评测同数据集约束与订单申请归属由应用事务检查，实施阶段评估是否追加复合 FK。
- 各类保留期、备份留存、脱敏及租户退出删除周期列为待决策。清理采用批次，考虑依赖顺序、法律保留和审计。

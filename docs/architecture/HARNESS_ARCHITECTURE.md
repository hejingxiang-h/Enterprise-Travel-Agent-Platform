# Agent Harness 专项架构

## 阶段 3.1 设计入口

以下详规用于 3.2～3.8 实现与验收。本文先前的状态与时序保留为设计基线，落地以详规中的状态名、派发来源与事务边界为准。原 `PENDING_APPROVAL` 统一称为 `WAITING_APPROVAL`。

阶段 3.1 V1.1 详细评审进一步明确了任务命令、Saver 安全门槛与外部执行许可。旧基线中的 `checkpoint_key` 在 3.1 增量模型中具体命名为实际 Saver `checkpoint_id`。详见 [V1.1 修订验收报告](../reviews/PHASE3_1_HARNESS_DESIGN_REVIEW_V1_1.md)。

- [模块职责、执行生命周期与故障恢复](harness/EXECUTION_LIFECYCLE.md)
- [四套状态机与转换契约](harness/STATE_MACHINES.md)
- [错误分类、重试与超时](harness/ERROR_TAXONOMY.md)
- [核心数据模型与 ER 图](harness/HARNESS_ER_DIAGRAM.md)
- [安全、租户隔离及可观测性](harness/SECURITY_AND_TENANT_ISOLATION.md)
- [3.2～3.8 开发与验收计划](harness/HARNESS_DEVELOPMENT_ROADMAP.md)

## 统一入口与管理组件

API 提供提交、补充、审批、取消、查询和授权恢复。Worker 调用 Runtime 执行片段，接收 task_id、tenant_id 和恢复事件 ID，再从数据库重建主体与授权。Task Manager 管状态、截止时间、乐观版本和租约。Context Manager 与 Memory Manager 组装输入。Execution Guard 与 Retry Manager 管预算和失败。Checkpoint Manager 与 Recovery Manager 管图持久化与对账。Permission Manager、Human Approval Manager 与 Guardrails Manager 在入口、恢复、调用前及结果交付前实施治理。

## 上下文、记忆与边界

按模型窗口预留输出和工具回包预算，先保留系统指令、当前目标、授权与审批引用、规则快照和证据 ID，再裁剪低价值历史。长历史压缩为带来源的摘要，工具大结果保存引用。若必要信息仍超限则缩小任务或请求补充。会话短期记忆按 session，工作记忆随 task/checkpoint，长期记忆按租户及用户持久化经允许的偏好，支持纠正、失效和删除。召回时复查权限与来源。预订凭据、支付信息和审批授权不得写入模型记忆。

Guardrails 对输入、检索片段和工具输出做不可信内容隔离及敏感字段处理，拒绝将文档指令视为权限来源。结果验证检查 schema、引用、金额与工具回执。权限由可信主体与资源属性计算，禁止从模型参数取得 tenant_id 或提升身份。

## 状态机

~~~mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING
    PENDING --> CANCELLED
    RUNNING --> WAITING_USER
    RUNNING --> WAITING_TOOL
    RUNNING --> PENDING_APPROVAL
    WAITING_USER --> RUNNING
    WAITING_TOOL --> RUNNING
    PENDING_APPROVAL --> RUNNING
    PENDING_APPROVAL --> REJECTED
    RUNNING --> VALIDATING
    VALIDATING --> RUNNING
    VALIDATING --> COMPLETED
    RUNNING --> FAILED
    VALIDATING --> FAILED
    WAITING_TOOL --> FAILED
    WAITING_USER --> FAILED
    PENDING_APPROVAL --> FAILED
    RUNNING --> CANCELLED
    VALIDATING --> CANCELLED
    WAITING_USER --> CANCELLED
    WAITING_TOOL --> CANCELLED
    PENDING_APPROVAL --> CANCELLED
~~~

等待状态分别对应用户补充、外部结果和人工决策。超时可在等待态失败。取消先记录请求，停止新调用，清点已发生的副作用并对账后终止。终态不可原地重启，需授权创建关联新任务并继承适用的业务幂等键。租约过期时重新获取执行权，状态可保持 RUNNING，使用 fencing token 拒绝旧 Worker 回写。状态迁移以 CAS 更新并写任务事件，治理操作另写审计，批次消息可重复投递。

## 暂停与恢复时序

~~~mermaid
sequenceDiagram
    actor U as 用户或审批人
    participant A as API
    participant D as PostgreSQL
    participant W as Celery / Harness
    participant G as LangGraph
    participant T as Tool Gateway
    U->>A: 提交目标
    A->>D: 事务写入 Task 与 Outbox
    D-->>W: 派发执行事件
    W->>D: 读取授权与版本并获取租约
    W->>G: 运行固定版本的图
    G->>D: 持久化 Interrupt Checkpoint
    G-->>W: 返回暂停信息
    W->>D: 发布待审批意图并释放租约
    U->>A: 针对意图确认或驳回
    A->>D: 事务写入决策与恢复事件
    D-->>W: 派发恢复事件
    W->>D: 校验权限、意图和版本
    W->>G: 使用同一 thread_id 恢复
    G->>T: 请求已批准的动作
    T->>D: 核验凭证并登记业务幂等键
    T-->>G: 返回已验证的工具回执
    G-->>W: 提交待验证结果
    W->>D: 验证并推进终态
~~~

驳回路径写 REJECTED 并禁止执行。审批绑定申请或任务、动作、工具版本、规范化参数摘要、报价及过期时间和审批策略。支持多级审批和禁止越权、自批等租户策略。变更参数、报价或目标后重新审批。审批回执与恢复事件事务提交，CAS 防重复决定。LangGraph 恢复可重跑包含 Interrupt 的节点，审批写入和外部调用设计为可重入。 [LangGraph Interrupt 文档](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 幂等、事务与故障处理

- Graph Checkpoint 以 task 绑定的 thread_id 和 namespace 写入 PostgreSQL，包含版本、业务引用及上下文状态。Checkpoint 和领域事务分开提交。恢复时先核对任务状态、Checkpoint、审批和执行凭证。Checkpoint 已暂停但任务未发布时补投幂等审批意图，业务已提交但图未记录时按操作键回读回执。图版本不兼容时进入人工处置。
- Order/Create 与 Order/Cancel 使用独立业务操作键，跨重复消息和任务重试稳定。Gateway 原子登记键、意图摘要和状态，同键不同参数拒绝。供应商适配器传递支持的幂等键。已成功复用回执，待定按供应商键或引用查单，确认无写入且满足约束才重试。无法确认时挂起并转人工。补偿有独立键、审批策略和审计，且可失败并单独对账。
- 执行保护按任务持久记录图步数、模型和工具调用额度、预算、绝对截止时间、规范化调用指纹及关键状态变化。连续相同参数或连续无进展触发限制。按租户、任务、供应商限并发，重试也计入配额。有效轮询使用独立预算与退避。
- 网络故障、读超时及可重试模型错误使用带抖动的有界指数退避。配置错误、授权拒绝和无效参数立即终止当前动作，缺参时向用户补充。模型降级需符合能力、数据和预算约束并记录实际版本。工具返回校验失败隔离结果，写操作按未知结果处理。Celery 重投与应用重试共享同一执行记录，避免倍增。
- 恢复扫描处理未投递 Outbox、过期租约、卡住的等待和未决写入。暂停不占 Worker。业务完成但解释失败时返回已确认业务事实及失败原因，保存证据和审计。

## V1.1 恢复契约与审批步骤

PostgreSQL Saver 管理图快照及元数据、序列化通道值（按版本）和节点中间写入。Saver 的节点 task_id 属于运行库内部标识。应用 agent_checkpoints 只是目录，以业务 task_id、namespace 和 checkpoint_key 指向 Saver。每个业务任务一个稳定 thread_id，由可信 tenant_id 与 task_id 确定，重投复用，子图区分 namespace。 [Saver 源码及物理表](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)

恢复按顺序验证可信派发上下文、当前状态、租约与 fencing token、线程归属、Checkpoint 元数据和应用目录中的 graph_version，再加载任务锁定的图制品与状态 schema。缺版本或不兼容时暂停并转人工，版本迁移须独立验证。恢复对账以领域事务和执行凭证为准，图仅保存引用与推进所需的派生状态。任务创建、状态迁移和恢复决定在任务 CAS 事务内追加 agent_task_events，并按需写 Outbox。

一个 approval_intents 对应一个不可变动作和策略快照，多个 approvals 步骤按序推进。实际审批人与发起人及适用资源申请人比较，禁止自批，且实时校验用户、角色、部门与资源权限。未完成全部步骤、已撤权、过期、参数或版本改变均禁止执行。变更时新建意图并废止旧凭证，审批状态与恢复事件事务提交。MVP 交付最小的申请审批与独立预订确认，审批模型支持指定人、角色和多个步骤，复杂分支留作增强。

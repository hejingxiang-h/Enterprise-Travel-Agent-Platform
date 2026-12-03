# Harness 模块、生命周期与恢复

后端继续作为模块化单体统一交付。FastAPI 接收操作，Celery 管派发和 Worker 进程，LangGraph 管图节点、条件边和 Interrupt。Harness 管授权、用量、运行状态和恢复，所有入口共用控制契约，所有工具经 Tool Gateway。PostgreSQL 是任务、审批、回执和调度意图的事实来源。Redis 服务于消息、短期结果及可再生限流，不承担业务终态。Vue 3/TypeScript 读取授权任务与事件视图。Compose 保持现有网络隔离，私有化部署可替换基础设施适配器。

## 模块契约

| 模块 | 输入 | 输出及责任 | 依赖 |
| --- | --- | --- | --- |
| Agent Runtime | 已授权任务、固定制品、运行上下文、恢复指针 | 从版本端口加载/初始化图，产生候选结果、Interrupt 或结构化故障，结束时释放运行资源 | Graph Port、Context、State、Checkpoint、Guard、模型和 Tool Gateway 端口 |
| Task Manager | 提交、查询、暂停、取消、恢复命令及可信主体 | 任务视图、命令回执、等待/终态推进及派发事件 | State、权限端口、事务仓储、Outbox |
| Context Manager | 会话、任务、用户、租户、模型窗口及访问策略 | 版本化引用与预算组成执行上下文。预留输出及工具回包容量，先保留目标、授权引用、规则与证据，再裁剪历史和引用大结果 | Memory、身份、模型目录、预算 |
| Memory Manager | 可信主体、租户和目的、可写候选 | 有权限的短期/长期/工作记忆引用，执行更正、到期和删除 | 租户仓储、授权端口、内容分类 |
| State Manager | 当前版本、命令、有效执行权、图局部结果 | 转换校验、CAS 与状态事件；图状态和业务任务状态各自有版本 | 事务仓储、状态规范、Saver 端口 |
| Checkpoint Manager | task/run/thread、namespace、fence、图状态或恢复命令 | 保存和读取检查点，验证图制品、schema、序列化版本、归属与目录协调水位 | PostgreSQL Saver、目录、租约端口 |
| Loop Guard | 跨重试累计计数、规范化工具指纹、状态进展摘要 | 调用许可或终止，限制轮数、LLM/Tool/MCP 次数、重复工具参数及连续无进展 | 预算存储、版本化策略 |
| Timeout Manager | DB 绝对期限、运行预算、调用超时策略 | 每层截止与取消信号，处理审批到期和到期扫描 | 时钟、事务仓储、运行端口 |
| Retry Manager | 结构化错误、回执、剩余次数与截止 | 修复、重试、对账或终止决定和下次执行时间 | 错误策略、计数、Outbox |
| Idempotency Manager | 权威业务意图、操作键、参数摘要、有效租约 | 首发许可、已有回执、等待、冲突或对账决定 | Gateway、执行凭证、授权与租约 |
| Human Approval Manager | 动作快照、风险、资格策略、授权决策 | 审批步骤、到期或撤销记录、可重验恢复事件 | 审批仓储、权限、审计、Outbox |
| Recovery Manager | 未派发记录、失效租约、未决调用、检查点和人工命令 | 接管、恢复、外部对账、补偿、降级或人工接管决定 | Checkpoint、State、领域/供应商读端口、幂等、Outbox |
| Observability Manager | 脱敏结构化阶段事件与证据引用 | Trace、Span、指标、审计关联，异步导出 | OpenTelemetry 端口及后续 Langfuse/Prometheus 适配器 |

认证和权限由应用服务在入口与正在执行的动作边界计算，图只能提议后续动作。预算在派发模型或工具前以数据库原子方式预留，返回后按实际消耗结算，未知消耗按上限占用直至对账。重试也消耗额度。计算进展指纹排除时间戳与日志等噪声，合法轮询使用独立次数和退避。

## 创建到完成

~~~mermaid
sequenceDiagram
    actor U as 员工
    participant A as API 与 Task Manager
    participant P as PostgreSQL
    participant O as Outbox Relay
    participant C as Celery 与 Redis
    participant H as Worker 与 Harness
    participant G as LangGraph
    participant T as Tool Gateway
    U->>A: 提交授权请求
    A->>P: 事务写 Task、事件和 Outbox
    A-->>U: 返回 Task ID 和版本
    O->>P: 认领到期 Outbox
    O->>C: 发布事件标识
    C-->>O: Broker 接收响应
    O->>P: CAS 标记已发布
    C->>H: 至少一次投递执行片段
    H->>P: 查可信派发记录并获取租约
    H->>G: 启动固定版本图
    G->>T: 通过受控端口提议工具
    T->>P: 授权、操作凭证和副作用防重检查
    T-->>G: 返回受验证的回执引用或等待原因
    G-->>H: 候选结果和证据
    H->>P: 校验及 CAS 推进终态与事件
    U->>A: 按授权查询任务及证据
~~~

## 审批等待与恢复

~~~mermaid
sequenceDiagram
    actor U as 审批人
    participant A as 审批服务
    participant H as Harness
    participant G as LangGraph
    participant P as PostgreSQL 领域库与 Saver
    participant T as Tool Gateway
    H->>G: 运行已固定的图
    G->>P: 保存 Interrupt Checkpoint
    G-->>H: 中断描述与检查点键
    H->>P: 原子发布等待状态、目录及审批命令引用，释放租约
    U->>A: 以当前意图版本决策
    A->>P: 重验权限与快照，事务写决定、审计及 Outbox
    alt 通过且仍然有效
        P-->>H: Outbox 经 Celery 派发恢复
        H->>P: 新租约、线程归属、版本与审批复验
        H->>G: 原线程恢复到指定中断
        G->>T: 提议已批准动作
        T->>P: 执行许可前重验摘要和版本
    else 驳回、失效或过期
        A->>P: 驳回、终止或发布重新规划命令
        Note over H,T: 原凭证无法取得执行许可
    end
~~~

图从包含 Interrupt 的节点起点恢复，审批前的操作须可重入。外部写只能在令牌复验和持久化许可之后。审批等待释放 Worker 和有效执行租约。审批过期由应用扫描治理，图 Interrupt 本身可无限等待。 [LangGraph Interrupt](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 崩溃、接管与对账

~~~mermaid
sequenceDiagram
    participant W as 旧 Worker
    participant P as PostgreSQL
    participant S as 恢复扫描与 Relay
    participant N as 新 Worker
    participant X as 供应商读接口
    W->>P: 取得 fence n，持久化执行许可
    Note over W,P: 外部请求可能已离开进程，旧 Worker 崩溃
    S->>P: 检测到期租约及未结执行，写恢复 Outbox
    S->>N: 通过 Celery 派发恢复事件
    N->>P: 原子接管，取得 fence n+1
    W-->>P: 旧写入被拒绝
    N->>P: 校验线程、版本、审批和许可状态
    opt 存在未知结果
        N->>X: 按供应商键或外部引用查单
        X-->>N: 已成功、确认未执行或仍未知
        N->>P: 记录对账证据和后续决定
    end
    N->>P: 按已确认回执续跑，或暂停并转人工
~~~

**事务与派发。** 命令事务锁定业务根，CAS 写状态、追加事件并插入唯一 Outbox。Relay 用短事务和 `SKIP LOCKED` 认领到期记录，再在事务外发布。发布返回成功后按认领令牌写 `published_at`。发布前崩溃由认领超时接续，发布后未标记则可能重复。消费者重新验证当前状态和执行权，记录稳定派发事件回执。对已标记但未推进的任务扫描重派，限定次数、间隔和人工告警，因此 Broker 的短期丢失不会使业务意图失踪。Celery Result Backend 仅作诊断。保留全局 `task_reject_on_worker_lost=false`，单任务策略须经过幂等验收。

**租约与写入围栏。** 使用 DB 时钟和任务行原子授予 `lease_owner/lease_until/fence`。过期接管或授权撤销递增 fence。续约要求 owner、fence 匹配且旧租约尚有效，失败立即停止授权新调用。更新 Run、Tool Call、回执、检查点目录、业务状态之前锁任务根并验证 owner、fence、到期和预期版本，再同事务写子表。跨任务的相同业务意图另锁幂等记录，使用其独立执行代次。建议固定锁顺序 Task → Run → 审批意图 → 执行凭证，涉及多个任务按租户内 ID 排序。业务发送授权必须先持久化，DB fence 无法撤回已外发请求。

**业务幂等。** Gateway 从租户、操作域、业务对象和不可变意图派生稳定 `operation_key`，重投、同意图后继 Run 和任务重试沿用。由 `(tenant_id, operation_key)` 唯一约束仲裁，另存规范化参数摘要防键冲突。账本状态为 RESERVED、IN_FLIGHT、SUCCEEDED、FAILED_CONFIRMED、UNKNOWN 或 COMPENSATED。IN_FLIGHT 提交后才调用外部；崩溃后先查询。成功回读已验证回执。确认未发出或供应商确认未执行且审批依然有效，才允许取得下一代执行权。仍未知则保留锁定意图并转人工。供应商支持时传同一供应商幂等键。没有可靠查询或幂等契约时，禁止自动重放未知写。补偿使用独立意图和键，另核授权、审批与审计。建立调用超时、取消请求、执行许可竞态的故障回归。

**Checkpoint。** Saver 保存图快照、版本化通道值、通道版本、元数据及节点中间写入。目录仅存应用协调引用。采用每个 task 一个稳定 thread，命名空间区分子图，run 追踪来源。恢复顺序为验证可信任务和租约、读取指定目录、安全重验图制品/状态 schema/序列化协议、核对业务回执/审批，再加载快照。禁止依赖最新一条无归属快照。已提交业务而图未记账，以业务回执回填；Saver 已提交而应用目录未登记，验证写入代次并按唯一检查点键补登记；过期代次的未发布快照隔离处理。应用库与 Saver 采用同 PostgreSQL 服务但分别提交，依靠可重放对齐。Saver 后端选择与原生表核验见数据模型。 [PostgreSQL Saver 源码](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)

**取舍。** 事务 Outbox 轮询可在现有 PostgreSQL/Celery 落地，代价是扫描负载和有限延迟。CDC 延迟较低但需要日志订阅与运维栈，留作扩展。进程内 Saver 适合可抛弃开发测试，Redis 单独存储无法提供当前要求的恢复事实链。若 PostgreSQL Saver 无法实现可靠租户与写入围栏，则通过 Saver 端口引入受控适配器或隔离部署。模型降级切换只发生在兼容的受控边界，仍需满足数据出境、模型能力、预算和版本可追溯约束。

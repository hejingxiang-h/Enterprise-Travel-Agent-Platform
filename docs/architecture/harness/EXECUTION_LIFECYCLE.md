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

## 3.2 任务 API 命令契约

| 接口 | 输入和授权边界 | 输出或状态约束 |
| --- | --- | --- |
| `create_task` | 服务端可信主体、已授权会话、固定 Agent 发布、任务输入引用，`expected_version=0` 表示首次创建 | 事务创建 PENDING Task、创建事件与命令回执。首发意图由 3.3 接通 Outbox |
| `get_task` | 任务 ID 与服务端可信主体，校验资源访问权 | 返回授权任务视图、状态及版本 |
| `list_tasks` | 允许的状态过滤、租户内游标和可信主体 | 按权限过滤并分页，游标绑定查询与租户 |
| `pause_task` | 任务 ID、预期版本、暂停权限。命令仅在允许暂停的运行态受理 | 记录暂停请求。达到安全边界并保存可恢复状态后进入 PAUSED，有在途调用时保留请求等待处置 |
| `resume_task` | 任务 ID、预期版本、恢复权限。校验允许恢复的等待态、截止时间和待处理原因 | 3.2 持久化已受理恢复意图、任务版本及回执，任务保持等待。3.3 派发后仍须由 3.4 的 Worker 取得租约并通过检查点校验，才按状态机进入 RUNNING |
| `cancel_task` | 任务 ID、预期版本和取消权限 | PENDING 且无执行时可直接取消，其余允许状态进入 CANCELLING，按状态机清点副作用 |

变更命令统一携带服务端确认的 `tenant_id`、`actor_id`，并要求 `command_id`、`expected_version` 和 `reason`。客户端只能提交命令数据或租户选择提示，可信身份来自认证和成员关系验证。先验证当前操作及资源访问权，无权调用不得更新 Task 或回执。命令去重键为 `(tenant_id, actor_id, command_id)`，创建也使用同一作用域。同键比较规范化摘要，摘要包含命令类型、目标 ID、输入、原因和期望版本。等价重复返回已存回执，即使任务版本已推进。同键异参返回冲突，禁止重新执行。新命令遇到 CAS 冲突后向仍有读取权的主体返回最新状态和版本，由客户端重新决定。回执与 Task/事件同事务持久化，竞争事务由唯一约束仲裁，重试读取已提交回执。可在现有 `agent_task_events` 的命令事件上用 actor、命令键、摘要和响应引用承载回执，3.2 验证唯一约束及保留期。

## 五层预算

| 层 | 创建时间 | 预留与结算 |
| --- | --- | --- |
| Task Budget | 创建 Task 时固定策略版本、总调用数、Token/费用上限及期限 | 所有 Run 和调用共享任务额度，任务累计用量不因更换 Worker 或 Run 重算 |
| Run Budget | 创建 Run 时按 Task 剩余额度分配 Run 上限 | 控制当前图推进的轮数、调用数和累计用量，等待/恢复继续消费同一 Run 额度 |
| LLM Budget | 确定模型、Tokenizer 版本和最终输入后，在发送前生成调用预算 | 估算输入、输出及必要的工具定义开销，预留最大允许量。收到可信用量后结算，缺失时继续按预留上限占用，直至对账或保守入账 |
| Tool Budget | Tool Gateway 校验提议后，对每个调用及尝试建立限额 | 发起前扣除次数和成本/时长额度，按合约、可核验结果和实际计量结算 |
| Retry Budget | 根据任务及 Run 策略建立共享重试额度，并为每个逻辑调用固定上限 | 每次新尝试原子占用一次重试额度及相应 LLM 或 Tool 额度，重复投递和回放复用同一尝试记录 |

Task 与 Run 在同一 PostgreSQL 事务校验版本、有效 lease/fence 和剩余额度，并按稳定尝试键原子预留。超额时拒绝发出。结算、取消预留或保守计费同样幂等。缺少用量时只有可证明未发出或供应方对账后才释放余额。固定模型及 Tokenizer 版本并计算工具 Schema、系统指令、输入和输出窗口开销。遇到供方计量差异使用保守估算及到达上限后的裁剪策略。切换模型时重新计算本次预留，并按统一成本/配额规则统计。Checkpoint 只保存预算记录引用及观察水位，恢复按 Task、Run、尝试记录读取持久余额。Worker 重启、Run 恢复、快照回放及后继 Run 均不重置父级预算。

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

**Checkpoint。** Saver 保存图快照、通道值和版本、元数据及节点中间写入。应用目录仅存实际 `checkpoint_id`、`parent_checkpoint_id`、归属、版本和发布状态。每个 Task 使用稳定 thread，namespace 区分子图，Run 标明写入来源。恢复先验证可信任务、当前租约、记录的 writer_fence 与当前恢复权限，再核对 `graph_version`、`schema_version`、`serializer_version`、父链和业务回执。历史快照的 writer_fence 由原写入证据证明，读取仍需当前授权，接管后可读合法旧快照，不能沿用旧执行权限。已提交业务而图未记账时按幂等操作回执回填。

- Saver 成功但目录未登记时，由对齐任务校验归属、父链、可信写入代次和实际内容完整性。在当前恢复权下按唯一键补登记并发布，来源不明或不符合预期的候选隔离。
- 目录先登记时只能为 PENDING。Saver 失败、实际 ID 不符或快照不完整时保留 PENDING 等待有界重试，超过对齐窗口转 QUARANTINED 并告警。PUBLISHED 项发现实际快照缺失也立即隔离，恢复只能选择仍存在且兼容的已发布祖先，经回执对账后续跑，或转人工。
- 正常图读取和列表排除未发布或已隔离记录。恢复扫描通过专用权限读取孤立元数据。清理前确认无活动恢复、子检查点、审计或对账引用，按受控 Saver 清理入口删除独占数据，并保留必要诊断引用，禁止按路径直接批量删除共享通道。分别覆盖 Saver 和目录两个提交边界。验收入口矩阵见 [安全设计](SECURITY_AND_TENANT_ISOLATION.md#saver-安全验收)。

**审批、报价与执行许可。** 审批决定产生可审计的授权依据。报价另有独立业务有效期。Gateway 在授权外发前，于同一协调事务内重新核验可信 `tenant_id`、当前 actor 权限、审批状态及版本、参数快照摘要、业务对象版本、报价有效期、工具版本、任务取消状态、当前租约以及操作幂等凭证。有效状态与供方键写入对应执行代次。候选审批、撤销、取消、影响资格的对象和授权版本更新，以及执行许可变更应锁定同一任务/意图协调根并遵守既定锁顺序。跨服务信息需以可事务核对的版本与期限为证据，无法证明新鲜度时拒绝许可。未派发许可可失效，最终短事务再次检查并原子标记“已授权派发”。该提交是与取消/撤权竞态的判定点。此后请求可能已发出，后续取消或失效阻断新发放并触发对账。许可绑定一次操作键和执行代次，过期禁止发出，崩溃后禁止把未确认状态当作未执行。

**取舍。** 事务 Outbox 轮询可在现有 PostgreSQL/Celery 落地，代价是扫描负载和有限延迟。CDC 延迟较低但需要日志订阅与运维栈，留作扩展。进程内 Saver 适合可抛弃开发测试，Redis 单独存储无法提供当前要求的恢复事实链。若 PostgreSQL Saver 无法实现可靠租户与写入围栏，则通过 Saver 端口引入受控适配器或隔离部署。模型降级切换只发生在兼容的受控边界，仍需满足数据出境、模型能力、预算和版本可追溯约束。

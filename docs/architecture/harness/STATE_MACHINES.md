# Harness 状态机

以下为闭合转换集。每次转换验证原状态、版本和调用权限。Worker 写入另需有效租约及 fence。条件不成立则事务回滚，重复同一命令返回既有回执，版本冲突需读新状态再判断。系统故障只走表中明确的失败或恢复路径。终态无自动出边，Approval 的 `APPROVED → INVALIDATED` 是凭证撤销，原决定保持可审计。

## 业务任务

任务状态表示用户可观察的执行进度。`WAITING_USER`、`WAITING_TOOL` 保留基线的补充资料与外部结果等待。`PAUSED` 用于授权暂停和人工接管。`CANCELLING` 专门表示取消已接受、在途结果尚需处置。

~~~mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING
    PENDING --> CANCELLED
    PENDING --> FAILED
    RUNNING --> VALIDATING
    RUNNING --> WAITING_USER
    RUNNING --> WAITING_TOOL
    RUNNING --> WAITING_APPROVAL
    RUNNING --> PAUSED
    RUNNING --> CANCELLING
    RUNNING --> FAILED
    RUNNING --> REJECTED
    VALIDATING --> RUNNING
    VALIDATING --> COMPLETED
    VALIDATING --> REJECTED
    VALIDATING --> FAILED
    VALIDATING --> CANCELLING
    WAITING_USER --> RUNNING
    WAITING_USER --> CANCELLING
    WAITING_USER --> FAILED
    WAITING_TOOL --> RUNNING
    WAITING_TOOL --> CANCELLING
    WAITING_TOOL --> FAILED
    WAITING_APPROVAL --> RUNNING
    WAITING_APPROVAL --> REJECTED
    WAITING_APPROVAL --> FAILED
    WAITING_APPROVAL --> CANCELLING
    PAUSED --> RUNNING
    PAUSED --> CANCELLING
    PAUSED --> FAILED
    CANCELLING --> CANCELLED
~~~

| 原状态 → 新状态 | 触发与前置条件 | 提交动作 | 失败处理 |
| --- | --- | --- | --- |
| 初始 → PENDING | 已认证、授权、请求去重成功、固定可执行制品 | Task、创建事件与首发 Outbox 同事务 | 无副作用回滚 |
| PENDING → RUNNING | 首次取得有效租约，授权和预算有效 | CAS、创建首个 Run | 暂时故障延迟派发，永久故障走 FAILED |
| PENDING → CANCELLED / FAILED | 授权取消且尚无执行，或截止/永久阻断且没有副作用 | 禁止旧派发启动，落原因 | 并发已启动则重新选择动作 |
| RUNNING → VALIDATING | 图产生候选结果及证据引用 | 固定候选引用和校验输入 | 按同阶段恢复，超限走 FAILED |
| RUNNING → WAITING_USER / WAITING_TOOL / WAITING_APPROVAL / PAUSED | 分别需要用户补充、供应商结果或计划重试、审批凭证、授权暂停或人工接管。已保存可恢复边界 | 保存恢复目录、等待原因及期限，审批路径同事务发布意图，释放租约 | 图已停而应用提交失败时按恢复记录补建，暂停请求对在途调用等安全点 |
| WAITING_USER / WAITING_TOOL / WAITING_APPROVAL / PAUSED → RUNNING | 已取得新租约，分别收到授权补充、已验证结果或到期重试、有效审批或受控重新规划、授权恢复。统一核验快照及未决副作用 | 消费恢复事件，恢复原 Run 或按 Run 契约创建后继 Run | 过期/撤权拒绝恢复。变化的意图需新审批。无法确认的外部写保持等待或人工接管 |
| VALIDATING → RUNNING | 可修复结果且重跑预算充足，无不明写入 | 追加有界返工决策，创建后继 Run | 不可修复转 FAILED 或规则驳回 REJECTED |
| VALIDATING → COMPLETED | 结构、引用、规则、所需审批和回执全部有效，所有副作用已确认 | 固定结果与证据并释放租约 | 重新读取最新证据，禁止交付未经校验结果 |
| RUNNING / VALIDATING / WAITING_APPROVAL → REJECTED | 确定的规则拒绝或有效审批拒绝，相关副作用已处置 | 保存规则或拒绝引用，终止当前动作 | 若结果未明，先在相关等待状态处置 |
| RUNNING / VALIDATING / WAITING_USER / WAITING_TOOL / WAITING_APPROVAL / PAUSED → FAILED | 截止、不可修复故障或审批过期终止策略已生效，副作用已处置 | 固定结构化失败及已发生业务事实，关闭活动 Run | 未知外部结果留待对账与人工，禁止写成无副作用失败 |
| 任一执行或等待非终态 → CANCELLING | 授权取消，原状态为 RUNNING、VALIDATING、WAITING_USER、WAITING_TOOL、WAITING_APPROVAL 或 PAUSED | 锁住新写入许可，撤销待执行审批，派发取消清点 | 并发完成时返回已完成结果，由独立业务流程处理 |
| CANCELLING → CANCELLED | 已停止新调用，已确认外部结果，所需补偿完成或已按策略移交且有记录 | 固定取消结果、已发生业务事实及补偿引用 | 无法确认时保持 CANCELLING，派发人工处置 |

RUNNING 的 Worker 接管可保持原状态并追加接管事件，获取更高 fence。状态版本负责 CAS，fence 负责拒绝旧执行权。每个状态迁移、事件、相关 Outbox 同事务。终态为 COMPLETED、REJECTED、FAILED、CANCELLED。应用重试只在有明确恢复事件、错误分类允许且仍在截止时间内执行。终态后重新提交创建关联新任务，原业务意图仍复用幂等键。

## Agent Run

一个任务可关联多个 Run，任何时刻最多一个活动 Run。Worker 进程重启、同一执行计划的暂停或审批恢复复用现有非终态 Run 和 thread。图已结束后验证返工、Run 已终止且策略允许重试，或替换执行制品时，创建带 `previous_run_id` 的新 Run。兼容续跑须确认可用检查点。变更不兼容时先人工决定迁移，或从受控边界新建关联任务及新线程。

~~~mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> INITIALIZING
    INITIALIZING --> RUNNING
    RUNNING --> PAUSED
    RUNNING --> WAITING_APPROVAL
    PAUSED --> RESUMING
    WAITING_APPROVAL --> RESUMING
    RESUMING --> RUNNING
    RESUMING --> PAUSED
    RUNNING --> SUCCEEDED
    CREATED --> CANCELLED
    INITIALIZING --> CANCELLED
    INITIALIZING --> FAILED
    INITIALIZING --> TIMED_OUT
    RUNNING --> FAILED
    RUNNING --> CANCELLED
    RUNNING --> TIMED_OUT
    PAUSED --> FAILED
    PAUSED --> CANCELLED
    PAUSED --> TIMED_OUT
    WAITING_APPROVAL --> CANCELLED
    WAITING_APPROVAL --> TIMED_OUT
    RESUMING --> FAILED
    RESUMING --> CANCELLED
    RESUMING --> TIMED_OUT
~~~

| 原状态 → 新状态 | 触发与前置条件 | 提交动作 | 失败处理 |
| --- | --- | --- | --- |
| 初始 → CREATED → INITIALIZING | 已分配任务租约，活动 Run 槽为空。启动片段持有同一执行权 | 固定快照、序列与前序引用，分别记录创建及初始化事件 | 唯一冲突后读既有 Run，初始化失败进入对应终态 |
| INITIALIZING → RUNNING | 图、窗口、上下文、授权与资源校验通过 | 固定开始时间、创建执行片段 | 缺制品或配置走 FAILED，耗尽走 TIMED_OUT |
| RUNNING → PAUSED / WAITING_APPROVAL | 用户/工具等待、主动暂停或审批 Interrupt，Saver 已持久化 | 目录指针、原因和任务等待状态同事务 | 双写间隙由恢复扫描对齐 |
| PAUSED / WAITING_APPROVAL → RESUMING | 当前任务恢复事件、租约和权限有效 | 固定恢复指令、读取目标检查点 | 无效审批留在等待，另起待确认意图 |
| RESUMING → RUNNING / PAUSED | 重验制品、检查点与回执后可续跑，或需人工等待 | 继续原 Run，或保存阻断原因并发人工事件 | 暂时故障延迟派发，版本冲突阻断自动续跑 |
| RUNNING → SUCCEEDED | 图推进完毕，候选证据可提交 | Run 成功，任务进入 VALIDATING | 提交冲突回查 Run 与候选引用 |
| CREATED / INITIALIZING / RUNNING / PAUSED / WAITING_APPROVAL / RESUMING → CANCELLED | 任务取消或审批拒绝停止本次推进，已停止本 Run 的新调用 | 记录关闭原因，保留回执 | 在途未知结果仍由任务状态跟踪 |
| INITIALIZING / RUNNING / PAUSED / RESUMING → FAILED | 不可重试运行错误或受控结束此 Run | 保存错误码和恢复指针，任务按独立策略处理 | 不能确定状态时转人工 |
| INITIALIZING / RUNNING / PAUSED / WAITING_APPROVAL / RESUMING → TIMED_OUT | 对应执行或等待截止策略要求终止 Run | 记录超时层级和已用预算 | 未知副作用仍需对账 |

RUNNING、INITIALIZING、RESUMING 可随任务租约接管保留状态并记录接管事件。Run PAUSED 可映射任务 WAITING_USER、WAITING_TOOL、PAUSED 或 CANCELLING。Run SUCCEEDED 只表示图执行成功。任务结果是否完成由独立的 VALIDATING 决定。Run 的其余终态分别向任务提供错误、取消或超时事件，由任务按策略选择等待、失败、驳回或新 Run。

## Tool Call

Tool Call 表示一次逻辑调用，多个尝试使用同一调用 ID。副作用凭证是跨调用的 `tool_executions`。同一操作键复用已验证回执时，单次调用仍保留授权与复用证据。

~~~mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> VALIDATING
    CREATED --> CANCELLED
    VALIDATING --> AUTHORIZING
    VALIDATING --> FAILED
    VALIDATING --> CANCELLED
    AUTHORIZING --> READY
    AUTHORIZING --> FAILED
    AUTHORIZING --> CANCELLED
    READY --> EXECUTING
    READY --> SUCCEEDED
    READY --> RETRYING
    READY --> RECONCILING
    READY --> FAILED
    READY --> CANCELLED
    EXECUTING --> SUCCEEDED
    EXECUTING --> FAILED
    EXECUTING --> RETRYING
    EXECUTING --> TIMEOUT
    EXECUTING --> RECONCILING
    RETRYING --> VALIDATING
    RETRYING --> FAILED
    RETRYING --> CANCELLED
    RECONCILING --> SUCCEEDED
    RECONCILING --> RETRYING
    RECONCILING --> FAILED
    RECONCILING --> CANCELLED
~~~

| 原状态 → 新状态 | 触发与前置条件 | 提交动作 | 失败处理 |
| --- | --- | --- | --- |
| 初始 → CREATED → VALIDATING → AUTHORIZING | Runtime 提议工具，Gateway 固定调用序号及版本，Schema 通过后进入授权 | 记录规范化摘要及校验事件 | 版本缺失按校验失败处理 |
| VALIDATING / AUTHORIZING → FAILED | 参数/返回契约前置不满足，或权限/当前审批不足 | 写结构化拒绝，禁止发出调用 | 参数或批准内容改变须重新提议，不能原地复用审批 |
| AUTHORIZING → READY | 用户、资源、审批、执行预算和版本的前置检查通过 | 绑定提议的意图摘要与操作键。外发许可仍待最终协调事务审批 | 任一条件变化时重新校验 |
| READY → EXECUTING / SUCCEEDED / RETRYING / RECONCILING / FAILED | 分别完成最终授权派发事务、授权命中成功回执、其他 Worker 正持有效授权、发现待定旧写入、同键参数冲突 | 登记执行代次和许可/回执/等待/对账或冲突原因 | 审批失效或授权撤销后阻断新发放，Redis/Celery 竞态不授予额外执行权 |
| EXECUTING → SUCCEEDED / FAILED / RETRYING / TIMEOUT / RECONCILING | 分别收到验证成功回执、确认终止且无未知写、可重试且已知未写、耗尽的只读超时、可能已写或回包无效 | 记录尝试、固定证据、按策略排程或对账 | 回执写入失败按不确定处理，不直接重试写调用 |
| RETRYING → VALIDATING / FAILED | 重试到期且有预算并可安全重试，或预算耗尽和依赖确定不可用 | 重新验证 Schema、授权、审批、版本与状态 | 副作用状态变化时阻断重试，申请对账 |
| RECONCILING → SUCCEEDED / RETRYING / FAILED / CANCELLED | 分别确认成功、确认未执行且已排除旧发送者及在途请求并可重新授权、确认终局失败、确认已撤销或未发生且任务取消 | 回写有来源的对账证据与回执引用，排程或关闭调用 | 查单为空或旧发送者仍可能外发时保持 RECONCILING，不能进入 RETRYING，无法确认则转人工 |
| CREATED / VALIDATING / AUTHORIZING / READY / RETRYING → CANCELLED | 已确认没有本调用在途副作用并收到授权取消 | 关闭等待与重试，固定原因 | 仍可能有共享待定操作时先对账 |

执行中收到取消只登记取消信号，已发出请求的最终状态仍由回执和对账决定。只读轮询若有业务理由使用独立预算。TIMEOUT 表示已确定无未知写入的超时终态。

Task 或 Run 接管、Worker 暂停后恢复时，已获授权派发的 Tool Call 不得原地退回 READY。Gateway 拒绝旧任务代次、旧执行代次及已消费许可。外发结果不确定时保持 RECONCILING，由任务停在 WAITING_TOOL 或 CANCELLING，保留并重新核验原批准证据。

## Approval

Approval 状态机作用于每个 `approvals` 步骤。只有当前序号可以决定。聚合意图的执行资格由全部步骤、有效期、实时授权、快照摘要及当前意图是否被替代共同计算。申请审批和预订确认使用分别可审计的动作及凭证。

~~~mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> APPROVED
    PENDING --> REJECTED
    PENDING --> EXPIRED
    PENDING --> CANCELLED
    PENDING --> INVALIDATED
    APPROVED --> INVALIDATED
~~~

| 原状态 → 新状态 | 触发与前置条件 | 提交动作 | 失败处理 |
| --- | --- | --- | --- |
| 初始 → PENDING | 固定动作类型、风险等级、参数引用及摘要、报价、工具/策略/审批版本、步骤和到期时间 | 唯一意图键和步骤序号创建待办 | 重复返回已有意图，摘要冲突阻断 |
| PENDING → APPROVED / REJECTED | 有效期内，当前步骤，实际操作者经指定用户/角色及 RBAC/ABAC 校验，禁止自批 | CAS，保存决定者、时间、理由、版本和审计，最终步骤通过或拒绝时写恢复/终止事件 | 旧版本、越权或过期均拒绝写入 |
| PENDING → EXPIRED / CANCELLED | 扫描达到期限或授权撤销，且未决定 | 锁定意图、终止资格、追加事件，未执行意图可关闭后续待办 | 并发决定则读新版本，过期即使尚未写状态也禁止执行 |
| PENDING / APPROVED → INVALIDATED | 工具版本、参数、金额、航班、酒店、报价或审批策略变化，或批准人权限失效 | 锁定意图，标记替代或撤权，保留原决定审计，必要时创建新意图 | CAS 冲突时回查并重验。已发出的动作需对账，失效不得撤销既成事实 |

审批决定、报价有效期和外部执行许可分别记录。APPROVED 表示审批步骤完成，报价可独立过期，Tool Call 进入 READY 仍不能外发。Gateway 按 [审批与执行许可协调契约](EXECUTION_LIFECYCLE.md#崩溃接管与对账) 验证租户、actor、审批状态及版本、参数摘要、对象版本、报价期限、工具版本、取消状态及当前幂等凭证。审批变更、撤权、取消与许可发放/派发共享事务协调边界。未派发许可失效时禁止发送，已标记授权派发的请求按可能已执行处理。审批状态及转换历史属于审计记录。

## 四套状态组合测试

| Task / Run / Tool Call / Approval 组合 | 验收断言 |
| --- | --- |
| WAITING_APPROVAL / WAITING_APPROVAL / AUTHORIZING / PENDING | 工具不得进入 READY 或取得外发许可。审批通过后仍需有效恢复命令、租约和 Gateway 重验 |
| RUNNING / RUNNING / READY / APPROVED | 许可尚未消费。报价过期、撤权或取消先提交时拒绝派发，审批若已失效则重新申请 |
| WAITING_TOOL / PAUSED / RECONCILING / APPROVED 或 INVALIDATED | A 延迟发送，B 接管后查单为空，仍不发放新许可。两套租约与派发代次须分别校验 |
| CANCELLING / PAUSED 或 CANCELLED / RECONCILING / APPROVED 或 INVALIDATED | 派发先发生时保存不确定状态，完成对账或受控移交后才关闭任务。未确认时不得标记无副作用 |
| VALIDATING / SUCCEEDED / SUCCEEDED / APPROVED | 回执及相应审批执行证据必须可追溯，重复读取回执不触发外发，任务须另过证据和规则验证才完成 |

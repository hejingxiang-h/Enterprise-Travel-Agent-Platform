# Business Side Effect Ledger · 事务与故障恢复

## 事务与发送边界

1. **A，登记。** Worker 完成可信 Locator 和 Receipt 流程，先原子提交 operation_id、授权修订与不可变请求指纹，恢复时严格按原版本校验；再在独立租户事务通过 C.3.1 分配或重读 Registry。随后在 Ledger 事务中绑定两者。指纹、Task、源 Event 与 Receipt 再验证后，受限函数创建或返回唯一 Ledger。Registry 已提交但 Ledger 写失败时，重试仍用原操作键；Registry 尚未提交时不能创建 Ledger。重复投递只读取原结果或等待。已过期/退休的旧登记保持占位，不允许新外发。登记成功既不是批准也不是发送。
2. **B，Gateway 派发。** Gateway 持独立的每 Ledger 权威租约，预留绑定持有实例、task fence、Gateway fence 和代次的一次性许可。最终短事务锁协调根，复核租户与用户权限、审批及版本、参数指纹、报价、预算、Task 取消、工具版本、Provider 契约、Task 租约及同事务锁定的权威 Gateway Lease；消费许可并提交 EXECUTING。提交结果未知时回读，未证明这一次消费确实提交且仍由当前 Gateway 发起时不得派发。随后才进入外部网络调用，配置截止时间。此网络段没有数据库事务或行锁；许可与网络写入之间无法做原子提交。旧 Gateway 若已越过最终校验，数据库 fence 只能拒绝旧写回，无法保证撤销网络发送。
3. **C，保存观测。** 新的短租户事务验证证据、Ledger 版本和代次，写入观测和状态。发生提交异常时先重读本地 observation_id，再按供应商观测对账，禁止基于数据库异常重新发送。过期代次可以递交证据，由对账服务校验和归约，不得直接覆盖业务状态。无法从外部取得可靠结果时，保留 UNKNOWN / RECONCILIATION_REQUIRED 并转人工。

```mermaid
sequenceDiagram
    participant W as Worker and Harness
    participant D as PostgreSQL
    participant G as Tool Gateway
    participant S as Supplier
    participant R as Reconciler
    W->>D: A verify tenant Task Receipt and Registry
    D-->>W: commit ledger PENDING
    W->>G: propose authorized intent
    G->>D: B claim ledger lease and reserve permit
    G->>D: B lock lease and verify fence then consume permit
    D-->>G: commit EXECUTING
    G->>S: send outside the transaction
    alt authoritative outcome
        S-->>G: result and evidence
        G->>D: C CAS evidence and status
    else uncertain outcome or commit
        G->>D: C recover local observation or record UNKNOWN
        R->>S: reconcile using stable reference
        R->>D: C append evidence and resolve or freeze
    end
```

CAS 保护已有 Ledger 的版本和代次；唯一索引仲裁首次创建与最多一条可消费许可；短行锁保护涉及多行的权限、取消和许可比较；数据库时间决定耗时边界。禁止依赖 Redis 或 Python 锁建立业务唯一性。预期冲突用唯一约束返回原记录，先核对 Registry 与请求。数据库死锁、序列化失败或本地提交结果未知时，允许回读并重试纯数据库事务，永远不把它当作重发外部请求的理由。

## 锁顺序

全局顺序为 Gateway Principal（适用时） → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Gateway Lease → Ledger Attempt → Ledger Event。已有 Outbox/Receipt 和 Registry 写入继续采用独立事务。父表 KEY SHARE、任务首次创建与旧实现的兼容例外见[全局锁审计及事务矩阵](../../reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。新事务不逆序获取显式行锁或升级父行锁。Receipt 完成与 Task CAS 分别提交，使用已提交证据 ID、owner_task_id 与 Task expected_version 交接。任何网络调用均在事务外。

## 故障与处置

| 场景 | 数据库及外部可能状态 | 可观测证据 | 重试、对账和人工 |
| --- | --- | --- | --- |
| 1 登记后、外发前崩溃 | PENDING，若许可未消费则外部未发送；若 EXECUTING 已提交，则供方可能未收到 | 许可记录、代次及提交证明 | 未消费预约验明失效后可重新提议。已消费但无法证明未发出时先 UNKNOWN 对账；证据不全转人工 |
| 2 供方成功、本地保存前崩溃 | EXECUTING 或 UNKNOWN，外部已成功 | 原供应商身份（如有键则按原契约）、请求号、权威查询或回调 | 无自动重发，确认原订单并保存；不明确转人工 |
| 3 API 超时但第三方成功 | UNKNOWN，外部可能已成功 | 超时、缺失确认、供应商权威证据 | 先对账。查单未命中不当作确认失败，证据不足人工 |
| 4 DB 断开、外部已执行 | 最后持久状态 EXECUTING，也可能 C 已提交 | 恢复后回读 observation_id，核实实际供方结果 | 只重试数据库写回、对账；无法验证时冻结并转人工 |
| 5 重复消息 | 注册表与 Ledger 唯一；原外部状态继续演进 | 已有同操作键、指纹、版本及许可 | 重读原记录，不重复发送；未知沿原对账计划，冲突拒绝 |
| 6 两 Worker 同时处理 | 同键一个 Ledger，最多一条可消费许可；实际发送次数由 Gateway 边界约束 | 唯一冲突、CAS 拒绝、许可和代次审计 | 失败方回读；旧执行者丧失新授权，可能已发送则对账 |
| 7 Task 取消，外部已执行 | Task 可处于取消中，Ledger 仍 EXECUTING / SUCCEEDED 等 | Task 取消与消费许可按提交排序，供方证据说明外部结果 | 不伪标 CANCELLED。必要时在独立审批后登记取消/退款动作；不能撤回则人工 |
| 8 供方返回成功，C 提交失败 | 数据库仍 EXECUTING 或已成功但 ACK 丢失；外部已成功 | 按 observation_id 读回，检查同一根引用或供应商权威观测 | 仅幂等补写 C；冲突时冻结、人工核查 |

无权威查单接口时仅可验证签名/鉴权回调、正式账单或供应商人工证据；仍无法确定则冻结，不做自动重发。无供应商幂等能力时最多消耗一次不确定的网络发送权，除非证明旧执行者再无发送资格、在途请求被排除并有权威未执行证据。供方支持幂等键时必须按 [Provider A/B 契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md) 检查键行为、缓存及窗口；未知首轮先对账，禁止通过换键解冻。重发必须重验授权与参数。供应商 Exactly-once 不由本地数据库承诺。旧 Gateway 暂停、租约到期、B 查不到订单、A 恢复的专项场景中，禁止 B 仅凭空查单发放新许可；保留冻结，直到能验证旧发送与在途边界。

依据：[既有执行许可和网络竞态约束](EXECUTION_LIFECYCLE.md) · [Registry 锁顺序](../../reviews/PHASE3_3_C_3_1_LOCK_ORDER_AUDIT.md) · [Receipt 锁顺序](../../reviews/PHASE3_3_C_2_LOCK_ORDER_AUDIT.md) · [Outbox 锁顺序](../../reviews/PHASE3_3_B_LOCK_ORDER_AUDIT.md)

在数据库短事务中，Gateway 按权威 Lease 主键锁行，验证当前持有者、数据库时间、Gateway fence 与独立的 Task fence。C 回写也核对同一代次与当前租约，旧 fence 被拒绝。续租不延长旧许可。接管发现已消费许可且缺乏可信结果时，只记录 UNKNOWN 并对账。外部 HTTP 不受 PostgreSQL 回滚或 fence 撤销。详见 [Gateway Lease](BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md) 与 [全局锁矩阵](../../reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。

Gateway 事务在取得任何业务锁之前，先按专用数据库 LOGIN 验证并共享锁定 Principal。到期和撤销的身份不能新增或消费许可，也不能写回结果。撤销事务只独占更新 Principal，提交后才在事务外终止旧会话并回收池。前序授权已经消费的外部请求仍须对账。Registry 绑定和派发重验读取有锁的同 Task、同源 Event、未退休且未过期登记；历史对账不因退休而改写绑定。

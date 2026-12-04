# Business Side Effect Ledger · 状态机

本状态机描述外部写入知识状态，与 Task、Outbox、Receipt 状态机相互独立。PENDING 上的 RESERVED 仅是一条 Attempt 记录。只有短事务消费一次性许可后，Ledger 才进入 EXECUTING。超时和断线只表示结果未知。

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> EXECUTING: consume permit
    PENDING --> CANCELLED: prove no dispatch
    EXECUTING --> SUCCEEDED: verified success
    EXECUTING --> FAILED_CONFIRMED: definitive no effect
    EXECUTING --> UNKNOWN: uncertainty
    UNKNOWN --> RECONCILIATION_REQUIRED: reconciliation opened
    RECONCILIATION_REQUIRED --> SUCCEEDED: verified success
    RECONCILIATION_REQUIRED --> FAILED_CONFIRMED: verified no effect
    FAILED_CONFIRMED --> PENDING: approve safe retry
    FAILED_CONFIRMED --> CANCELLED: cancel unexecuted intent
```

| 状态 | 持久语义 |
| --- | --- |
| PENDING | 尚无已消费的新许可。前代必须已确认未执行且不可继续发送，才可重新进入 |
| EXECUTING | 消费许可已提交，可能已经发送。实际供应商接收或成功仍未确认 |
| SUCCEEDED | 权威证据确认此意图的外部写入成功 |
| FAILED_CONFIRMED | 可核验的最终拒绝或确认未执行，且不存在相关副作用；若历史派发不确定，还要排除旧发送与在途请求 |
| UNKNOWN | 至少一代可能已发送，缺少权威结果。冻结任何自动重放 |
| RECONCILIATION_REQUIRED | 已进入对账流程，等待权威观察或人工处置。观测不足时继续冻结 |
| CANCELLED | 此意图确认不会产生外部副作用，且不允许再发放许可 |

| 合法边 | 角色、条件与原子写入 |
| --- | --- |
| 创建 → PENDING | 登记服务校验可信上下文、指纹、归属，唯一约束仲裁，创建 Ledger 和首次审计 |
| PENDING → EXECUTING | Gateway 校验双租约、当前 Task 权限、审批和报价等授权版本、未取消、已批准的 Provider 分支及对应外部请求身份；消费一次性许可，CAS 写代次及时间 |
| PENDING → CANCELLED | 受限取消服务确认无已消费许可，在同一协调事务撤销未消费预约 |
| EXECUTING → SUCCEEDED | Gateway 写入当前代次的已核验供方成功凭证；更新外部根引用并关闭许可 |
| EXECUTING → FAILED_CONFIRMED | Gateway 有供应商权威终局拒绝或确定未执行且旧送出路径已排除；关闭许可并写证据 |
| EXECUTING → UNKNOWN | Gateway 或恢复服务记录超时、网络异常或派发确认缺失；冻结许可，开始对账计时 |
| UNKNOWN → RECONCILIATION_REQUIRED | 对账服务记录开始与证据来源。原超时标识保留 |
| RECONCILIATION_REQUIRED → SUCCEEDED / FAILED_CONFIRMED | 对账服务复核权威成功，或核实无外部效果且旧发送和在途请求已排除；人工意见需附真实依据 |
| FAILED_CONFIRMED → PENDING | 确认旧发送权失效、无在途请求且存在权威未执行证据；同时重验审批、报价、权限、预算与 [Provider 重试契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md)。内部身份不变，外部键行为采用 A/B/C 分支，由 Gateway 后续另取代次 |
| FAILED_CONFIRMED → CANCELLED | 取消服务核对确认未执行证据，禁止后续发放 |

| 代表性非法边 | 处理 |
| --- | --- |
| PENDING → SUCCEEDED 或跳过许可直接发送 | 拒绝。异常收到供方观测则追加隔离审计并交人工核查 |
| EXECUTING、UNKNOWN、RECONCILIATION_REQUIRED → CANCELLED / PENDING | 拒绝。取消只能记录请求；可能已执行的意图必须先对账 |
| UNKNOWN → FAILED_CONFIRMED / SUCCEEDED | 拒绝直接归约，先登记对账。有权威的迟到结果也按对账路径处理 |
| RECONCILIATION_REQUIRED → FAILED_CONFIRMED 且只有一次查单空结果 | 拒绝，保留冻结和重查计划 |
| SUCCEEDED / CANCELLED → 任意状态 | 拒绝状态回写；取消成功订单、退款等须为独立业务意图并重新授权 |
| 所有未列边、旧版本、旧 fence、无证据或跨租户输入 | 拒绝 CAS；不覆盖现有状态，允许受权的迟到观测进入对账审计 |

状态操作携带 tenant_id、task_id、Ledger ID、expected version 和适用的执行代次。数据库受限函数按行锁和 CAS 更新权威行，追加结构化审计。合法无状态变更观测可增加版本与审计序号。重放相同 observation_id 返回原结论。旧代次不能直接写状态，但权威迟到证据可交对账服务；如果与当前成功引用冲突则保留两份证据、冻结该意图的后继操作并告警。没有足够证据时不得重放。

## Attempt 与原子序号

| 许可状态 | 时间与闭合语义 |
| --- | --- |
| RESERVED | reserved_at 有值，dispatch_authorized_at、closed_at、close_reason 均为空。未消费，禁止发送 |
| AUTHORIZED | 仅一次写 dispatch_authorized_at，表示数据库消费时间，等价于“可能已发送”，不证明网络实际到达 |
| CLOSED | closed_at 与结构化 close_reason 非空，例如 CANCELLED_BEFORE_CONSUME、LEASE_EXPIRED_BEFORE_CONSUME、RESULT_CONFIRMED、UNKNOWN_HANDOFF。保留原消费时间，不得清空。是否可能已发送由消费时间非空保守推导；确认未执行的证明另存，关闭本身不会清除风险 |

CHECK 保护时间次序和必填组合。受限函数约束只能 RESERVED → AUTHORIZED → CLOSED 或 RESERVED → CLOSED。reserve_attempt 在已锁 Ledger 上将 current_generation 加一并插入唯一 Attempt；其他事件不改变代次。每个成功业务变更在同一事务 CAS 增加 Ledger version、插入 sequence 等于新版本的审计行。初始 version/sequence 为 1，初始 current_generation 为 0。仅追加观测也增加版本；需要多条观测时拆成各自事务，保持一变更一序号。CAS 拒绝、重复观测 ID 和无状态变化的读不分配新序号。状态、版本、代次和审计一同提交或回滚，不能用先读 MAX(sequence) 再独立写入。

## 第三轮：租约失效的状态边

在 PENDING 上，未消费许可过期可关闭并释放，不改变意图的未派发事实。EXECUTING 上，Lease 过期、主动释放或接管本身不证明未发送。恢复服务无权威终局证据时执行 EXECUTING → UNKNOWN，并冻结新尝试。旧 Gateway 即使返回成功也不能以旧 fence 直接完成状态写入，其证据交独立对账服务。Gateway 可用候选证据、Task 租约和权威 Gateway Lease 共同校验状态边，详情见 [Gateway Lease 设计](BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md)。

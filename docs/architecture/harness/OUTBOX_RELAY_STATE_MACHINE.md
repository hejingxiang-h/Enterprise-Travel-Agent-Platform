# Relay 领取与状态机

~~~mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> PUBLISHING: 到期且取得行锁
    PUBLISHING --> PUBLISHING: 过期接管并更换令牌
    PUBLISHING --> PENDING: 可重试并设置可用时间
    PUBLISHING --> PUBLISHED: 传输发布返回成功
    PUBLISHING --> FAILED: 不可重试或耗尽
    FAILED --> PENDING: 已审计的授权重排
    PUBLISHED --> PENDING: 后续补偿审查后重排
    PUBLISHING --> PUBLISHED: 回执阻止重发并恢复原发布事实
~~~

~~~mermaid
flowchart TD
    A[开始短数据库事务] --> B[筛选到期或过期记录]
    B --> C[同批排序并跳过已锁定行]
    C --> D[校验重试预算]
    D --> E[更新状态和令牌]
    E --> F[提交并释放行锁]
    F --> G[网络调用在事务外]
~~~

候选为 `PENDING AND available_at <= db_now` 或 `PUBLISHING AND claim_until <= db_now`。使用 PostgreSQL 16 的 `FOR UPDATE SKIP LOCKED`，按有效到期时间排序（PENDING 取 available_at，过期领取取 claim_until），其次 created_at、tenant_id、id 保证确定性。非严格 FIFO，采取短批次和年龄告警监测饥饿。建议每批最多 16、并发 4 且只领取当前空闲槽位，服务端拒绝超过硬上限的请求。领取事务用数据库时钟，不用实例本地时间，以同一事务获取候选、更新并返回已领取的业务定位字段。 [PostgreSQL 16 SELECT 锁定子句](https://www.postgresql.org/docs/16/sql-select.html)

锁定 Outbox 行后复查数据库时间和预算，签发随机 claim_token 并增加领取次数。发布前另开短事务，在 Outbox 行锁下校验当前令牌及剩余时间，为该令牌创建一条持久预约。发布调用在事务外，每条预约至多一次调用。领取后、预约前崩溃不占发布预算。

## 持久发布预约

选择独立表 `outbox_publish_attempts`。Outbox 的单一累计列无法恢复一次调用的证据、确认结果或历史授权。把历史塞入 Outbox 字段会扩大热行，且缺少按预约约束及检索的边界。以下为新增表设计，既有 3.3-A 表和 Migration 保持为基线。

| 字段 | 定义 |
| --- | --- |
| tenant_id, attempt_id | UUID，非空。复合主键，attempt_id 由服务端生成 |
| event_id, claim_token | UUID，非空。复合外键 `(tenant_id, event_id) REFERENCES outbox_events(tenant_id, id)`，禁止级联删除。令牌为签发快照，历史不引用可变的 Outbox 当前令牌 |
| budget_cycle, attempt_no | 非负周期号、从 1 起的事件内累计预约序号。人工重新授权可开启有上限的新周期，序号继续递增 |
| status, budget_state | 固定枚举及合法组合。状态见下表，预算为 HELD、SPENT 或 RELEASED |
| reserved_at, publish_started_at, finalized_at | 数据库 timestamptz。后两列可空。publish_started_at 是进入调用边界前最后一笔持久记录的时间，调用实到 Broker 的时间无法通过该字段证明 |
| publish_result, error_code | 未收尾为空，收尾时为四类发布结果之一及可选白名单错误码。不得保存响应正文、载荷或凭据 |
| confirm_retry_count | 非负整数。已提交的确认重试登记数。数据库不可用期间的本地尝试由遥测统计，不能推定已落库 |

`UNIQUE (tenant_id, event_id, claim_token)` 阻止同一代发两次预约，`UNIQUE (tenant_id, event_id, attempt_no)` 稳定历史顺序。后者索引支持按事件回查，建立租户前缀的活跃预约部分唯一索引 `(tenant_id, event_id) WHERE status IN ('RESERVED','STARTED')`，限制每事件一条活跃预约。检查时间顺序、枚举及终态字段组合。预算按本周期 HELD/SPENT 计数，Outbox 的 publish_attempts 保留为累计预约摘要，在创建预约事务中递增，不作为发布预算或真实 Broker 调用数。

| 转移 | 证据与预算 |
| --- | --- |
| 新建 → RESERVED | 有效令牌及可用额度，置 HELD |
| RESERVED → STARTED | 锁定 Outbox 后复验，写 publish_started_at 并提交后才能调用接口 |
| RESERVED → FINALIZED | NOT_ATTEMPTED，释放 HELD。接管可在旧代过期后据未跨边界的持久状态完成此转移 |
| STARTED → FINALIZED | PUBLISHED、FAILED_CONFIRMED 或 PUBLISH_UNKNOWN，默认 SPENT。有明确未调用的证据可写 NOT_ATTEMPTED 并释放；明确的全局 Redis 认证拒绝按故障规则释放；不能证明时按 PUBLISH_UNKNOWN 计 SPENT |

确认时按 Outbox → 预约锁定顺序，以当前令牌 CAS，在同一事务收尾预约及 Outbox。确认重试沿用原 attempt_id 和已取得的结果，在 T_confirm 内先查是否已提交，不再调用 Broker。失败期间未提交的计数以遥测为准，不能因记账失败延长确认窗口。过期接管在新预约前锁住 Outbox 并收尾旧活跃预约。旧 Relay 不可覆盖过期预约或终态。人工重排保留原 event_id 和所有旧预约，审计新周期及追加额度。回执和预约作为事实保留，Outbox 清理须尊重引用与审计保留期。

## 租约时间与发送边界

| 参数 | 设计起点 | 定义 |
| --- | --- | --- |
| T_lease | 30 秒 | 从数据库采样签发时间至 claim_until |
| T_publish | 5 秒 | 单次发布全程截止，包含连接、网络写入与等响应 |
| T_confirm | 3 秒 | 发布结果落库的总截止，包含连接池等待、SQL、提交和允许的有限重试 |
| T_safety | 2 秒 | 安全余量，覆盖计时转换和调度抖动，待实测 |

启动须满足 `T_lease > T_publish + T_confirm + T_safety`。领取事务提交后等待调度的时间同样消耗租期。开始发布前，在行锁下复核状态和令牌，剩余时间必须严格大于 `T_publish + T_confirm + T_safety`，发布端以单调时钟保守扣除往返和本地等待。预检与截止均不提供原子外发保证。无法可靠限制 transport 发布时间时暂停启用该通道，其调用超时后的在途请求仍可能到达 Broker。

时间线示例。数据库 t=0 签发 T1，t=19 剩余 11 秒可以发，最晚 t=24 结束发布等待，t=27 结束确认等待。t=20 剩余 10 秒拒绝新发送。t=30 恰好过期，旧令牌确认或失败更新返回零行，即使尚未接管。新领取换成 T2。确认、失败和释放均在取得行锁后使用新鲜数据库时钟（例如 clock_timestamp()），匹配 tenant_id、id、PUBLISHING、claimed_by、claim_token 和 `db_now < claim_until`。事务必须受截止约束，已通过校验并提交的转移由行锁与接管串行化。

暂停可能发生在预检和实际网络发送之间。恢复后先检查本地截止，能识别到期则放弃发送。已经跨过不可撤销的调用边界时，旧请求仍可能到达。T2 可按未知结果规则重发同一个 event_id，旧 T1 永远不能覆盖 T2。消费端负责收敛重复，不以发送前令牌检查承诺单次传输。

索引现为租户前置部分索引。跨租户批量扫描的 EXPLAIN 和拥塞数据作为实现验收证据。如现有索引不满足 SLO，单独评审狭义跨租户到期部分索引。对批量确认只做每条独立 short CAS，部分成功不回滚其他记录。

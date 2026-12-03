# 3.3-B Outbox Relay 总体设计

3.3-A 已实现同事务保存 Task、事件、回执和 Outbox。3.3-B 设计只读此事实与发布协调字段。PostgreSQL 是派发与处理事实来源，Redis 承载消息，Celery 执行传输和调度。允许至少一次投递，端到端不承诺 exactly-once。

~~~mermaid
flowchart LR
    API[FastAPI 与 Task Manager] --> PG[(PostgreSQL Outbox)]
    R[独立 Relay] --> F[受限数据库函数]
    F --> PG
    R --> B[(Redis Celery Broker)]
    B --> W[3.3-C Worker]
    W --> X[受限定位与可信租户事务]
    X --> PG
    X --> C[任务事件和消费回执]
~~~

| 模块 | 职责 |
| --- | --- |
| 3.3-A 仓储 | 只登记 PENDING 及最小定位载荷 |
| Relay Poller | 短事务领取、按可用并发限制批量、空闲退避 |
| Publisher | 白名单绑定、JSON 校验、有限时发布、每条独立回写 |
| 数据库函数 | 领取、发送授权、确认及失败收尾。管理重排使用独立接口 |
| 3.3-C Consumer | 可信定位、复验任务条件、持久化接收和完成回执 |

~~~mermaid
sequenceDiagram
    participant R as Relay
    participant P as PostgreSQL
    participant B as Redis Broker
    participant W as 3.3-C Worker
    R->>P: 短事务领取并提交令牌
    R->>P: 核验令牌和剩余时间并提交一次发布预约
    R->>B: 事务外发布固定消息
    alt 发布接口返回成功
        R->>P: 令牌 CAS 确认 PUBLISHED
    else 尚未调用或确认失败
        R->>P: 令牌 CAS 记录结果并释放或隔离
    else 结果未知
        R->>P: 令牌 CAS 记录未知并决定是否同 ID 重试
    end
    B-->>W: 可能重复投递同一个 event_id
    W->>P: 可信定位并登记持久消费回执
~~~

## 发布及消费契约

提议固定注册映射 `(task.created, TASK, 1) → harness.execute_task → travel.harness`，仅在对应消费者通过接入验收后启用。禁用调用端临时建队列或从载荷决定任务名。现有 `system.health_check` 与 `travel.system` 继续独立。Celery `task_id = str(event_id)` 为传输关联标识，业务 task ID 为 aggregate_id。Publisher 复制数据库记录的最小载荷，经严格 Schema 且与行列互相验证。未知类型、额外字段、错误类型、非规范 UUID、超长输入或未知版本拒绝发送，建议 JSON 上限 2 KiB。运行身份、租户、预算、审批及状态均由消费端重新读取，禁止从消息授权。

~~~json
{
  "event_id": "17f1fec2-f3e9-48ad-b2d2-ce6441c69a16",
  "event_type": "task.created",
  "aggregate_type": "TASK",
  "aggregate_id": "07bac619-8a5d-47a7-a995-fcb2866af747",
  "schema_version": 1
}
~~~

保持 Redis Broker、仅 JSON、acks_late=true、acks_on_failure_or_timeout=true、reject_on_worker_lost=false、prefetch=1、deduplicate_successful_tasks=true、visibility_timeout 当前默认 120 秒及现有连接恢复（broker_connection_retry/startup=true、上限 5）。Celery successful-task deduplication 依赖重投标记、late ACK 及结果后端的 SUCCESS 记录等条件。业务幂等依赖 PostgreSQL 消费回执唯一约束及 Task CAS，Redis 结果过期或同 ID 并行送达时仍须成立。现有 Worker ACK 和可见性不会确认 PostgreSQL 写入，也不能把整容器故障和单子进程故障视作一类。Relay 独立客户端单次发布关闭内部自动发布重试，显式限制连接、写入及全程截止，重试由持久策略控制。当前 transport 是否能提供可靠调用截止，须实测。 [Celery Redis Broker](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)

### 3.3-C 交接

1. 消费入口分别验证固定队列与任务名、消息结构和标识。专用服务身份调用受限解析函数，从数据库得到唯一可信租户、任务及契约定位。缺记录、字段冲突、未授权发布记录或不允许事件拒绝并审计。解析函数只定位，业务事务重新验证记录、任务状态、期限、可执行版本及当前身份授权。
2. 回执唯一键为 `UNIQUE (tenant_id, event_id, consumer_kind)`，由可信定位结果写入，按租户复合引用 Outbox。并发首次接收插入 RECEIVED，冲突读取既有回执。推进时在同一 PostgreSQL 事务交换 RECEIVED → PROCESSING、执行 Task.version CAS 并持久化 Worker 执行归属与租约。CAS 失败整笔回滚，再读当前事实。完成时验证当前 Worker 租约和代次，Task CAS、任务事件与 COMPLETED 在同一事务提交。确定的终局拒绝持久化 TERMINAL_REJECTED，涉及任务推进时同样与 Task CAS 同事务。没有可信定位的消息仅审计。外部副作用继续遵循稳定业务意图和对账约束。
3. 查询返回事件 ID、消费类别、状态和最近处理时间或可核验版本。合法发布预约存在时允许早于 PUBLISHED 回写的消息被接收，仍须完成可信复验。回执缺失等待阈值由 3.3-C 配置与压测确定，自 published_at 按 DB 时钟计算。自动补偿在同一短事务锁定 Outbox 并重查回执、保留原 event_id、记录审计并调度 PENDING。首次登记回执与补偿资格检查须使用同一事件锁顺序，后续仍可能收到已在途消息，由唯一键与 Task CAS 收敛。

| 回执 | 补偿决定 |
| --- | --- |
| 无回执 | 超过等待阈值后允许限速、限次、可审计补偿 |
| RECEIVED | 禁止直接重复启动，由消费端处理既有接收记录 |
| PROCESSING | 禁止直接重新执行，超时进入 Worker Lease / Recovery |
| COMPLETED | 禁止补偿 |
| TERMINAL_REJECTED | 禁止自动补偿，纠正原因需独立人工审查，禁止自动重置回执 |

正式业务队列启用以 3.3-C 的真实 PostgreSQL 消费幂等、Task CAS、Worker 恢复与补偿竞态验证全部通过为前置条件。

### 数据库事务与锁顺序

所有会改变同一事件发布、补偿或消费状态的事务统一先锁 Outbox，再查锁相关 Receipt。需要时随后锁发布预约，涉及推进时最后执行 Task CAS。仅候选扫描、指标聚合和 Resolver 定位为无锁读取，不进行授权、启动或补偿。写事务必须重查资格，多个事件按独立事务处理。同一事件的相关消费者使用固定消费类别，若需处理多条回执，按 consumer_kind 排序。禁止持 Task 锁后反向获取 Outbox 锁。持锁期间禁止调用 Broker 或执行耗时业务。

| 操作 | 同一事务内顺序 |
| --- | --- |
| 首次登记（含 PUBLISHED 后到达） | Outbox 行锁 → 查 Receipt → 验证定位、契约及发布资格 → 已有回执则只处理该回执，缺失则插入 RECEIVED → Commit |
| RECEIVED → PROCESSING | Outbox 行锁 → Receipt 行锁 → 验证接收状态和 Worker 资格 → 写 PROCESSING 及执行租约 → Task CAS 和相关事件 → Commit。任一失败回滚 |
| COMPLETED 或终局拒绝 | Outbox 行锁 → Receipt 行锁 → 校验当前执行代次或终局拒绝依据 → 写回执和处理时间 → 必要的 Task CAS 与相关事件 → Commit。任一失败回滚 |
| 超期补偿或授权重排 | 无锁发现候选后，Outbox 行锁 → 重查 Receipt → 复查状态、阈值及预算 → CAS 更新 Outbox 并写审计 → Commit。无 Task CAS |
| 重新派发 | Outbox 行锁 → 重查 Receipt → 校验代次及发送资格 → 写 RESERVED → Commit。实际调用前新事务按相同顺序复查并写 STARTED → Commit 后调用。回执已经存在时取消未调用的补偿，释放 Claim，恢复其原 PUBLISHED 事实，保留审计 |
| 发布确认或过期接管 | Outbox 行锁 → 查询相关 Receipt → 锁预约并校验代次和时间 → 收尾预约与 Outbox → Commit。已发送消息的成功确认允许已有回执 |

自动补偿重排在审计中保存 prior_published_at 和事件复合键，并在同一事务切换至 PENDING、清空 Outbox.published_at，兼容 V1.2 状态约束。若在重发前发现回执，CAS 恢复 PUBLISHED 时从该审计取回原时间。此转移仅用于有历史发布证据且当前未调用的补偿，不能用 RECEIVED 推定 Broker 已确认新尝试。消息先于补偿重发到达时，历史发布事实仍可作为验证依据。首次登记与补偿检查用同一 Outbox 物理行互斥。补偿先提交时，随后登记可阻止还未越过发送边界的补偿。若重发已跨边界，允许相同 event_id 再次到达，回执唯一键与 Task CAS 仍只允许一次业务推进。

~~~mermaid
sequenceDiagram
    participant W as Worker 首次登记
    participant P as PostgreSQL
    participant R as Relay 补偿
    alt Worker 先取得 Outbox 行锁
        W->>P: 锁 Outbox 查无回执并插入 RECEIVED
        R->>P: 等待同一 Outbox 行锁
        W->>P: 提交
        P-->>R: 获锁后查到 RECEIVED 并跳过补偿
    else Relay 先取得 Outbox 行锁
        R->>P: 锁 Outbox 重查回执并排入补偿
        W->>P: 等待同一 Outbox 行锁
        R->>P: 提交
        W->>P: 获锁后验证历史发布并登记 RECEIVED
        R->>P: 重新授权时锁行重查 已有回执则取消未发送补偿
    end
~~~

## 部署与诊断

建议独立长期进程及容器，复用后端构建产物，仅加入 database/queue 网络。Beat 依赖 Broker 触发且需要额外调度协调，不适合作为主 Relay。禁止把循环放入 FastAPI。启动校验配置、DB 策略版本、Redis 连通及路由允许表，支持多实例，无单主假设。每实例数据库与 Broker 使用独立小池及硬上限，数据库连接释放后才发网络请求。数据库连接和发布设置超时，Broker 故障时暂停新领取、退避探测，避免耗尽每条消息的重试预算。

SIGTERM 停领取，限时处理本地在途任务，无法确认时保留领取记录等过期恢复。liveness 监视循环推进，readiness 反映依赖、权限、停止状态和持续阻断，避免用重启风暴掩盖故障。配置项包括并发、批量、轮询、空闲退避、领取截止、发布截止、重试上限、池大小及停机宽限期，启动校验时间层级。所有凭据独立注入及轮换，日志不得记录连接 URL、令牌原值、原始载荷或业务敏感字段。

| 观测 | 定义 |
| --- | --- |
| outbox_pending_count / outbox_publishing_count / outbox_published_count / outbox_failed_count | 当前保留窗口内的状态存量，定时经受限聚合查询取样 |
| outbox_oldest_pending_age | 当前 DB 时间减最早待派发 created_at，另区分延迟重试和已到期记录 |
| relay_claim_total / relay_lease_expired_total / relay_stale_claim_rejected_total | 已提交领取数、观察到的过期再领数、令牌 CAS 拒绝数 |
| relay_publish_total / relay_publish_failure_total / relay_publish_latency | 调用发布接口次数、按有界错误码分组的失败次数、单次发布时延直方图 |
| relay_republish_attempt_total | Relay 发布接口调用处计数。相同 event_id 曾存在已调用或可能调用的预约时，本次新调用计一次，无论调用结果。单纯领取、预约及确认重试不计 |
| consumer_duplicate_delivery_total | Worker 收到合法消息并锁定查到已有同消费键回执时计一次，每次处理入口最多计一次。包括 Broker 重投、Relay 重发等来源，不能仅凭此指标判定由 Broker 造成 |
| consumer_duplicate_receipt_total | PostgreSQL 消费回执插入路径发现同唯一键冲突且读取成功时计一次，仅计本来尝试插入但被唯一约束抑制的写入。锁后提前读到回执只计 duplicate_delivery。此指标正常串行路径预计接近零，不能与上一项相加推算重复消息 |

结构化日志记录 event_id、relay_instance_id、claim_token 摘要、trace_id 或 Span Link、publish_attempt、error_code、Redis 返回分类。标识只进日志/Trace，Metrics 仅有限状态、事件类与错误类别，禁止租户或事件 ID 标签。积压年龄、连续认证失败、FAILED 增速及 PUBLISHED 未回执触发告警。

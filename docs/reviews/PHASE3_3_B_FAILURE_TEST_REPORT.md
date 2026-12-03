# PHASE 3.3-B 故障整改复验

## 阶段关闭复验

原始故障矩阵共 23 项。第 19 项拆为 19A、19B，第 20 项拆为 20A、20B，因此最终明细共 25 个验收条目。17、19B、22 为 DEFERRED_TO_3_3_C，19A、20A 为 PASS，20B 为 DEFERRED_TO_PRODUCTION_PERFORMANCE_VALIDATION。

- [全量 Pytest 日志](PHASE3_3_B_EVIDENCE/pytest.log) 记录最终轮 93 项通过。新增 Lease 回写场景使用 PostgreSQL 时钟切换代次，依次覆盖 A 先、B 先和两者竞争。并发路径由数据库目录证明两条失败回写同时等待同一行锁。A 均被拒绝，B 均成功，预约终态分别为 UNKNOWN/SPENT 与 FAILED_CONFIRMED/RELEASED。无残留锁、无新增事件 ID、无重复扣减。
- [Redis 专项日志](PHASE3_3_B_EVIDENCE/redis.log) 记录 3 项通过。[迁移](PHASE3_3_B_EVIDENCE/migration.log)、[角色与 RLS](PHASE3_3_B_EVIDENCE/postgresql.log)、[Ruff](PHASE3_3_B_EVIDENCE/ruff.log) 证据包含最终复跑及保留的历史输出。
- 停机矩阵使用 `tests/verify-phase3-3-b-compose.ps1 -ShutdownMatrix`。测试脚本只在随机隔离 Compose 项目中安装故障屏障，执行原 Relay 入口。通过 Docker 发送 SIGTERM，通过 PostgreSQL 和 Redis 验证跨调用边界的实际状态。关闭后的生产相关项目见主报告。
- [停机证据](PHASE3_3_B_EVIDENCE/shutdown-compose.log) 保留首次强杀断言失败。该轮的五个正常停机场景通过，但测试屏障放在数据库调用自身的 3 秒超时范围内，导致 STARTED 用例先走正常退出，实测退出码为 0。将屏障移到数据库事务及超时范围之外后，使用同一个 137 断言重新验证。Relay 运行代码未改动。
- 19A 为 PASS，隔离 Compose 验证 Redis 重启后持久化标记及 Relay 就绪。19B 为 DEFERRED_TO_3_3_C，等待真实回执、补偿判断、PROCESSING 恢复与消费幂等。
- 20A 为 PASS，积压计数、年龄、阈值、告警去重和恢复已有实测。20B 为 DEFERRED_TO_PRODUCTION_PERFORMANCE_VALIDATION，含 [1 万及 10 万条容量计划](../architecture/harness/OUTBOX_RELAY_TEST_PLAN.md#20b-生产容量验收方案)。

| 真实 Compose 场景 | 结果 |
| --- | --- |
| 已领取未预约、RESERVED、已提交 STARTED | 三个正常退出用例通过。实际收到 SIGTERM，在宽限内确认，新增哨兵事件未被领取 |
| Redis 已收、数据库确认前 | 正常退出通过。独立事务可在 Broker 边界取得事件行锁，当前事件确认成功 |
| 数据库确认进行中 | 使用外部 PostgreSQL 事务持锁，通过数据库目录确认 finalize_publish 已实际在等待。SIGTERM 后释放测试锁，确认成功并退出 |
| STARTED 及已入队后的两次强制终止 | Docker 两秒测试宽限耗尽，退出码 137。验证仍留 STARTED，新实例接管后保留原 event_id，旧预约记 UNKNOWN。前者队列一条，后者允许同 ID 两条。旧令牌均不能覆盖新写入 |

生产配置的宽限与隔离保护未修改。这里的两秒宽限仅用于故障注入。

所有故障注入使用隔离数据库及消息服务。CPU、数据库连接与 Broker 延迟均来自测试环境。生产容量和告警阈值需要单独评估。

## 重现与证据

- 在完整仓库执行 `tests/verify-phase3-3-b.ps1`。脚本用随机容器名、临时凭据、PostgreSQL 16.15、pgvector 0.8.6 和 Redis 8.4.0 执行真实测试。
- 执行 `tests/verify-phase3-3-b-compose.ps1` 可复验独立 Relay 启动、健康探针、指标、Redis 重启和持久化检查。
- [Pytest 日志](PHASE3_3_B_EVIDENCE/pytest.log) 保留各轮执行与失效证据。Redis 停机测试早期遇到两类夹具问题。一是已转发的 LPUSH 尚未被 Broker 处理，改为在 Redis 队列观察到该 ID 后再停止。二是 Docker 重启后动态端口改变，改用随机分配后固定的本机端口。早期失败输出保留。
- [PostgreSQL 日志](PHASE3_3_B_EVIDENCE/postgresql.log) 含真实角色、RLS 与直接越权验证。[迁移日志](PHASE3_3_B_EVIDENCE/migration.log) 中的重复 ID 错误为预期的迁移阻断。

## 重点场景断言

| 场景 | 观察口径 |
| --- | --- |
| 人工重排 | PostgreSQL 真实角色与审批范围，排除终态、处理中和回执缺失或过期。请求重放只检索已有审计，不能增加周期 |
| Redis 中断 | 在真实 Redis 入队与确认之间执行容器停机，验证 breaker、事件状态、预约、claim token 和恢复后的消息 ID |
| PostgreSQL 中断 | 终止该测试专用连接，分别在领取前、领取后、实际入队后验证。新一代领取后并发提交旧成功、旧失败及新确认 |
| 三路批次 | 同次领取三个真实事件，分别成功、认证明确拒绝、LPUSH 响应丢失。检查两个实际入队、独立 CAS、预算及下轮候选 |
| 停机 | Relay 进入已入队、未确认窗口时触发停止，检查当前批次收尾与停止新领取。进程强杀、预约前后恢复沿用数据库证据 |
| Lease 精确边界 | 在 PostgreSQL 中使用单次冻结时间和 -1、0、+1 ms 验证严格大于关系，同时执行真实旧代与新代竞争 |
| 连接池 | 同批次模拟领取后预约等池、空闲物理连接断开、发布后确认等池，记录最大、活动、等待、超时及恢复时长 |
| 积压 | 真实 PostgreSQL 累加候选和派发领取，核对数量及年龄、报警状态和同一状态重复采样不会持续告警日志 |

## 后续边界

本轮人工重排入口独立于 Worker Runtime，并在隔离数据库中完成正负向验证。真实生产消费回执和业务恢复必须保持关闭，直到 3.3-C 单独通过验收。具体执行状态以主报告的逐项矩阵和日志为准。

## 本轮结论

最终全量 Pytest 为 **93 passed**，以 [最终执行日志](PHASE3_3_B_EVIDENCE/pytest.log) 为准。真实停机用例在停机前确认 1 条已入队消息，重启后三个原事件均使用既有 ID 入队。连接池用例记录最大连接数 1、持有期间活动连接数 1、每次 1 个等待操作、2 次超时、恢复后活动连接数 0，单轮恢复计时见日志。积压告警验证阈值触发、状态不变不重复记日志，以及批量领取后清除。隔离 Compose 验证 Migration 11、诊断指标、Redis 重启和平台重新就绪。

早期两次全量失败分别为 3 失败和 10 失败。保留完整输出，定位为故障代理在实际入队之前触发停机、日志捕获器未挂到独立 logger，以及 Docker 重启变更动态端口造成后续测试连接失败。已修正场景控制和日志采集，保留业务断言。

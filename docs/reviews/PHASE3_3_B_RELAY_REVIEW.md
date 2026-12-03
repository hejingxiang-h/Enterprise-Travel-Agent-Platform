# PHASE 3.3-B Outbox Relay 工程验收记录

工程核心与受限人工重排已实现，实测范围见逐项矩阵。正式业务队列保持关闭。Worker 消费状态机、业务幂等和完整恢复属于 3.3-C。

## 整改增量

新增 Migration `20261203_11`，以及真实 PostgreSQL 测试 `test_relay_manual_requeue.py`、`test_relay_database_interrupt.py`、`test_relay_mixed_batch.py`、`test_relay_broker_stop.py`。更新原 Redis 发布和任务内核测试、Ruff/迁移验收脚本、Relay 仓储和内网观测、角色初始化 SQL、Compose、示例环境及本轮评审文档。完整文件清单及 Git diff 随 ZIP。

`dispatch_api.requeue_failed(event_id, actor_id, reason_code, approval_id, request_id)` 是隔离环境的人工入口。独立 NOLOGIN `dispatch_operator` 只授予窄函数调用权限。真实数据库登录身份必须与事件租户、操作人绑定。审批绑定事件、操作者和幂等请求且必须在有效期内。原因码限定为 `INFRASTRUCTURE_RECOVERED`、`RECONCILED` 或 `OPERATOR_REVIEW`。使用看到当前 Task 的 PENDING 状态及可信有效的 ABSENT 回执证据作为放行条件。缺失、过期或非 ABSENT 证据，以及完成、取消或处理中任务，均拒绝。没有生产审批入口或 Worker 回执写入逻辑。

人工重排在原 Outbox 行锁下同步追加审计和新预算周期，保留 event_id、历史预约、原失败原因与 Task 状态。追加最多两个周期，每周期最多八次。发生幂等重放时只读取原审计。提供无高基数标签的 `relay_manual_requeue_total`，数据库日志仅关联 event_id 和周期。两个消费重复指标仍由 3.3-C 消费端产出。

核心实现、隔离实测、生产部署和正式队列启用是四个验收范围。本轮只覆盖前两项。Compose 必须显式使用 relay-test profile 和 `relay_test_` 前缀隔离数据库。告警阈值通过 `RELAY_BACKLOG_ROWS` 和 `RELAY_BACKLOG_SECONDS` 配置，两项一起提供才启用，状态转换才记录告警日志。

本轮测试细节、历史失败与重现入口见 [故障整改复验报告](PHASE3_3_B_FAILURE_TEST_REPORT.md)。下文原工程验收结果保留为历史对照，本轮矩阵另列。

## 最终复验矩阵

原始故障矩阵共 23 项。第 19 项拆为 19A、19B，第 20 项拆为 20A、20B，因此最终明细共 25 个验收条目。

阶段关闭复跑中全量 Pytest **93 passed**、Redis 专项 **3 passed**，Ruff lint 和格式检查通过。迁移复验 03 → 11 → 03 → 11，历史重复样本按预期被拒绝。PostgreSQL 真实 RLS 与角色边界复验通过。故障矩阵以本表为准。

| 编号 | 状态 | 证据与边界 |
| --- | --- | --- |
| 01 | PASS | 两连接竞争领取 |
| 02 | PASS | 24 个事件、6 个并发领取 |
| 03 | PASS | RESERVED 子进程终止后释放额度 |
| 04 | PASS | 真实 Redis 在 LPUSH 后被停止，未知结果及 breaker 保留。重启后恢复派发 |
| 05 | PASS | 真实认证拒绝、熔断、释放额度、半开后恢复 |
| 06 | PASS | 已入队未确认时强杀，重新派发沿用原 ID |
| 07 | PASS | Redis 入队并扣留应答，结果保持未知 |
| 08 | PASS | 数据库过期令牌被拒绝并签发替代领取 |
| 09 | PASS | 旧代成功和旧代失败无法覆盖新代 |
| 10 | PASS | 并发接管同批过期记录 |
| 11 | PASS | 真实 Relay 数据库连接分别在领取前、领取后、入队后中断并恢复 |
| 12 | PASS | 发布后仅重试确认，Broker 不增加消息 |
| 13 | PASS | 一个领取批次包含成功、拒绝和未知，独立状态与预算，下一轮只重领可重试项 |
| 14 | PASS | 操作员、审批、拒绝矩阵、幂等、历史及两周期预算 |
| 15 | PASS | 真实角色、FORCE RLS、Locator ACL 与直接任意写入拒绝 |
| 16 | PASS | 真实跨租户重复 ID 阻断和 Locator 投影 |
| 17 | DEFERRED_TO_3_3_C | 同 ID 重复入队及锁契约已验证，生产消费幂等尚未实施 |
| 18 | PASS | 真实 Compose Relay 的五个 SIGTERM 正常退出边界和两个宽限耗尽强杀场景通过。新实例接管，保留事件 ID，拒绝旧令牌 |
| 19A | PASS | Redis 重启保留持久化标记，Relay 恢复就绪 |
| 19B | DEFERRED_TO_3_3_C | PUBLISHED 消息缺少有效消费回执时的检测、补偿，以及真实 Worker Receipt、PROCESSING 恢复和消费幂等 |
| 20A | PASS | 真实积压数量、最老消息年龄、阈值、告警去重和恢复 |
| 20B | DEFERRED_TO_PRODUCTION_PERFORMANCE_VALIDATION | 长期吞吐与容量验收。已制定 1 万和 10 万条方案，见故障测试计划 |
| 21 | PASS | 真实 PostgreSQL 验证 A 先、B 先、两条失败回写同时等待同一行锁。A 过期未退出及 B 已确认时均拒绝旧写，预算与事件 ID 保持正确 |
| 22 | DEFERRED_TO_3_3_C | 真实 PostgreSQL 锁契约已验，长期 PROCESSING 后 Worker 接管未实施 |
| 23 | PASS | 同批真实数据库池耗尽、断连与发布确认池耗尽。记录上限、活动、等待、超时、恢复时间 |

独立技术评审结论为 **工程实现及隔离故障验证通过**。消费回执与补偿延期到 3.3-C，正式容量验收按 20B 独立执行。未启用正式队列，未进入 3.3-C，无 Git 提交或推送。

阶段关闭仅新增 PostgreSQL 竞态测试、Compose 测试屏障与编排脚本，并更新验收文档和评审包。未改 Relay 业务实现、人工重排、Migration 11、RLS 或数据库隔离保护。最终版 ZIP 已实际解压，文件数量、CRC 与 SHA-256 清单均已核验。

## 一、设计与前置审计

- [3.3-A 锁顺序审计](PHASE3_3_B_LOCK_ORDER_AUDIT.md) 核对显式锁、命令 advisory lock、复合 FK 和事务调用。原创建路径先写新 Task，再写新 Outbox，同一事务提交前 Relay 不可见。现有命令路径不会在持 Task 锁时更新已存在的 Outbox。
- [发布预约 DDL 草案](PHASE3_3_B_PUBLISH_ATTEMPT_SCHEMA_REVIEW.md) 明确复合外键、令牌代次、预算组合、不可逆状态转换和权限。两项审计完成后按依赖顺序实施。
- [总设计](../architecture/harness/OUTBOX_RELAY_DESIGN.md) 与 [故障矩阵](../architecture/harness/OUTBOX_RELAY_TEST_PLAN.md) 作为验收标准。保持 30 秒租约、5 秒发布、3 秒确认及 2 秒余量，保留既有 Celery Worker ACK 配置。

## 二、工程与数据库

保留 Outbox 租户复合主键。迁移 04 预检历史冲突并并发建立全局事件 ID 唯一索引，再绑定为约束。迁移 05 建立独立预约表，复合外键和每代唯一键保留历史，部分唯一索引阻止同时存在多个活跃预约。迁移 06–10 配置窄列权限、角色定向 RLS 和受控函数。应用运行身份、Relay、Locator 均使用各自权限，数据库管理员仅用于隔离测试部署和准备夹具。

发布流程以 PostgreSQL 领取，网络调用前持久化一次性许可，Redis 调用在事务外执行。Celery 关闭发送重试，同一事件沿用同一 task_id。跨网络边界无法证明结果时持久化未知，明确 Redis 认证拒绝释放事件预算并熔断，确认重试不再发送。每周期最多 8 个实际占用额度的预约。

子进程先预热，再在发送许可内执行最多 5 秒的发布。独立进程通过 SIGINT、SIGTERM 停止新批次。Compose 的 relay-test profile 仅接受 relay_test_ 前缀的隔离数据库，使用 travel.harness.relay_test。使用内部数据库和队列网络，未对宿主机发布探针端口。

## 三、接口清单

| 范围 | 接口 |
| --- | --- |
| Relay 诊断 | GET /live、GET /ready、GET /metrics，独立 Relay 的内网 9091 端口 |
| 领取与发送 | relay_api.claim_outbox、relay_api.reserve_publish、relay_api.start_publish |
| 结果及诊断 | relay_api.finalize_publish、relay_api.outbox_stats、relay_api.prior_dispatch |
| Worker 可信定位 | dispatch_api.resolve_outbox，只返回最小定位。relay_api.has_dispatch_proof 为函数所有者内部布尔检查 |
| Schema 状态保护 | public.check_publish_attempt_transition，触发器使用 |

Relay 实测发布计数、重发尝试计数、延迟与状态存量。消费重复投递和回执冲突指标保留在 3.3-C 接口，当前无正式消费指标样本。当前无新增业务 HTTP API。

## 四、测试结果与失败证据

- Windows Python 3.13.12 全量 Pytest **84 passed**。PostgreSQL 16.15、pgvector 0.8.6 和 Redis 8.4.0 均为真实独立实例。单独 Redis 故障测试 **3 passed**。
- Ruff lint 和格式检查通过。真实迁移从 20261203_03 升至 20261203_10，降回 03 后重升 10。历史重复 ID 样本预期以唯一冲突阻断迁移，移除隔离夹具后升级成功。
- PostgreSQL 两表 ENABLE/FORCE RLS 为真。三个服务身份无超级用户或 BYPASSRLS 权限，两个函数所有者为 NOLOGIN。真实运行身份、Relay 的越权路径被拒绝，Locator 最小投影通过。
- 隔离 Compose 构建、角色初始化、迁移、Relay 健康探针和指标通过。真实 Redis 重启保留隔离持久化标记，Relay 恢复就绪。验证后停止临时服务。
- 早期失败及修订证据见 [失败记录](PHASE3_3_B_EVIDENCE/early-failures.log)。全量原始输出和重现命令见 `PHASE3_3_B_EVIDENCE/` 与 `tests/verify-phase3-3-b*.ps1`。数据库角色夹具命令及测试输出已脱敏。

## 五、原始 23 项故障测试历史记录

“局部”表示已验证部分断言，不能计作完整通过。“契约”表示真实 PostgreSQL 与隔离回执表验证锁顺序，未实现生产回执和业务推进。

| 编号 | 结果与证据 |
| --- | --- |
| 01 | 通过。两连接持锁竞争，SKIP LOCKED 不等待同一行 |
| 02 | 通过。24 条事件、6 个竞争调用，各条只交付一代 |
| 03 | 通过。真实子进程在 RESERVED 后被终止，接管释放额度 |
| 04 | 局部。真实 Broker 调用前超时归未发送，Compose 重启后恢复，未在同一批次注入完整停机 |
| 05 | 通过。真实认证拒绝，熔断停领、预算释放，探测恢复后同 ID 成功发布 |
| 06 | 通过。真实发布后、DB 确认前终止进程，接管按未知收尾，同 ID 可再次入队 |
| 07 | 通过。Redis 已入队但代理丢弃响应，分类仍为 PUBLISH_UNKNOWN |
| 08 | 通过。数据库截止后签发新令牌，旧发起被拒绝 |
| 09 | 通过。旧代不能覆盖预约和新代结果 |
| 10 | 通过。过期批次由 6 个连接竞争，每条只取得一代 |
| 11 | 局部。真实池耗尽时未领、未发，原 3.3-A 的真实连接断开试验通过。Relay 专用停库恢复未单独注入 |
| 12 | 通过。发送后确认池暂不可用，只重试确认，Broker 仍仅一条 |
| 13 | 局部。单条成功、失败、未知均有实测，同批三路同时注入未执行 |
| 14 | 阻断。人工重排依赖生产回执读口、权限及审计授权，当前未开放 |
| 15 | 通过核心权限检查。真实角色、FORCE RLS、直接 DML、SET ROLE 及 Locator 权限验证 |
| 16 | 通过。历史冲突阻断、新写入唯一性和真实 Worker Locator 验证 |
| 17 | 传输与锁契约通过。两次同 ID 入队，回执锁顺序通过。Worker 业务推进留待 3.3-C |
| 18 | 局部。Compose 优雅停止通过，停机中不同在途任务的分支尚未矩阵验证 |
| 19 | 局部。Redis 重启保留标记并恢复就绪。PUBLISHED 消息丢失后的正式补偿仍依赖生产回执 |
| 20 | 局部。聚合指标准确反映新增积压及内网抓取。长时积压告警未运行 |
| 21 | 局部。DB 截止边界拒绝旧授权，已发送请求仍可重复。精确调度竞态组合需补测 |
| 22 | 契约。真实 PostgreSQL 验证首次登记与补偿锁互斥。PROCESSING 超时走 Worker Recovery，未做 3.3-C 运行验证 |
| 23 | 局部。分别验证授权前池耗尽和发布后确认池阻塞，尚未将三类事件同时注入一个批次 |

## 六、文件及 Git 状态

- ORM 与运行模块位于 `backend/app/harness/`。变更包括 outbox.py、publish_attempt.py、relay_repository.py、relay_publisher.py、relay_breaker.py、relay_runner.py、relay_main.py、relay_observability.py 和核心日志格式。
- 迁移包括 `20261203_04_outbox_global_event_id.py` 到 `20261203_10_relay_locator_and_metrics.py`，以及 Alembic metadata 注册和离线测试更新。
- 验收代码位于后端 PostgreSQL、Redis 和熔断测试，及两个 PowerShell 重现脚本。部署更新位于 compose.yaml、.env.example、docker-entrypoint.py 和角色初始化 SQL。
- `main` 的提交基线仍为 `cc9f8d5`。未提交或推送。既有 AGENTS.md 修改及 3.2、3.3-A 本地包保留。完整变更清单和范围内 Git diff 随评审 ZIP 提供。

## 七、交付与验收限制

根目录归档包为 **PHASE3_3_B_REVIEW_PACKAGE.zip**。内容包含实际源代码、迁移、权限 SQL、测试、原始测试日志、最终报告、Git 快照、AGENTS.md 和 SHA-256 清单。归档复核包括实际解压、文件清单核对、SHA-256 及 ZIP CRC 校验。延期项目以最终复验矩阵为准。

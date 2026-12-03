# PHASE 3.3-B Outbox Relay 设计评审

## 状态与基线

**DESIGNED** 已完成。**REVIEWED** 为本次文档自检，环境级权限、迁移、发布及故障矩阵待实现后验证。**APPROVED** 待人工技术验收。

实际存在并复核的规范为根 `AGENTS.md`、`backend/AGENTS.md`、`backend/app/harness/AGENTS.md`。其余任务指定的目录规范文件不存在，沿用父级规范。复核 3.3-A 最终验收包中的 outbox.py、task_manager.py、Celery 应用、任务基类、任务注册、迁移 `20261203_03`、Compose、执行生命周期、Harness ER 图及验收报告。结合 2.6/2.7 已验证的 ACK 和故障边界。代码、表和部署仍采用 V1.2 基线。

## 交付文件

| 文档 | 内容 |
| --- | --- |
| [总体设计](../architecture/harness/OUTBOX_RELAY_DESIGN.md) | 架构图、交互时序、职责、Schema、Celery 参数、部署、可观测性与 3.3-C 消费/回执接口 |
| [状态与领取](../architecture/harness/OUTBOX_RELAY_STATE_MACHINE.md) | 并发领取流程图、状态图、短事务、独立预算计数、领取截止与令牌 CAS |
| [租户与权限](../architecture/harness/OUTBOX_RELAY_SECURITY.md) | 角色权限矩阵、函数边界和 Worker 可信定位 |
| [故障处理](../architecture/harness/OUTBOX_RELAY_FAILURE_HANDLING.md) | 失败分类、退避、Redis 持久化、重排及人工核查 |
| [验收矩阵](../architecture/harness/OUTBOX_RELAY_TEST_PLAN.md) | 23 项故障测试及各自状态、令牌、计数和人工判定 |
| [ADR-026](../decisions/ADR_OUTBOX_RELAY_DATABASE_ACCESS.md) · [ADR-027](../decisions/ADR_OUTBOX_EVENT_GLOBAL_ID.md) | 决策对比、权限与全局 ID，待人工审批 |

另更新 Harness 执行生命周期入口及 ADR 索引。新增资料有意保持 3.3-A ORM、迁移和生产配置原样。

## 主要决策与风险

| 等级 | 风险 | 设计应对及待确认 |
| --- | --- | --- |
| 高 | 跨租户扫描越权或函数暴露 | 推荐专用 Relay 登录身份、NOLOGIN 函数所有者、受控 API 和角色定向 RLS。待确认迁移角色、函数所有权及生产权限分配，实测直接 DML、PUBLIC 与角色继承拒绝 |
| 高 | 仅凭租户内唯一 ID 无法全局定位 | 推荐保留复合 PK，新增全局 UNIQUE(id)，使用窄 resolver。迁移前先查重复，未验证前不启用业务队列 |
| 高 | Redis 已收、回写失败，或已发布但消息丢失 | 同一 event_id、当代令牌 CAS、消费回执与补扫。3.3-C 验证闭环前不得向未经证明幂等的业务处理器派发 |
| 高 | 凭据滥用或伪造消息 | 限网、最小权限、进程隔离、可信数据库复验与可审计拒绝。生产 Redis ACL 与身份体系待部署验证 |
| 中 | 重试预算、租约、吞吐和积压相互影响 | 每周期 8 次发布预算、30 秒租约和并发 4 为设计起点。以执行计划、网络截止、阻塞及高载试验确认参数。需评审人工重排附加预算与审计 schema |
| 中 | Broker 数据卷坏损、备份窗口及长期滞留造成漏处理 | PostgreSQL 负责事实和回执，对账采用有界窗口与人工告警。生产恢复时限及保留策略待确认 |

当前没有业务发布记录或负载证据。本阶段的测试矩阵只定义预期。新增 UNIQUE(id)、角色政策、函数、Relay 部署及启用路由需在人工同意后按步骤实施。3.3-C 以 Relay 实现与测试通过为前置条件。

## 补充修订与原因

保持原有四种 Outbox 状态与两份 ADR 的选择。发布接口前后故障可产生不同结果，因此明确四类发布结果、五类计数、按数据库时钟执行的租约不等式及精确到期边界。发送预约后的不确定窗口保守计入发布额度，避免重复派发无限增长。实际计数、预约记账结构、截止参数与池容量需工程验收。

全局 ID 迁移增加历史冲突停机门槛、唯一索引、最小 Resolver 投影和真实 RLS/ACL 验收。补偿按四类消费回执控制，长时间 PROCESSING 转 Worker Recovery。新增 21–23，并强化真实角色测试。Celery task_id 保持原 event_id，正式业务队列须通过 3.3-C PostgreSQL 消费幂等和恢复验收。

## 第二轮最终补充

八份交付文档均已更新。采用独立发布预约表保存令牌代次、调用边界、结果和预算历史。补偿、首次登记和任务推进使用统一的锁顺序，覆盖两种竞争顺序及调用在途边界。Redis 认证异常打开系统熔断并保留事件。三个指标分别统计重发尝试、消费重复到达和回执唯一冲突，第 05 项及相关专项验收同步更新。

预约表、角色权限、真实 PostgreSQL 并发与 Redis 故障注入仍是批准后的工程验收项。状态保持 DESIGNED，等待人工最终验收。

## Git 与停止点

本轮仅修改上表及本报告共八份设计文档。测试矩阵属于工程验收计划。

开始时 `main` 与 `origin/main` 同步至 `cc9f8d5`。保留既有 `AGENTS.md` 编辑和本地 3.2、3.3-A 验收包。本阶段仅更改 Markdown 设计材料，未提交 Git，未执行迁移、启动 Relay 或发布消息。等待人工审批，3.3-C 尚未开始。

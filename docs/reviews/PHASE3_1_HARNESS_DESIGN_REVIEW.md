# 阶段 3.1 Harness 设计验收

## 执行前检查

核对根 AGENTS、backend AGENTS、agent/harness/observability 模块规范。路径 `backend/app/AGENTS.md` 与 `backend/app/workers/AGENTS.md` 不存在，适用父级规范。复核 PRD、项目结构、总体架构、Harness 架构、ER 图和数据字典，以及 Registry、RAG、遥测设计、ADR 和开发路线图中与执行边界的约定。复核阶段一评审、阶段 2.4 数据库、2.5 Celery、2.6 部署及补充修订、2.7 联调报告。阶段 2.7 提交 `643341b` 的 Python 3.12、3.13 远程 Job 均核实为 success。 [GitHub Actions](https://github.com/hejingxiang-h/Enterprise-Travel-Agent-Platform/actions/runs/47003084806)

## 交付范围

| 交付 | 评审内容 |
| --- | --- |
| [总体架构入口](../architecture/HARNESS_ARCHITECTURE.md) | 延续模块化单体和 LangGraph/Harness 分工，明确新旧状态名称与详规优先级 |
| [模块与生命周期](../architecture/harness/EXECUTION_LIFECYCLE.md) | 13 个模块输入、输出、依赖。正常执行、审批恢复、崩溃接管三张时序图，含应用事务、消息重复、对账与补偿 |
| [状态机](../architecture/harness/STATE_MACHINES.md) | 业务任务、Agent Run、Tool Call、Approval 四张 Mermaid 状态图及转换表，包含触发、前置条件、提交动作和失败路径 |
| [重试与超时](../architecture/harness/ERROR_TAXONOMY.md) | 12 类错误和六级业务超时，给出重试上限、退避、人工接管及对账规则 |
| [数据模型](../architecture/harness/HARNESS_ER_DIAGRAM.md) | Mermaid ER 增量子图，评估全部候选实体。区分 Saver 状态、目录、任务和 Run。复用审批、Outbox、记忆及执行凭证 |
| [安全设计](../architecture/harness/SECURITY_AND_TENANT_ISOLATION.md) | 可信租户、RBAC/ABAC、FORCE RLS、Saver 与记忆隔离、取消审计、可验证证据链与 OTel 插桩点 |
| [开发计划](../architecture/harness/HARNESS_DEVELOPMENT_ROADMAP.md) | 3.2～3.8 的串行前置条件、交付目标、输入输出、路径、数据变更及故障验收 |

## 历史事项及验收证据计划

| 历史风险 | 设计控制 | 后续验证 |
| --- | --- | --- |
| Celery 重复执行和 Redis 结果过期 | 稳定业务键及租户唯一账本，短期结果与业务事实分离 | 3.3、3.6、3.8，重投及接管不重复产生业务副作用 |
| DB 提交与消息发布之间断点 | 事务 Outbox、Relay 过期认领、已发未处理补扫 | 3.3，提交前后、Broker 确认前后故障 |
| 双 Worker 与旧进程回写 | CAS、DB 时钟、租约与单调 fencing | 3.3、3.8，旧持有人和过期快照拒绝 |
| LangGraph 快照与业务事实分开提交 | 持久 PostgreSQL Saver、目录登记和业务回执对齐 | 3.4，版本不符隔离、升级和回放断点 |
| 租户上下文泄漏、未授权身份及跨租户引用 | 可信派发记录、租户复合关联、同步落实 FORCE RLS、池清理 | 3.2～3.4，跨租户拒绝、失去上下文默认拒绝 |
| 审批内容变化及人工决策竞态 | 快照绑定、审批版本、即时重验与不可绕过的执行许可 | 3.7，金额、参数、角色变更与取消竞争 |
| 可观测性及 Agent 输出可验证性 | Run 与 Trace/Span 关联，模型及 Prompt 版本、Token、证据、规则、回执、审批追踪 | 3.8，跨异步边界查证，敏感字段和高基数标签剔除 |

## 设计风险与待确认

- 必须锁定 LangGraph/Saver 版本并验证本地部署兼容性、异步生命周期、同事务 fence 和所有存储访问点的租户隔离。若任一写入路径绕过围栏，共享部署方案不能验收。
- Broker 确认的语义、消费者去重窗口、扫描频率、缓存降级与应用背压需要真实 PostgreSQL、Redis 和 Prefork 故障注入。
- 待确认租户审批矩阵、授权撤回的生效时限、私有化部署的密钥归属、日志和证据保留期限、人工对账和补偿的职责与响应目标。
- 待与供应商确认幂等键范围、有效期与查询一致性。无法确认未知写入时维持人工接管，禁止自动重放。
- Run 与业务任务的保留期、状态扩展与告警阈值、并发和延迟预算将在实现阶段用隔离样本校准。

## Git 与结论

初始 `main` 与 `origin/main` 同步，基线 `bcd9461`。保留既有 `AGENTS.md` 本地改动。阶段 3.1 仅变更架构、数据库设计入口、ADR 和验收 Markdown 文档。本次文档通过相对链接、空白检查和 `git diff --check`。核对到四张状态图、三张时序图、一张 ER 图和七个小阶段，Mermaid 已做文本结构检查，渲染结果待人工验收。没有执行模型、数据库迁移、业务测试或部署操作，未创建 Git 提交。代码实现及阶段 3.2 待验收授权。

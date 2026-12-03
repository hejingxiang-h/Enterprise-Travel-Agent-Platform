# PHASE 3.1 最终修订 V1.2

修订范围为租户约束、命令字段、外部副作用执行安全和相关验收标准。保留 Harness 模块、四套状态机、技术选型及 3.2～3.8 的顺序。

## ER 图与约束对照

| 表 | 租户唯一约束 |
| --- | --- |
| agents | `UNIQUE(tenant_id, code, version)` |
| agent_tasks | `UNIQUE(tenant_id, thread_id)` |
| memories | `UNIQUE(tenant_id, kind, scope_key)` |
| tool_executions | `UNIQUE(tenant_id, operation_key)` |
| outbox_events | `UNIQUE(tenant_id, event_key)` |
| approvals | `UNIQUE(tenant_id, approval_intent_id, approval_sequence)` |
| approval_intents | `UNIQUE(tenant_id, intent_key)`，无全局唯一要求 |
| agent_task_events | `UNIQUE(tenant_id, task_id, event_sequence)`、`UNIQUE(tenant_id, actor_id, command_id)` |
| agent_checkpoints | `UNIQUE(tenant_id, task_id, namespace, checkpoint_id)` |

租户发布表与全局制品目录继续分开。所有租户表使用复合主键、同租户复合外键及默认拒绝的 FORCE RLS。需保证同任务时附加 task_id，跨任务凭证复用须通过同租户和业务授权。命令事件统一用 `actor_id` 引用可信主体，命令 ID 非空时主体必填。无命令的系统事件允许 NULL 命令键。差旅预算流水的 `operator_id` 属于其他领域。约束同步至 [Harness ER 图](../architecture/harness/HARNESS_ER_DIAGRAM.md)、[全局 ER 图](../database/ER_DIAGRAM.md) 与 [数据字典及 SQL 示例](../database/DATA_DICTIONARY.md)。

## 出站执行与未知结果

Gateway 执行进程独占供应商凭据与外发能力，任务租约和 Gateway 执行租约分离。同一租户业务意图只发放一个有效许可，供应商幂等键贯穿重试、恢复和后继 Run。数据库原子消费许可与网络发送之间存在间隙，fence 无法撤销已发送或已越过最终校验的请求，因此不承诺分布式 exactly-once。

专项场景覆盖 A 暂停、租约到期、B 接管后查单为空、A 恢复请求旧发送。Gateway 拒绝旧 Worker 的许可和执行权。旧 Gateway 已消费许可时，B 仍不能仅凭空结果重发，须先证明旧发送能力失效并排除在途请求，再收集权威未执行证据。对账明确区分已成功、确认未执行及仍未知。无法证明安全时冻结并转人工，缺少可靠供应商幂等和对账能力时禁止自动重放。

## 新增验收及未实现事项

3.6 落实验收层的单许可、稳定供应商键、旧 Worker 拒绝、空查单不得解冻及拒绝重放标准。3.8 增加延迟发送、崩溃恢复、双 Worker 竞争、供应商键稳定与结果未知、取消与发送许可竞态，检查实际副作用计数或安全冻结证据。Task/Run 预算上下级约束、原子并发分配、预留/结算/释放去重及四套状态组合进入专项测试。3.2 外部人工技术验收的代码、迁移、真实 PostgreSQL 测试与证据要求已加入路线图。

Gateway 进程隔离、双层租约、对账证据能力、数据库约束、预算实现和故障注入均待后续工程实现。设计检查不能替代迁移、RLS、并发或运行时验收。

## 文档自检

Mermaid 11.17.2 解析 12 张图通过。检查 42 份 Markdown 中的 80 个相对链接。ER 表格、数据字典及 SQL 示例交叉核对 9 组唯一约束，并检查命令主体字段一致性。`git diff --check` 通过。

## Git 变更清单

- `docs/architecture/harness/HARNESS_ER_DIAGRAM.md`
- `docs/architecture/harness/EXECUTION_LIFECYCLE.md`
- `docs/architecture/harness/SECURITY_AND_TENANT_ISOLATION.md`
- `docs/architecture/harness/STATE_MACHINES.md`
- `docs/architecture/harness/HARNESS_DEVELOPMENT_ROADMAP.md`
- `docs/database/ER_DIAGRAM.md`、`docs/database/DATA_DICTIONARY.md`
- 本报告

既有 `AGENTS.md` 工作区编辑保留。本次未修改业务代码、未执行 Migration、未创建提交，未进入 3.2。

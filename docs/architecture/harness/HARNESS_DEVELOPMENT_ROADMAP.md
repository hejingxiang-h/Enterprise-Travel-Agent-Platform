# Harness 3.2～3.8 开发计划

本计划细化 Harness 专项交付，与全项目路线图的阶段编号独立。每阶段均以前一阶段验收通过为前置条件。身份、工具和供应商未就绪时，使用可信测试夹具或接口替身完成验收，测试入口与生产入口分离。后续实现 PR 需注明迁移和 RLS 验收影响。

| 阶段 | 目标与功能 | 输入 → 输出 | 目录与数据库影响 | 测试及人工验收门槛 |
| --- | --- | --- | --- | --- |
| 3.2 | 固定端口及任务状态内核。落实 create_task、get_task、list_tasks、pause_task、resume_task、cancel_task。恢复先建接口、命令验证和转换契约 | 可信主体、授权命令、期望版本 → Task/事件/命令回执，恢复仅登记待执行意图 | `backend/app/harness`、API 端口、tests、migrations。先落实 Agent 版本引用、任务及任务事件的租户约束和 FORCE RLS | 重复命令回执稳定，同键异参拒绝，CAS 冲突仅向已授权主体返回最新版本。验证两租户隔离、池化清理和审计。Worker 实际恢复依赖 3.3、3.4 |
| 3.3 | 建立事务 Outbox、Relay、Worker 可信派发、租约接管 | 持久任务事件 → 到期派发、Worker 执行权与回执 | `harness`、`workers`、`infrastructure`。Outbox、任务租约字段、派发条件及索引 | 提交与发布各断点、重复消费、旧 fence 拒绝、Broker 重启后重扫。仍保持全局重投关闭 |
| 3.4 | 先固定 LangGraph/Saver 版本，通过存储安全适配 PoC 后再接正式 Runtime | 固定图测试制品、同租户 thread、接管许可 → Run/RunEvent、目录、快照与恢复结果 | `harness`、`agent`、持久化适配与 migrations。Run、RunEvent、目录与受控 Saver 物理存储 | 验收全部实际 Saver 入口的隔离和 fence、两侧提交断点、父链和版本校验。区分同 Run 恢复与后继 Run |
| 3.5 | 上下文及记忆、Task/Run/LLM/Tool/Retry 五层预算、循环防护、超时和重试 | 模型窗口、经授权证据、剩余额度、错误 → 最小上下文、原子预留、结算、停止或排程决定 | `harness`、`agent` 和模型端口。复用 memories、任务及 Run 计数与持久调用记录 | Tokenizer 差异、未知用量、并发额度、防重复预留、超时退避、权限撤回、恢复后继承预算 |
| 3.6 | 建立 Gateway 执行边界、Tool Call、业务幂等和对账端口 | 工具提议、冻结版本、业务意图 → 已授权回执、等待、对账或拒绝 | `harness`、Gateway/Registry 公开端口及 migrations。Tool Call、执行凭证和恢复记录 | 同键并发仅一个许可、冲突拒绝、成功回放、写超时不重试、供应商确认后才恢复。供应商用 Mock |
| 3.7 | 审批 Interrupt、版本及失效，分离审批决定、报价有效期与外部执行许可 | 动作快照、审批人、报价、授权决定、取消 → 审批状态、执行许可、审计与恢复结果 | `harness`、审批应用端口、API、migrations。意图、步骤、快照和执行代次的许可证据 | 越权或自批阻断，撤权、报价失效、取消、参数或业务版本变化与发放许可/授权派发竞态 |
| 3.8 | 端到端故障回归、追踪/脱敏与人工接管验收 | 可复现 Mock 工作负载、故障脚本 → 完整证据链、告警、恢复操作手册 | `harness`、`workers`、`observability`、tests、docs。核验查询索引、保留策略及清理 | 真实 PostgreSQL/Redis/Prefork 验证命令去重、可信派发、杀进程和快照断点、RLS、五层预算继承、审批许可和幂等。故障无重复副作用，异常可查 |

3.2 的租户身份使用已验证的服务身份契约或隔离测试夹具。3.3 消费可信映射依赖事务控制用例。3.4 通过原生 Saver 安全适配验证才能进入图恢复集成。3.6 在审批服务完成前以拒绝默认和授权测试夹具验收高风险路径，真实审批许可在 3.7 接入。3.8 只采用 Mock 验收，真实模型、供应商与完整差旅业务遵循全项目路线图。

## 3.6 与 3.8 专项验收

- **3.6**：同一租户业务意图只允许一个有效执行许可，供应商幂等键在重试、接管和后继 Run 中保持不变。未知结果不得直接重试。旧 Worker 无法取得新的发送授权。未证明旧发送者已隔离且无在途请求时，查单为空不能解冻。缺少可靠幂等和对账能力时拒绝自动重放。
- **3.8**：注入 Worker 延迟发送、Gateway 消费许可后暂停、Worker 崩溃及进程恢复、旧 Worker 与新 Worker 同时竞争，以及取消与授权派发竞态。验证同一供应商键稳定、一次查单为空或结果未知不能解冻。用供应商 Mock 的实际副作用计数验收。可证明安全时计数不得重复，证据不足时系统须冻结并升级人工。另覆盖四套状态组合及 PostgreSQL 并发预算分配、预留/结算/释放去重和恢复后额度继承。

## 3.2 人工技术验收材料

交付实际 Harness 核心、Task Manager、状态机、Command Handler、Repository、Event Manager、FastAPI Router、Pydantic Schema、SQLAlchemy 模型和 Alembic Migration。保留状态流转、任务创建查询、暂停恢复取消、命令幂等、并发 CAS、多租户隔离、真实 PostgreSQL RLS、迁移、API 集成及故障测试代码。

提交可复现的完整 Pytest、Ruff、迁移执行、实际约束、RLS、并发结果和 API 请求/响应样例。涉及前端时另提供 TypeScript 检查。RLS、CAS 和数据库幂等约束须用真实 PostgreSQL 验证，Mock、单元测试或 Python 判断仅可作为补充。保留原有测试和全部失败结果。3.2 完成后创建 `docs/reviews/PHASE3_2_TASK_STATE_KERNEL_REVIEW.md`，记录设计、实现、文件、数据库和 API 变化、测试结果、失败项、风险、Git 状态，并等待人工验收。

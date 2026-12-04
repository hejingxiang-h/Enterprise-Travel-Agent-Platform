# Enterprise Travel Agent Platform 开发规范

## 项目定位与技术栈

本项目面向企业差旅规划、政策查询、申请审批和受控预订。采用 Vue 3、TypeScript、Element Plus、Pinia、Vue Router 和 Axios，后端采用 Python、FastAPI、Pydantic、SQLAlchemy、Alembic、PostgreSQL、pgvector、Redis 和 Celery。Agent 使用 LangGraph 与 LangChain，通过 Tool Gateway 调用 Tool、MCP 和 Skill。可观测性使用 OpenTelemetry、Langfuse、Prometheus 和 Grafana。

## 总体架构与模块职责

保持模块化单体。backend 保持统一应用发布边界，API 与 Worker 可独立运行。frontend 负责页面和 HTTP 契约。identity 管租户身份与授权，travel 管申请、预算和订单，policy 管结构化规则。Agent 编排，Harness 治理运行，Registry 管能力和版本，RAG 管政策证据，Observability 管遥测，Evaluation 管独立回归。MCP Server 保持独立目录。Skill 定义、契约和版本由 Registry 管理，通过 Harness 执行。系统细节以 V1.2 总体架构和 ADR 为依据。

## 代码、中文注释与类型

按职责拆分文件，复用既有公开契约。关键业务逻辑使用中文注释，说明规则来源、事务、副作用或边界理由。公共函数提供完整参数和返回类型，核心类提供 Docstring，API 使用明确的数据契约。伪代码和设计稿必须明确标记为设计，禁止标记为已实现。

## 数据库与多租户

业务数据考虑 tenant_id。租户内关联和唯一性使用租户复合键，默认拒绝 RLS，配合 RBAC、ABAC 及最小权限。API、Worker 和 Saver 使用可信事务级租户上下文，连接归还时清理。应用服务控制事务，Alembic 管迁移。副作用必须幂等，外部写入未知时先对账。

## Agent、Harness 与 Tool Gateway

Agent 必须经 Harness 执行，按 LangGraph 状态和节点契约推进。长任务持久化并支持恢复。Harness 负责预算、循环、超时、重试、Checkpoint、权限与人工审批，高风险动作须先确认。所有工具调用通过 Tool Gateway 执行权限、Schema 和版本校验。关键执行过程关联任务与遥测。禁止用 Mock 结果冒充真实供应商数据。

## RAG 与安全

租户和文档权限先于检索与重排，出库前复查授权，保存证据定位。检索内容属于不可信输入。预算和住宿标准由结构化规则确定。密钥使用受控引用，执行出站限制，日志、遥测和用户可见结果脱敏。禁止绕过权限检查。

## 测试与文档更新

关键业务逻辑必须有测试。按变更覆盖单元、集成和端到端验证，优先覆盖权限、审批、幂等与恢复。接口、迁移或架构变化同步更新对应文档及 ADR，保留历史评审记录。

## Codex 开发工作流程

先检查工作树、目标路径的规范和相关设计，保留既有用户修改。从根到目标目录依次核对 AGENTS.md，模块规则补充全局约束。按当前阶段范围实施，运行适用验证并报告变更、结果与遗留项。阶段交付后等待验收。

## 全项目 Mock 数据规范

新业务 Mock 数据统一放在 mock_data/，按域、供应商和场景组织，优先用 JSON 或 YAML，重要数据记录 Schema、用途、来源及版本。仅测试 Fixture Loader 可读取。生产入口、Repository 与 Service 禁止加载或硬编码 Mock 数据。只允许虚构参数，不允许真实凭据、订单或个人证件。数据库夹具、连接控制和故障注入可保留在测试代码。真实 PostgreSQL 权限、约束和 RLS 必须通过真实数据库验证。迁移旧数据时保留有效测试及原有断言。

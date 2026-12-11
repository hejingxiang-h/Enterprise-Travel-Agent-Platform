# 项目状态

Enterprise Travel Agent Platform 面向企业差旅规划、政策查询、申请审批与受控预订。

- 前端采用 Vue 3、TypeScript、Element Plus、Pinia、Vue Router 和 Axios。后端采用 FastAPI、Pydantic、SQLAlchemy、Alembic、PostgreSQL/pgvector、Redis 和 Celery。
- 系统保留模块化单体。LangGraph 负责图编排，Harness 治理运行，Tool Gateway 是统一工具出口。RAG 提供政策证据，结构化规则独立决策。可观测性规划使用 OpenTelemetry、Langfuse、Prometheus 和 Grafana。
- 已评审里程碑包括阶段一 V1.2 设计、阶段二工程底座、Harness 设计及 B.2.2.2-4.1 预约内核。本轮隔离执行闭环迁移链 Head 为 `20261203_31`，正式验收状态见 [阶段验收](PHASE_ACCEPTANCE.md)。
- 使用真实登录与受控事务建立租户授权，默认拒绝 RLS。副作用要求稳定幂等身份、双 Fence、可信授权与持久回执。网络结果未知时冻结自动重派并交由对账。
- 生产供应商接入、生产证据归约及对账接管尚未完成。生产身份和凭据准入按 [工程风险清单](docs/reviews/HARNESS_ENGINEERING_RISKS.md) 管理。

恢复工作时先读 [当前任务](CURRENT_TASK.md)，按需查阅 [工程决策](ENGINEERING_DECISIONS.md) 和 [总体架构](docs/architecture/SYSTEM_ARCHITECTURE.md)。

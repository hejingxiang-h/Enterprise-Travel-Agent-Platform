# Enterprise Travel Agent Platform

企业差旅智能 Agent 平台。项目计划让员工通过自然语言发起差旅需求，核对企业政策，比较机票和酒店，提交申请，并在人工审批和预订确认后创建订单。

## 当前状态

**阶段 2.2 已完成 Vue 3 前端初始化，待人工验收。** 当前可运行演示工作台和登录占位页。真实登录、后端接口与差旅业务留待后续阶段接入。

## 技术栈与目录

前端采用 Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router 和 Axios，使用 ESLint 与 Prettier 检查代码。后端计划采用 Python、FastAPI、SQLAlchemy、Alembic、PostgreSQL、pgvector、Redis 和 Celery。Agent 计划使用 LangGraph 和 LangChain，配合 Tool Gateway 和 MCP。可观测性计划采用 OpenTelemetry、Langfuse、Prometheus 和 Grafana。

| 路径 | 职责 |
| --- | --- |
| `frontend/` | 页面、路由、状态、HTTP 客户端和前端测试 |
| `backend/` | 模块化单体应用、Worker、迁移和后端测试 |
| `mcp-servers/` | 独立 Mock MCP 服务目录 |
| `tests/` · `deploy/` | 端到端测试与夹具，以及本地部署和遥测配置 |
| `docs/` · [AGENTS.md](AGENTS.md) | 设计、评审及全局开发规范 |

## 本地运行前端

使用 Node.js 22.13 或更高的 22.x 版本，或 Node.js 24 及以上。已在 Node.js 24.22.3 和 npm 10.5.2 下验证。先用 `node --version` 检查当前终端使用的版本。

```sh
cd frontend
npm ci
npm run dev
```

保持终端运行，打开 Vite 输出的地址，默认是 [工作台](http://localhost:5173/) 和 [登录占位页](http://localhost:5173/login)。页面统计和最近任务使用标记的演示数据。启动演示无需配置后端或凭据。

在 `frontend/` 目录可运行 `npm run build`、`npm run type-check`、`npm run lint` 和 `npm run format:check`。生产构建完成后，运行 `npm run preview`，默认在 [本地预览](http://localhost:4173/) 查看。

## 开发阶段

- 第一阶段交付 V1.2 设计。 [最终评审](docs/reviews/PHASE1_FINAL_REVIEW.md)
- 阶段 2.1 建立项目骨架与开发规范。 [骨架验收报告](docs/reviews/PHASE2_1_PROJECT_SKELETON_REVIEW.md)
- 阶段 2.2 初始化前端工程、统一 HTTP 客户端和演示页面。 [前端验收报告](docs/reviews/PHASE2_2_FRONTEND_REVIEW.md)

## MVP 计划

员工提出差旅需求 → 检索政策与校验规则 → 查询机票和酒店 → 确认方案并提交申请 → 人工审批 → 再次确认预订 → 创建 Mock 订单 → 查询任务结果与 Trace。

首版计划采用一个主 Agent、约 15 个 Mock Tools、2 个 Mock MCP Server、4 个基础 Skill，并建立 100 条评测用例。政策知识库支持 PDF、Word 和图片 OCR。火车票、订单取消、完整费用、Excel、真实供应商、支付、自动退款和复杂多级审批属于后续扩展。

## 第一阶段交付

| 文档 | 内容 |
| --- | --- |
| [产品需求](docs/requirements/PRD.md) | 用户角色、差旅流程、MVP 边界与验收条件 |
| [总体架构](docs/architecture/SYSTEM_ARCHITECTURE.md) | 模块化单体、多租户隔离、模块依赖与安全边界 |
| [Agent Harness](docs/architecture/HARNESS_ARCHITECTURE.md) | 任务状态、执行保护、人工审批、检查点与恢复 |
| [注册中心](docs/architecture/REGISTRY_ARCHITECTURE.md) · [政策知识库](docs/architecture/RAG_ARCHITECTURE.md) | Tool Gateway、工具路由、政策证据与结构化规则 |
| [可观测性与评测](docs/architecture/OBSERVABILITY_AND_EVALUATION.md) | Trace、Span、Metrics 和独立 Agent Evaluation |
| [ER 图](docs/database/ER_DIAGRAM.md) · [数据字典](docs/database/DATA_DICTIONARY.md) | 44 张逻辑表、租户约束、预算一致性与向量索引边界 |
| [项目目录](docs/architecture/PROJECT_STRUCTURE.md) · [开发路线图](docs/DEVELOPMENT_ROADMAP.md) · [ADR 索引](docs/decisions/ADR_INDEX.md) | 目录和开发约定、15 个阶段及其验收关卡、架构决策 |
| [V1.1 评审](docs/reviews/PHASE1_ARCHITECTURE_REVIEW.md) · [V1.2 最终评审](docs/reviews/PHASE1_FINAL_REVIEW.md) | 修订记录、静态检查结果及待验证事项 |

第一阶段文档提交为 [`693fc98`](https://github.com/hejingxiang-h/Enterprise-Travel-Agent-Platform/commit/693fc98fe9751e5e6bdbe01cfb6415b257c932fa)，包含产品需求、总体与专项架构、数据库设计、路线图、ADR 和两份评审记录。

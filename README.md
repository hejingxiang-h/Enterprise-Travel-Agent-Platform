# Enterprise Travel Agent Platform

企业差旅智能 Agent 平台。项目计划让员工通过自然语言发起差旅需求，核对企业政策，比较机票和酒店，提交申请，并在人工审批和预订确认后创建订单。

## 当前状态

**第一阶段 V1.2 设计已完成，待人工验收。** 当前仓库交付需求、架构、数据库设计和评审文档。第二阶段工程初始化尚未启动。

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

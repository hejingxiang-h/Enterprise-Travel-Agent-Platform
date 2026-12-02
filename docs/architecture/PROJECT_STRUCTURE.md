# 项目目录与开发规范

下列为目标目录。Python 子模块集中在 backend/app，保留同一应用发布边界。目录名表示职责，初次开发阶段再建立骨架和适用规范。

~~~text
/
├── AGENTS.md
├── docs/
│   ├── requirements/
│   ├── architecture/
│   ├── database/
│   ├── decisions/
│   └── DEVELOPMENT_ROADMAP.md
├── frontend/
│   ├── AGENTS.md
│   ├── src/{api,components,features,router,stores}/
│   └── tests/
├── backend/
│   ├── AGENTS.md
│   ├── app/
│   │   ├── api/
│   │   ├── bootstrap/
│   │   ├── identity/
│   │   ├── travel/
│   │   ├── policy/
│   │   ├── agent/
│   │   ├── harness/
│   │   ├── registry/
│   │   ├── rag/
│   │   ├── observability/
│   │   ├── evaluation/
│   │   ├── workers/
│   │   └── infrastructure/
│   ├── migrations/
│   └── tests/{unit,integration}/
├── mcp-servers/
│   ├── AGENTS.md
│   └── mock-travel/
├── tests/{e2e,fixtures}/
└── deploy/{compose,observability}/
~~~

## AGENTS.md 组织与内容

根规则作用于全仓库。子目录规则补充模块接口、禁止跨越的边界和必要验证。各模块 PR 说明影响范围并更新相关设计，涉及关键架构变化时补 ADR。

| 路径 | 拟写入的约束 |
| --- | --- |
| /AGENTS.md | 模块化单体、Mock 边界、迁移及验证约定。关键业务逻辑用中文注释，公共函数有类型注解，核心类有 Docstring，复杂逻辑解释原因。关键业务流程有测试，禁止删除业务规则换取通过，禁止将伪代码标为实现 |
| frontend/AGENTS.md | Vue 模块与路由组织、类型化 API、受控审批状态和权限反馈、前端与 E2E 检查 |
| backend/AGENTS.md | 应用与领域层、迁移、事务、RLS、跨租户集成验证 |
| backend/app/agent/AGENTS.md | 图节点可重入、图与 Prompt 版本、通过 Harness 调用能力 |
| backend/app/harness/AGENTS.md | 状态机、租约、预算、Interrupt、恢复和并发故障用例 |
| backend/app/registry/AGENTS.md | 发布不可变契约，Gateway 统一校验，MCP 发现和授权审计 |
| backend/app/rag/AGENTS.md | 检索前权限、证据校验、规则引擎边界、删除及跨租户验证 |
| backend/app/observability/AGENTS.md | Trace 传播、脱敏和指标标签约束、关联验证 |
| backend/app/evaluation/AGENTS.md | 隔离租户、用例及版本固定、发布回归和质量门槛 |
| mcp-servers/AGENTS.md | Mock 数据、服务凭据边界、输入输出兼容性和契约测试 |

## V1.1 设计评审入口

设计评审记录统一放在 docs/reviews/。Mock MCP 服务目录扩展为两个受控服务，建议分别承载机票和酒店接口。安全边界按 Registry 与总体架构的出站约定验证。

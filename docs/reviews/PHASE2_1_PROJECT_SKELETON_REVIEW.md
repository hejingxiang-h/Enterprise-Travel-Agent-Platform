# 第二阶段 2.1 项目骨架验收

## 目录结构

~~~text
/
├── AGENTS.md
├── README.md
├── .gitignore
├── .env.example
├── docs/
│   ├── requirements/
│   ├── architecture/
│   ├── database/
│   ├── decisions/
│   ├── reviews/
│   └── DEVELOPMENT_ROADMAP.md
├── frontend/
│   ├── AGENTS.md
│   ├── src/{api,components,features,router,stores}/
│   └── tests/
├── backend/
│   ├── AGENTS.md
│   ├── app/{api,bootstrap,identity,travel,policy,agent,harness,registry,rag,observability,evaluation,workers,infrastructure}/
│   ├── migrations/
│   └── tests/{unit,integration}/
├── mcp-servers/
│   ├── AGENTS.md
│   └── mock-travel/{flights,hotels}/
├── tests/{e2e,fixtures}/
└── deploy/{compose,observability}/
~~~

backend/app 下的 agent、harness、registry、rag、observability 和 evaluation 各有模块级 AGENTS.md。

## 新建文件与职责

| 文件 | 职责 |
| --- | --- |
| AGENTS.md | 全局架构、编码与测试、租户、安全及 Codex 工作流程 |
| frontend/AGENTS.md | 页面、路由、HTTP 契约、权限反馈与前端验证 |
| backend/AGENTS.md | 统一发布边界、应用事务、迁移、RLS 与后端集成测试 |
| backend/app/agent/AGENTS.md | LangGraph 状态及节点、图版本与 Harness 入口 |
| backend/app/harness/AGENTS.md | 执行控制、上下文、审批、Checkpoint 和恢复 |
| backend/app/registry/AGENTS.md | 注册版本、Gateway、模型及工具治理 |
| backend/app/rag/AGENTS.md | 文档接入、租户检索、证据和索引维度 |
| backend/app/observability/AGENTS.md | 任务与 Trace 关联、脱敏及指标标签 |
| backend/app/evaluation/AGENTS.md | 版本化数据集、可复现回归和阻断性断言 |
| mcp-servers/AGENTS.md | Mock 服务契约、输入与权限校验和出站限制 |
| .gitignore | 忽略本地配置、依赖、编译缓存、IDE 临时文件、日志和上传 |
| .env.example | 环境变量占位及本地安全默认值 |
| docs/reviews/PHASE2_1_PROJECT_SKELETON_REVIEW.md | 记录 2.1 变更和验收证据 |

另更新根 README.md，保留第一阶段文档索引并补充技术栈、目录和本地运行计划。

## AGENTS.md 父子继承检查

从四个目标工作目录分别向 Git 根目录回溯，并读取各文件的条款。均发现根规范及适用的子级规范，仓库对应路径未发现 AGENTS.override.md。以目标目录作为新 Codex 运行起点时，项目规范按下表顺序加载，较近的规范补充父级。此次验证为文件路径与内容模拟，未启动新 Codex 会话或连接模型。 [Codex AGENTS.md 发现规则](https://learn.chatgpt.com/docs/agent-configuration/agents-md#how-codex-discovers-guidance)

| 假设工作的目录 | 仓库规则读取顺序 | 继承依据及子级补充 | 冲突检查 |
| --- | --- | --- | --- |
| frontend/ | AGENTS.md → frontend/AGENTS.md | 根「总体架构与模块职责」规定页面与 HTTP 边界，「RAG 与安全」要求权限校验。前端「开发规范」「安全要求」补充 Axios 类型化调用、两次确认分别展示和后端鉴权。 | 未发现，前端反馈按后端授权结果显示 |
| backend/app/agent/ | AGENTS.md → backend/AGENTS.md → backend/app/agent/AGENTS.md | 根「Agent、Harness 与 Tool Gateway」要求 Harness 入口和网关执行，后端「允许依赖」要求公开端口。Agent「开发规范」补充类型化状态、局部更新、节点可重入及固定版本。 | 未发现，Agent 通过注入契约编排 |
| backend/app/harness/ | AGENTS.md → backend/AGENTS.md → backend/app/harness/AGENTS.md | 根要求长任务持久化及审批，后端「安全要求」要求可信事务级租户上下文。Harness「开发规范」「安全要求」补充 Outbox、租约、Fencing Token、Saver 归属及恢复检查。 | 未发现，应用事务和图持久化各按职责执行 |
| backend/app/rag/ | AGENTS.md → backend/AGENTS.md → backend/app/rag/AGENTS.md | 根「RAG 与安全」要求先授权再检索、保存证据和区分规则判定，后端要求 RLS。RAG「开发规范」「安全要求」补充文档生效期、出库复检、证据定位和向量维度。 | 未发现，越权拒绝且检索内容按不可信数据处理 |

## 与 V1.2 的差异

保留 V1.2 模块边界。目录设计正文列出 mock-travel，评审补充建议隔离机票和酒店服务，因此本次使用 flights/ 和 hotels/ 子目录。根 README.md、.gitignore、.env.example 由本任务要求补齐，docs/reviews/ 沿用既有评审位置。Skill 定义归 Registry，相关设计文档沿用注册中心架构。

## Git 状态与遗留问题

起始 main 与本地 origin/main 跟踪分支一致，工作区干净。阶段 2.1 的提交范围为 README.md 更新和 13 个新文件，第一阶段设计文档保持原样。空目录已在本地创建。Git 只跟踪文件，完整目录树可查阅本报告，空目录将在添加实际文件后随提交纳入。

## 验收结果

目录、规范文件、忽略规则和四个场景的继承关系已作静态核对。依赖安装、工程运行、数据库、外部模型及业务实现属于后续小阶段。2.1 交付待人工验收。

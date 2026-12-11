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

关键业务逻辑必须有测试。模块变更运行相关专项，跨模块变更运行相关集成测试，数据库和安全变更运行对应的真实环境专项。按风险覆盖安全、权限、审批、幂等、并发、故障与恢复。大型阶段结束时对最终源码执行一次完整回归；与本次变更无关且已有可靠证据的测试无需重跑。不得为节省 Token 跳过必要验证。

接口、迁移或架构变化同步更新对应文档及 ADR，保留历史评审记录。详细设计继续由原有架构文档维护。

## Codex 开发工作流程

先检查工作树、目标路径的规范和相关设计，保留既有用户修改。从根到目标目录依次核对 AGENTS.md，模块规则补充全局约束。按当前阶段范围实施，运行适用验证并报告变更、结果与遗留项。阶段内部推进、检查点和人工验收遵循下列规则。

### Token 与上下文使用

在保证代码质量、安全性和测试覆盖的前提下，减少重复读取、分析、测试和文档生成。恢复任务时优先按顺序读取以下四份入口，再核对当前任务涉及的 AGENTS.md：

1. [PROJECT_STATE.md](PROJECT_STATE.md) 维护长期项目状态。
2. [CURRENT_TASK.md](CURRENT_TASK.md) 维护当前任务及恢复入口。
3. [ENGINEERING_DECISIONS.md](ENGINEERING_DECISIONS.md) 维护已确认决策及原始 ADR 入口。
4. [PHASE_ACCEPTANCE.md](PHASE_ACCEPTANCE.md) 维护阶段验收状态和准入条件。

工程风险统一在 [HARNESS_ENGINEERING_RISKS.md](docs/reviews/HARNESS_ENGINEERING_RISKS.md) 跟踪。只查阅与当前任务有关的架构、源码和 Migration，避免每次启动都扫描全仓。复用已确认的架构决策，只有出现新证据或需求变化时才重新讨论。

将修改限定在任务涉及的模块。优先复用现有 Repository、Service、Schema 和测试工具，避免重复实现、无实际用途的抽象以及重复生成已有设计文档。

默认精简汇报完成内容、修改文件、测试结果、失败及风险、下一项任务和交付位置。详细日志保存在文件中，出现问题时再展开根因及相关日志。省略重复的项目背景和已经明确的完整执行计划。

## 人工评审与工程交付规则

### 1. 默认执行模式

以大型功能闭环为工程实施和人工验收单位。阶段内部的 Migration、Repository、Service、API、测试及其他关联模块由 Codex 自主连续实施。内部测试门禁通过后，自动进入下一模块，无需等待人工确认。

### 2. CHECKPOINT 检查点

阶段未完成且执行中断或确需保存检查点时，保存实际工程成果，更新 `CHECKPOINT_STATUS.md` 并生成 CHECKPOINT ZIP。记录当前 Migration、已完成任务、剩余任务、测试结果和风险。下次执行从检查点直接恢复未完成任务。CHECKPOINT 默认无需人工评审，当前阶段按已获授权继续实施。

### 3. 强制提前评审条件

仅在以下情况提交 CHECKPOINT ZIP 进行人工评审：

- 核心架构契约冲突。
- 重大安全风险。
- 不可逆数据风险。
- 必须修改已经确认的核心设计。
- 连续尝试后仍无法解决的工程阻断。
- 必须由用户决定的业务需求。

普通工程问题、测试失败和待实现功能不构成人工评审阻断条件，由 Codex 自主处理并继续验证。

### 4. VERIFIED 正式评审

整个大型阶段完成且满足全部验收条件后，生成 VERIFIED ZIP。包内必须包含实际源码、Migration、测试、原始日志、JUnit XML、锁矩阵、风险清单、Git 状态、Git Diff 和 SHA-256 清单。生成后停止，等待人工统一验收。人工验收通过后方可进入下一大型阶段。

### 5. 禁止事项

- 禁止将内部模块完成作为整个阶段完成。
- 禁止频繁申请非必要人工评审。
- 禁止因生成 CHECKPOINT 而停止正常工程推进。
- 禁止使用旧阶段材料冒充当前成果。
- 禁止伪造测试结果。
- 禁止未经人工验收自动进入下一大型阶段。

## Git 版本管理与 Commit History 规范

本节适用于整个仓库。所有 Codex 任务在涉及 Git 操作时都必须遵守；本节补充全局开发流程，不替代项目原有的架构、安全、测试和阶段验收要求。

### 1. 提交原则

1. 每个独立开发任务或阶段，在实现完成、相关验证通过并达到验收条件后，使用一条新的 Git Commit 记录。
2. 每条新提交必须生成新的 Commit Hash，并保留可追溯的提交历史。
3. 不要把多个边界清晰、已分别完成的任务随意合并成一条提交。
4. 不要为了增加提交数量而拆分没有独立意义的修改；同一任务内紧密相关的变更可以放在同一条 Commit。
5. 讨论、方案设计或尚未完成的工作不要求提交。若项目阶段要求先等待用户验收，则验收通过后再提交。
6. 如果用户明确要求只检查、不提交，必须遵守，不得自行创建 Commit。

### 2. 提交前检查

每次准备提交前，按顺序执行并检查结果：

```bash
git branch --show-current
git status --short --branch
git diff --check
git diff
git diff --cached
```

根据实际情况检查未跟踪文件，并确认本次变更的归属。只暂存当前任务相关文件，优先使用明确文件路径，不要不加判断地执行 `git add .` 或 `git add -A`。

提交前必须确认：
- 没有误包含其他任务或用户尚未完成的修改；
- 没有提交 `.env`、访问令牌、密码、私钥、证书或其他敏感信息；
- `.env.example` 等示例配置不包含真实密钥；
- 测试和必要检查已执行，结果如实记录；
- 当前分支符合项目约定。

如果工作区存在无法确认归属的修改、冲突、敏感信息风险或测试失败，暂停提交并向用户说明，不得擅自覆盖、丢弃或重置这些修改。

### 3. Commit Message 格式

使用 Conventional Commits 风格：

- `feat:` 新增功能
- `fix:` 修复问题
- `refactor:` 重构代码
- `docs:` 更新文档
- `test:` 增加或调整测试
- `chore:` 工程配置、依赖或基础设施维护
- `perf:` 性能优化
- `ci:` CI/CD 配置调整

提交说明应简洁、具体，准确描述本次变更，优先使用中文。例如：

```text
feat: 完成差旅申请模块
chore: 新增 Redis 与 Celery 基础设施
fix: 修复租户上下文清理问题
test: 增加差旅审批流程集成测试
docs: 更新阶段 2.5 部署说明
```

### 4. 创建提交与提交后核验

确认以上检查通过后，执行：

```bash
git add <本次任务涉及的明确文件路径>
git diff --cached
git commit -m "type: 本次任务说明"
git status --short --branch
git log -5 --oneline --decorate
```

提交后核对新 Commit Hash、提交说明和文件范围，确认工作区状态。不得仅凭命令执行无报错就宣称提交成功；必须检查 Git 返回结果和提交历史。

### 5. 保护已有历史

未经用户明确授权，禁止执行任何可能改写、删除或覆盖已有提交历史的操作，包括但不限于：

- `git commit --amend`
- `git reset --hard`
- 对已共享提交进行历史改写的 `git rebase`
- `git push --force`
- `git push --force-with-lease`
- 对已有提交进行 Squash 或其他会改变共享历史的操作
- 删除远程分支或覆盖远程历史

如确实需要修正已提交内容，默认通过新的修复 Commit 完成。遇到合并冲突或远程历史分歧时，先分析并向用户说明，不得擅自强制覆盖。

### 6. Push 规则

1. `git commit` 是创建本地提交；`git push` 是同步到远程仓库，两者必须明确区分。
2. 只有用户明确要求同步远程，或当前任务/项目流程已明确授权 Push 时，才执行普通 `git push`。
3. Push 前确认远程仓库、当前分支和目标分支正确。
4. 禁止强制推送。普通 Push 被拒绝时，先检查原因并向用户报告。
5. Push 后核验远程同步结果；未 Push 时明确说明提交仅存在于本地。

### 7. 每次提交后的汇报

每次成功创建 Commit 后，向用户简要报告：

- 本次提交完成的任务；
- Commit Message 和完整或可复制的 Commit Hash；
- 当前分支；
- 本次提交涉及的主要文件；
- 执行过的测试及结果；
- 是否已 Push 到远程；
- 最近 5 条 Commit History；
- 尚未解决的问题或风险（如有）。

### 8. 与阶段开发流程的关系

遵循项目既定的分阶段开发和人工验收流程，不得为了 Git 提交而提前进入下一阶段。每个阶段完成后，先完成测试、结果汇报和用户验收；验收通过后再为该阶段创建独立 Commit，并按授权情况 Push。用户明确要求立即提交时，仍须先完成提交前安全检查。

## 全项目 Mock 数据规范

新业务 Mock 数据统一放在 mock_data/，按域、供应商和场景组织，优先用 JSON 或 YAML，重要数据记录 Schema、用途、来源及版本。仅测试 Fixture Loader 可读取。生产入口、Repository 与 Service 禁止加载或硬编码 Mock 数据。只允许虚构参数，不允许真实凭据、订单或个人证件。数据库夹具、连接控制和故障注入可保留在测试代码。真实 PostgreSQL 权限、约束和 RLS 必须通过真实数据库验证。迁移旧数据时保留有效测试及原有断言。

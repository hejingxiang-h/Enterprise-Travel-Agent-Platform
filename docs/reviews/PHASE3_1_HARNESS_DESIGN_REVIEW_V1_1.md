# 阶段 3.1 Harness 设计深度评审修订 V1.1

本次定向修订保留原模块划分、四套状态机、技术路线、模块化单体和 3.2～3.8 顺序。执行前复核根及 backend、harness、agent、registry 的开发规范，并核对总体架构、Harness 总览和详规、原验收报告。当前分支为 `main`，基线 `8d0d26f`。既有 `AGENTS.md` 编辑保留。

## 修订前后与 Git 变更清单

| 文件 | 修订前 | V1.1 |
| --- | --- | --- |
| [总体架构](../architecture/SYSTEM_ARCHITECTURE.md) | Skill 权限散见于模块和审查条目 | 明确 Skill 在 Harness 内继承已授权上下文，禁止持有供应商密钥，每个工具经 Gateway 独立校验 |
| [Harness 总览](../architecture/HARNESS_ARCHITECTURE.md) | 旧基线使用 checkpoint_key，并链接 3.1 详规 | 标明实际 Saver checkpoint_id 术语及 V1.1 入口 |
| [ER 图与数据模型](../architecture/harness/HARNESS_ER_DIAGRAM.md) | 笼统以 tenant_id 为目录默认，目录使用 resume_state，跨任务凭证授权缺少完整清单 | 区分平台全局制品与租户发布绑定，列出六项租户唯一键、复合外键及跨任务复用约束。Checkpoint 增加父链、发布状态和版本校验字段，去除 resume_state，补齐命令回执与执行许可证据 |
| [执行生命周期](../architecture/harness/EXECUTION_LIFECYCLE.md) | 任务命令、预算、检查点双写和审批许可为原则性设计 | 列出六个任务 API，定义可信主体、命令去重、CAS 与恢复依赖。补齐 Saver 与目录双向断点、两阶段许可和五层预算 |
| [状态机](../architecture/harness/STATE_MACHINES.md) | READY 前置检查与许可边界不够明确 | 保留图与状态，明确 READY 只是准备就绪，批准、报价及最终外部许可分别处理 |
| [安全与租户隔离](../architecture/harness/SECURITY_AND_TENANT_ISOLATION.md) | 界定了 RLS、池化和 Saver 角色，但未单列共享角色失陷 | 区分可信应用身份、数据库 RLS、运行角色、安全函数与高隔离部署。Saver 全入口以真实数据库做负向验证，先固定版本并完成 PoC |
| [开发计划](../architecture/harness/HARNESS_DEVELOPMENT_ROADMAP.md) | 恢复命令、Saver 安全和预算继承的分阶段边界不清晰 | 3.2 固定命令，3.3 可信派发及租约，3.4 版本安全 PoC，3.5 五层预算，3.6 Gateway 幂等对账，3.7 审批与许可，3.8 综合验收 |
| [ADR 索引](../decisions/ADR_INDEX.md) | ADR-023～025 记录初始选择 | 链接命令、凭证及 Saver 审核门槛，ADR-025 保持待决策 |
| 本修订报告 | 无 | 记录差异、待验证事项与自检情况 |

## 待实现与验证

- 3.2 应验证重复命令、同键不同摘要、允许的任务转换、权限变更和 CAS 竞态。恢复命令登记不授予 Worker 执行权。
- 3.3～3.4 应固定依赖，验证 Saver 的 put、put_writes、get_tuple、list 及锁定版实际入口，覆盖线程、父链、旧 fence、跨租户访问与目录/Saver 双向断点。共享 Runtime 角色失陷仍需独立租户部署等额外边界。
- 3.5 应实测多模型 Tokenizer、未知消耗、并发预留和回放后预算不重置。
- 3.6～3.8 应验证跨任务凭证拒绝、审批撤销、报价过期、取消与授权派发竞态，以及未知结果对账。执行许可只能依赖可核实的新鲜授权和业务版本。

## 自检与验收状态

Mermaid 11.17.2 解析了 `docs/` 下的 12 个图块，全部通过。检查 41 份 Markdown 中的 74 个相对链接，并通过 `git diff --check`。本阶段仅修订 Markdown，未修改业务代码或迁移，未执行数据库变更，未创建 Git 提交。等待人工验收，3.2 尚未开始。

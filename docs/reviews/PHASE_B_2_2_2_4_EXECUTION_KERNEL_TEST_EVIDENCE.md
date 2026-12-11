# B.2.2.2-4 阶段测试证据

## M31 最终验证

原始日志和 JUnit XML 随本地评审包保存。下列链接按仓库相对路径定位，解压评审包后可直接查阅。

以 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18` 在临时 PostgreSQL 和 Redis 上执行。先将非空历史库前向迁移至 31 并比对摘要，再执行专项及后端全量回归。16 项降级相关用例按阶段约束列为 NOT_RUN。

最终 PostgreSQL 专项 83 项通过，后端全量回归 297 项通过，均无失败或错误。Ruff lint、格式检查与 Git diff 检查通过。临时容器清理和进程环境恢复已验证。真实预约复验曾因测试 Proof 有效期超出租约而被拒绝。修正后按预约的真实租约期限签发并完成整套回归。[修正前日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142339-ca3288e378af/postgresql-tests.log)

- [最终命令、结果及清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/commands.log)
- [真实 PostgreSQL 专项](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/postgresql-tests.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/postgresql-tests.xml)
- [后端全量回归](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/full-pytest.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/full-pytest.xml)
- [前向迁移](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/migration.log) · [历史数据摘要](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-142545-6c2240e59947/head-history.log)

| HTTP 场景 | HTTP 请求 | 模拟副作用 | Attempt 最终状态 | Ledger 关闭结果 |
| --- | ---: | ---: | --- | --- |
| 回执签名有效、确认成功 | 1 | 1 | CLOSED | SUCCEEDED |
| 已明确拒绝 | 1 | 0 | CLOSED | FAILED_CONFIRMED |
| 执行后响应丢失 | 1 | 1 | CLOSED | UNKNOWN |
| 响应超过调用期限 | 1 | 1 | CLOSED | UNKNOWN |

端到端用例经真实 `permit_api.issue`、租约领取和预约函数形成授权目标。每个场景使用两个并发 Sender 调用竞争同一领取，验证实际 HTTP 请求次数与关闭回执。HTTP 单测另外验证稳定操作 ID 的重放、异内容冲突及错误验证公钥，服务只保存一条模拟副作用。

M27～M29 测试运行与失败恢复记录参见 [CHECKPOINT_STATUS](../../CHECKPOINT_STATUS.md)。原始日志与 JUnit 由各独立 run ID 保留。下文为 M24 基线证据。

本轮交付核对了前次 M31 归档内的源码、配置、Fixture、测试及最终 run 文件与工作区的字节一致性，并读取原始日志和两份 JUnit 核对统计。业务源码与测试未变更，沿用该次运行证据。

## M24 历史基线

当前仅记录权威事实底座专项。数据库验证使用独立临时 PostgreSQL 16.15 与 Redis，未执行降级或连接持久化业务数据库。

| 运行 | 命令与结果 | 原始证据 |
| --- | --- | --- |
| `20261205-163137-cb40cb130c2e` | `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18 -ExecutionAuthorityOnly`。从含历史记录的 18 前向升级到 24，历史摘要一致，专项 2 passed。 | [命令](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163137-cb40cb130c2e/commands.log) · [迁移](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163137-cb40cb130c2e/migration.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163137-cb40cb130c2e/execution-authority-tests.xml) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163137-cb40cb130c2e/cleanup.log) |
| `20261205-163356-ebbb4692da0c` | `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -ExecutionAuthorityOnly`。空库升级到 24，最终版专项 2 passed，0 failed/errors/skipped。 | [命令](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163356-ebbb4692da0c/commands.log) · [日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163356-ebbb4692da0c/execution-authority-tests.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163356-ebbb4692da0c/execution-authority-tests.xml) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-163356-ebbb4692da0c/cleanup.log) |

最终版专项覆盖真实 LOGIN 读回版本、无 GUC、跨 Task、跨 Tenant、旧版本、直接 SELECT、SET ROLE、普通 Worker 执行拒绝及三表 FORCE RLS。双连接通过 `pg_blocking_pids` 观测阻塞，撤销提交后原请求返回 `42501`。两次运行均记录容器清理及环境恢复。

迁移 Metadata 与既有 Proof 密码学单测同次执行，共 40 passed。Ruff lint、Ruff format --check 与 `git diff --check` 通过。16 项降级用例继续列为 NOT_RUN。合并阶段全量回归、审批、Proof 数据库验签、consume、发送和关闭的集成测试均未执行。本轮首个 Ruff 检查发现一处行宽超限，已修正并复查通过。

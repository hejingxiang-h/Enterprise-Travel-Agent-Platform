# Evidence + Recovery · M39 工程验收

当前 M39 的交付及测试结论见 [阶段评审](docs/reviews/PHASE_B_2_2_2_EVIDENCE_RECOVERY_REVIEW.md) 和 [当前任务](CURRENT_TASK.md)。下文保留当时的工程检查点。

## Evidence + Recovery · M32 历史检查点

**PARTIALLY_COMPLETED**。M31 已由人工验收，当时开发 Head 为 `20261203_32`。签名底座、Fact、Todo、处理回执及默认拒绝访问已实现。

- 隔离 PostgreSQL 16.15 非空历史库前向升级至 M32，历史行摘要一致。专项 4 项通过，覆盖外键目标及三个真实登录类别的直接访问拒绝。[运行证据](docs/reviews/PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-150815-2c9912486230/commands.log)
- 初次升级已到 M32，历史核对因工具仍期待 M31 中断。修复后使用 Alembic 链的实际 Head 重跑。[首轮日志](docs/reviews/PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-150711-3002990b912d/head-history.log)
- Evidence 密码学与迁移单测 12 项通过，1 项降级相关未执行。后续 Evidence 登记、认领恢复、Recovery 与 Reconciliation、UNKNOWN 收尾和人工介入尚未接通。端到端故障测试与最终全量回归尚未执行。
- 检查点用于保存和恢复本阶段进度，暂无需要人工决策的工程阻断。

## PHASE B.2.2.2-4 · M31 已人工验收

最终 Head 为 `20261203_31`。隔离执行闭环、历史前向升级和后端回归已通过。最终运行 `20261211-142545-6c2240e59947` 的 PostgreSQL 专项 83 项通过，后端回归 297 项通过，16 项降级用例 NOT_RUN。评审入口见 [执行内核评审](docs/reviews/PHASE_B_2_2_2_4_EXECUTION_KERNEL_REVIEW.md) 和 [测试证据](docs/reviews/PHASE_B_2_2_2_4_EXECUTION_KERNEL_TEST_EVIDENCE.md)。

## M29 历史检查点

**PARTIALLY_COMPLETED**。Alembic Head 为 `20261203_29`。本检查点用于恢复工程实施，统一阶段验收仍以 A～E 完整闭环为准。M26 原包保持可追溯。

隔离预订已跑通原件 HMAC 复核、Snapshot、独立 `mock-flight-booking` 请求编译及审批落库。M27 实现持久 Decision，人工审批和受控免审批均以真实 PostgreSQL 验证。M28 实现内部 Ed25519 公钥目录及撤销。M29 实现 Proof v2、锁外原件复核、受限签发登记、独立验签回执及撤销。

| 证据 | 结果 |
| --- | --- |
| `20261205-165842-411829f1f971` | PostgreSQL 组合专项 13 passed，包含旧 quote 回归及非空库 18→26 前向升级。 |
| `20261205-165923-768bef89a0bb` | 最终权威事实和审批专项 4 passed，实际 PostgreSQL 阻塞后拒绝已撤销策略的审批。 |
| `20261205-170034-d57c0c1d14d2` | 47 个策略、密码学和 Metadata 测试通过。Ruff lint、format 与 Git diff 检查通过。 |
| `20261205-173123-837add3c65dd` | M27 专项 6 passed。人工与免审批均观测到并发冲突等待并返回原 Decision。 |
| `20261205-173710-a7fda9ab6d2a` | M28 公钥撤销竞争 1 passed，独立验签 LOGIN 等待实际行锁后被拒绝。 |
| `20261206-090544-444a96a983f5` | Docker 引擎未启动，专项未运行；恢复引擎后另起运行。 |
| `20261206-090735-e0ca21a9a9ec` | 6 passed，1 failed。首次 Proof 登记在读取 Snapshot 前比较指纹，已修正取锁与校验顺序。 |
| `20261206-090940-98cdcf98dd02` | M29 修正后专项 7 passed。非空隔离库升级到 29，历史摘要一致。 |
| `20261206-091125-3546c307422d` | 策略、Ed25519 v1/v2、对象复核及 Metadata 48 passed。Ruff lint、format 和 Git diff 检查通过。 |
| `20261206-091232-c9892d67b149` | 最终源码 M29 PostgreSQL 专项 7 passed，覆盖独立签发 LOGIN 读取材料、锁外复算、签发登记、独立验签回执、重复登记及撤销拒绝。非空隔离库升级 18→29，历史摘要一致。 |

NOT_RUN 包括最终全量回归、16 项降级用例、真实供应商，以及消费、Mock HTTP 和关闭的端到端验收。早期检查点报告及失败证据保留各自记录时的范围与数据。

恢复入口为 `consume_permit`。下一项任务是以 Gateway 独立身份在批准的锁序内保护 Outbox、Receipt、双 Fence、Proof、验签回执、Key、审批及当前事实，再原子写入消费回执、AUTHORIZED 和 Ledger CAS。消费审查需特别覆盖历史 Permit、未知提交、一键一次授权和锁后撤销。现有 Proof 和验签回执不提供外发资格。无待人工决策的阻断项。

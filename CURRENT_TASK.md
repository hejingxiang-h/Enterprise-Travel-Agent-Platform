# 当前任务

Evidence + Recovery 已完成 M39 隔离工程验证，等待统一人工评审。M31 隔离执行闭环已通过人工验收。

- Alembic Head 为 `20261203_39`。隔离路径已覆盖签名原件校验、Evidence 与观察待办原子登记、Recovery 领取及交接、只读查单、成功及封存拒绝归约、人工审批与处理回执。M39 增加领取历史、有限退避和转人工。
- 非空历史库前向升级、94 项 PostgreSQL 专项、320 项后端全量回归、Ruff 与 Git diff 检查通过。16 项降级用例按约束记为 NOT_RUN。阶段结果以 [阶段评审](docs/reviews/PHASE_B_2_2_2_EVIDENCE_RECOVERY_REVIEW.md) 及其原始证据为准。
- 当前任务为人工核验 VERIFIED 包。生产接入风险单独跟踪，Harness 完整集成验收须另获准入。
- 遵循 [V3 FINAL](docs/reviews/PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md) 及 [全局锁顺序](docs/reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。Mock 数据集中使用 `mock_data/`。
- 本阶段仅使用隔离环境，禁止开放真实供应商、操作持久化业务数据库、修改历史 Migration、提交或推送 Git。

# 工程决策

下表给出既定决策的检索编号。详细设计和正式 ADR 仍由各自源文档维护。

| 编号 | 决策 | 原因 | 影响范围 | 修改条件 |
| --- | --- | --- | --- | --- |
| ED-01 | 模块化单体，API 与 Worker 在统一后端发布边界内独立运行 | 共享业务契约并保留进程隔离 | 全仓 | 架构评审及 ADR |
| ED-02 | LangGraph 图编排、Harness 运行治理、Registry 管版本、Tool Gateway 统一调用 | 在模型输出和外部副作用之间执行确定性校验 | Agent、Harness、Registry | 架构评审及 ADR |
| ED-03 | 复合租户键、可信事务级租户身份、默认拒绝 RLS、运行角色最小权限 | 在连接复用及多进程下保持授权隔离 | API、数据库、Worker | 安全评审及真实 PostgreSQL 验证 |
| ED-04 | Outbox、Lease、Fencing Token、Checkpoint 和持久回执 | 支持至少一次传递、进程恢复和旧代拒绝 | Harness、Relay、Worker | 评审事务边界及并发证据 |
| ED-05 | 可信审批/Decision、独立签发和验签、一次许可消费、受控发送；未知结果冻结 | 将一次外发绑定到确切的业务请求和授权版本 | 执行内核 | 按 V3 FINAL 审批契约变更并验证故障矩阵 |
| ED-06 | RAG 检索与结构化规则独立；真实权限、事务和锁使用 PostgreSQL 测试 | 保留证据可追溯性并验证数据库实际行为 | Policy、RAG、测试 | 评审对应契约与验证方式 |

[ADR 索引](docs/decisions/ADR_INDEX.md) · [V3 FINAL](docs/reviews/PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md) · [全局锁审计](docs/reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)

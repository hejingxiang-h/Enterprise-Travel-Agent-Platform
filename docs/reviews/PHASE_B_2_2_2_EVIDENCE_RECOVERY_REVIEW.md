# Evidence + Recovery 工程评审

**隔离工程门禁通过，待统一人工评审。** 最终 Alembic Head 为 `20261203_39`。非空历史库前向升级后摘要一致；真实 PostgreSQL 专项 94 项通过，后端全量 320 项通过，16 项降级用例 NOT_RUN。Ruff lint、格式检查和 Git diff 检查通过。Harness 完整集成验收尚未获准。

## 整改后的工程范围

当前源码以 M32 的签名及存储底座为前置，向前实施至 M39。M31 人工验收记录保留。以下交易均在隔离环境执行，不授予 Recovery 任何写供应商、重新消费 Permit 或重发权限。

| 迁移 | 实际增量 |
| --- | --- |
| M33 | 独立 Verifier 对内容地址和原件 SHA-256 验证，并校验 Ed25519 及账号身份。专用 LOGIN 的受限函数核对实际租户、请求摘要、有效 Key、Grant、Task、Ledger、Attempt 和代次，原子登记 Fact 和观察待办。 |
| M34 | 领取在短事务中进行，代次递增。采纳事务再次检查授权及 Ledger 版本，追加 Observation Event 及处理回执。已完成请求可读回原回执。 |
| M35 | 已采纳的可信成功证据驱动 `UNKNOWN → RECONCILIATION_REQUIRED → SUCCEEDED`，两个状态 Event 与回执原子提交。 |
| M36 | 已消费且原 Gateway 执行资格失效时可接管，Attempt 关闭并冻结为 UNKNOWN。消费回执和原 Fence 保留。 |
| M37 | 人工请求、审批/撤销及执行以不同真实 LOGIN 和主体绑定。审批绑定证据、请求摘要、有效期及 Ledger 版本，获准审批的一次消费与归约同事务。 |
| M38 | 仅凭隔离供方查询的持久封存拒绝证明进行失败归约。空查单、超时、身份或摘要不符时冻结。只读查询具有独立凭据及签名域。 |
| M39 | 领取代次历史、有限退避及转人工。已提交回执阻止重复处理。 |

## 锁与边界

| 写入路径 | 取锁和提交边界 |
| --- | --- |
| Evidence 登记 | Verifier S → Trust S → Task U → Ledger K → Attempt K → Verifier Grant S → Fact 插入 → Todo 插入 |
| Todo 领取与退避 | 独立事务取得 Todo 锁，随后写该代尝试历史；读取提交态授权只用于调度筛选 |
| Observation 采纳 | Recovery S → Trust S → Task U → Recovery Grant S → Ledger U → Attempt K → Fact K → Todo U → 尝试历史 → Event → Receipt |
| UNKNOWN 接管 | 历史 Gateway S → Recovery S → Task U → Recovery Grant S → Ledger U → Gateway Lease S → Attempt U → Event → 交接回执 |
| 对账归约 | Recovery S → 可选人工执行主体 S → Trust S → Task U → Recovery Grant S → Ledger U → Attempt K → Fact K → 可选审批 U → Event → 归约回执 |
| 人工决定 | 独立身份 Scope S → Task U → Ledger K → Attempt K → Fact K → 审批 U；取锁后复核时效 |

公网调用与数据库状态事务分离。供方只读查询锁定 loopback，生产 Evidence Source、真实供应商及其终局证明、生产对账接管和生产 IAM/KMS 均保留为上线前风险。[风险清单](HARNESS_ENGINEERING_RISKS.md) · [全局锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) · [测试证据](PHASE_B_2_2_2_EVIDENCE_RECOVERY_TEST_EVIDENCE.md)

调查服务先提交初始待办领取，再调用可信只读查询及签名证据登记适配器。其后采纳初始观察和已持久化的新观察，使用新回执版本归约；初始观察的历史读回不会再次触发查询。若进程在后续事实登记后退出，新事实待办保留，后继领取可继续处理。[调查服务](../../backend/app/workers/recovery_reconciliation_service.py)

## M32 首轮冻结历史

**未达到最终验收门槛。** 工程核验使用 `E:\Enterprise-Travel-Agent-Platform` 的 `main` 工作树，提交基线为 `b0ad39d`，Alembic 唯一 Head 为 `20261203_32`。M31 保留已通过的人工验收结论。

| 范围 | 工作树核验 | 最终验收 |
| --- | --- | --- |
| Evidence | v1 规范正文、Ed25519 签名信封、M32 不可变数据结构及默认拒绝访问。未见权威来源适配器、受限登记或原子生成观察待办 | 未满足 |
| Recovery 与 UNKNOWN | M19/M20 有授权与信任管理，M31 有发送结果 UNKNOWN 冻结；未见恢复主体执行收尾及已消费许可接管入口 | 未满足 |
| Reconciliation | 有 Ledger 状态枚举及待办/回执表；未见开始对账、锁内复核并归约和历史回执读回 | 未满足 |
| 人工介入 | M31 预发送审批仍可追溯；未见对账专用审批、执行职责分离与消费回执事务 | 未满足 |
| PostgreSQL 验证 | M32 专项覆盖真实登录的直接访问拒绝、ENABLE/FORCE RLS、复合 FK 及完整唯一目标；运行入口未接通 | 仅存储底座 |
| 恢复端到端 | 未找到撤销竞争、领取过期、未知提交读回、防重复归约、进程崩溃或人工接管的可运行测试 | NOT_RUN |

另有独立回归失败。既有 `test_catalog_and_migration_head` 将版本写死为 M31，实际数据库已正确前向升级到 M32。冻结核验保留了失败断言及原始记录。[失败用例源码](../../backend/tests/integration/test_postgresql_engineering_baseline.py)

M32 存储专项 4 项通过。既有 PostgreSQL 专项 82 项通过、1 项失败，后端全量回归 311 项通过、1 项失败，16 项降级用例为 NOT_RUN。两套回归的失败均来自同一版本断言。

[数据库迁移](../../backend/migrations/versions/20261203_32_recovery_evidence_storage.py) · [签名源码](../../backend/app/workers/recovery_evidence_crypto.py) · [权限与约束测试](../../backend/tests/integration/test_recovery_evidence_storage_postgres.py) · [测试证据](PHASE_B_2_2_2_EVIDENCE_RECOVERY_TEST_EVIDENCE.md)

首轮冻结只复核和记录工作树及测试，当时未生成 VERIFIED 包。

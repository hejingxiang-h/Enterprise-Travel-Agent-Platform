# B.2.2.2-4 执行内核评审

当前 Alembic Head 为 `20261203_31`。隔离预订链路从权威事实、审批和持久 Decision，经过 Proof 签发、独立验签、原子消费、受控 Mock HTTP，落到 Attempt 关闭及 Ledger Event。以下 M24 工程记录为历史证据。M29 检查点记录已经完成的签发和撤销测试。[测试证据](PHASE_B_2_2_2_4_EXECUTION_KERNEL_TEST_EVIDENCE.md)

## M30～M31 隔离回路

- `consume_permit` 只接受原 Gateway LOGIN。原子追加消费回执和 `ATTEMPT_AUTHORIZED`，并通过 CAS 推进 Attempt 与 Ledger。操作失败整体回滚。历史回执按原 Gateway 凭据代只读。
- 独立 Sender LOGIN 在数据库提交一次性领取事务，服务随后按原 Artifact 摘要复核字节并发送。目标固定为 loopback 预订路径，测试启动时注入临时端口、公钥及随机认证材料。供应商幂等键使用原业务操作 ID。
- 独立 Mock HTTP 监听服务保存其自身的请求与副作用计数，使用 Ed25519 签名响应。Sender 验证签名后登记观察。Gateway 只根据已提交观察关闭，落库 `SUCCEEDED`、`FAILED_CONFIRMED` 或 `UNKNOWN`。Gateway 与 Sender 使用不同数据库登录和函数权限。
- 成功和明确拒绝分别产生 `ATTEMPT_CLOSED_SUCCEEDED`、`ATTEMPT_CLOSED_FAILED`。响应丢失和超时产生 `ATTEMPT_UNKNOWN_HANDOFF`。历史关闭回执可通过原 Gateway 查询，重复请求不新增 Event。
- 领取后进程失联且缺少观察时保留持久领取，冻结自动重派。生产外发、生产供应商证据归约及对账接管沿用各自后续准入条件。[风险清单](HARNESS_ENGINEERING_RISKS.md)

锁顺序、外键和权限职责集中记录在全局审计中。[锁矩阵](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)

## 最终冻结与验收状态

| Migration | 本阶段内容 |
| --- | --- |
| 24～26 | 权威事实存储、受限发布、版本及撤销、可信审批 |
| 27～29 | 不可变 Execution Decision、内部 Proof Key Directory、Proof 及独立验签 |
| 30～31 | 原子消费及消费回执、受控发送交接及 Attempt 关闭 |

隔离 PostgreSQL 专项 83 项通过，后端全量回归 297 项通过，两者均无失败、错误、跳过或预期失败。16 项降级相关用例按约束列为 NOT_RUN。四种真实 HTTP 场景各发送一次；成功、响应丢失和超时各产生一次模拟副作用，明确拒绝产生零次。四种 Attempt 均已关闭，响应丢失和超时对应 Ledger `UNKNOWN`。详细断言及日志见 [测试证据](PHASE_B_2_2_2_4_EXECUTION_KERNEL_TEST_EVIDENCE.md)。

源码和证据已冻结，等待统一人工验收。生产供应商连接器、出站部署和生产对账接管须另行验证。

## M24 历史工程记录

M24 检查点完成 A 门禁的权威事实存储与受限读取。以下记录保留当时的范围和证据。

## Migration 24 与运行边界

| 对象 | 职责 |
| --- | --- |
| `execution_authority_scopes` | 以 `session_user` 的实际 LOGIN 绑定 Tenant、Task、主体、有效期和撤销状态。 |
| `execution_authority_facts` | 以 Tenant、Task、事实类别、主体和版本标识历史事实，校验有限时间窗和正文摘要，六类分别对应 Identity、Role、Budget、Quote、Approval、Policy。 |
| `execution_authority_current` | 通过完整五列外键指向当前事实版本。撤销和切换复用同一锚行。 |
| `execution_authority_api.read_fact` | 只在隔离数据库中按真实 LOGIN、Task scope、当前版本和数据库时间读事实。`app.tenant_id` 用于过滤，不能赋予权限。 |

三表启用 ENABLE/FORCE RLS，复合 FK 使用 `ON DELETE RESTRICT`。NOLOGIN 函数所有者使用固定 `search_path`，普通 Worker、Gateway 和 PUBLIC 无执行权限，独立 reader 只有受限函数 EXECUTE。owner 的列级 UPDATE 仅支持锁权限，RLS 拒绝写入。正常部署不创建 reader LOGIN，专项使用一次性数据库随机创建登录并装载预算测试 Fixture。生产 Adapter 尚未接入，应用未装配此读取路径作为生产授权来源。

## 已实现事务锁序列

| 事务 | 锁及提交边界 |
| --- | --- |
| 隔离读取 | `01` Task Scope `FOR SHARE` → `02` 当前事实锚 `FOR SHARE` → 采样数据库时间、比较版本、读取已提交的不可变正文 → 调用事务结束。 |
| 测试撤销 | 独立管理员测试事务对 `02` 当前事实锚 UPDATE，提交后读取方在锁内复核并拒绝。此用例不赋予生产写权限。 |

读取不创建记录，因而没有隐式 FK 父锁。Scope 与 Fact 的 Task FK 及锚点到 Fact 的完整 FK 由 PostgreSQL 强制；后续发布、撤销和决策写入入口必须在落地时给出完整锁序列。批量读取若后续加入，应在同一事务先确定完整事实集合和全序，按同级完整主键取得共享锁，避免调用单事实端口临时回锁。

## M24 当时尚未交付的范围

六类事实的发布授权、审批身份分离、策略评估与持久 Decision 尚未形成 A 门禁闭环。Proof 持久化、内部 Key Directory、签发和独立验签登记尚未实现。本轮没有进入消费、发送和关闭模块。实际模拟预订、Mock HTTP 请求计数、状态 Event 及端到端证据均为 NOT_RUN。未创建 VERIFIED 评审包。

改动包括 Migration 24、权威事实 ORM 与受限读取 Adapter、数据库角色预置、迁移断言、测试 runner、真实 PostgreSQL 专项、预算 Fixture 与 Schema，以及本阶段风险和证据文档。既有工作区修改和原始日志均保留。[执行证据](PHASE_B_2_2_2_4_EXECUTION_KERNEL_TEST_EVIDENCE.md)

# B.2.2.2-2 受限写入基础验收

本阶段从 Alembic `20261203_18` 前向升级至 `20261203_19`。设计依据为 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md) 和[全局锁顺序审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。执行记录见[测试证据](PHASE_B_2_2_2_2_TEST_EVIDENCE.md)。

## 范围与契约

| 对象 | 工程状态 | 数据库约束 |
| --- | --- | --- |
| Recovery Principal | ORM、Migration、只读身份复核 | 真实 LOGIN 唯一绑定租户、实例、凭据代；状态与撤销时间一致 |
| Recovery Grant | ORM、Migration、受限签发／续发／撤销及状态读取 | 复合主键和同租户 Principal、Task 外键；每个作用域最多一个 ACTIVE；已过期旧版保留为 SUPERSEDED |
| Recovery 管理授权范围 | 由隔离库管理员预置的管理 LOGIN、Task、可信 Actor 绑定 | 同租户 Task 复合外键；签发与撤销权限分开；授权截止时间也限制派生授权 |
| Verifier Principal、Grant | ORM、Migration；运行和管理 API 尚未开放 | 主体、Task、Ledger Provider 账号、Attempt 代次及 Trust Account 均采用完整键；ACTIVE 利用部分唯一索引仲裁 |
| Provider Trust Directory | Account、Key ORM 与 Migration；运行角色无表权限 | Provider/账号及 Verifier 复合 FK；仅公开验证材料，Ed25519 v1 公钥格式、有效窗口和不可信起点约束 |
| 既有 Gateway Principal、Gateway Lease、Ledger | 继续复用 | Ledger 新增 `(tenant_id,task_id,id,provider,provider_account_ref)` 完整唯一目标，供 Verifier Grant 外键使用 |

新表启用 ENABLE/FORCE RLS。Verifier 与 Trust Directory 目前没有运行策略或运行角色表权限。所有新 FK 使用 ON DELETE RESTRICT；部分索引只用于 ACTIVE 唯一性。Migration 19 前向维护，降级入口明确拒绝，授权历史由前向修复保护。

## 权限矩阵

| 身份 | 表权限 | 受限接口 |
| --- | --- | --- |
| `recovery_auth_function_owner` | 仅 Recovery 路径必要 SELECT、Grant INSERT、Grant 状态列 UPDATE；Principal、Task、管理范围的 UPDATE 列授权只支持加锁，RLS WITH CHECK 拒绝实际改写 | NOLOGIN、NOSUPERUSER、NOBYPASSRLS；拥有固定 `pg_catalog, pg_temp` 搜索路径的函数 |
| `recovery_grant_admin` 的专用 LOGIN | 无直接表访问 | `manage_grant`；以 `session_user` 和受控 Task scope 推导 Actor，区分签发和撤销 |
| `worker_recovery` 的专用 LOGIN | 无直接表访问 | `read_grant`；只返回自身有效版本或 NULL，不能作为外发许可 |
| `worker_evidence_verifier` | 无 | 角色预留 |
| 普通 Worker、PUBLIC | 无新增表权限 | 无新增函数权限 |

管理接口把 `authorization_id` 作为唯一审计关联，来源由持有受控管理 LOGIN 的服务负责。数据库独立验证其会话身份、Task 范围、权限和有效期。生产审批提供方与授权记录的外部真实性仍需接入并验证。

## 锁与事务

签发、续发、撤销在独立事务按 01 Recovery Principal U → 01 管理主体 scope S → 06 Task K → 07 Recovery Grant U/插入执行。只读检查按 01 Recovery Principal S → 06 Task K → 07 Recovery Grant S。Grant 写入所需的 Principal 和 Task 父键预先保护；数据库时间在获得这些锁后检查。版本比较和 ACTIVE 部分唯一索引分别处理过期调用和并发唯一性。锁验证覆盖现有 PostgreSQL 基本兼容模式及 Recovery 撤销先取得锁的竞争。Verifier 授权及业务收尾事务尚未验证。

## 遗留与下一阶段准入

- Verifier Grant 管理函数、Provider 账号与签名密钥的可信配置来源、Verifier 专用 LOGIN 全链路验证待实施；目前保持默认拒绝。Provider 真实契约及业务写入流程均需后续审批。
- 当前实现只接受立即生效的 Recovery Grant；延迟生效授权由表结构表达，尚无管理入口。生产管理身份、部署侧凭据代生命周期和外部授权审批仍需受控接入。
- Permit Command、Evidence Fact、Human Approval、Processing Todo、Gateway 写入和 Recovery 收尾留待后续。
- 生产身份认证、历史凭据轮换和正式发布镜像的全新构建仍是生产准入项。进入后续实施前须完成独立人工评审。

工作区保留既有根目录 AGENTS.md 修改及历史交付物。阶段文件清单、完整 Git 状态和限定阶段的差异随评审包交付。

## 验收结果

隔离 PostgreSQL 专项 21 项通过，后端最终回归 187 项通过；16 项降级相关测试按限制列为 NOT_RUN。Migration 19 的空库、含历史租户记录的升级路径均已验证。Verifier 与 Trust Directory 的工程验收仅覆盖库结构与默认拒绝边界，授权管理仍为未完成项。

隔离 Compose 复跑确认普通 Worker 和 Beat 的凭据、网络隔离继续生效，后端、Relay 及既有专用 LOGIN 正常。阶段交付属于受限基础，整体等待人工技术评审。

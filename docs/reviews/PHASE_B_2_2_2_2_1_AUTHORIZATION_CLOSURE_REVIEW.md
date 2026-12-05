# B.2.2.2-2.1 受限授权管理闭环验收

实施依据为 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md) 和[锁顺序审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。前向 Migration 为 `20261203_20`，父版本 `20261203_19`。执行记录见[测试证据](PHASE_B_2_2_2_2_1_TEST_EVIDENCE.md)。

## 实施范围

| 契约 | 实施 |
| --- | --- |
| Recovery、Verifier 主体 | 受限登记与撤销函数。签发只能绑定一个由部署侧预置的真实、非高权限 LOGIN，检查必要运行权限及与管理权限的隔离。不覆盖已有绑定。撤销锁定主体行，核对原登录与 Credential Epoch，保留历史。 |
| Recovery Grant | 继续使用 Migration 19 的管理和读取接口。新撤销入口与既有 Grant 路径锁定同一 Principal；先提交撤销的旧主体无法签发或通过读取校验。 |
| Verifier Grant | 新增指定 Task、Ledger、Attempt Generation、Provider/account、用途、授信时窗和版本的管理接口。ACTIVE 唯一范围保持 `(tenant_id,verifier_id,task_id)`。续发只接受同范围的过期 ACTIVE；撤销后的新授权或变更范围必须显式提供独立审核决定和新的不可复用审核 ID。旧版终态保留。读取仅返回当前有效版本，用于校验授权记录。 |
| Trust Directory | 将账号与租户绑定；注册公钥检查 Ed25519 的 32 字节原始格式、签名版本、有效期和 Verifier 归属。轮换写入新 Key ID；撤销保留历史和失陷起点。允许撤销尚未到生效时间的 Key。没有存储私钥，也没有执行签名验证。 |
| ORM | 新增租户管理范围、Verifier Task 管理范围。Verifier Grant 增加审核引用及租户内唯一约束，旧行可保留空值；受限函数要求新授信提供审核引用。同步修改 Key 生效前撤销约束。 |

真实 LOGIN 的创建、凭据代分配、密码轮换和连接终止由部署身份负责。上线按“旧主体撤销并提交 → 部署身份停止旧 LOGIN 并终止池连接 → 以不同 LOGIN 配置新凭据代 → 签发新主体”执行。已建立连接在主体撤销提交后失去数据库接口能力；物理连接关闭和生产角色凭据轮换属于独立上线操作。生产授权管理端必须确保 LOGIN 名称与主体标识不可复用，并通过已有审批来源发布作用域及审核 ID。数据库能力不授予供应商访问权限。

## 权限矩阵

| 角色 | 允许 |
| --- | --- |
| `principal_admin` | 主体管理函数；还需匹配 session_user 与租户管理范围 |
| `verifier_grant_admin` | 管理 Verifier Grant；还需同租户 Task scope 和复合外键 |
| `provider_trust_admin` | 注册账号、注册或撤销公钥；还需匹配租户管理范围 |
| `worker_evidence_verifier` | 只读自身特定范围的授权版本 |
| `authorization_function_owner` | NOLOGIN、NOSUPERUSER、NOBYPASSRLS；只拥有流程必要的指定对象权限 |
| 普通 Worker、PUBLIC | 没有新增入口与底层表权限 |

所有新表均启用 ENABLE/FORCE RLS；函数使用固定 `pg_catalog, pg_temp` 并撤销 PUBLIC EXECUTE。可信管理范围由部署侧配置。调用方设置 GUC 不能替代真实 LOGIN、Task scope 或 Principal 校验。Task、Ledger、Attempt 的列更新授权仅用于取得父行锁，RLS 拒绝实际更新。

## 锁顺序

- 主体撤销为 01 目标 Principal U → 01 其他管理主体范围 S。新主体插入前验证会话授权，以完整键唯一性仲裁重复身份。
- Verifier Grant 为 01 目标 Principal U → 01 管理主体和固定 Task 授权记录 S → 02 Trust Account K → 06 Task K → 10 Ledger K → 13 Attempt K → 14 Verifier Grant U。先保护完整 FK 父键，避免写 Grant 后回锁父对象。纯读取保持 01 真实 Principal S，随后读取已提交的授权快照。
- 公钥登记与撤销为 01 Verifier Principal S → 01 管理主体范围 S → 02 Trust Account K → 02 具体 Key U 或插入，始终先账号后 Key。终止状态仍由数据库时间和锁内校验确定。

## 剩余边界与准入

生产审批、KMS 管理与 LOGIN 实际轮换不在本轮实现。不能仅凭公钥字节格式证明其来自供应商或具有有效签名。Evidence Fact、引用消费、许可及 Recovery 收尾留给专门阶段。本阶段只在隔离环境执行前向迁移和测试。B.2.2.2-3 等待人工技术评审决定。

## 验收结论

真实 PostgreSQL 专项 28 项通过；后端回归 194 项通过、16 项降级相关用例 NOT_RUN。Migration 18、19 和 20 的历史整行指纹核验通过。Celery 与隔离 Compose 各三轮通过。待人工技术评审；生产认证、审批来源和实际凭据轮换仍是上线准入项。

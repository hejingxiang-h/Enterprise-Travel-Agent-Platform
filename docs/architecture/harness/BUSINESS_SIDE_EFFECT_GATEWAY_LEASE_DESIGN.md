# Gateway Lease 与 Fence · 设计草案

状态：3.3-C.3.2-A 第三轮，尚未实现。

## 选择与数据模型

采用独立 `worker_gateway_leases`。现有 `agent_tasks.fence` 和 `lease_until` 保护 Task Runtime 的提议与推进。一个 Task 能有多个独立 Ledger，同一个 Gateway 实例也可能负责多个 Task。共享 Task fence 会将所有副作用代次绑定到 Task 接管，既无法区分 Gateway 独立失效，也不能精确撤销某个 Ledger 的新许可。因此 Gateway fence 只在 `(tenant_id,ledger_id)` 内比较，绝不跨 Ledger 或跨 Task 比较。Task 仍单独校验其 fence 和租约。

| 字段 | 权威存储与约束 |
| --- | --- |
| tenant_id、ledger_id | UUID 非空，复合主键并以 RESTRICT 引用 Ledger。一个 Ledger 最多一条当前 Lease 行 |
| gateway_id | 当前持有实例 UUID 非空，由认证绑定派生 |
| gateway_fence | bigint 非空，初次领取为 1，同 Ledger 上接管严格加一，不复位、不回绕 |
| acquired_at、renewed_at、lease_until | 数据库 timestamptz 非空，acquired_at ≤ renewed_at < lease_until |
| released_at | 可空 timestamptz，不早于 renewed_at。释放立即终止授权；行保留以维护最后 fence |

鉴权采用下文唯一方案：每实例、每租户专用 PostgreSQL LOGIN，通过受控管理员写入 worker_gateway_principals。运行账户只有共享 NOLOGIN 执行组权限。任何业务输入均不能指定可信 gateway_id。

## 领取、续租与接管

Gateway 在短事务锁定 Ledger 后锁其 Lease。初次领取由复合主键处理唯一插入；获取已释放或已过期行时，在同一行的 PostgreSQL 条件 UPDATE 中原子执行 `gateway_fence = gateway_fence + 1`，并设置新持有者及有效期，返回提交后的 fence。未过期租约不能被另一个实例抢占。续租只在实例与 fence 一致且尚未过期时延长期限，不加代；过期不得续回原 fence。主动释放核对实例与 fence，保留水位，下一次领取仍加代。数值耗尽拒绝接管并告警。

校验时使用加锁后取得的数据库当前时间；有效条件为未释放且严格早于 lease_until。TTL、续租节奏和最大发送授权时长须在后续实施配置中显式设置并验收。Attempt 的许可期限不得超过 Task Lease、Gateway Lease、审批/报价和 Provider 窗口的最早有效期。Gateway 续租不能隐式延长已发出的 Permit。进程失效、认证撤销或接管会阻止旧实例获得新许可；数据库旧 fence 写回即使持有原始许可也一律拒绝。

## 许可消费与未知结果

reserve_attempt 在锁住 Task、Intent、Registry、Ledger 及其 Lease 后，从实际 Lease 行复制 gateway_id、gateway_fence，保存 Task fence 及允许发送的截止。Attempt 按 (tenant_id,ledger_id) 引用稳定 Lease 主键；fence 只是历史快照，不能做指向可变当前 fence 的 FK。

consume_permit 按相同顺序，在同一事务锁当前 Lease 和 Attempt，验证会话实例、双方 fence、数据库时间、状态、代次、一次性许可和所有授权版本，再写消费时间与 EXECUTING。写回时重新验证当前 Lease、实例、fence、Task 活动资格和原代次；不匹配或已过期时拒绝直接写结果。旧实例签名的迟到证据可导入隔离的对账端口，由独立身份复核来源和时间范围，不能以旧 fence 覆盖状态。

Lease 失效时，未消费预约可以关闭，仍须复核资格才可重提议。已消费且没有权威终局证据时转 UNKNOWN，即使旧实例声称没有发送。任一 fence 都无法撤销已提交给网络的 HTTP 请求，也无法单独阻止已越过最终检查的进程迟到发送。新持有者接管时只能收尾或启动对账，禁止自动重新派发；重新发送须满足 [Provider 契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md) 的冻结解除条件。

## 权威接口与锁顺序

| 拟定受限入口 | 输入与输出 | 角色及约束 |
| --- | --- | --- |
| claim_gateway_lease | 可信租户、Task、Ledger、当前 Task fence → Lease 主键、fence、到期时间 | 认证 Gateway。实例由会话解析；按完整授权顺序领取，未知/已消费意图的接管只授予恢复资格 |
| renew_gateway_lease | Lease 主键、expected_gateway_fence → 新到期时间 | 原认证持有者。单行条件 UPDATE，续租不触碰较低级别的 Task 或 Ledger 锁，也不恢复已失效许可 |
| release_gateway_lease | Lease 主键、expected_gateway_fence、固定原因码 → 释放结果 | 原认证持有者。单行条件 UPDATE。若同时处置许可，另开恢复事务按全局顺序获取 Ledger → Lease → Attempt → Event |

权限或版本不匹配不返回其他实例信息。Gateway 写事务顺序见[全局锁审计](../../reviews/PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。并发验收须覆盖续租边界、双接管、陈旧实例写回、许可已消费后旧进程延迟送出和无供方确认时冻结。

## 唯一身份映射方案

每个 PostgreSQL LOGIN 只对应一个租户和一个 Gateway 进程实例。可信部署管理员先验证工作负载身份与租户授权，并为每次启动生成新的 gateway_id、从未用过的 login_name 和独立短期凭据，为该 LOGIN 只授予 Gateway 的 NOLOGIN 执行组。重启和凭据轮换一律签发新身份，不重用前一实例的登录、gateway_id 或物理连接。一个进程若要服务多个租户，必须拆分为各自受认证的运行实例，不能在同一 Gateway 身份下切换租户。

| 字段 | 含义 |
| --- | --- |
| login_name | PostgreSQL name，主键，精确匹配独立会话登录名 |
| tenant_id | UUID NOT NULL，引用 tenants(id)，身份生存期内固定 |
| gateway_id | UUID NOT NULL，全局唯一，并以完整 (tenant_id,gateway_id) UNIQUE 作为 Lease 与 Attempt FK 目标 |
| status、credential_version | ACTIVE 或 REVOKED，版本为正整数，由部署管理员分配。重启/轮换产生新主体记录，版本用于审计，不信任客户端声明 |
| expires_at、created_at、revoked_at | timestamptz。前两者非空，REVOKED 必须有 revoked_at。凭据及主体有效期均受控 |

受限 SECURITY DEFINER 函数以 `session_user` 解析真实登录主体，`current_user` 函数内部为固定 NOLOGIN 所有者，只用于执行权限，不能作为调用者身份。先核对真实会话标识对应唯一 ACTIVE 且未过期主体，再比较事务级 tenant_id；随后以记录中的 gateway_id 进行租约和 Attempt 校验。Gateway 专用函数不接收可替换的 gateway_id 参数。若诊断上下文携带实例标识，只能与推导值核对，不能授予权限。禁止 Gateway 登录拥有任意角色切换、会话身份替换、管理员、表所有者或 BYPASSRLS 能力。即使通过许可组切换 current_user，session_user 仍是原登录名。

映射表 ENABLE 与 FORCE RLS。NOLOGIN 函数所有者只获得按真实 session_user 限定的读取及语句行锁所需最小权限，读取策略匹配登录名及受信租户。Gateway 运行登录和 PUBLIC 无直接表权限。独立部署管理员以受审配置身份通过单独管理策略增补及撤销，不能调用发送函数。固定 search_path、schema 限定，分别撤销 PUBLIC 的 schema 与函数权限。行锁所需的最小授权以及管理员策略必须在真实 PostgreSQL 验证，运行登录始终没有直接写表权限。

每个 Gateway 授权/写回事务首先以共享行锁读取 Principal，并在消费或写回前再次用数据库时钟核对有效期。撤销事务独占更新同一 Principal 的 status 和 revoked_at，提交后旧会话的后续受限调用均拒绝。准入、续租和撤销按同一行串行化。管理端先冻结新连接、提交撤销并执行 NOLOGIN 或凭据撤销，然后终止对应旧后端连接并销毁实例池。仅修改凭据或 NOLOGIN 不足以使已建立会话失效，因此数据库函数每次均重新验证映射。若事务先于撤销取得授权并已消费许可，撤销不能撤回外部 HTTP；仍按 UNKNOWN 及对账处理。

连接池以数据库、租户、login_name、gateway_id、credential_version 划分，禁止代理把不同 Gateway 归并为同一数据库登录。重新签发或重启后为新主体创建新池，旧池销毁。事务退出回滚/清理 tenant GUC，借用时仍校验 session_user，禁止通过连接复用或 SET ROLE 改绑实例。

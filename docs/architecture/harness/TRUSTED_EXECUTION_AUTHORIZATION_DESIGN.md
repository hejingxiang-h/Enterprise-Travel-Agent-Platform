# 可信执行授权证明设计（拟议）

## 身份与数据链

已核验 Intent → 不可变业务快照 → 固定连接器请求产物 → 人审或免审决定 → 独立签发及验签 → 当前 Attempt。Permit 摘要与 provider_request_id 仅定位或证明预约绑定。Gateway 无签发权。各工作负载用独立、不可复用的登录凭据代，受限入口通过 session_user 映射主体，复核租户、Task 和版本；GUC 仅过滤。所有新增功能等待评审。

| 主体 | 能力 |
| --- | --- |
| Harness 快照服务 | 从认证身份及已核验参数登记快照 |
| Connector 编译服务 | 读取获准版本，写不可变编译产物；无发送、决策或签发权 |
| 人工审批与策略服务 | 产生不可变决定，职责见决策设计 |
| 执行授权签发服务 | 核对已提交快照、产物、决策及当前预约，通过专用 KMS Key 签发 |
| 授权验证服务 | 独立验证签名和规范信封，登记验证事实；无签发 Key 或消费权限 |
| Gateway | 申请原命令一次性消费；受限读取历史状态；无证明写入权限 |
| 安全撤销与审计 | 撤销主体追加撤销记录；审计主体只读脱敏历史 |

签名提议为域分离 Ed25519，签名覆盖全部不可变证明字段、信封版本与签发域。签名与验签在业务事务外，验签服务必须以独立认证身份写入绑定同一正文摘要、Key 与 Proof 的验证事实。消费在锁内复核可信验证记录、Key 状态、内容与期限；不接受 Gateway 提交的 verified 或 approved 标志。轮换保留历史公钥用于历史验证；撤销及失陷冻结未消费证明，已消费事实保留。普通哈希不能代替认证。为防 Gateway 在授权后改写字节，供方凭据和出口归独立受控发送适配器。适配器通过可信首次提交结果定位不可变产物，结合账号配置复核实际业务字节，差异即拒绝。部署和发送联动属于待审批边界。

## 拟议逻辑 ORM

按 SQLAlchemy 2.x 的 UUID、BigInteger、SmallInteger、Text、LargeBinary、时区 DateTime 映射；下列为设计清单，除另述外字段 NOT NULL。所有业务 FK 使用 ON DELETE RESTRICT 及完整唯一目标。

| 表 | 关键字段和关系 |
| --- | --- |
| execution_authorization_proofs | UUID tenant_id、proof_id、task_id、ledger_id、permit_id、gateway_id、snapshot_id、artifact_id、decision_id、issuer_id；bigint generation、task_fence、gateway_fence、expected_ledger_version、gateway_credential_epoch、policy_version、fingerprint_key_version；text operation_type、operation_scope、provider_id、provider_account_id、connector_id、connector_version、policy_id、decision_kind、signing_key_id、signature_algorithm；smallint fingerprint_version、canonical_version、envelope_version；bytea business_fingerprint、request_digest、envelope_digest、signature；timestamptz issued_at、not_before、expires_at。PK (tenant_id,proof_id)，完整 UNIQUE (tenant_id,task_id,ledger_id,generation,permit_id,proof_id)；CHECK 代次、Fence、版本范围、32 字节摘要、64 字节 Ed25519 签名及有效窗口 |
| execution_proof_verifications | tenant_id、proof_id、envelope_digest、signing_key_id、verifier_id、verified_at、verification_version。PK (tenant_id,proof_id)，复合 FK (tenant_id,proof_id,envelope_digest,signing_key_id) → Proof 同序完整 UNIQUE。只追加成功验证事实 |
| execution_proof_revocations | tenant_id、proof_id、revoked_by、revoked_at、reason_code。PK (tenant_id,proof_id)，同租户 FK 到 Proof，终止事实只追加 |
| execution_authorization_uses | tenant_id、proof_id、task_id、ledger_id、generation、permit_id、gateway_id、event_sequence、consumed_at。PK (tenant_id,proof_id)，UNIQUE (tenant_id,permit_id)、(tenant_id,ledger_id,generation)、(tenant_id,ledger_id,event_sequence)；六列 FK 到 Proof，(tenant_id,ledger_id,event_sequence,generation) → Event 完整目标；锁内复核 Gateway |

Proof 用 (tenant_id,task_id,ledger_id,permit_id) → Command，(tenant_id,ledger_id,generation,permit_id) → Attempt，(tenant_id,gateway_id) → Gateway Principal。以完整业务键关联同 Task／Ledger 的 Snapshot、Artifact 与 Decision（见配套文档）。存在多个历史证明时，Permit 和代次的使用回执仍唯一。锁内复核原指纹、产物摘要、连接器、决策及政策版本等所有重复字段的等值关联。历史无命令 Attempt 拒绝。所有证明及其生命周期记录只追加；撤销和过期不抹除历史；历史读回不可发送。留存期限和归档权限待审批。

## 权限、锁、提交

拟议表均 ENABLE/FORCE RLS。独立 NOLOGIN、NOSUPERUSER、NOBYPASSRLS 函数 owner，固定 search_path，限定 schema，取消 PUBLIC EXECUTE；Gateway、普通 Worker 无底层 DML、无高权 SET ROLE。各角色分配最低 EXECUTE 与必要的列级 owner 权限。审计查询校验同租户 Task 访问，不返回正文或凭据。

V3 FINAL 保留既有顺序：00 租户键 → 01 主体 → 02 信任 → 03 Outbox → 04 Receipt → 06 Task → 08 Intent → 09 Registry → 10 Ledger → 11 Command → 12 Lease → 13 Attempt → 16 Approval → 18 Event。**建议新增子序待审批**：政策及 Key 在 02，Snapshot/Artifact 在 10 后、11 前，决定在 16，Proof 锚行及其验证/撤销位于 16 后、18 前，使用回执在 Event 后。不替换原矩阵。01 主体全集预选后按固定类型和完整主键排序；同级父 FK 先加键保护再插入；定位快照在加锁后重验；禁止回锁或升级。最终消费如以发布状态授权，03 首次取 SHARE 并重读。Proof 撤销与消费均先取同一锚行 U，避免只读取“当前无撤销记录”的竞态。审批锁前置，锁后采样数据库时钟再复核主体、双 Fence、有效期、策略和 Key。

待审批消费事务将原 RESERVED → AUTHORIZED、Ledger PENDING → EXECUTING 的 CAS、同代 Event、适用审批回执及 Proof 使用回执一起写入，保持 Generation。异常整体回滚。首次提交、历史状态、明确拒绝、未知提交分别返回；结果未知先冻结，按原 Permit 查持久回执，不补签或重派。数据库不能撤销已发网络请求，也不承诺供方 exactly-once。

### 复合关联与锁审查要点

Proof → Artifact 使用 (tenant_id,task_id,ledger_id,snapshot_id,artifact_id)，Proof → Decision 使用 (tenant_id,task_id,ledger_id,generation,permit_id,snapshot_id,artifact_id,decision_id)，Proof → Snapshot 使用 (tenant_id,task_id,ledger_id,snapshot_id)；三个父目标均为完整 UNIQUE。迁移评审需逐项输出具名约束并核验引用列顺序。审批关联不可复用另一个 Permit 的决定。强绑定但无法表示于现有父唯一键的差异，须在审批后增加完整候选键或受限入口内的锁后比较；禁止依赖调用方填值。

拟议锁事务分离：快照登记锁完租户与可信生产者、Task/Intent/Registry/Ledger 后追加，不同事务编译并登记 Artifact；决策登记先取政策和目标父行，再写 16 决策；签发提前定位全部主体和父键并依序获取，签名/验签结果在独立事务验证后登记，消费必须重读同一锁序和决策状态。Proof 撤销只锁撤销主体及其授权所需前序事实，再锁 Proof 并追加；Key、政策撤销在各自控制面锚点提交，禁止反向取得 Proof 或业务锁。需要锁后判断成功的分支保留既有超时与安全冻结。

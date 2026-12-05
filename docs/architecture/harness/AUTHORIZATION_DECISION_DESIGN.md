# 审批及免审批决策设计（拟议）

## 决策规则与职责

沿用 V3 FINAL 的发起人、审批人、执行人、审计人分离。生产初始允许的免审集合为空。预订、退款、改签、跨预算或政策例外、不可逆动作及未知风险操作需要可验证的人工审批；租户具体类型和阈值须批准配置。只读检索不使用本执行证明；未来可将明确低风险且符合批准策略的动作加入免审清单，例示操作名不构成许可。规则必须精确覆盖租户、角色、业务类型/范围、金额上限和币种、账号、连接器版本及预算、报价版本。缺规则、缺数据、歧义、相互冲突或审批过期均 DENY。政策变化使旧未消费证明失效；不自动沿用旧决定或重签。

审批人由可信认证与租户职责映射派生，不得与发起者或执行者同一主体；执行服务的实际身份绑定 Gateway，人工代理身份若适用也需核对。策略编辑、发布和运行分离。策略管理员发布经复核的不可变版本，策略引擎只执行已发布的同租户版本，无权改变规则。人工审批或免审批结果由各自真实会话写入，不接受客户端的 approved 标志和自报角色。人工因果链包括原审批事实、审批范围摘要与决策审计；免审保留 Policy ID/Version、命中规则、输入摘要、引擎版本和判定理由。拒绝记录可审计但不能签出执行证明。

## 数据与校验

拟议 execution_decisions：UUID tenant_id、decision_id、task_id、ledger_id、permit_id、gateway_id、snapshot_id、artifact_id、decision_actor_id、request_actor_id、approval_id（免审批为空）；BIGINT generation、expected_ledger_version、policy_version、task_authorization_version；TEXT policy_id、decision_kind、outcome、reason_code、engine_version（人工可为空）；BYTEA scope_digest、input_digest；TIMESTAMPTZ decided_at、not_before、expires_at。PK (tenant_id,decision_id)，完整 UNIQUE (tenant_id,task_id,ledger_id,generation,permit_id,snapshot_id,artifact_id,decision_id) 供 Proof 引用。CHECK 决策类型、摘要长度、区间、人工必有 approval_id、免审必有规则及引擎版本；免审规则 ID 另存。外键以 Artifact 完整索引、同租户 Policy 完整版本键及 Task/Ledger/Attempt/Command 的已存在完整目标为基础；人工 approvals 必须提供同目标的完整复合 FK，待 Human Approval 落地；NULL 仅适用于免审批分支，同时受 CHECK 限制。版本与所有身份绑定写入后不可更改。

政策版本表 PK (tenant_id,policy_id,policy_version)，单一当前生效指针 PK (tenant_id,policy_id)，指针复合 FK 引用版本。使用不可变规则和追加发布审计。撤销决定采用独立撤销事实及同一 Decision 锚行排他锁；人工源 Approval 撤销也需锁其权威行。消费取策略指针与版本保护、源审批与决定锚行，锁内重验已发布版本、主体隔离、范围摘要、最终请求及全部 FK、数据库时钟、Task/Fence 与有效期。先撤销则消费拒绝；消费先提交保留历史事实并走既有对账边界。消费时将适用人工审批的执行回执、最终证明回执、状态 CAS 与 Event 在同一事务提交；禁止使用发起时的审批快照跳过撤销检查。实际 Schema、RLS 及 API 均为待评审。见[证明与锁顺序](TRUSTED_EXECUTION_AUTHORIZATION_DESIGN.md)。

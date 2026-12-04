# PHASE 3.3-C.3.2-B.2.2.2 Write Contract V3 最终补充审计

V3 方向已通过，写入实施待审批。本文补充 [V3](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3.md)。以下对象、权限、SQL 和检查均为拟议设计，Migration 18 与只读接口延续原验收结论。

## P1-01 · Evidence Fact 验证者身份及证据版本

拟设每租户、验证实例及凭据代独立的 PostgreSQL LOGIN，由受控部署身份签发且不复用。public.worker_evidence_verifier_principals 将 login_name 唯一绑定 tenant_id、verifier_id、凭据版本、状态和到期时间。public.worker_evidence_verifier_task_grants 以 (tenant_id, verifier_id, task_id) 绑定有效 Task 和证据用途，分别引用主体唯一键 (tenant_id, verifier_id) 与 public.agent_tasks (tenant_id, id)。管理写入和撤销以 Principal 为串行点。函数用 session_user 解析 Principal，在加锁后核验可信事务租户、有效 Task Grant、Ledger、Permit 和代次。verifier_id 从锁内主体派生；接口不接受调用方提供该字段。普通 Worker 和 Evidence Verifier 使用不同真实登录，且不存在角色互相继承或切换路径。

| 数据库身份或角色 | 拟议能力 | 范围和限制 |
| --- | --- | --- |
| Evidence Verifier LOGIN → worker_evidence_verifier | EXECUTE 验证后登记外部事实的专用入口；读回自身相同观测的最小结果 | 此角色仅用于经过部署认证的供方验签或权威查询适配器。按有效 Tenant、Task、来源类型、Provider 账号和代次授权；无通用 Event 或状态写入权 |
| Gateway、Cancellation、Recovery、Reconciliation 专用 LOGIN | 在各自获准状态事务中按事实 ID 读取已验证的最小字段 | 仅同租户同 Task 与同操作。Gateway 不得登记外部事实；取消、过期和 UNKNOWN 交接的内部事实只能由相应受限入口根据锁内状态生成 |
| 合规审计专用 LOGIN | 经只读审计入口读取授权范围内的证据元数据 | 按 Tenant 和审计授权过滤，记录访问；完整证据查验经独立授权档案 |
| evidence_function_owner（NOLOGIN、NOBYPASSRLS） | 固定 search_path 的 SECURITY DEFINER 所有者；受限列 SELECT、INSERT | ENABLE/FORCE RLS；无事实 UPDATE/DELETE、无表所有者身份；锁父行所需权限单列授予，写策略保持拒绝 |
| 可信部署/授权管理员 | 配置主体、Task Grant 与可用验签 Key 的受控注册 | 无事实 DML、状态入口或供应商外发能力 |
| 普通 Worker、app_runtime、PUBLIC | 默认拒绝 | 无登记或读事实的 EXECUTE、无直接表权限、无函数所有者成员关系 |

外部证据只由有权验证源的受控适配器核验。Provider 支持签名时按锁定的 Provider 契约和已登记公钥核验原厂签名；使用权威查询时核验渠道认证、Provider 账号、请求标识、结果覆盖窗口及防重放身份，再签发内部结构化证明。供应商验签与查询在状态事务外执行；收尾事务核对已经提交的同代事实和仍有效的证据信任记录。通用日志、消息载荷、无签名的客户端声明与任意链接不能取得事实身份。

| 版本项目 | 最终提案 |
| --- | --- |
| 规范化与摘要 | canonical_version=1，固定顺序编码 domain tag、租户、Task、Ledger、Permit、Generation、观测 ID、Provider/来源身份、契约版本、观察时间和规范化结果字段。字符串 UTF-8 NFC、UUID 固定 16 字节、整数为大端定长、时间为 UTC 微秒、可空值显式标记、变长字段带字节长度；各来源字段顺序由 schema_version 固定，拒绝未知字段。摘要算法为 SHA-256；版本、域和算法名纳入签名信封 |
| 内部签名 | signature_version=1，拟用 Ed25519 对 domain-separated 规范信封签名，信封绑定 canonical_version、schema_version、摘要、signing_key_id、签发时间和验证事实身份。来源签名的算法与版本单独记录并按 Provider 契约校验。算法变更建立新版本并保留旧验证器 |
| Key 来源与权限 | signing_key_id 是可信验证服务从受控 KMS 签名版本获得的不可复用 ID。信任目录维护公钥、主体、租户、用途、有效区间及撤销信息；管理权限与签名权限分开。状态服务与数据库只使用公钥或已审批验证证明。信任目录的检查、主体和 Key 锁必须置于 Principal 阶段 |
| 信任验证 | 受控验证端口在事务外验签，登记入口只接受其真实登录，会话身份、注册 Key、事实摘要和授权绑定均须校验。事实记录签名、摘要、算法、时间和 Key 版本；消费入口复查可信状态与事实归属。若写入前需独立复验签名，使用另一受控验证进程与绑定同一摘要的可信验证结果；禁止普通应用提交 verified=true 作为证明 |
| 轮换与撤销 | 轮换保留历史公钥、算法与生效区间，用可信原签发时间验证，而非用当前 Key 重签。普通退役仅停止新签发。泄露撤销记录不可信时间下界，命中或无法证明早于下界的证据停止自动归约并隔离。已记历史结果保留，进入人工复核；可凭独立权威来源追加新证据 |
| 防覆盖与失败处理 | 各角色无 UPDATE/DELETE，且拟加表级保护触发器拒绝运行写路径改删。相同观测只有身份、规范化摘要和版本一致才允许重读。验证失败保存脱敏错误码和受控引用、隔离该事实，结束自动归约并转人工；未知状态继续冻结 |

内部过期、取消和未知交接事实使用数据库受限入口生成的规范化事实及摘要，其 verifier_id 由该入口识别的服务主体派生，外部签名相关列为空；两类事实由 CHECK 区分。事实与附档按 V3 拟议保留策略管理，仅批准的独立合规流程可以处理归档与依法删除。

## P1-02 · Recovery Grant 授权契约

worker_recovery_principals 使用每租户、实例和凭据代的独立 LOGIN，PK(login_name)，UNIQUE(tenant_id, recovery_id)。主体的 ACTIVE、REVOKED、credential_version 和 expires_at 沿用 V3；通过 session_user 及事务租户验证。worker_recovery_task_grants 使用 PK(tenant_id, recovery_id, task_id, grant_version)，两个复合外键分别指向 Principal 的 (tenant_id, recovery_id) 和 Task 的 (tenant_id, id)，均 ON DELETE RESTRICT。受控目的枚举为 ANALYZE、CLOSE_EXPIRED、UNKNOWN_HANDOFF、RECONCILE，可在一版授权中组合，但不合并不同操作者的权限；每个 (tenant_id,recovery_id,task_id) 最多一条 ACTIVE，使用部分唯一索引。正整数 grant_version 由授权服务在锁住主体后单调分配；保留 issued_by、issued_at、not_before、expires_at、status、revoked_by、revoked_at。ACTIVE 同时要求处于有效时间窗；REVOKED、SUPERSEDED 终态保留，过期由数据库时钟判定，续发靠新版本。

签发者为可信 Harness Recovery Authorization 管理服务，先验证 Task 分配和租户审批；撤销者为该租户的授权管理员或受控安全撤销服务，两者均与 Recovery 执行角色隔离。签发、撤销与业务事务从同一个 Recovery Principal 行开始，管理事务取排斥更新锁，执行事务取 FOR SHARE。需关联 Task 时先保护 Task，再锁或读取 Grant，入口按锁内数据库时钟复核状态、用途、版本及有效期。先持共享锁的操作可能先提交；撤销一旦先提交，等待者须读新状态或重新鉴权。阻塞退出沿用 V3 的有界撤销与失败冻结。管理员不得持 Grant 回锁 Principal 或 Task。

| Recovery 授权 | 合法行为与限制 |
| --- | --- |
| CLOSE_EXPIRED | 可对已撤销 Gateway 的未消费 RESERVED，仅在锁内证明截止已过后关闭，Ledger PENDING → PENDING。不得沿用 Gateway 身份或改写其历史 Fence |
| UNKNOWN_HANDOFF | 已消费且授权主体失效、Lease/Fence 不再有效或结果无法确认时，EXECUTING → UNKNOWN，关闭许可并保留消费时间，禁止重派 |
| RECONCILE | 独立对账授权允许 UNKNOWN → RECONCILIATION_REQUIRED，且仅凭已核验的权威同代事实归约为 SUCCEEDED 或 FAILED_CONFIRMED |
| 人工升级 | 证据不足、互相矛盾、不可复核、旧发送能力或在途请求无法排除，以及企图重新授权或变更业务操作时转人工。人工批准也不能绕过权威证据及既有状态机 |
| 禁止能力 | 无 Permit Command 签发、reserve_attempt、consume_permit、Gateway Lease 的 claim/renew/release、供应商写凭据与供应商外发权限。旧 Fence 的迟到证据只能由独立证据验证和对账入口处理 |


### FINAL-01 · 已过期 ACTIVE Grant 续发

只有可信授权管理服务可以在**新授权审核通过后**续发。先对同一个 Recovery Principal 取排斥行锁，再锁该租户的 Task，随后锁当前 Grant。完成取锁后采样 PostgreSQL `clock_timestamp()`；旧版本仍为 ACTIVE 且 `expires_at <= db_now` 时才允许转为 SUPERSEDED。随后分配历史最高版本加一，新行带新的审核凭据、有效窗口与签发人。更新旧行和插入新行在同一事务提交，任一步失败整体回滚。新有效期不得通过修改旧行产生。

撤销和续发共享 Principal → Task → Grant 顺序。撤销先提交时，续发重读到 REVOKED 或主体、Task 授权失效便拒绝，不能将其改为 SUPERSEDED 或顺延。撤销若意图取消整个 Task 授权，须锁内定位当时的当前版本并撤销；版本定向撤销若命中已被替换的旧版本，返回版本冲突以供授权管理员复核，不宣称已撤销当前权限。旧版本终态保留且不可重新激活。拟议 ACTIVE 部分唯一索引作为数据库最终保护，确保每个主体、Task 最多一个 ACTIVE，包括已过期但尚未完成续发的版本。

## P1-03 · 历史 Attempt 扩展及切换方案

下列 SQL 仅供隔离库预检，不在本轮执行。预检使用获准、确有全量可见性的维护身份，在隔离副本先运行，进入实施窗口后于写入冻结范围内复核；FORCE RLS 下被过滤的零行不能用作通过证据。异常须导出脱敏数量和内部标识并停止，不自动改写或重建历史行。

```sql
-- 历史 Attempt 缺 Ledger 或租户不匹配。
SELECT a.tenant_id, a.ledger_id, a.generation
FROM public.worker_side_effect_attempts AS a
LEFT JOIN public.worker_side_effects AS l
  ON l.tenant_id = a.tenant_id AND l.id = a.ledger_id
WHERE l.id IS NULL OR l.task_id IS NULL;

-- 历史 Permit 重复、活跃许可重复。
SELECT tenant_id, permit_id, count(*)
FROM public.worker_side_effect_attempts GROUP BY tenant_id, permit_id
HAVING count(*) > 1;
SELECT tenant_id, ledger_id, count(*)
FROM public.worker_side_effect_attempts
WHERE permit_state IN ('RESERVED','AUTHORIZED')
GROUP BY tenant_id, ledger_id HAVING count(*) > 1;

-- 代次和状态边界；旧历史 Fence 可小于当前 Fence。
SELECT a.tenant_id, a.ledger_id, a.generation
FROM public.worker_side_effect_attempts AS a
JOIN public.worker_side_effects AS l
  ON l.tenant_id = a.tenant_id AND l.id = a.ledger_id
LEFT JOIN public.worker_gateway_leases AS gl
  ON gl.tenant_id = a.tenant_id AND gl.ledger_id = a.ledger_id
LEFT JOIN public.worker_gateway_principals AS gp
  ON gp.tenant_id = a.tenant_id AND gp.gateway_id = a.gateway_id
WHERE a.generation <= 0 OR a.generation > l.current_generation
   OR a.task_fence < 0 OR a.gateway_fence < 1 OR gl.ledger_id IS NULL
   OR gp.gateway_id IS NULL OR a.gateway_fence > gl.gateway_fence
   OR (a.permit_state IN ('RESERVED','AUTHORIZED')
       AND a.generation <> l.current_generation)
   OR a.permit_state NOT IN ('RESERVED','AUTHORIZED','CLOSED')
   OR a.reserved_at >= a.lease_until
   OR (a.dispatch_authorized_at IS NOT NULL AND
       (a.dispatch_authorized_at < a.reserved_at OR
        a.dispatch_authorized_at >= a.lease_until))
   OR (a.closed_at IS NOT NULL AND
       a.closed_at < coalesce(a.dispatch_authorized_at,a.reserved_at))
   OR (a.permit_state = 'RESERVED' AND
       (a.dispatch_authorized_at IS NOT NULL OR a.closed_at IS NOT NULL OR a.close_reason IS NOT NULL))
   OR (a.permit_state = 'AUTHORIZED' AND
       (a.dispatch_authorized_at IS NULL OR a.closed_at IS NOT NULL OR a.close_reason IS NOT NULL))
   OR (a.permit_state = 'CLOSED' AND (a.closed_at IS NULL OR a.close_reason IS NULL));
```

1. **扩展与回填。** 保留已验收 Migration 15～18。待批准的前向扩展迁移冻结 Attempt 写入，新增 task_id、command_permit_id 与受管历史标识 legacy_without_command。仅对切换前已存在的行，从 Ledger 同租户复合键回填 task_id，同时标记无命令历史，command_permit_id 为空。回填不改 Permit、Ledger、代次、Fence、状态或历史业务身份。不伪造 Command。核对行数、原业务键及关闭历史摘要，然后将 task_id 与历史标识收紧为 NOT NULL，默认新行 legacy_without_command=false。
2. **约束。** 保留 Attempt 主键、租户内 Permit 唯一及活跃部分唯一索引，新增 Attempt 完整 UNIQUE (tenant_id,ledger_id,generation,permit_id) 和 Event 完整 UNIQUE (tenant_id,ledger_id,sequence,generation)。Attempt 新增 (tenant_id,task_id,ledger_id) → Ledger 同序完整 UNIQUE，(tenant_id,task_id,ledger_id,command_permit_id) → Command 同序完整 UNIQUE (tenant_id,task_id,ledger_id,permit_id)，均 ON DELETE RESTRICT。Command FK 采用 MATCH SIMPLE 支持历史空值；CHECK 要求 legacy_without_command 时 command_permit_id 为空，其他行 command_permit_id 非空且等于 permit_id。受限入口只插入非历史行，运行权限禁止写历史标识和原绑定，拟增加 INSERT/UPDATE 保护拒绝运行时制造新历史。对所有新外键执行 VALIDATE。回填后核验每条 task_id 等于 Ledger.task_id、所有迁移历史命令列为空、历史标识与预检快照一致。
3. **并存和切换。** 先安装保持现有只读函数签名与原字段投影的兼容结构；旧版 read-only 和新版查询可并存。任何旧版写程序须在扩展前下线，新写角色与路由在完成预检、回填、验证及权限复核后统一启用。禁止同一数据库双写或临时放宽 FORCE RLS。历史无命令记录保持可读，不可补领或自动回放；有潜在外发的遗留记录在指定授权下进入收尾或人工核查。
4. **失败与降级。** 优先单个事务完成冻结窗口下的扩展、数据修改和约束验证，任一步失败则回滚并保留原版本，恢复旧只读服务。切换失败先关闭新写流量并回退程序到兼容读取版本。已有业务行时禁止破坏性数据库降级，尤其是存在回填、Command、关闭凭据、事实或新审计历史时；仅经批准的空基线可测试结构降级。既有数据库的撤回通过前向修正或隔离备份恢复演练，任何恢复动作另行授权。


### FINAL-02 · 活跃 Attempt 的迁移前关联预检

在前述历史、唯一性和时间组合预检之外，按下列查询复核当前授权链。用一次语句级数据库时间判断等于截止时间也已过期。此处采用保守的运行资格判定：迁移只自动接受 RUNNING、未请求取消、未到 Task 截止且持有有效 Task Lease 的活跃记录。其他状态要求人工按已验收的状态机复核。本查询是历史迁移停止门，不能作为 Gateway 授权证明。已冻结写入后由维护角色复跑，确认它对关联表具有完整预检可见性。

```sql
WITH audit_time AS (SELECT pg_catalog.statement_timestamp() AS checked_at)
SELECT a.tenant_id, a.ledger_id, l.task_id, a.generation, issues.code
FROM public.worker_side_effect_attempts AS a
CROSS JOIN audit_time AS tm
LEFT JOIN public.worker_side_effects AS l
  ON l.tenant_id = a.tenant_id AND l.id = a.ledger_id
LEFT JOIN public.agent_tasks AS t
  ON t.tenant_id = l.tenant_id AND t.id = l.task_id
LEFT JOIN public.worker_gateway_leases AS gl
  ON gl.tenant_id = a.tenant_id AND gl.ledger_id = a.ledger_id
LEFT JOIN public.worker_gateway_principals AS seen_gp
  ON seen_gp.tenant_id = a.tenant_id AND seen_gp.gateway_id = a.gateway_id
LEFT JOIN public.worker_gateway_principals AS current_gp
  ON current_gp.tenant_id = gl.tenant_id AND current_gp.gateway_id = gl.gateway_id
CROSS JOIN LATERAL (
  VALUES
    ('HISTORICAL_RELATION_MISSING',
      l.id IS NULL OR t.id IS NULL OR gl.ledger_id IS NULL
      OR seen_gp.gateway_id IS NULL OR current_gp.gateway_id IS NULL),
    ('ACTIVE_ATTEMPT_IDENTITY_MISMATCH',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND gl.ledger_id IS NOT NULL
      AND a.gateway_id IS DISTINCT FROM gl.gateway_id),
    ('GATEWAY_FENCE_MISMATCH',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND gl.ledger_id IS NOT NULL
      AND a.gateway_fence IS DISTINCT FROM gl.gateway_fence),
    ('TASK_FENCE_MISMATCH',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND t.id IS NOT NULL
      AND a.task_fence IS DISTINCT FROM t.fence),
    ('GATEWAY_PRINCIPAL_INACTIVE',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND current_gp.gateway_id IS NOT NULL
      AND (current_gp.status <> 'ACTIVE' OR current_gp.revoked_at IS NOT NULL
           OR current_gp.expires_at <= tm.checked_at)),
    ('GATEWAY_LEASE_RELEASED',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND gl.released_at IS NOT NULL),
    ('GATEWAY_LEASE_EXPIRED',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND gl.lease_until <= tm.checked_at),
    ('TASK_TERMINATED',
      a.permit_state IN ('RESERVED', 'AUTHORIZED')
      AND t.status IN ('COMPLETED', 'REJECTED', 'FAILED', 'CANCELLED')),
    ('TASK_NOT_EXECUTION_ELIGIBLE',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND t.id IS NOT NULL
      AND t.status NOT IN ('COMPLETED', 'REJECTED', 'FAILED', 'CANCELLED')
      AND (t.status <> 'RUNNING' OR t.cancel_requested
           OR t.deadline <= tm.checked_at
           OR t.lease_until IS NULL OR t.lease_until <= tm.checked_at)),
    ('ACTIVE_ATTEMPT_GENERATION_MISMATCH',
      a.permit_state IN ('RESERVED', 'AUTHORIZED') AND l.id IS NOT NULL
      AND a.generation IS DISTINCT FROM l.current_generation)
) AS issues(code, detected)
WHERE issues.detected
ORDER BY a.tenant_id, a.ledger_id, a.generation, issues.code;
```

一条记录可同时列出多个异常。CLOSED 只校验历史实体引用及历史值的结构合法性；允许保留原 Gateway 和比当前值更旧的 Fence，不受当前 Gateway 是否有效、Task 状态或租约是否释放约束。任一异常均停止自动迁移，保存脱敏类别和内部 ID，交授权人员核查。禁止自动补造关系、关闭记录、修改 Fence 或重写业务身份。

## P1-04 · 签发与审计 Actor 权限

Permit Command 由 Harness 签发服务生成，签发身份记 issued_by，不产生 Ledger Event。人工审批依据来自受认证 Actor 的可信命令或证据读回；人工决策经独立受限入口执行且不能放宽状态机。下表中的入口是拟议逻辑名称。数据库以真实会话身份、可信命令绑定和锁内事实确定 actor_id、actor_role 与 event_type，业务入参不得直接指定这些字段。

| Event | actor_role | actor_id 来源 | 允许入口 |
| --- | --- | --- | --- |
| ATTEMPT_RESERVED | GATEWAY | 当前锁内 Gateway Principal.gateway_id | reserve_attempt，仅已签发命令与有效双 Fence |
| ATTEMPT_AUTHORIZED | GATEWAY | 当前锁内 Gateway Principal.gateway_id | consume_permit |
| ATTEMPT_CLOSED_UNCONSUMED | RECOVERY / CANCELLATION | Recovery Principal.recovery_id / 已持久化取消命令的认证 Actor | close_expired / apply_authorized_cancel，按已验证原因选入口 |
| ATTEMPT_UNKNOWN_HANDOFF | GATEWAY / RECOVERY | 当前 Gateway 或获准 Recovery Principal 的实例 ID | handoff_unknown；撤销或旧 Fence 的 Gateway 被拒绝 |
| ATTEMPT_CLOSED_SUCCEEDED | GATEWAY | 当前 Gateway Principal.gateway_id | close_with_verified_success；接管后走独立对账 |
| ATTEMPT_CLOSED_FAILED | GATEWAY | 当前 Gateway Principal.gateway_id | close_with_verified_no_effect；接管后走独立对账 |
| EVIDENCE_OBSERVED | RECONCILIATION | 对账受限主体 ID；原验证者保存在 Fact.verifier_id | append_verified_observation。Evidence Verifier 只登记事实，独立事务不锁 Ledger Version 也不直接追加 Event |
| RECONCILIATION_STARTED | RECONCILIATION | 具有单独对账授权的服务主体 ID | start_reconciliation |
| RECONCILIATION_RESOLVED | RECONCILIATION / HUMAN_RECONCILIATION | 对账主体 ID / 受信审批命令的已认证人工 Actor | apply_verified_resolution / apply_approved_resolution；均需权威事实 |


## FINAL-03 · Evidence Fact 生命周期与崩溃恢复

证据内容保持不可变。拟议受控候选登记和处理回执保存生命周期，禁止用状态更新重写已签名 Fact。候选、验证通过和处置是不同的持久事实；受控流程可由待办投影读出当前阶段，业务判断须核对权威证据与回执。

| 阶段 | 规则 |
| --- | --- |
| 候选 | 用受控归档 ID、规范化摘要和来源元数据登记待核验证据，隔离访问。未经验证的消息、重复附件、待复核迟到信号和缺少覆盖范围的材料留在候选或人工队列，不生成 EVIDENCE_OBSERVED |
| 已验证 | 由独立验证者提交不可变 Fact。通过校验且被正式提交为可供 Ledger 归约的新业务观测时，必须生成一条 EVIDENCE_OBSERVED；内部到期、取消、未知交接等只为某次状态变更提供依据的事实默认由对应 Event 原子绑定，不要求另增一条观测事件。单纯预验或已归档但未提交归约的事实不触发 Ledger 写入 |
| 已采纳 | 对账入口在受控事务中核对事实、当前 Ledger Version 和代次。若只登记观测，追加同状态 EVIDENCE_OBSERVED；批准该事实用于终局归约时，以独立归约命令追加合法状态边，引用原已记录的事实，不重发 EVIDENCE_OBSERVED |
| 拒绝或隔离 | 类型、来源授权、摘要、签名或归属失败，保存脱敏原因及受控引用。禁止影响 Ledger、生成可采纳事件或自动触发外发 |
| 人工复核 | 矛盾、来源撤销、覆盖不足或超过处理阈值的事实进入审核。已有 Event 或关闭凭据保持不变；复核结论须作为独立可信事实或受控决定追加，未知意图继续冻结 |

外部 Fact 提交与 Ledger Event 提交分属两次事务，不能依赖进程内回调。正式提交为业务观测时，在写入 Fact 或登记既有 Fact 的事务内持久写入待处理记录，唯一身份为 (tenant_id,ledger_id,fact_id,purpose)，purpose 区分 OBSERVE 与受权归约。待办只作重试定位，不能授予处理权限。用受限租户范围按首次就绪时间发现超阈值未处理记录，对重复失败分类告警与人工复查。认领租约和退避用于调度，过期后按同一处理键恢复；认领在独立短事务提交，禁止持有待办行锁回取前序 Task 或 Ledger 锁。

处理事务沿全局顺序锁定 Ledger 后重查事实与用途，利用同 Ledger 的 observation_id 唯一约束以及处理回执唯一键仲裁，并按需验证认领代次。首次正式采纳时 CAS 递增 Ledger Version，写入相同 Sequence 的 Event 并写处理回执，原子提交。标记调度完成可重试，始终以持久回执为准。处理进程在提交前崩溃则事务回滚，后继按原处理键重试；若提交响应丢失或在完成标记前崩溃，应先读回回执和 Event，已有相同结果则只恢复调度标记。严禁仅为补流水再次递增 Version。存在超期但仍在途的事务时等待确定结果，不因超时自动接受另一份证据。

同一 observation_id 对应不同摘要、版本、Permit、代次或证据源时拒绝替换并隔离复核。验证端口将来源稳定标识派生成规范 observation_id，重复包不得换 ID 绕过去重；不同合法观察即使内容相似也保留各自来源身份。相互矛盾的事实分别保留且冻结自动归约，不覆盖已接受事件、关闭凭据或终态。待办、回执和观测记录的具名约束与角色授权仍待独立审批。

## 实现级检查与评审门槛

| 检查 | 结论及后续验证 |
| --- | --- |
| Permit Command 定位与加锁 | 只允许用非锁定可信查询定位不可变主键，结果无授权效力；加锁顺序沿 V3，Principal → 业务父级 → Ledger → Command → Lease → Attempt。锁后重新核验归属、版本、授权和状态，禁止持 Command 回锁 Ledger |
| Fact 的 Outbox 父键保护 | 验证事实写事务预先取主体和相关可信 Key 保护，再锁源 Outbox 的同租户同 Task 目标键，随后 Task、Ledger、Attempt、Fact。状态事务若依赖 Outbox 源，先锁源再锁 Task 与 Ledger；禁止按 Fact 回取 Outbox |
| Close Evidence 的 Event 复合 FK | (tenant_id,ledger_id,closed_sequence,generation) 引用 Event 完整 UNIQUE (tenant_id,ledger_id,sequence,generation)。关闭记录最后插入，目标 Event 同事务创建，业务父键提前按序保护。Fact 在 Event 之前取得必要的键保护；关闭 FK 只重用已持父键锁。Fact 运行期间只追加，归档须离线冻结写入 |
| Version 与 Sequence | 成功状态或观测事务只执行一次 Ledger Version CAS，每个新 Event 的 Sequence 等于 CAS 返回的版本。关单、Fact 引用与 Event 共事务；独立登记 Fact 无 Ledger Event |
| Generation 与重复预约 | 仅预约推进 Generation。已应用同 Permit 先返回原代次和序号，跳过写入 |
| 重复关闭 | 同 Permit、证据身份、版本和摘要一致只读回，不增长 Version 或 Sequence；僵局、迟到或冲突先冻结核查 |
| 旧 Fence | 锁内复核当前双 Fence、主体及代次，旧 Fence 不得覆盖新状态。旧发送证据进入隔离验证和独立对账，不驱动直接写回 |

沿用 [全局锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 和 [Ledger 事务设计](../architecture/harness/BUSINESS_SIDE_EFFECT_TRANSACTION_DESIGN.md)，不在本轮执行 SQL、变更角色或实现写接口。风险见 [风险清单](PHASE3_3_C_3_2_B_2_2_2_WRITE_RISKS.md)。

## FINAL-04 · Evidence Verifier Grant 生命周期

以下是拟议 worker_evidence_verifier_task_grants 契约。以 (tenant_id, verifier_id, task_id, grant_version) 为主键，分别通过同租户复合 FK 引用 Verifier Principal 和 Task。每个 (tenant_id, verifier_id, task_id) 通过部分唯一索引最多一行 ACTIVE；同一版本只授权一个明确的证据范围，多范围必须由独立授权版本或独立验证主体提供。

| 字段 | 约束 |
| --- | --- |
| grant_version | 正整数，在主体锁下按上述授权主键范围单调分配；签发后不可变 |
| status | ACTIVE、REVOKED、SUPERSEDED；后两者为不可恢复终态。ACTIVE 必须额外通过数据库时间窗校验 |
| issued_at、not_before、expires_at | 数据库记录签发时间，满足 issued_at ≤ not_before < expires_at。三者和授权范围不可变 |
| issued_by | 可信 Evidence Authorization 服务从认证授权决定中派生的签发主体 ID，必填 |
| revoked_at、revoked_by | REVOKED 时同时必填，分别由数据库时间和已认证撤销主体给出。其他状态为空 |
| purpose | 受控枚举 VERIFY_SIGNED_PROVIDER_FACT 或 VERIFY_AUTHENTICATED_PROVIDER_QUERY；按验证入口和 Provider 契约绑定，不用于授权写回或外发 |
| provider、provider_account_ref | 受控 Provider 代号与租户内已登记账号引用，必须精确匹配 Ledger 及证据来源，拒绝通配符 |
| ledger_id、generation | 精确绑定同租户同 Task 的 Ledger 与指定 Attempt 代次，通过完整复合 FK 指向同 Task Ledger 及同 Ledger Attempt。旧代迟到证据可在该旧代的明确授权下登记，不得作用于新代 |

可信 Evidence Authorization 服务凭有审计的授权决定签发。租户安全管理员或受控安全撤销服务可撤销；管理身份与 Evidence Verifier LOGIN 分离。签发、续发及撤销使用 Verifier Principal → Provider Trust Directory → Task → Ledger → Attempt → Verifier Grant，独立提交。事实登记使用共享 Principal → Trust → 必要的 Outbox 与 Receipt → Task → 必要的 Operation Intent 与 Registry → Ledger → 必要的 Gateway Lease → Attempt → Verifier Grant → Fact → 可选 Todo。Verifier Grant 锁在 Attempt 之后，先保护其 Ledger、Attempt 父键；与 Task 后、Intent 前的 Recovery Grant 位置不同。完整模式以全局锁审计为准。登记在持锁后、写入前用 PostgreSQL 时钟重查有效期、Grant 版本和范围。撤销先提交时，等待者重读并拒绝；登记先取得锁且在有效期内通过最终校验时，可先提交其事实。整个竞争以同一 Principal 串行化。

续发需要新的审核决定。取锁后确认旧 ACTIVE 已过期，原子地置其为 SUPERSEDED 并插入更高版本；旧版本若已 REVOKED，不允许续发原决定，需要独立重新授权。旧记录及原时间窗完整保留。过期或撤销禁止新增 Fact、拓宽范围或为旧 Fact 重新签章。撤销前合法提交的事实继续保留，可通过独立读取和对账权限引用；密钥泄露、签名失信或证据覆盖不足仍按 P1-01 隔离和复核。读回已登记 Fact 不会延长 Grant。

## FINAL-05 · 人工审批身份分离

拟设不可变审批内容、追加式决策审计和一次性执行回执。approval_id 由受控审批服务生成 UUID，以 (tenant_id, approval_id) 唯一；通过完整复合 FK 固化 tenant_id、task_id、ledger_id、generation 对应的 Ledger 与 Attempt。单次授权限定到明确动作、参数摘要与适用状态边，不能由审批放宽既有状态机、供应商证据要求或未知外发冻结。

| 角色 | 权限与身份来源 |
| --- | --- |
| 发起人 | 由可信认证及租户成员关系派生 request_actor_id，提交动机代码、脱敏理由、目标动作和证据引用；不能审批本人请求 |
| 审批人 | 独立授权角色从认证会话生成 approver_actor_id 与数据库审批时间；与发起人和执行人分离，按 Task 与范围授权审批或拒绝 |
| 执行人 | 独立受限执行服务从可信服务身份及可选受审人工执行绑定派生 executor_actor_id；数据库核验其区别于审批人。在合法状态事务中消费审批并记录数据库执行时间 |
| 审计人 | 独立只读权限，查看脱敏审批、证据摘要、决策和实际执行序号。审计角色不分配审批、执行或改写权 |

审批持久化包含 request_actor_id、reason_code、reason_summary、action_type、scope_digest、evidence_digest、proof_ref、digest_version、expected_ledger_version、expected_generation、受信 Task 授权与策略版本、状态、decision_at、approver_actor_id、expires_at、revoked_at/revoked_by、executor_actor_id 和 executed_at。状态为 PENDING、APPROVED、REJECTED、REVOKED、EXPIRED、EXECUTED；实际有效必须处于 APPROVED 且库时钟早于 expires_at。原因和范围以去敏、版本化规范化内容计算摘要，审批决定绑定 approval_id、范围及证据摘要和基线版本。内容不可原位修改；重新提议、版本变化或证据变化须新建审批。决定和执行为追加审计，表级限制禁止调用方改写身份或通过 approved=true 取得权限。

撤销者由审批管理权限绑定并与执行权限隔离。撤销或消费在相同审批行锁上串行；未消费的审批可撤销，消费先提交时撤销不能追溯撤回已执行的事务。执行前重新核验身份分离、期限、审批摘要、证据来源与可信度、Task 权限和策略版本、Ledger version 和当前 Generation。任何不匹配均拒绝。按全局锁审计的完整序列，先保护主体、Trust 和必要来源，依次持 Task、Ledger、适用的 Gateway Lease、Attempt、Fact、Approval、可选 Todo、Event 及最终回执。审批消费、状态 CAS、Event、执行回执在一次数据库事务内提交，失败整体回滚；同审批的重复执行仅可核对原回执，不能重复消费。需要外部网络的行为仍受原 Gateway 许可流程约束，审批接口不提供外发权限。

## FINAL-03 · 待办领取、重试与人工接管

以下字段为拟议处理待办字段，与不可变 Fact 和 Event 分离。claim_owner 是可信工作登录映射出的运行实例 ID；claim_generation 为初始零、每次领取或接管递增的整数；claim_until 为数据库截止时间。retry_count 记录已耗用的自动重试预算，next_retry_at 表示可再次领取时间，last_error_code 为脱敏结构化错误码，dead_letter_at 为进入人工复核队列的数据库时间。以 (tenant_id, ledger_id, fact_id, purpose) 唯一标识同一待办与回执。

- 领取在独立短事务内按到期资格原子 CAS，比较当前代次、截止和待办终态。后续状态事务按照既定锁序先保护 Principal、Task、Ledger、Attempt 和 Fact，再锁待办并核验 claim_owner、claim_generation 和数据库时间，然后才写 Event 与唯一处理回执。续租只能保持同代；授权过期或抢占后旧代不能提交。持有待办行的领取或调度确认事务不得回锁 Ledger。
- 已有处理回执直接读回，跳过业务判断、Version CAS 和新增 Event。提交结果未知先查询回执；若仍无回执且旧事务可能未结束，等待其释放锁或交人工，不把超时当成确定回滚。确认回滚后方可在现行代次或新领取代次重试同一处理键。
- 拟定上限为首次失败后最多 5 次自动重试，仅用于确认可重试的瞬时错误。退避以 5 秒起步按 2 的幂递增，最多 5 分钟并加入小幅抖动。领取失效由恢复扫描分类；未确知结果前不消耗业务重试预算。凭据、权限、证据冲突和不可重试故障直接进入人工复核。超过重试预算时写 dead_letter_at，并停止自动领取。待办超过 15 分钟未完成或连续发生超期领取触发告警；数值拟在实施前按负载与故障演练审批。
- 人工复核通过独立授权领取新 claim_generation，并先查回执。仅能登记人工处理决定、回收待办或按既有授权追加审计，不得改写已提交 Fact、Event 或历史关闭凭据。

## FINAL-02 · 当前 Gateway Lease 唯一性与历史记录

已存在的 WorkerGatewayLease ORM 与 Migration 15 都定义 pk_gateway_leases PRIMARY KEY (tenant_id, ledger_id)。每个 Ledger 只有一条权威 Lease 行，状态可以是有效、已过期或已释放。定位始终使用该完整主键；有效性另外以 released_at IS NULL、lease_until 晚于数据库时间及匹配的 Principal 等条件判定，无需部分唯一索引。接管更新同一行并递增 Fence，释放保留该行及 Fence 水位。

现有 Attempt 保存历史 gateway_id、gateway_fence、task_fence 和许可期限，不能还原所有历次未预约的 Lease。同有保留完整租约历史的需求时，拟另用不可变审计或历史表，按租户、Ledger、Fence 与历史记录序号组织，禁止历史记录进入权威 Lease 表。该历史表及序号是拟议对象，当前 ORM 和 Migration 未定义。

FINAL-02 的预检只按 (tenant_id, ledger_id) 连接权威表，主键天然阻止多 Lease 展开；若权威主键缺失、失效或副本异常，应先停止预检，不能用 DISTINCT 或选最新一行掩盖异常。CLOSED 独立复核同租户 Ledger/Task、历史 Gateway Principal、稳定 Lease 父键及 Permit 生命周期约束，不比较当前 Gateway ID、当前授权资格或当前 Fence 相等性，也不要求历史审计表已存在。已核对 SQL 所用的 agent_tasks.fence、lease_until、deadline、cancel_requested，worker_gateway_leases.gateway_id、gateway_fence、lease_until、released_at，以及 Attempt、Ledger、Principal 的关联字段均来自已存在模型与迁移。Grant 生命周期、审批、待办和完整 Lease 历史相关的新字段均为本文件拟议内容。

## 全局锁序及源码基线收敛

新增写入路径的唯一权威为 [全局锁顺序审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 中的 V3 FINAL 等级表和完整事务序列。前述局部流程只描述事务目的，锁模式和跳过条件均以该矩阵为准。Recovery Grant 锁在 Task 之后、Intent 之前；Evidence Verifier Grant 锁在 Attempt 之后、Fact 之前，以便先保护 Ledger、Attempt 复合 FK 父键。独立 Todo 领取只锁 Todo，实际处理在 Fact、可选 Approval 之后锁 Todo，并在 Event 及可选关闭凭据后写 Processing Receipt。

已静态核对 Migration 15、18 与现有 Ledger、Attempt、Gateway Lease、Gateway Principal、Task ORM。审批和 Verifier Grant 的同 Task Ledger 键及同 Ledger Attempt 代次键有真实目标；拟议的四列 Permit/Generation 键、Event 代次键、Verifier 主体键和 Trust 目录键仍需前向 DDL 评审。预检仅引用现有列。本轮没有库内 DDL、角色变更或锁验证。

## 最终交付证据与 Principal 取锁说明

以 [全局锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 为唯一权威。多主体事务先确定完整主体集合，按 **Gateway Principal → Recovery Principal → Evidence Verifier Principal → 其他 Principal（固定枚举）** 排序，同类型按完整主键排序，然后统一取锁。凡 Recovery 过期关闭、UNKNOWN_HANDOFF 或其他路径同时需要历史 Gateway 与 Recovery 行锁，明确使用 **Gateway Principal K/S → Recovery Principal S → 后续业务对象**。发现遗漏主体时回滚并从头取锁，禁止在已锁 Recovery、Verifier 或业务对象后补拿前序 Principal。仅涉及 Recovery Grant 管理且不需要历史 Gateway 锁时，从对应管理事务的主体集合起步。Verifier Grant 管理与登记、Human Approval、Todo 处理与人工接管、Gateway 结果写回采用同一排序规则；只读已提交的主体快照不授予写权限。

最终包直接收录仓库中的 Migration 02、15～18。15～18 为连续线性依赖，详细 GRANT/REVOKE、POLICY、RLS、约束和降级影响见全局审计。特别是 16 降级会直接删除 Task Grant 表及已有授权记录，即使 Intent 业务数据保留，亦不能视为无损回滚。已有 ORM/Migration 的结论均为静态核对；V3 FINAL 的新对象和权限未实施，本轮未运行 PostgreSQL 验证、并发或死锁测试。

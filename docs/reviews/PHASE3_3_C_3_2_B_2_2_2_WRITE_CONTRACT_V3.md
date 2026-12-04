# PHASE 3.3-C.3.2-B.2.2.2 Attempt 写入契约 V3

Attempt Read-only 与 Migration 18 已验收。本稿收敛 [V2](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md) 的三个阻断项。下列表、约束、角色、函数权限及超时数值为拟审批设计，沿用现有 [状态机](../architecture/harness/BUSINESS_SIDE_EFFECT_STATE_MACHINE.md) 和 [Gateway Lease](../architecture/harness/BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md)。

## P1-A · Permit 命令持久化

拟使用 public.worker_permit_commands。唯一创建者为 Harness 内的 Permit Command Service，使用独立受限签发登录。服务从已验证的任务授权和当前 Ledger 派生预约意图，通过拟议的受限数据库入口签发。数据库生成随机 UUID 作为 permit_id 并持久化；模型、外部用户、普通 Worker 和 Gateway 均无签发权。Worker 通过可信命令分发取得标识，再交 Gateway 执行；消息中的标识只作定位。

| 字段及类型 | 约束与语义 |
| --- | --- |
| tenant_id、task_id、ledger_id、permit_id UUID NOT NULL | PK (tenant_id, permit_id)。完整 UNIQUE (tenant_id, task_id, ledger_id, permit_id) 供新 Attempt 以同序 FK 引用。Ledger 使用完整 (tenant_id, task_id, id) UNIQUE 作为 FK 目标 |
| expected_version BIGINT NOT NULL | CHECK ≥ 1，保存签发时锁内确认的 Ledger version。UNIQUE (tenant_id, ledger_id, expected_version) 使同一版本只能签发一个预约命令 |
| issued_by UUID、issued_at TIMESTAMPTZ NOT NULL | 来自受控签发身份与数据库时间，作为签发审计元数据 |
| status TEXT NOT NULL | ISSUED、APPLIED、SUPERSEDED。仅受限入口按合法边更新 |
| applied_generation、applied_sequence BIGINT NULL | APPLIED 时均非空，其他状态为空，指向本次预约生成的代次和 Event 序号。由写入口核验与同 Permit 的 Attempt、Event 一致 |
| resolved_at TIMESTAMPTZ NULL | APPLIED 或 SUPERSEDED 时必填，数据库时间，只写一次 |

身份、租户、Task、Ledger、预期版本和签发元数据写入后不可变。拟为 Attempt 增加 task_id，按既有 Ledger 关联回填历史行。新增预约从锁内命令写入 task_id，通过 (tenant_id, task_id, ledger_id) 引用 Ledger，并以四列复合 FK 持久绑定命令。若历史 Attempt 没有命令，只允许经审查保留历史行；所有后续预约要求命令关联，禁止合成历史签发证明。命令角色沿用 FORCE RLS 和默认拒绝，运行方无直接表权限。终态命令和 Permit 唯一键在 Ledger 存续期内保留；归档或受合规要求清理时，先关闭在线恢复入口，保留不可复用的受控去重记录与关联审计。拟议保留基线与关闭证据一致。

| 阶段 | 事务边界及恢复 |
| --- | --- |
| 签发事务 | 完整鉴权后锁 Task 和 Ledger，确认 PENDING、无活跃许可及预计版本。按版本唯一键创建或读取原命令，提交后才分发。签发不改变 Ledger version、Generation，也不产生 Attempt。签发响应丢失时按租户、Ledger、已验证的预期版本读回，禁止按最新版本另签 |
| 预约事务 | Gateway 以命令和当前授权进入完整锁序。先锁 Ledger，再锁命令并重查。APPLIED 且归属匹配则返回原结果，仍须满足当前读取授权，不产生执行授权。ISSUED 时核验不可变 expected_version、PENDING、活跃许可、双 Fence 和其他资格。单次 CAS 推进 version 和 current_generation，创建同 Permit 的 RESERVED、追加审计并写命令 APPLIED，一起提交 |
| 两个 Worker 恢复 | 两者都只能持同一命令标识转交有权限的 Gateway。Ledger 和命令行锁串行化，现有 Attempt 复合主键、Permit 唯一键与活跃部分唯一索引仲裁。后到者读回已提交结果或收到资格拒绝 |
| 预约提交成功、响应丢失 | 重新建事务，通过原 Permit 必要时等待原事务释放命令锁；读到 APPLIED 后交叉核对 Attempt 和审计序号，返回原结果。未知期间禁止签新 Permit、推进代次或外发 |
| 确认回滚或资格已变更 | 回滚后同一命令仍 ISSUED，若原 version 及所有资格仍匹配，重试原 Permit。若版本已改变或取消已确认，由另一个受限事务标记 SUPERSEDED；不刷新预期版本。只有后续独立授权的新业务预约才可签发新命令，且继续受原业务幂等和未知结果冻结约束 |

## P1-B · 关闭证据模型

拟新增 public.worker_attempt_evidence_facts 和 public.worker_attempt_close_evidence。前者保存受控验证者产生的最小结构化事实，后者固定关闭所采纳的唯一证据。两表 ENABLE/FORCE RLS，按真实登录、事务租户与授权 Task 限定受限函数；普通角色无直接读写。下列标识列为 UUID，版本、代次和序号为 BIGINT，摘要为 BYTEA，时间为 TIMESTAMPTZ，受控类型、原因及 observation_id 为 TEXT。除明确可空处均 NOT NULL。

| 关系 | 目标字段与约束 |
| --- | --- |
| 证据事实 | PK (tenant_id, fact_id)；保存 task_id、ledger_id、generation、permit_id、observation_id、source_kind、schema_version、observed_at、verified_at、verifier_id、verification_method、canonical_digest、规范化事实字段；source_event_id、签名 key ID、外部证明的受控档案对象 ID 按类型可空。UNIQUE (tenant_id, ledger_id, observation_id) 与完整 UNIQUE (tenant_id, task_id, ledger_id, generation, permit_id, fact_id, observation_id) |
| 关闭凭据 | PK (tenant_id, permit_id)；保存 task_id、ledger_id、generation、fact_id、observation_id、closed_sequence、close_reason、closed_at。完整复合 FK 按上行 UNIQUE 绑定验证事实，UNIQUE (tenant_id, ledger_id, observation_id) 和 UNIQUE (tenant_id, ledger_id, closed_sequence) 禁止复用关闭证明及审计 |
| 共同父键 | 两表各用 (tenant_id, task_id, ledger_id) 指向 Ledger 的同 Task 完整 UNIQUE；(tenant_id, ledger_id, generation, permit_id) 指向拟新增的 Attempt 同序完整 UNIQUE。事实有 source_event_id 时，经 (tenant_id, task_id, source_event_id) 引用 Outbox 完整 UNIQUE (tenant_id, task_id, id) |
| Event 关联 | 关闭凭据用 (tenant_id, ledger_id, closed_sequence, generation) 引用 Event 的拟新增同序完整 UNIQUE (tenant_id, ledger_id, sequence, generation)，防止跨代关联。Event 的 reason_code、证据类型及引用由受限入口从同一事实构造，不接受客户端事件字段 |
| 完整性与保留 | 所有业务 FK 为 ON DELETE RESTRICT。CHECK 校验 schema_version ≥ 1、SHA-256 摘要 32 字节、受控枚举及必填组合。版本化规范化规范定义摘要输入并纳入租户、Task、Ledger、Permit、Generation、来源身份和观察时间。事实、关闭凭据及关闭后的 Attempt 无运行时 UPDATE/DELETE。拟议默认从 Ledger 终态起保留至少七年，适用租户合规及保全要求时从严，须先批准数据保留策略。到期仅通过独立归档或合规程序成套处理父子与去重标识 |

| 来源 | 可验证的持久事实与边界 |
| --- | --- |
| 内部许可过期 | 在锁住 Lease/Attempt 后取库时钟，保存截止、检查时刻、未消费事实及 Fence 快照。内部事实由受限函数生成并计算摘要 |
| 取消命令 | 引用事先提交、同租户同 Task 的受信取消 Outbox 事件，核验行为授权和命令版本；记录取消标识及未消费事实。无持久取消证据时不关闭 |
| 供应商成功 | 获准验证端口保存绑定供应商账号、请求身份、结果类别及规范化证据摘要。使用厂商签名及受管 key ID 校验，或由认证后的权威查询适配器签发结构化验证事实，检查覆盖时间、版本和防重放身份 |
| 供应商终局失败 | 沿用同一验证链，同时固化权威终局无效果、旧发送能力已失效及无在途请求的证明。单次空结果、超时或网络断开不满足条件 |
| UNKNOWN_HANDOFF | 保存已消费事实、当前代次和可信超时、失联或 Lease/Fence 失效的观测。仅证明应冻结并启动对账，无权宣告终局 |
| 恢复服务关闭 | 事实记录受控恢复主体、工作命令或稳定内部观测、当时 Lease/Fence 和判定原因。按未消费到期或已消费未知分类；权威终局结果进入独立对账归约。恢复身份本身不构成厂商结果证明 |

外部事实由受权证据验证端口单独写入并提交，状态事务引用其同代不可变事实。同 observation_id 只允许相同来源及内容摘要重读，冲突时记录安全审计并转人工。内部事实可在锁内生成。仅存受控字段、规范化摘要及授权对象 ID，敏感原始请求、凭据、任意 URL 不入库。必要的外部证明由授权档案保管，证据 ID 能定位不可变版本；重验失败、证据过旧或算法不受支持则转人工。

关闭事务锁内比较 Permit、原因、事实身份、来源、版本和摘要。首次成功关闭按 Ledger version CAS 写 Attempt、Event、关闭凭据，同步提交；相同规范化证据的重放由当前读授权返回原序号，同 Permit 不同证据或原因拒绝覆盖。已登记的 observation_id 若归属于一条观测 Event，关闭 Event 只引用事实，避免再次占用现有 Event 的 observation_id 唯一索引。关闭提交结果未知时先读原关闭凭据；缺失时确认原事务结束并重新核验，仍不确定则冻结。

## P1-C · Recovery 身份和权限

Recovery 使用每租户、实例及凭据代独立 PostgreSQL LOGIN，通过拟议 public.worker_recovery_principals 将不可复用 login_name 主键绑定 tenant_id、全局唯一 recovery_id、签发版本、到期、撤销状态。受限函数由 session_user 查真实主体，匹配事务租户，再依据拟议 public.worker_recovery_task_grants 的 (tenant_id, recovery_id, task_id) 主键和同租户复合 FK 校验 Task、授权用途、期限和撤销。授权写入与撤销通过锁住该 Recovery Principal 串行，随后按先主体后 Task 的顺序核验授权。运行主体只持独立 NOLOGIN 执行组；写入口由独立 NOLOGIN、NOBYPASSRLS 所有者持有，固定 search_path、使用限定 schema 和列级范围，撤销 PUBLIC EXECUTE。与普通 Worker、Gateway、证据验证者权限分离。

Recovery 可在自身授权下检查已撤销 Gateway 留下的 Attempt，但必须以锁内的当前 Tenant、Task、Ledger、Lease/Fence 和 Attempt 状态为依据。允许关闭已过期且未消费的 RESERVED，Ledger 保持 PENDING；可把已消费且无权威结果的 EXECUTING 关闭为 UNKNOWN 并冻结；仅有单独对账授权时可开启 UNKNOWN → RECONCILIATION_REQUIRED，以及按权威事实执行该状态的终局归约。协调取消由独立取消入口处理。旧 Fence 的迟到证据只可经独立验证端口登记，原 Gateway 无写回权；如与终态冲突、覆盖区间不足、来源不可验证、或无法排除在途外发，转人工并保持冻结。actor_id 为 recovery_id，actor_role 由入口固定为 RECOVERY 或 RECONCILIATION。仅有读取、受限收尾与对账权限，数据库执行组无预约、许可消费、失败重发、Gateway Lease 签发、供应商写凭据或出站访问能力。

## Credential Epoch 撤销与接管

拟定双层时限，最终通过负载验证：Principal 锁等待上限 500 ms（事务获取锁前设置 lock_timeout）；普通授权/撤销语句 statement_timeout 2 s；idle_in_transaction_session_timeout 5 s；控制面从停止旧流量到撤销确认最多等待 10 s。应用入口和可信部署角色初始化连接基线，并在事务开始校验配置。函数不能通过长事务、网络或调用方自行声明延长授权窗口。超时事务整体回滚，关闭该连接；对仍阻塞的旧 LOGIN，仅由运维在撤销事务外核对目标库会话后终止，再用新连接有限重试。权限拒绝不重试。撤销单独锁旧 Principal 并提交；若不能确认该状态已提交，同时冻结新写入身份和新 Gateway Lease 接管，隔离旧池及其出口并告警，移交人工。仅清池或停新登录无法证明所有旧会话失效。

刚切换的新 LOGIN 只有在旧撤销已确认且新 Principal 有效时参与接管。按权威 Lease 规则等待旧 Lease 释放或到期，在 Ledger → Gateway Lease 下用条件更新原 Lease 行并递增 Fence；禁止删除 Lease 重置 Fence。旧实例的预约、消费和写回均重新校验主体和双 Fence。已消费的旧许可保留可能已发送事实，UNKNOWN/对账冻结约束跨 epoch 继续生效。

## 审计合法组合

| 类别 / event_type | previous_status → new_status | Attempt 状态 | close_reason |
| --- | --- | --- | --- |
| 同状态预约 / ATTEMPT_RESERVED | PENDING → PENDING | 新建 RESERVED | NULL |
| 真实消费 / ATTEMPT_AUTHORIZED | PENDING → EXECUTING | RESERVED → AUTHORIZED | NULL |
| 同状态过期 / ATTEMPT_CLOSED_UNCONSUMED | PENDING → PENDING | RESERVED → CLOSED | LEASE_EXPIRED_BEFORE_CONSUME |
| 真实取消 / ATTEMPT_CLOSED_UNCONSUMED | PENDING → CANCELLED | RESERVED → CLOSED | CANCELLED_BEFORE_CONSUME |
| 真实成功 / ATTEMPT_CLOSED_SUCCEEDED | EXECUTING → SUCCEEDED | AUTHORIZED → CLOSED | RESULT_CONFIRMED |
| 真实确认失败 / ATTEMPT_CLOSED_FAILED | EXECUTING → FAILED_CONFIRMED | AUTHORIZED → CLOSED | RESULT_CONFIRMED |
| 未知交接 / ATTEMPT_UNKNOWN_HANDOFF | EXECUTING → UNKNOWN | AUTHORIZED → CLOSED | UNKNOWN_HANDOFF |
| 仅追加观测 / EVIDENCE_OBSERVED | 当前合法状态 → 同状态 | 不改变；带代次时必须真实存在 | NULL |
| 对账开启 / RECONCILIATION_STARTED | UNKNOWN → RECONCILIATION_REQUIRED | 保留已关闭 Attempt | NULL |
| 对账归约 / RECONCILIATION_RESOLVED | RECONCILIATION_REQUIRED → SUCCEEDED 或 FAILED_CONFIRMED | 保留已关闭 Attempt，不重写关闭证据 | NULL |

这些组合只限定本契约涉及的入口，沿用已验收的其他 Ledger 状态边。真实变更以及首次接受的仅追加观测采用同一次 version CAS，Event.sequence 等于新 version。只有预约推进 Generation。入参不可指定状态、事件类型或序号；拟用类型组合 CHECK 和受限函数锁内校验跨表状态。重复观察、重复关闭、已应用命令读回或拒绝不分配新版本。取消无预约时仍走既有取消边。

## 全局锁顺序与死锁分析

延续 [全局锁顺序审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)，括号内仅插入 V3 新对象，不调整旧对象相对顺序。

**Principal（Gateway 或 Recovery） → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Permit Command → Gateway Lease → Attempt → Evidence Fact → Event → Close Evidence。**

租户等外层元数据先取必要键保护；运行事务不允许改写或硬删除被引用的父键。Recovery 授权随其 Principal 串行，若须加授权行锁，在 Task 父键之后、Intent 之前取得；禁止先锁授权再回锁 Task。引用同一个已持锁父键的 FK 不产生反向等待。跨对象的来源需先解析不可变标识再依全序核验。多个实体同级锁按租户和稳定主键排序。Attempt 插入前已持 Ledger、Command、Lease 和 Principal 的相关行锁，事实插入前已持 Attempt 及所需源 Outbox 的键保护锁。已登记的证据按末段顺序锁定；其验证者/来源若存在独立身份 FK，先按固定 Principal 同级顺序取得键保护。关闭凭据只引用已持锁的 Ledger、Attempt、事实和本事务新写 Event。Event 只携带事实安全标识，关闭凭据反向引用 Event，避免循环 FK。任何外部验证网络请求在状态事务外执行。

| 流程 | 竞争与防止反向取锁 |
| --- | --- |
| 签发 / 预约 | 签发持 Task → Ledger → Command 并独立提交，作业领取不持 Command 回取 Ledger。预约获取已有 Ledger 行锁后再查命令并验 Lease/Fence，两 Gateway 在 Ledger 串行 |
| 取消 | 受信取消来源若是 Outbox，先获得键保护再锁 Task。既有 Task CAS 已持 Task 时，通过持久命令与后续协调事务交接。消费和取消按 Task/Ledger 锁顺序仲裁，消费已提交则禁止未发送式取消 |
| 撤销 | 管理员只更新目标 Principal；不等待 Ledger 或 Lease。超时终止会话与重试在事务外，避免控制面与业务锁互等 |
| 接管 | Principal → Task → Ledger → Lease。已有 Lease 的续租/释放只持 Principal 与 Lease，需要处置 Attempt 则另起事务，禁止 Lease → Ledger |
| 关闭与证据核验 | 主体与来源先验，再按 Task → Ledger → Lease → Attempt → Fact → Event → Close Evidence。权限撤销和旧 Fence 在各自锁序下拒绝。供方验证结果独立提交，等待事实时不反向取得前序锁 |
| 审计失败或数据库死锁 | 全事务回滚，不另开审计补写或从 Event 回拿业务锁。可重试故障只从总序起点重建事务，并使用原 Permit 或同一关闭证据。结果未知先读回 |

## 验收边界

[风险清单](PHASE3_3_C_3_2_B_2_2_2_WRITE_RISKS.md)跟踪数据库迁移审查、真实双会话锁和权限验证。V3 仅供人工审批。

# PHASE 3.3-C.3.2-A 全局锁顺序审计

## 规范与兼容例外

> 本节及 V3 FINAL 之前的旧锁顺序只作为历史基线与兼容例外记录。新增业务事务统一使用 V3 FINAL 的 00～20 等级表及完整事务矩阵，两者共同作为唯一实现依据。不得从旧版局部矩阵推导新增路径的锁顺序。

### 隔离权威事实发布与审批的已实现锁序

| 事务 | 取锁及事务边界 |
| --- | --- |
| 发布事实 | 01 发布 LOGIN Scope S → 02 当前锚 U（若已存在）→ 06 Task K → 追加新事实及绑定新锚。并发首发由完整主键仲裁，冲突回滚整条事实。Task FK 已取父键 K，新版本 FK 指向本事务插入的事实。 |
| 撤销事实 | 01 发布 Scope S → 02 当前锚 U → 追加原版本撤销 → 更新锚。撤销 FK 引用同一锚当前指向的不可变事实，禁止直接删除历史版本。 |
| 审批 | 01 审批 Scope S、同租户用户行按 ID S → 02 Policy 锚 S、事实 K → 02 Role 锚 S、事实 K → 06 Task S → 10a Snapshot K → 10b Artifact K → 16 追加 Approval。定位阶段读取 Task 发起人，持锁后重新核对。三个复合 FK 的父行在插入前已保护。 |
| 撤销审批 | 01 审批 Scope S → 16 本人 Approval U → 追加撤销，约束保证同审批一次撤销。隐式 FK 复用已保护的 Approval。 |
| 决策登记 | 01 决策 Scope S 与按 ID 排序的用户 S → 02 完整事实锚 S 与对应版本 K（按类别、主体排序）→ 06 Task S → 10 Ledger S → 10a Snapshot K → 10b Artifact K → 11 Permit S → 13 Attempt S → 16 Approval S（适用时）→ 16a Decision 及事实版本关联。所有复合 FK 引用此前保护的父行。 |
| 决策撤销 | 01 决策 Scope S → 16a Decision U → 追加撤销。 |
| Proof 公钥读取 | 先定位不可变 Key，再按 01 Issuer S → Verifier S → 02 Key S 取锁，核对真实 LOGIN、凭据代、撤销与时效。 |
| Proof 公钥撤销 | 01 Key Admin S → 02 Key U → 追加撤销事实。 |
| Proof 签发登记和验签登记 | 01 Gateway S → Issuer S → Verifier S（适用时）→ 02 Key S → Connector S → 固定顺序的事实锚 S 与版本 K → 06 Task S → 08 Intent S → 09 Registry S → 10 Ledger S → 10a Snapshot K → 10b Artifact K → 11 Permit S → 12 Lease S → 13 Attempt S → 16 Approval、Decision S → 16b Proof S 或插入 → 16c 验签回执。对象复算、签名和独立验签在登记事务外。 |
| Proof 撤销 | 01 Key Admin S → 16b Proof U → 追加撤销。 |
| Permit 消费 | 01 Gateway、Issuer、Verifier S → 02 Key、Connector、当前事实 S 及版本 K → 03 Outbox S → 04 Receipt S → 06 Task S → 08 Intent S → 09 Registry S → 10 Ledger U → 10a Snapshot K → 10b Artifact K → 11 Permit S → 12 Lease S → 13 Attempt U → 16/16a Approval、Decision S → 16b Proof S → 18 Event、消费回执。独立验签回执事先提交，正文摘要固定。 |
| Mock 发送领取 | 01 Gateway、Sender Scope S → 06 Task S → 10 Ledger U → 12 Lease S → 13 Attempt U → 16b Proof S → 发送资格插入。消费回执先提交，领取提交后才发起 HTTP。 |
| 发送观察 | 01 Sender Scope S → 发送资格 S → 观察插入。独立服务的签名在事务外核验，响应丢失与超时记为 UNKNOWN。 |
| Attempt 关闭 | 01 原 Gateway S → 06 Task S → 10 Ledger U → 12 Lease S → 13 Attempt U → 观察 K → 18 Event、关闭回执。已提交关闭按原 Gateway 身份只读回执。 |

以上入口只在隔离数据库启用，等待后以数据库时间复核有效期。持久决策在库内最终判定策略，消费、发送和关闭按表中顺序分事务进行。

V3 FINAL 之前的历史局部锁顺序为 **Gateway Principal（适用时） → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Gateway Lease → Ledger Attempt → Ledger Event**，可跳过无关级别。该顺序仅用于解释既有实现及兼容例外；新增业务事务唯一遵循 V3 FINAL 的 00～20 等级表及完整事务矩阵。题设候选序漏掉已存在的 Relay 发布预约及新增 Operation Intent，需插入上述位置。任何业务锁前先建立可信租户上下文。既有命令 advisory lock 仅限 TaskManager 入口，并先于该入口持有的任何业务锁。业务元数据父表的 FK 核验视为外层只读引用，禁止并发硬删除或改父键。锁不跨外部连接。

实际基线：Migration 09/11 Relay 对既有 Outbox 先加锁，再处理发布预约；Migration 12 回执按 Outbox → Receipt。TaskManager.create 先插入全新 Task，再追加命令事件和新 Outbox；它不锁任何已存在 Outbox，是私有新行例外。TaskManager.execute 的 Task CAS 不反向访问 Outbox。Migration 14 登记可先由 Task 复合 FK 取 KEY SHARE 再验证 Outbox FK；它必须单独提交，不能与后续 Ledger 事务合并。旧登记事务不取既有 Task 的排他锁，新 Gateway 使用 Task NO KEY UPDATE，兼容上述 Task KEY SHARE。Outbox 维护与登记不可再进入 Task CAS。上线前用真库屏障验证可能的锁等待，不以此静态审计宣称无死锁。

## 事务矩阵

普通读不作为加锁顺序。下表列明允许业务表及实际行锁。其他表只能通过授权端口或已提交证据读取，不能自行追加反向加锁。

| 事务 | 表范围与锁顺序 | 独立提交及交接 |
| --- | --- | --- |
| Task 首建 / 命令 | 命令 advisory → 新 Task → 新 Task Event → 新 Outbox；既有 Task 修改只进入 Task CAS 和 Task Event | 首建提交后才对 Relay 可见。命令路径不调用 Registry 或 Ledger |
| Relay 领取、预约、确认 | 既有 Outbox → Relay Publish Attempt；补偿若需要 Receipt 则先取 Receipt | 提交后才调用 Broker。禁止从 Task 回取前级锁 |
| Receipt 登记或完成 | Outbox → Receipt；完成证据先独立持久化，按事件绑定，受 FK KEY SHARE | 使用 C.2 函数，提交后通过 receipt_id、evidence_id 和 task_id 交给 Task CAS |
| Task 推进 | 新事务只锁 Task → Task Event，expected_version CAS | 先校验已提交完成证据和归属；任务状态变更和审计同事务，不回锁 Receipt |
| 操作意图创建 | Task KEY SHARE → Operation Intent 唯一槽位 | 提交 operation_id、槽位和契约后才调用 Registry |
| Registry 登记 / 退休 | 现有函数仅访问 Registry 和父表 FK；退休只改 Registry | 使用独立事务，不调用 Ledger；返回 Registry ID 和持久状态 |
| Ledger 创建与绑定 | 先锁定所引用的 Outbox/Receipt 的键保护锁 → Task KEY SHARE → Operation Intent → Registry 的非键更新锁 → Ledger → Event | 在 Registry 行锁内重验未退休、未过期与指纹；意图绑定及 Ledger/审计一起提交。持有 Ledger 后不再去取任何父行锁 |
| Gateway 预约 / 最终授权 | Principal 共享锁 → Task NO KEY UPDATE → Operation Intent → Registry 非键更新锁 → Ledger → Gateway Lease → Ledger Attempt → Event | 校验有锁下的取消、审批/版本、过期退休和许可；只读取已提交来源事件。消耗许可与 CAS 提交后才允许外发 |
| 保存结果、对账观测 | Gateway 写回走 Principal 共享锁 → Task → Ledger → Gateway Lease → Ledger Attempt → Event；纯对账可跳过 Lease，若需关闭授权则按同顺序取锁 | 不反向取 Registry、Task 或 Receipt；可信迟到观测可追加。若需重发许可，另起 Gateway 授权事务 |
| 取消 / 策略变更 | Task → 同一意图/Registry（确有需要时）→ Ledger → Gateway Lease → Attempt → Event | 持 Task 与授权根时不取 Outbox/Receipt。以许可消费提交顺序判定取消边界 |

### 隐式 FK 与退休竞态

Ledger 的引用建立前按顺序取得父行必要键保护锁，避免写入时首次隐式 KEY SHARE 落在已取的更高层锁之后。更新版本、状态、许可不改外键列；Event 的 Ledger 和 Attempt 已在该事务锁定。操作意图绑定的 Registry FK 在已按顺序锁定 Registry 后执行。新路径对父表需要的列权限与锁方法必须在隔离 PostgreSQL 验证；禁止运行登录直授更新父表，仅考虑受限函数所有者所需的最小权限。

退休与 Ledger 创建在 Registry 同一行串行化。退休先提交则拒绝绑定；创建先提交则保留 Ledger 历史，后续许可复核会拒绝已退休键。已消费许可不能撤销；退休后仍允许写回与对账。若需要同一事务涉及多个 Ledger，第一版业务保持单条；未来批处理先固定全集，按上述层级分别锁定，同层按 (tenant_id, 主键) 排序；Lease 按 (tenant_id,ledger_id)，Attempt 按 (tenant_id,ledger_id,generation)。不能为下一条 Ledger 在已持 Attempt 时重新取低层锁。已持 Task、Registry 或 Ledger 的事务不得反向读取并加锁旧 Outbox/Receipt。并发 DDL、硬删除和批量历史迁移不与在线执行混跑。

[Outbox 基线](PHASE3_3_B_LOCK_ORDER_AUDIT.md) · [Receipt 基线](PHASE3_3_C_2_LOCK_ORDER_AUDIT.md) · [Registry 基线](PHASE3_3_C_3_1_LOCK_ORDER_AUDIT.md)

## 第三轮：Gateway Lease 锁与分离事务

全局顺序以 Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → **Gateway Lease** → Ledger Attempt → Ledger Event 为准。领取和接管按 Ledger → Lease，前面需要 Task 与授权校验的入口按表中完整顺序先取得低级别锁。Lease 以稳定外键引用 Ledger，首次插入前先持 Ledger 锁；写入 Attempt 前先持 Lease 锁保护其 FK 目标。续租和主动释放只更新 Lease 一行，不向前索取 Ledger 或 Task 锁。释放后需要关闭许可及写审计时，在另一事务从 Ledger 开始同向推进。

reserve_attempt 和 consume_permit 分别走 Task → Intent → Registry → Ledger → Lease → Attempt → Event，consume_permit 持 Lease 行锁校验当前数据库时间、实例与 fence。Task 取消若确需关闭 Attempt，按相同顺序向后获取 Lease，不能从已有 Lease 事务回锁 Task。执行结果写回从 Task 开始检查其授权，然后按顺序到 Lease 和 Attempt，拒绝旧 fence。纯对账从 Ledger 起步，可跳过 Lease，只在需要处置许可时加锁。对账需要新许可时另开授权事务；Receipt 完成 → Task CAS 的已提交证据交接保持不变。

## 第四轮 · 身份与外键锁矩阵增量

| 事务 | 补全后的取锁顺序 |
| --- | --- |
| Gateway 领取、预约、消费 | Principal 共享锁 → Task → Intent → Registry → Ledger → Gateway Lease → Attempt → Event。会话身份与租户在第一步验证，终点不能再回取 Principal |
| Gateway 续租或释放 | Principal 共享锁 → Gateway Lease。禁止再读取并锁 Task 或 Ledger |
| Gateway 写回 | Principal 共享锁 → Task → Ledger → Gateway Lease → Attempt → Event。纯对账走独立身份和既有 Ledger 路径，需要证据时只读 |
| 管理员签发或撤销 | 锁或创建 Principal。不得在同一事务等待 Lease、调用网络或终止会话；撤销提交后再终止连接、销毁连接池 |
| 同 Task Receipt、Registry、Intent 归属核验 | Receipt 仍按 Outbox → Receipt；Intent/Ledger 新写入按 Outbox → Receipt → Task → Intent → Registry → Ledger。新增 FK 的目标提前按顺序取得键保护，禁止状态路径改写父键 |

Gateway Lease 与 Attempt 对主体行的 FK 只取得同一 Principal 的键保护，执行入口先获取共享锁。撤销阻塞在 Principal，持锁后不访问后级行，避免反向依赖。迁移 15 对 Registry 增加 Outbox 三列 FK 后，Migration 14 的非空来源插入仍为独立事务，其 Task → Outbox 隐式 KEY SHARE 例外保留，不能合并到 Ledger 路径。既有 Outbox/Receipt 的新增外键检查不需要主动反向取 Task 锁。迁移窗口冻结父键修改及删除，真实锁等待在实施阶段校验。

## V3 FINAL · 唯一全局锁序与事务审计

本节是新增写入拟议路径的权威顺序，收敛前文和 V1～V3 的局部描述。旧行为及隔离事务例外仍以前文为准。下表新增对象均为设计，尚未上线。

| 等级 | 对象 | 锁行为 |
| --- | --- | --- |
| 00 | Tenant 等只读元数据父键 | 需要引用时取必要键保护；禁在线改键和硬删除 |
| 01 | Principal，包括 Gateway、Recovery、Evidence Verifier 及确需锁定的其他认证主体 | 鉴权用 S，签发、撤销用 U 或插入。先完成所有主体锁 |
| 02 | Provider Trust Directory，包括账号绑定、签名 Key 与撤销记录 | 验证用 S，变更用 U；首次引用另保护父键 |
| 03 | Outbox | 来源用 K，旧 Relay 自身更新依原契约 |
| 04 | Receipt | 只作来源用 K，验收与状态同步需要 S；旧回执写按既有契约 |
| 05 | Relay Publish Attempt | 旧 Relay 专用；Ledger 新路径不锁它 |
| 06 | Task | FK 用 K；状态资格、取消/Fence 串行用 U |
| 07 | Recovery Grant | 执行用 S，签发、续发和撤销用 U 或插入 |
| 08 | Operation Intent | 资格与属性核验用 S；纯 FK 用 K |
| 09 | Registry | 退休竞争用 S 或 U，写入口在有锁下核验 |
| 10 | Ledger | 状态事务 U，纯父键验证 K |
| 11 | Permit Command | 预约/失效用 U、新签发用插入 |
| 12 | Gateway Lease | 当前租约核验用 S、接管/续期/释放用 U，纯 FK 用 K |
| 13 | Ledger Attempt | 状态更新 U、纯父键 K；插入为新行 |
| 14 | Evidence Verifier Grant | 登记用 S、签发/续发/撤销用 U 或插入。其 Ledger、Attempt 父键均在它之前 |
| 15 | Evidence Fact | 已提交事实需要后续 FK 时先取 K；登记只追加 |
| 16 | Human Approval | 创建插入，审批、撤销、消费用 U |
| 17 | Evidence Processing Todo | 领取、认领核验、完成或重试更新用 U；首次登记插入 |
| 18 | Ledger Event | 追加新行，不更新历史；引用既有 Event 时取 K |
| 19 | Close Evidence | 只追加或对已有行取 K 供引用 |
| 20 | Processing Receipt | 只追加；读取既有回执使用已提交快照 |

K = FOR KEY SHARE；S = FOR SHARE；U = FOR NO KEY UPDATE（排他于其他 S/U，专用于非键更新）；确需完全排他时用 FOR UPDATE，禁止运行路径改写父键。需更新的行一开始取所需等级的锁，禁止持后序锁后回头升级前序锁。建议受限 NOLOGIN 所有者按实际 PostgreSQL 需求取得最小锁权限，普通运行角色无直接表权限；若加锁需列级 UPDATE，拟用隔离角色和默认拒绝的实际更新策略，必须用真实 PostgreSQL 验证，禁止依赖隐式权限假设。

显式锁和 FK 隐式 KEY SHARE 使用同一顺序。先按全序保护所有既有 FK 父键（包括事实、审批依据源和 Verifier Grant 的 Ledger/Attempt），再写子记录。外键检查仅可重用已持有足够强度的同一父行锁或引用本事务新插入的父行。已有 Grant 续发时先取其父键，再锁旧 Grant 与插入新 Grant；禁止锁旧 Grant 后回取其父行。Event 与 Fact 之间采用先 Fact 后 Event，Close Evidence 引用同一事务中先写入的 Event。Processing Receipt 引用已锁 Todo 和同事务新建或已按序保护的 Event；先持回执锁后回查 Todo 被禁止。纯读取定位采用已提交记录和不可变主键，后续锁内重验；读取不等于授权，也不能掩盖间接 FK 锁。跨租户操作禁止。一笔合法多 Ledger 操作需要预先固定同租户全集，按等级批量取锁，同级按 (tenant_id, 稳定对象类型编码, 完整主键) 排序，排序不使用可变状态或业务时间；Principal 类型固定为 Gateway → Recovery → Evidence Verifier → 其他，其他类型同样使用实施前冻结的枚举顺序。禁止对每个 Ledger 单独跑完全部等级后再取下一条 Ledger。

### 新事务的完整取锁序列

所有序列都先行绑定可信租户；涉及既有租户等外层 FK 时添加 00。表中括号表示分支可跳过的等级，需引用该父键的分支不得跳过。表外只允许已提交普通读取。事件记录中的 actor 标识仅按可信绑定派生；若以后增加主体 FK，对应 Principal 必须并入 01 并预排序。

**等级 01 固定为 Gateway Principal → Recovery Principal → Evidence Verifier Principal → 其他 Principal。** 确定完整主体集合后，先按该类型次序排序，再在每类内按完整主键排序（现有 Gateway Principal 的主键为 login_name；拟议其他类型使用其各自完整主键）。其他 Principal 的类型由实施前冻结的固定枚举排序。表中 P(…) 表示把列出的必需及适用主体合并、去重，并按此顺序统一取锁；同一主体取所需的最高锁模式。若定位后发现遗漏主体、父键变动或范围不匹配，必须回滚并从等级 01 重新开始。不得先锁当前调用者再临时回锁前序主体。

| 事务 | 从第一业务锁到最后一把锁 |
| --- | --- |
| Recovery Grant 签发、撤销、续发 | P(Recovery Principal U；若管理认证另需主体锁，其他 Principal S) → Task K → Recovery Grant U/插入。保持独立事务；仅凭历史 Gateway 标识判断授权来源时只读已提交数据。若本事务另需锁历史 Gateway，则在 Recovery 前取 Gateway K/S。先撤销则续发拒绝 |
| Recovery Principal 撤销 | Recovery Principal U。独立提交后清理会话；无 Grant、Ledger 或 Lease 等待 |
| Recovery 过期关闭或 UNKNOWN 收尾 | Gateway Principal K/S（历史主体；仅在需键保护或锁内核验时获取）→ Recovery Principal S→（Trust S）→（来源 Outbox K → Receipt S）→ Task U → Recovery Grant S → Ledger U → Gateway Lease S → Attempt U → Fact K/插入 → Event 插入 → Close Evidence 插入 |
| Verifier Grant 签发、续发或撤销 | P(Evidence Verifier Principal U；若引用历史 Gateway 则 Gateway Principal K/S；授权管理主体 S 如需) → Trust S/K → Task K → Ledger K → Attempt K → Verifier Grant U/插入。以不可变标识定位授权父键，锁后核验；撤销同序，独立提交 |
| Verifier Principal 或信任目录撤销 | 适用 Principal U/S → Trust U（仅主体撤销到 Principal 即停）。独立提交并清理会话；不得等待后级锁 |
| 外部 Evidence Fact 登记 | P(Evidence Verifier Principal S；必要的历史 Gateway Principal K/S、Recovery Principal K/S 或其他主体 K) → Trust S →（来源 Outbox K → Receipt S）→ Task U →（Intent S → Registry S，须复核执行契约或绑定时）→ Ledger K →（Gateway Lease S，仅需当前授权时）→ Attempt K → Verifier Grant S → Fact 插入 →（Todo 插入）。已撤销主体不得登记；旧代证据只能按合法证据授权登记 |
| Human Approval 发起/审批/撤销 | P(发起、审批或撤销主体 S 如需；被引用的 Gateway、Recovery、Verifier 或其他主体 K/S) →（Trust S → 来源 Outbox K → Receipt S）→ Task K → Ledger K → Attempt K →（Fact K，存在对应事实引用时）→ Approval U/插入。审批与业务消费分离；撤销也走此顺序 |
| Human Approval 消费并归约 | P(执行主体 S；必要的 Gateway、Recovery、Verifier 或其他主体 K/S) → Trust S →（来源 Outbox K → Receipt S）→ Task U →（Recovery Grant S → Intent S → Registry S）→ Ledger U →（Gateway Lease S，许可仍受当前租约约束时必取）→ Attempt S/U → Fact K → Approval U →（Todo U）→ Event 插入 →（Close Evidence 插入）→ Processing Receipt 插入 |
| Todo 领取、续期或调度完结 | Todo U。仅更新非键字段，工作者认证及目标标识通过只读已提交数据核对，不获取其他行锁；单独提交 |
| Todo 处理 / 人工接管后的实际处理 | P(执行、对账或人工接管主体 S；必要的 Gateway、Recovery、Verifier 或其他主体 K/S) → Trust S →（来源 Outbox K → Receipt S）→ Task U →（Recovery Grant S → Intent S → Registry S）→ Ledger U →（Gateway Lease S，许可处置分支必取）→ Attempt S/U → Fact K →（Approval U）→ Todo U → Event 插入 →（Close Evidence 插入）→ Processing Receipt 插入。与领取事务分开；待办代次在行锁内重验 |
| Gateway 预约 / 消费 | Gateway Principal S →（Trust S）→（来源 Outbox K → Receipt S）→ Task U → Intent S → Registry S → Ledger U → Permit Command U → Gateway Lease S → Attempt 插入/U →（Fact K → Approval U）→ Event 插入。已验收角色与状态边须另行批准实现 |
| Gateway 领取/接管租约 | Gateway Principal S →（Trust S → Outbox K → Receipt S）→ Task U →（Intent S → Registry S）→ Ledger U → Gateway Lease U/插入。随后若需关闭旧许可，另起恢复事务 |
| Gateway 结果写回 / 协调取消 | P(当前 Gateway Principal 或 Cancellation 主体 S；所有被引用的历史 Gateway Principal K/S 及其他必要主体 K/S)→（Trust S → 来源 Outbox K → Receipt S）→ Task U →（Intent S → Registry S）→ Ledger U → Gateway Lease S → Attempt U → Fact K/插入 →（Approval U）→ Event 插入 → Close Evidence 插入。无 Attempt 的取消走既有状态边并省略相应后级 |

签发命令独立提交：签发主体 S → Task U → Ledger U → Permit Command 插入，预约只读已提交命令后按完整序列锁内处理。旧 Task CAS 不合并协调取消；从 Task CAS 的已提交命令定位 Outbox 后另开事务。外部验签、供应商查询和上传证据在数据库状态事务外进行；事实登记提交后才允许归约，且归约每次复核 Trust 与当前执行者授权。对已合法提交事实的历史引用不依赖旧 Verifier Grant 续发。待办完成或提交结果未知时，用已提交回执和 Event 判断，不另行写版本；读不到且旧事务可能未结束时继续等待/恢复。审计或回执失败全组回滚，从顺序首端重试，不在事务内绕开冲突。

### 数据库基线 · 静态交叉核验

| 对象 | 现有 ORM/Migration 结论 | 拟议差距 |
| --- | --- | --- |
| Gateway Lease | WorkerGatewayLease 与 Migration 15 含 pk_gateway_leases (tenant_id,ledger_id)；FK 至 Ledger (tenant_id,id) 与 Gateway Principal (tenant_id,gateway_id)。列为 tenant_id、ledger_id、gateway_id、gateway_fence、acquired_at、renewed_at、lease_until、released_at | 当前一行，不存在历史 Lease 表；历史记录不参加预检 JOIN |
| Attempt | PK (tenant_id,ledger_id,generation)，唯一 (tenant_id,permit_id)，活跃部分唯一 (tenant_id,ledger_id) 仅 RESERVED/AUTHORIZED；FK 至 Lease (tenant_id,ledger_id) 和 Principal (tenant_id,gateway_id) | task_id、Command 绑定和拟议四列 UNIQUE 均不存在；活跃部分唯一索引不能作为 FK 目标 |
| Gateway Principal | login_name 为 PK；gateway_id 全局 UNIQUE；(tenant_id,gateway_id) 完整 UNIQUE；实际列另有 tenant_id、status、credential_version、created_at、expires_at、revoked_at | Recovery、Evidence Verifier 的主体和授权对象分别拟议，不能用 Gateway 主体的现有唯一键冒充 |
| Task、Ledger、来源 | agent_tasks PK (tenant_id,id)，实际有 fence、lease_until、status、cancel_requested、deadline；Ledger PK (tenant_id,id)，完整 UNIQUE (tenant_id,task_id,id)，有 current_generation、version、effect_status；Ledger 的 Task、Outbox、Receipt、Intent、Registry 和父 Ledger 复合 FK 在 Migration 15；源 Outbox 完整 UNIQUE (tenant_id,task_id,id) | 各预检 SQL 已按实际列核对，没有引用 Attempt.task_id、历史租约或拟议 Grant。保守 RUNNING 条件为迁移停止门 |
| FINAL-04 Verifier Grant | Task PK、Ledger 同 Task UNIQUE、Attempt 同 Ledger Generation PK 支持相应三个父键。来源 Outbox 同 Task 完整键已存在 | Grant 主键与部分唯一、Verifier Principal 的 (tenant_id,verifier_id)、Trust 的 Provider/账号完整键均需拟议 DDL。单用 Attempt PK 不表达 Task；应同时通过同一 ledger_id 指向 Ledger 的同 Task 完整键 |
| FINAL-05 Human Approval | 可用 (tenant_id,task_id,ledger_id) → Ledger (tenant_id,task_id,id)，再用相同 tenant_id、ledger_id 加 generation → Attempt PK。若审批还须绑定 permit_id，Attempt 四列完整目标尚无 | Approval/Approval Receipt、组合约束及 Role 皆拟议，不使用活跃部分唯一索引作为父键 |
| Ledger Event、Close Evidence、Processing Receipt | Event PK (tenant_id,ledger_id,sequence)，其 generation 可空，FK 指向 Attempt PK；观测索引是非空部分唯一 | 若通过包含 generation 的四列 FK 保证同代，须补完整 Event UNIQUE (tenant_id,ledger_id,sequence,generation)。Close Evidence 和 Processing Receipt 及其唯一键未实现 |
| RLS 与权限 | Migration 15 对六张底座表启用 ENABLE/FORCE RLS 并 REVOKE PUBLIC，主体配置策略只给 gateway_principal_admin。Migration 18 仅为 attempt_function_owner 添加三张表的列级 SELECT 与相应 SELECT 策略；Grant 策略匹配 session_user。三个 attempt_api 函数固定 search_path，撤销 PUBLIC EXECUTE，授予 worker_attempt_reader；按 GUC、真实 Task Grant 和 Ledger 归属查询 | read_current_attempt 只比较当前 Generation、Attempt 截止和状态，不读取 Gateway Lease 或双 Fence。本轮未验证运行数据库目录或改动权限 |

源码参照：WorkerSideEffect、WorkerGatewayPrincipal、WorkerGatewayLease、WorkerSideEffectAttempt、WorkerSideEffectEvent 的 ORM，AgentTask ORM，Migration 02、15～18 及角色预置脚本。结论来自静态阅读，执行级权限、隐式锁和并发验证仍待独立审批。

### Migration 15～18 · 源码依赖与累计变更

静态读取仓库全部 revision 声明，得到唯一线性 head 20261203_18；本段顺序为 20261203_14 → 20261203_15 → 20261203_16 → 20261203_17 → 20261203_18。各段 down_revision 指向直接前置 revision，无重复 revision、分叉或合并。branch_labels 和 depends_on 均为空。Migration 02 单独作为 Task 字段的来源证据，评审包不是独立可运行的完整迁移目录。

| Revision / down_revision | 向前累计变化 | 降级影响 |
| --- | --- | --- |
| 20261203_15 / 20261203_14 | 增加 Intent、Ledger、Gateway Principal、Gateway Lease、Attempt、Event 六表，全部 ENABLE/FORCE RLS，并 REVOKE PUBLIC 表权限。三条主体配置 POLICY 和有限 GRANT 只开放给 gateway_principal_admin；历史预检策略在同迁移撤销。为 Outbox、Receipt、Registry 增父键 UNIQUE，Receipt/Registry 新增同 Task Outbox FK；底座新增复合 FK、活跃 Attempt 与非空观测等部分唯一索引 | 对六张底座表加锁并临时允许迁移预检读取；任一非空即拒绝。空底座时删除六表及本迁移添加的父表约束。该回退移除底座策略和权限，历史父表数据仍保留，但新增归属约束不再适用 |
| 20261203_16 / 20261203_15 | 新增 worker_intent_task_grants，PK(login_name,tenant_id,task_id)，复合 FK 至 Task，ENABLE/FORCE RLS。新增 intent_actor_grant、父表 SELECT/锁策略和 intent_repository_scope；父表 SELECT（Registry 为整表 SELECT）及指定锁列 UPDATE 归 intent_function_owner，Intent 另授 SELECT、INSERT、UPDATE(registry_id)。四个 intent_api 入口撤销 PUBLIC EXECUTE 后只授 worker_intent_writer，私有 require_task 撤销 PUBLIC。无新增其他业务索引或 FK | 删除 Intent 函数与自身策略/权限，保留 Intent 及其历史 Registry 绑定。**直接 DROP worker_intent_task_grants，无非空守卫，现存授权记录会丢失**。按逆序先撤销 18/17 的依赖；在独立批准、隔离备份及权限重建方案确认前，不应对现有授权数据执行该降级 |
| 20261203_17 / 20261203_16 | 无结构、索引或 FK 变化，也不改 ENABLE/FORCE。新增 ledger_parent_read/lock、ledger_task_binding、ledger_row_read/create、ledger_initial_audit；ledger_function_owner 获父表列级读及指定锁列 UPDATE、Task Grant 读、Ledger SELECT/INSERT 和 Event INSERT。RLS 仅允许初始 PENDING 和首次 CREATED 审计；ledger_api 两入口仅授 worker_ledger_writer，私有函数及公开入口均撤销 PUBLIC EXECUTE | 删除本迁移函数、策略和相应授权，保留已有 Ledger、审计、Task Grant 及前序 RLS |
| 20261203_18 / 20261203_17 | 无结构、索引或 FK 变化，也不改 ENABLE/FORCE。仅新增三表 attempt_api_read SELECT 策略、attempt_function_owner 列级 SELECT；三个 attempt_api 只读入口撤销 PUBLIC EXECUTE 后授 worker_attempt_reader。查询依赖 16 的 Task Grant 表、15 的 Ledger/Attempt 表及部署预置角色和 schema | 仅移除该迁移函数、SELECT 策略和相应列级授权，保留业务与授权行、底座 FORCE RLS 和 16/17 原有权限 |

父表 FOR UPDATE 策略在 16/17 使用 WITH CHECK (false) 配合有限 UPDATE 列用于取锁，具体有效权限仍需结合现网角色成员关系、其他 RLS 策略和真实运行角色验证。部署脚本预置 schema、角色和成员关系，不是这些 migration 的 downgrade 删除对象。本轮核验是 ORM/Migration 与源码声明的静态核对；V3 FINAL 新写入对象与角色均属拟议、未实施。本轮未执行 DDL、运行 PostgreSQL 权限验证或重跑并发与死锁测试。

# PHASE 3.3-C.3.2-B.2.2.2 Attempt 写入契约 V2

只读接口与 Migration 18 已通过人工验收。本文补充 [第一轮写入契约](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_REVIEW.md)，沿用[状态机](../architecture/harness/BUSINESS_SIDE_EFFECT_STATE_MACHINE.md)、[Gateway Lease 设计](../architecture/harness/BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md)和[全局锁顺序](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。所有新增写入权限、审计类型和证据存储均为待审批设计。

## P1-1 Credential Version 与会话撤销

- **每个 Credential Epoch 使用专用 LOGIN。** 可信部署身份先核验工作负载及租户授权，为每个租户、Gateway 实例及签发代次创建从未使用的数据库 login_name 和 gateway_id。部署端从其签发记录分配正整数 credential_version，绑定到同一不可变 Principal 行。逻辑部署实例内的轮换顺序由部署端串行分配，跨实例无需比较版本大小。旧 login_name 永不重用。应用池不共用数据库登录。
- **数据库绑定。** SECURITY DEFINER 入口用 session_user 精确匹配 worker_gateway_principals.login_name，以加锁后的行作为 tenant_id、gateway_id、credential_version 的权威来源。current_user 仅是函数所有者。可信事务租户必须与主体匹配；调用方 GUC、消息字段和参数不得提供凭据版本证明。Lease 和 Attempt 的 gateway_id 可追溯到该不可变签发行。普通运行身份无法修改主体绑定，也不能切换真实会话身份。
- **旧连接识别。** 轮换签发新 LOGIN，旧会话的 session_user 保持旧名，映射仍为旧 epoch。原地 ALTER ROLE PASSWORD 或凭据到期仅影响后续登录，无法区分同名旧会话，因此禁止同 LOGIN 原地轮换。旧别名退出服务后仍保留审计映射。
- **竞争与清理。** Gateway 事务最先对匹配的 Principal 行取 FOR SHARE，核验 ACTIVE、租户、版本绑定、未撤销以及数据库时钟下的有效期；执行条件写入前再次检查时间。撤销事务独占更新同一行，只写 status/revoked_at，提交后旧会话后续调用拒绝。先获锁的短事务可先完成，撤销先提交时等待者必须读取新状态或在序列化失败后重新鉴权。部署端停止旧池借用，限制新连接，提交撤销，设置旧 LOGIN 为 NOLOGIN 并撤销执行组，终止旧 LOGIN 在目标库的会话，销毁旧池。强制轮换时先撤销旧身份再启用新写流量。后台回收与终止会话在撤销事务外进行。
- **外部边界。** 撤销、到期或连接终止无法收回已提交的许可消费或已发出的 HTTP。新实例须取得新 Gateway Fence。对可能已发送的旧代次保留未知结果及对账流程。

## P1-2 首次预约及关闭审计

首次预约事件属于 Ledger 审计。调用入口需要一个由可信 Runtime 在可恢复命令记录中持久分配的预约标识，绑定于租户、Task、Ledger、预期版本和该次预约，作为复用的 permit_id。正式实现前须审批该持久命令载体。数据库从可信输入恢复它，不接受外部用户或模型分配许可。Gateway 校验主体、来源、Task/取消、审批、Intent、Registry、Lease 与双 Fence 后，在已锁 Ledger 上 CAS 校验当前 PENDING、预期 version、旧 generation 和无活跃许可。成功时递增 current_generation 和 version，插入同代 RESERVED Attempt 并追加一条审计。Ledger 业务状态保持 PENDING。

| 首次预约字段 | 取值 |
| --- | --- |
| event_type | ATTEMPT_RESERVED |
| previous_status / new_status | PENDING / PENDING |
| generation | CAS 分配的新代次，同时是 Attempt 复合外键的一部分 |
| sequence | CAS 返回的新 Ledger version |
| actor_id / actor_role | 主体行 gateway_id / GATEWAY，角色由获准入口固定 |
| trace_id | 由可信运行链路传入的 UUID，可空；不可用于授权 |
| evidence_kind / evidence_ref | INTERNAL_RESERVATION / 结构化的 permit_id 引用，数据库按新 Attempt 生成 |

关闭须锁住同代 Attempt，并依据已验收状态边或明确的同状态审计进行。下面各事件名为提议值。每次实际关闭均保持 generation，CAS 将 version 增一并使用新 version 作为 sequence；此前记录的 dispatch_authorized_at 原样保留。Event、关闭证据和状态同步提交。

| 情形 | event_type | previous_status → new_status | close_reason / 证据 |
| --- | --- | --- | --- |
| RESERVED 到期且未消费 | ATTEMPT_CLOSED_UNCONSUMED | PENDING → PENDING | LEASE_EXPIRED_BEFORE_CONSUME / 锁内可验证的截止与未消费状态 |
| RESERVED 被取消且未消费 | ATTEMPT_CLOSED_UNCONSUMED | PENDING → CANCELLED | CANCELLED_BEFORE_CONSUME / 已授权取消命令与未消费状态，由协调取消事务关闭 |
| 已消费且无终局证据 | ATTEMPT_UNKNOWN_HANDOFF | EXECUTING → UNKNOWN | UNKNOWN_HANDOFF / 可信超时或恢复观测，冻结重派 |
| 已消费且确认成功 | ATTEMPT_CLOSED_SUCCEEDED | EXECUTING → SUCCEEDED | RESULT_CONFIRMED / 经验证的权威供方成功证据 |
| 已消费且确认失败无副作用 | ATTEMPT_CLOSED_FAILED | EXECUTING → FAILED_CONFIRMED | RESULT_CONFIRMED / 权威拒绝或确认未执行且已排除可能的在途或旧外发 |

Gateway 写回的 actor_id 来自 Gateway Principal；取消或恢复的 actor_id 来自对应获准服务或操作者的可信绑定，actor_role 由入口固定为 CANCELLATION 或 RECOVERY。trace_id 延用可信 UUID 或空值。Event 保存同代 generation、关闭 evidence_kind/ref 和 reason_code。UNKNOWN 属于 Ledger；UNKNOWN_HANDOFF 关闭许可而保持冻结，迟到的终局观测另走独立对账、另写审计，保持原关闭记录。

## P1-3 关闭证据持久化

拟新增只追加的关闭证据记录，以 (tenant_id, permit_id) 为主键，完整引用现有 Attempt 的租户内 Permit 唯一约束。附带 task_id、ledger_id、generation、closed_sequence。拟为 Attempt 提供完整 UNIQUE (tenant_id, ledger_id, generation, permit_id)，关闭记录以同序四列 FK 固化同一许可与代次。Task 使用 Ledger 的完整租户、Task、Ledger 复合引用或受限锁内校验，具名目标待迁移审查。Event 主键 (tenant_id, ledger_id, sequence) 为引用目标，Event 代次通过同代 FK 或受限校验与证据匹配。相关外键采用 ON DELETE RESTRICT。具体约束与历史兼容须经新迁移评审。

| 字段 | 必填性与可信来源 |
| --- | --- |
| permit_id | 必填，来自锁定的 Attempt，每许可最多一条关闭证据 |
| close_reason | 必填受控枚举，与 Attempt 的最终关闭字段及 Event reason_code 一致 |
| evidence_kind | 必填，受控分类，包含内部到期、授权取消、未知交接、供方成功、确认无效果 |
| evidence_ref | 必填，指向已经验证且不可变的有版本证明记录或安全引用；禁止原始响应、凭据及任意 URL |
| observation_id | 必填，按证据源分命名空间。内部关闭使用可信命令或单次调度观测的稳定标识；供方关闭按已验收 Provider 契约派生 |
| source_event_id | 内部取消或恢复若使用持久事件作为授权证据则必填；仅有直接验证的供方观测或按库时钟判定的内部到期可空。同值必须通过同租户、同 Task 的 Outbox 复合 FK 并核验事件类别；不得用原始供方 ID 冒充 Outbox 引用 |

同 Ledger 的 observation_id 沿用既有 Event 唯一索引。关闭 Event 独占绑定时将 observation_id 写入 Event；如证据已由受信入口前置登记为同 Ledger 观测，关闭记录引用已登记观测，关闭 Event 不重复写 observation_id，证据表仍对 (tenant_id, ledger_id, observation_id) 唯一。异常冲突不能消费其他 Ledger 或代次的证据。证据引用保留可核验的来源、签名或内容摘要、观测时间与覆盖边界，受限函数须核验归属及指向的不可变版本。若需读取源 Outbox 或更新其他父记录，在拿到 Ledger 之前按全局顺序取得必要锁；不允许从末尾证据路径回头拿锁。

关闭记录、关联 Event 及已关闭 Attempt 的身份和证据字段只读。相同 Permit 与完整规范化证据身份重放，在当前调用者仍获读权限时返回原关闭结果，无新增版本或 Event。相同 Permit 的不同原因、证据、观测或来源拒绝覆盖，并交独立审计或对账。提交未知时新事务用原 Permit 查询关闭凭据，匹配后确认原结果；证据缺失或冲突时按权威状态处理。已消费且仍未知的许可继续冻结。

## 全局锁顺序复核

全序为 **Gateway Principal → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Gateway Lease → Attempt → Event**。关闭证据仅作为同一事务末尾的追加记录，锁顺序在 Event 之后。父键 FK 隐式 KEY SHARE 纳入顺序：预先锁定需引用的来源事件和业务父键，最后插入证据时只引用已经持锁或同事务新建的行。多行同级锁按租户和稳定主键排序。网络调用、连接清理、调度回执在事务之外。

| 竞争或故障 | 顺序与结果 |
| --- | --- |
| Gateway 撤销 | 撤销只锁 Principal，与 Gateway 事务的首锁串行。提交后才清池和终止旧连接，不取得 Task 或 Lease 锁 |
| Task 取消 | 取消从 Task 开始，按需再持 Intent、Registry、Ledger、Lease、Attempt 和 Event；不回取 Outbox、Receipt 或 Principal。取消源事件须提前持锁或由独立已提交命令通过不可变标识交接。预约先持 Task 时，取消仍须按消费顺序核验未消费，才允许关闭和取消 |
| Lease 接管 | 接管先核对新 Principal 和 Task 授权，再锁 Ledger、Lease；续租或释放可跳过无关前序，只持 Principal → Lease，后续关闭另起事务。禁止持 Lease 回取 Ledger |
| 两个 Gateway 同时预约 | 各锁自己的 Principal，按同序竞争一个 Ledger。后到者重读 CAS 版本、活跃许可和当前 Lease/Fence，唯一约束兜底，最多一条活跃 Attempt |
| 旧 Fence 写回 | 写回先锁 Principal，再按 Task → Ledger → Lease → Attempt。拒绝旧主体、旧双 Fence 或旧代次。迟到证据只由授权对账入口复核和归约 |
| 预约中崩溃 | 提交前，Ledger CAS、Attempt 与审计全回滚；提交后，读回原 Permit，未消费只允许合法关闭或恢复，已消费须核对事实 |
| 提交结果未知 | 用原持久 Permit、Ledger、命令标识和预期版本查回。原事务状态仍未知时等待或交恢复服务；不得换标识、盲进代或发送。确认回滚后从全序起点重新校验 |
| 审计插入失败 | 回滚整个事务，包括 Ledger CAS、Attempt 与关闭证据。错误处理在事务外区分唯一冲突与系统失败，不从 Event 反向获取任何业务锁 |

## 已验收只读接口的部署与语义

部署管理员只给需要读取对应 Task 的真实 Worker LOGIN 授予 worker_attempt_reader 的成员关系（GRANT worker_attempt_reader TO <worker_login>，不带 ADMIN OPTION）。使用现有受控管理通道登记 (login_name, tenant_id, task_id) 授权，实际池以该 LOGIN 连接并使用事务级租户。该角色只有 attempt_api schema USAGE 与三个指定函数的 EXECUTE。对 app_runtime、公共运行角色和 PUBLIC 保持默认拒绝。撤销时先停止该登录的池借用，撤销 Task 授权和角色成员资格，销毁池；需要立即清退或降低进行中事务可见性时，由运维终止对应后端会话。读取池按数据库、真实 LOGIN 和受信租户隔离，每次事务结束回滚或清理上下文，代理不得把不同 LOGIN 折叠为同一 session_user。

read_current_attempt 返回 Ledger 当前代次中状态匹配、且 Attempt.lease_until 晚于语句时间的许可快照。Attempt Lease 是单次许可固定的截止，Gateway Lease 是 Ledger 当前 Gateway 持有者、Fence 和可续租期限的权威行。续租不会延长旧许可。查询不检查当前 Principal 或 Gateway Lease 的实时有效性，也不校验 Task Fence、消费 CAS 或审批；同一快照可能紧接着过期、关闭或被接管。任何外发必须经过另行审批的 Gateway 最终授权流程。

## Relay 测试隔离方案

现有固定历史 available_at 夹具明确排序，验证真实数据库领取和 Broker 发布，但仍共享可领取事件集合，结果依赖全局排序、其他用例无异常早时间及后台未并发消费。优先采用每个涉及全局领取的用例或测试组独立的临时数据库与 Redis 实例或独立测试命名空间。建库后用同一迁移链、受限角色与扩展初始化，仅写本测试预期的待派发事件；并发测试显式创建其竞争集合。按独立进程运行，测试结束清理资源，最终核对消息和事件 ID，随机化执行顺序验证隔离。备选为每个 pytest 进程独占数据库，在每个领取用例前重建隔离数据副本。仅按 tenant_id 分组无法隔离 Relay 的全局领取。性能成本和 CI 资源配置待实施评估。本轮仅形成测试方案。

## 评审入口

风险和后续验收要求见 [写入风险清单](PHASE3_3_C_3_2_B_2_2_2_WRITE_RISKS.md)。本稿不构成写入实施授权。

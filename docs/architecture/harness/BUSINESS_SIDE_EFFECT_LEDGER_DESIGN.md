# Business Side Effect Ledger 总体设计

状态：3.3-C.3.2-A 待评审。本文是设计，后续实施和故障验收均未执行。

## 现有事实与目标

Task State Kernel 的 `agent_tasks` 使用租户复合主键与版本 CAS。Outbox 的 ID 全局唯一，业务引用仍须带 tenant_id；TASK 类事件的 task_id 等于 aggregate_id。Relay 管 PENDING、PUBLISHING、PUBLISHED、FAILED，本地发布成功既不代表收到消息也不代表供应商成功。Receipt 在 Migration 12 建立，按 event_id 唯一，登记函数锁 Outbox 后验证 Task 映射。Migration 13 约束完成证据与 Receipt 的 tenant_id 和 event_id。Migration 14 的 `worker_idempotency_keys` 按 `(tenant_id, operation_type, operation_scope, key_digest)` 唯一，分别通过复合外键绑定 owner_task_id 与可选 owner_event_id。Registry 查询、退休和重复登记受 owner_task_id 限制。以上语义保持。

源码：[Task ORM](../../../backend/app/harness/models.py) · [Outbox ORM](../../../backend/app/harness/outbox.py) · [Receipt ORM](../../../backend/app/workers/receipt_models.py) · [Registry 服务](../../../backend/app/workers/idempotency_registry.py) · [Migration 12](../../../backend/migrations/versions/20261203_12_worker_receipts.py) · [Migration 13](../../../backend/migrations/versions/20261203_13_receipt_completion_evidence.py) · [Migration 14](../../../backend/migrations/versions/20261203_14_worker_idempotency_keys.py)

## 业务身份与边界

Task、Outbox Event、Receipt、Idempotency Key 是四种不同身份。一个 Task 可有多个独立动作。Harness 操作意图服务在持久化动作槽位时分配业务操作 UUID，C.3.1 据此生成稳定键并登记版本化 HMAC 指纹。同一 Registry 只允许零或一条 Ledger；一个 Ledger 只描述一个可独立确认、对账或取消的外部写意图。多个执行代次属于同一意图，绝不分配新业务键。原任务或后续 Run 重投时使用原操作 ID 和 Ledger。

| 场景 | 操作拆分 |
| --- | --- |
| 机票与酒店 | 各用独立键。若供应商拆成多笔可独立成败的订单，每笔各建 Ledger |
| 支付申请、退款申请 | 各是一条独立写意图；退款关联原支付意图并单独确认与审批 |
| 差旅审批 | 本地审批走审批事务；外部审批系统提交才建 Ledger。审批状态和外部提交证据分开 |
| 取消订单 | 取消是独立副作用，关联原预订 Ledger。原预订成功历史继续保留 |
| 第三方通知 | 独立收件目标或投递契约各有自己的业务键；本地通知 Outbox 保留原职责 |

单条 Ledger 最多保存一个权威外部根引用。供应商保证整个请求原子完成时，可用一个组订单引用，明细留给订单领域。多次非原子外部调用必须拆成独立子意图；预校验或只读查询不另建写 Ledger。工作流依赖由 Harness 管理，子意图可在 Ledger 中存可选父 ID。禁止将跨任务或跨租户业务意图绑定在一起。供应商能力契约、工具版本和授权绑定已固定的业务意图，参数或供应商实质变化时重新确认并按新业务身份处理；旧意图若仍未知，不得用新键绕过冻结。

Gateway 是唯一出站边界，Worker 可登记和提议，无法持有供应商凭据或发送。Receipt 的 COMPLETED 与 Task 的完成按既有契约单独推进。Ledger 成功状态不得替代 Migration 13 的完成证据；未来由可信适配器按事件和业务成功条件写入合格的证据。此阶段不实现适配器。

## 权限矩阵

拟独立预配四类身份，所有运行角色均 NOSUPERUSER、NOBYPASSRLS，运行角色不授予 NOLOGIN 所有者成员关系。新表默认拒绝 RLS 并启用 FORCE RLS，包括审计与尝试表。专用会话继承事务级租户设定，数据库额外核对 `session_user` 的可信租户与角色能力绑定。Task 来源为服务端鉴权和可信定位，不信任 Broker 中声明的 UUID。账户共享同租户时，由可信 Runtime 负责提供经验证的 actor/Task，UUID 没有认证能力。

| 身份 | 读取 | 写入与执行边界 |
| --- | --- | --- |
| Ledger NOLOGIN 函数所有者 | RLS 下的 Ledger、尝试、审计及已列明的父表校验字段 | 固定受限函数的最小列权限。审计仅追加；业务运行方无直接表权限 |
| Ledger 登记服务 | 同租户同 Task 的状态和既有记录 | 仅执行登记、读取；不得发放许可、写结果或退休 Registry |
| Gateway 专用服务 | 同租户、已授权 Task 与当前代次 | 调受限预留、消费许可与写观测；通过出站边界才持供方凭据 |
| 对账/人工处置服务 | 受授权的租户和待对账事实 | 可记录经验证的观测，按策略归约状态。人工决定另存 actor 和理由码，不能绕过审批或直接重放 |
| Migration Role | 迁移所需 DDL 与受审的历史校验 | 不承载在线请求，无 SUPERUSER 或 BYPASSRLS |
| 既有 Runtime / Relay / Locator / Receipt / Registry Writer | 保留现有契约 | 无新 Ledger 函数、表权限或成员关系 |
| PUBLIC | 无 | 撤销 schema、函数默认 EXECUTE 及表权限 |

受限 SECURITY DEFINER 固定 `search_path = pg_catalog, pg_temp`，所有对象 schema 限定。父表验证只对新函数所有者开放必要列或独立只读验证接口，使用专用 RLS 策略，当前角色不扩权。跨租户及伪造归属默认返回无记录或权限拒绝，错误不暴露其他租户的存在。权限预配和授权重验方法由后续实施评审。

## 外部关联、脱敏和保留

保存供应商枚举、已校验的根订单引用或受控引用、短状态码，以及每代次稳定的请求关联 ID。供应商幂等键按契约单独绑定，可空或按已确认未执行的规则换代，详见[供应商契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md)。供应商身份和账户边界随意图固定。引用如包含可识别数据，使用受控加密引用且只向有权限的对账人员解出。第三方原始响应、卡号、支付凭据、证件号、旅客资料及原始请求禁止进入 Ledger 与日志。仅保留最小可审计状态、证据类型和受控证据定位；需要留存原始证据时由独立数据保留审批解决。

保留策略以去重、法定审计和供方争议窗口为依据，时长由数据治理评审确定。既有 Registry 外键已经限制 Task/Outbox 删除；本设计加上的反向引用同样使用 RESTRICT。禁止级联抹除历史，禁止把必需归属 SET NULL。已有引用的 Receipt、Outbox 不物理删除。确需归档可先做逻辑归档，继续保留主键、唯一键和必要的身份映射；离线迁移须在新存储保留等效去重与外键后独立评审。无终态或未关闭争议的意图不得归档。外部订单号只保留满足对账、争议和约定义务所需的最短期限。

## 可观测性

日志关联 trace_id、task_id、event_id、ledger_id、operation_type、effect_type、provider 枚举、effect_status、generation 和固定 error_code。日志禁止外部订单号、幂等键、支付数据和请求正文。入口 Trace 经可信任务上下文传播，登记、许可、供应商调用和对账分别发 Span，独立恢复用 Span Link 关联原 trace。日志只在提交后宣告持久状态。

指标为 side_effect_created_total、side_effect_execution_started_total、side_effect_succeeded_total、side_effect_failed_confirmed_total、side_effect_unknown_total、side_effect_reconciliation_required_total、side_effect_duration_seconds。计数按已提交的状态事件统计、审计消费按事件身份去重；execution_started 统计提交的派发许可消费，不推断供应商收到。Ledger 端到端耗时与外部调用耗时分开。标签仅采用受控 effect_type、provider、status 或固定错误分类，禁止 tenant_id、task_id、event_id、external_reference 等高基数字段。沿用 Worker/Gateway 观测链路，实际采集留后续验证。

[数据模型与迁移计划](BUSINESS_SIDE_EFFECT_ER_DIAGRAM.md) · [状态机](BUSINESS_SIDE_EFFECT_STATE_MACHINE.md) · [事务与故障恢复](BUSINESS_SIDE_EFFECT_TRANSACTION_DESIGN.md)

## 持久 operation_id 决策

| 方案 | 优缺点 |
| --- | --- |
| A：权威操作意图持久化 operation_id | 意图可先于 Registry 创建，保存 Run 无关的业务槽位及作用域；不改 Migration 14 和现有登记协议。需后续增加意图表及跨事务恢复 |
| B：Registry 新增稳定身份 | 记录集中，但只能在登记时分配，仍需稳定的调用前定位键来恢复。改变现有 Registry schema、签名与兼容行为 |

选择 A。可信 Harness 操作意图服务是唯一生成者。它从已确认业务对象和持久动作目录得出不可变的 action_slot，按 `(tenant_id, task_id, action_slot, intent_revision)` 唯一登记，服务端生成 UUID。单次执行只恢复可信授权绑定的确切修订。槽位须区分任务内不同动作，例如已确认行项目 ID 与操作类型组合。槽位不含 event_id、run_id、重试次数或 LLM 自由文本。同一槽位修订不可覆盖。独立业务动作使用新槽位；原动作的实质参数变更经重新确认后分配新修订及新 operation_id。

先提交意图，再独立调用 C.3.1 登记，将恢复出来的 operation_id、不可变 origin_event_id，以及固定的类型、作用域、编码版本和参数交给现有服务。最后在新事务校验并绑定 Registry ID、创建 Ledger。崩溃发生在任意两步之间，Worker 以已授权 Task、动作槽位和持久授权绑定的 intent_revision 读取原 operation_id，验证原参数快照与指纹后重跑未提交的步骤。Registry 已提交但绑定未提交时，从意图重建同一 Key，通过现有受限查询及指纹验证取回原行。后继 Run 同样读取持久槽位；重复消息先按 Receipt 识别投递，再按业务槽位识别意图。Broker 不能授权新的槽位，LLM 只能提出业务候选，不能读写或分配 operation_id。

仅有旧 Registry 摘要、缺少独立可信操作身份时，无法反推出 operation_id，禁止猜测或重建一个新身份并继续发送。旧数据保留原状，未绑定记录须由受权运营核实和评审兼容策略。

## 拟定 SECURITY DEFINER 契约

迁移预配独立 NOLOGIN 所有者及专用登录组；下表是新增函数计划，不代表现有数据库已有这些名字。所有函数固定 search_path、schema 限定、撤销 PUBLIC 权限，统一验证 session_user、事务级租户及可信 Task。共同参数省略 tenant_id、task_id。实际返回最小字段，不返回密钥、原始参数、完整证据或其他租户数据。

| 函数 | 输入 | 输出 | 调用及授权限制 |
| --- | --- | --- | --- |
| ensure_operation_intent | action_slot、受权修订引用、固定操作描述、参数版本与已验证指纹 | operation_id、版本与绑定状态 | 仅可信意图服务。按槽位返回原身份，拒绝对已确认修订的语义变更；调用方不可传自选 operation_id 或自由修订号 |
| find_operation_intent | action_slot、受权修订引用 | 最小操作身份、Registry 绑定状态 | 意图/登记服务，只读且限 Task |
| create_or_read_ledger | operation_id、registry_id、receipt_id、event_id、参数契约与校验结果引用 | Ledger ID、状态、版本 | 登记服务；锁内校验真实参数指纹、Registry 生命周期、三重来源归属，原子绑定和登记。校验结果从可信端口获得，不能只接受调用者声明 |
| read_ledger | ledger_id | 状态、版本、最小授权/对账视图 | 登记、Gateway 或对账按各自授权读取 |
| reserve_attempt | ledger_id、expected_version、双 fence、授权版本及到期条件 | generation、permit_id、lease_until | 仅 Gateway；锁定并验证权威 Lease，再选择已批准 Provider 分支，禁止对未知记录预留 |
| consume_permit | ledger_id、version、generation、permit_id、双 fence 与当前授权依据 | 一次性消费结果、授权时间 | 仅 Gateway；在同事务锁定并重验权威 Lease、双 fence、取消、权限、契约和窗口；重放只返回已消费状态，不能再次发送 |
| record_observation | ledger_id、generation、observation_id、证据引用、观察与覆盖时间 | 去重结果、状态与版本 | Gateway 仅能在当前有效 Lease 和匹配 fence 下提交受权代次的执行结果；旧实例的迟到证据由独立对账端口验证并追加。按服务身份检查证据来源，不接受任意状态字段 |
| open_reconciliation | ledger_id、expected_version、原因码 | 对账状态、版本 | 受限恢复/对账服务，只允许从 UNKNOWN 进入 |
| resolve_reconciliation | ledger_id、expected_version、已验证证据 ID、处置原因及操作者授权引用 | 已核验状态与版本 | 对账/人工服务，仅合法状态边，审计保留原代次与真实依据 |
| authorize_retry | ledger_id、expected_version、未执行证明、新审批以及批准的 Provider 分支 | PENDING 或拒绝、版本 | 人工或策略授权服务；只在 FAILED_CONFIRMED，不能发放发送许可，分支 C 须人工 |
| cancel_unexecuted | ledger_id、expected_version、取消依据 | 取消请求审计或确认 CANCELLED、版本 | 可信取消服务；无可能已发送才可置 CANCELLED，其他情况只能记录并对账 |
| close_reservation | ledger_id、expected_version、generation、关闭原因 | 许可关闭及是否可能已发送 | Gateway 或受限恢复服务；不得把已消费许可改回未消费，也不能借关闭直接重新发放 |

原 C.3.1 的 Registry 登记和退休仍由既有函数执行。需要 Task 或 Registry 锁的上述入口只在受控事务中获取，现有诸角色不扩权。Ledger 函数也不能绕过既有审批和 Tool Gateway。供应商证据验证具体见 [Provider 契约](BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md)。

## 不可变参数与修订

首次确认在可信 Harness 意图服务中读取已授权的不可变参数快照，按 C.3.1 规范化契约及当时有效的 HMAC 密钥计算 intent 指纹。一个 PostgreSQL 事务写入 operation_id、参数快照版本、指纹及两个算法/密钥版本、授权引用和 intent_revision，确认事务失败则不发布该动作。参数引用必须能定位不可变版本，单独指向当前对象的可变引用不满足要求。

恢复和后继 Run 以授权记录明确指定的 (tenant_id,task_id,action_slot,intent_revision) 查找原 operation_id，从原版本快照重新计算原算法及原密钥版本的 HMAC 并常量时间比较。快照缺失、算法/密钥不可用或指纹不一致时拒绝恢复、登记及发送。Registry 的指纹仍按已验收服务规则计算，若轮换使 Registry 与 Intent 采用不同密钥版本，需要分别以各自持久版本验证同一快照，不能直接比较不同版本的摘要。绑定后也不回写 Intent 指纹。

原意图历史只追加审计与授权事实，旧 operation_id、修订、指纹和快照版本不可更新。参数实质变化经人工/策略重新确认后，在同一动作槽位追加新授权修订及新 operation_id，显式链接被替代修订。分配修订号时锁定同一 Task 协调根、核对前驱并由受控服务递增；重试读取原授权的确切修订，不取最大值。独立动作另分配 action_slot 并从修订 1 起。允许新修订建档不等于允许派发，旧意图若未知则继续冻结，其未执行、成功或补偿依据必须先按既有流程核实。LLM 只能提出新的业务候选，不能分配 operation_id、修改指纹、提交授权或提高 intent_revision。

Gateway 租约与 Task 租约分别持久化且独立验证。租约身份、原子代次及失败边界见 [Gateway Lease 设计](BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md)。本轮不新增实际数据库函数或运行角色。

## 第四轮 · 登记与授权复核

创建或读取 Ledger 的写入入口先按需取源 Outbox 和 Receipt 键保护锁，再锁 Task、Intent、Registry。首次创建或绑定时，在 Registry 行锁内验证 owner_task_id、owner_event_id 与不可变源事件、指纹及退休/过期。使用获取锁后的数据库时钟，只有 retired_at IS NULL 且 expires_at 严格晚于当前时刻才允许绑定。Gateway 预约与最终许可消费按同一规则再次验证。任何零行、身份不符或失效均返回固定分类，禁止新建或派发；既有审计和对账可读取历史证据。Registry 退休同一行串行化，不更改历史 registry_id。

Gateway 的身份只由专用 PostgreSQL LOGIN 和 [worker_gateway_principals](BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md) 推导。Gateway 专用受限入口不采信参数中的实例标识，授权、续租与写回先取得 Principal 的共享锁。部署管理身份只能配置/撤销映射，没有执行外发入口权限。既有 Receipt 的新数据库归属约束以及 Intent 绑定的完整 FK 见 [Migration 15 约束清单](BUSINESS_SIDE_EFFECT_ER_DIAGRAM.md)。

# PHASE 3.3-C.3.2-A 设计评审

本轮交付设计草案，待人工审核。基线为 3.3-C.3.1 已验收源码。读取根、backend、Worker 和 Harness 规范，检查 TaskManager、Task ORM、Outbox、Receipt 服务及模型、Registry 服务/仓储、租户事务、角色预配和 Migration 12–14。不存在 backend/app、backend/migrations 或 backend/tests 的独立 AGENTS.md。

- [总体设计、授权矩阵、安全及归档](../architecture/harness/BUSINESS_SIDE_EFFECT_LEDGER_DESIGN.md)
- [ER 图、字段字典和迁移方案](../architecture/harness/BUSINESS_SIDE_EFFECT_ER_DIAGRAM.md)
- [状态机及角色化转移规则](../architecture/harness/BUSINESS_SIDE_EFFECT_STATE_MACHINE.md)
- [事务时序、锁顺序和故障处置](../architecture/harness/BUSINESS_SIDE_EFFECT_TRANSACTION_DESIGN.md)

## 后续实施测试矩阵

真实数据库测试使用隔离 PostgreSQL、真实 Migration Role 和各租户的受限登录；并发用独立事务、屏障和 PostgreSQL 锁等待证据。仅外部 API 采用可控供应商模拟器记录实际写入次数与证据。以下为计划，不是执行结果。

| 项目 | 测试输入与步骤 | 预期数据库 | 预期外部状态 |
| --- | --- | --- | --- |
| ORM / DDL | 导入 Metadata，核对三表和实际系统目录；插入合法及缺字段记录 | 日期、复合键和唯一性符合字典，非法记录拒绝 | 0 写调用 |
| 合法状态转移 | 在真实库逐条执行状态表中的允许边，提供相应角色与证据 | 状态/时间、版本、代次及审计同事务对齐 | 仅许可消费后允许外发 |
| 非法转移 | 无许可、过期、终态再发、UNKNOWN 直接失败、有效版本错误 | 拒绝并保留原行和审计历史 | 0 新写调用 |
| 幂等关联 | 同租户同 Task 多独立操作，混入其他任务的 Key / Receipt / Event | 合法动作各一行，错误归属被 FK/受限入口拒绝 | 0 写调用 |
| 重复创建 | 2 和 10 请求同 Registry 并发登记，制造事务回滚再重试 | 一条 Ledger，同 id 回读；获胜者回滚时另一事务可成功 | 0 写调用 |
| 同键异参 | 重放已登记键，改变金额或业务字段 | Registry 返回冲突，Ledger 不变 | 0 写调用 |
| 租户隔离 / RLS / FORCE | 使用 A/B 实际登录、伪造 tenant GUC、角色变更、无租户上下文 | 跨租户读空或拒绝，写禁止；NOLOGIN 所有者也受 RLS | 0 写调用 |
| 角色权限 | Runtime、Relay、Receipt、PUBLIC 尝试 DML 与调用受限函数 | ACL 拒绝。登记人无法发许可；对账人不可直接执行外发 | 0 写调用 |
| CAS / 双 Worker | 屏障同时领取、消费同一许可，过期旧实例尝试写回 | 一次状态推进及一个有效代次，旧 fence 写回拒绝 | 最多一个授权发送入口；另测已越过校验的旧进程竞态 |
| 事务回滚 | 在状态写入和追加审计之间注入数据库失败 | 状态与审计均回滚，重读确定持久状态 | 回滚的消费许可无发送 |
| API 超时 | 供应商保存成功但响应超时，后续有权威查询 | UNKNOWN → 对账 → SUCCEEDED，保留同键 | 仅一次业务写 |
| 崩溃故障矩阵 | 分别在 A 后、B 提交后、网络后、C 提交前后终止 Worker/Gateway，恢复进程 | 未消费路径可撤销；已消费结果不明冻结；C 幂等恢复 | 禁止二次发送，除非有完整未执行证据并经新许可 |
| 旧发送者竞态 | A 消费许可暂停，B 接管查单为空，再恢复 A | B 不发新许可；保留不确定状态和追踪 | 不允许 B 以空查询重放 |
| 取消竞态 | Task 取消分别先于或晚于 B 提交 | 前者撤预约，后者记录取消请求并对账 | 前者无外部写，后者可能已成功，需独立取消动作 |
| Migration 升级 | 使用已修订版本 14、已有 Task/Receipt/Outbox/Registry 的库升级 | 旧数据不变，新约束生效；核对角色与历史索引成本 | 无调用 |
| Migration 降级保护 | 插入真实 Ledger 后降级，检查全套对象；另用空库往返 | 非空失败、版本和记录完好；空表可降级及升级 | 无调用 |

## 待决策与验收边界

1. 各供应商的幂等窗口、查单权威语义、可靠旧发送隔离手段和证据形式需单独验收。无法证明时只允许冻结及人工处置。
2. 明确审计和订单引用的保留期限、证据存储边界、实例观测采集方式。归档不能提前破坏去重约束。
3. 实施前在真实 PostgreSQL 审核父表列授权、FK 锁等待、历史表索引创建与降级回滚。测试矩阵和权限策略尚未运行。
4. Task 完成条件、Receipt 证据生产者以及人审入口由后续阶段装配。当前不会启用正式队列。

首轮交付四份设计文档、评审报告和根目录评审 ZIP。Git 工作树原有 AGENTS.md 修改及早期阶段产物独立保留。包内附可信基线代码、Migration/权限 SQL、Git 状态和变更补丁。本阶段等待人工评审，未提交或推送 Git。

## 第二轮修订与验收增量

- 持久动作身份选择方案 A，以 Harness 权威意图表保存 operation_id。复位测试须在意图提交、Registry 提交及 Ledger 绑定三个边界分别终止 Worker，然后从同一动作槽位恢复。预期同一 operation_id、同一 Registry 和最多一条 Ledger，外部无重复写。另验两个动作槽位同 Task 时保持独立键。
- 按 Provider 能力分类 A/B/C。模拟缓存拒绝、窗口过期、重放回调及迟到证据。预期已确认未执行且合约允许时才创建新外部身份，内部键不变；未知时冻结且外部写入仍只有原尝试。
- 新增全局锁审计与事务矩阵。使用真实 PostgreSQL 屏障覆盖 Registry 退休与 Ledger 创建、Gateway 授权与 Task 取消、Receipt 完成与 Task CAS、批处理中不同租户及多 Ledger 的顺序、父表 FK 键保护与终态归档。预期事务无反向锁或重复许可，只有满足条件的提交能够触发网络写。
- 新增拒绝绕过受限函数、伪造证据、重复 observation_id 与 Attempt 许可关闭测试；在写状态、代次和事件之间断开会话，预期所有变更回滚或同一次提交，未知请求不再发。

[供应商适配器契约](../architecture/harness/BUSINESS_SIDE_EFFECT_PROVIDER_CONTRACT.md) · [统一锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)

本轮为四份原设计稿和原评审报告的修订，新增两份设计文档。上述测试未执行，角色/函数/schema 均为设计；旧 Migration 12–14 和工程实现保持原样。

## 第三轮修订与待验收案例

- **P1-1** 明确 Intent 四列完整 UNIQUE 作为 Ledger 同列复合 FK 的目标，两列部分唯一索引只保护非空 Registry 绑定。准确的父表目标与新增约束见 [Migration 15 约束草案](../architecture/harness/BUSINESS_SIDE_EFFECT_ER_DIAGRAM.md)。实施时验证全新与有历史数据升级、错误三元组/四元组、未绑定 NULL，以及不同 Intent 重用 Registry 的拒绝。
- **P1-2** 追加不可变请求指纹、算法与密钥版本、快照版本和意图修订。预期 Worker 在各提交点崩溃后以原授权修订和原指纹恢复；测试替换可变引用、指纹不同、密钥轮换或缺失及 LLM 伪造修订。参数实质变更须新授权并保留旧记录。旧意图未知时不得改用新操作身份继续发送。
- **P1-3** 增加独立的每 Ledger Gateway Lease 方案。预期两个 Gateway 抢占只推进一次 fence，旧实例不得消费、续租或直接写回。测试已消费后租约到期及旧进程迟到，预期只对账，未确认外部结果留在 UNKNOWN。配合真实 PostgreSQL 屏障验证新增锁级及隐式 FK。详见 [Gateway Lease 设计](../architecture/harness/BUSINESS_SIDE_EFFECT_GATEWAY_LEASE_DESIGN.md) 和 [全局锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。

本轮对外键可引用性作静态设计核查，并未执行 PostgreSQL DDL 或测试。Migration 15 仅为草案，旧 Migration 12–14 保持原样。待人工技术验收。

## 第四轮 · 最终设计验收增量

本轮敲定 Receipt/Outbox 的数据库归属、Intent/Registry 完整 FK 与每实例每租户 PostgreSQL LOGIN 映射。Migration 12–14 保持原样，Migration 15 具名约束为草案。历史 Receipt 与 Outbox 是否存在实际不一致尚未查询数据库。实施需先执行具备完整迁移可见性的检查，任何异常均整体回滚并保持版本 14。

| 新增设计测试 | 输入与执行步骤 | 预期数据库结果 | 权限结果 |
| --- | --- | --- | --- |
| Receipt 与 Outbox Task 不一致 | 在隔离库旧版插入同租户不同 Task 的 Receipt，执行 Migration 15；另在新版试写同样引用 | 历史预检阻止升级并保留原行；新版 FK 拒绝，正确引用可写 | 在线直写仍拒绝；测试夹具管理员不改变 FK 结果 |
| Ledger 引用其他 Task 的 Receipt | 用正确 Tenant/Task 和错误 Receipt ID 分别调用登记入口与隔离约束夹具 | 受限函数拒绝，直接绕过仍触发四列 FK；无新 Ledger | 登记服务不能越 Task |
| Intent 绑定其他 Task 的 Registry | 保持 tenant 相同，改 registry_id 指向另一 Task | 三列 FK 或入口拒绝；原绑定不变 | 登记服务仍限 Task |
| 同 Registry 绑定两个 Intent | 两事务屏障，以两个槽位引用同一个活跃 Registry | 仅一条绑定成功，部分唯一索引拒绝另一条，无第二条 Ledger | 两个有权调用也不能绕过唯一约束 |
| 退休 Registry 创建 Ledger | 先提交退休，再调用创建；并发时交换提交顺序 | 退休先行则拒绝创建，创建先行则保留既有 Ledger，退休后禁止新许可 | 无权解除退休或改绑；按数据库时钟测试过期 |
| Gateway 伪造 gateway_id | A 使用自己的专用 LOGIN 携带 B 的 UUID 或 B 的 Permit | 不能改变主体绑定、Lease 或 Attempt | 输入不赋权，真实 session_user 派生 A |
| 凭据撤销后旧连接 | 保持已认证 A 连接，管理员撤销并提交；在终止前从旧连接调用入口 | Principal 已撤销，旧调用不推进租约或结果 | 即使旧连接尚存，也因映射被拒绝；管理身份没有派发权限 |
| 连接池跨实例复用 | 将 A 物理会话错误路由给 B，分别验证借用及事务校验 | B 不取得任何 A 的 Lease 或操作状态，异常连接销毁 | session_user 不匹配导致拒绝 |
| Gateway 多租户越权 | A 的连接设置 B 的 tenant GUC，传 B 的 Ledger | 无查询和写入，映射不跨租户 | 专用登录只授权单租户 |
| FORCE RLS | NOLOGIN 函数所有者执行受限路径验证 RLS，运行登录及 PUBLIC 尝试直读写 | 仅匹配真实会话和租户的行可见，运行方无 DML | 所有者策略不等于 BYPASSRLS |
| SECURITY DEFINER 身份混淆 | 两登录调用相同所有者函数，或尝试 SET ROLE / SET SESSION AUTHORIZATION | current_user 相同但主体结果依 session_user 隔离，无跨主体写入 | 身份替换拒绝，角色切换不改变认证主体 |

另在真实 PostgreSQL 使用屏障验证 Principal 撤销与许可消费、非空历史预检与并发写冻结，以及 Registry 新复合 FK 引入后的等待路径。测试未执行。本轮设计申请最终人工技术验收，未进入实现阶段。

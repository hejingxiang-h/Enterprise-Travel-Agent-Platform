# PHASE 3.3-C.3.2-B.2.2.2 写入风险清单

[第二轮契约](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md)定义拟议控制。只读接口及 Migration 18 延续已验收结论。以下写入控制均待人工设计审批，真实数据库验证待后续授权。

| 风险 | 设计处置 | 后续验收 |
| --- | --- | --- |
| P1-1 同名轮换使旧连接伪装新凭据 | 每 epoch 独立 LOGIN 和不可变 Principal 行，撤销与共享锁竞争后销毁独立池 | 新旧 LOGIN 并发事务、原连接跨轮换、撤销先后、过期、伪造 GUC 与代理混池 |
| P1-2 预约或关闭缺审计，状态未变时漏递增 | Ledger CAS、Attempt、Event、关闭证据原子写入，sequence 对齐版本 | 注入审计/证据失败，确认回滚无孤立数据；两 Gateway 同时预约及同状态事件 |
| P1-3 重复关闭覆盖旧证明 | 每许可一条不可变关闭证据，核验源身份，严格重放比对 | 同证据重放、异证据覆盖拒绝、跨 Task 源、无效签名、重复 observation_id |
| 提交确认丢失后重复预约 | 原持久 Permit 读回和原命令验证，提交未知期间冻结 | 模拟提交前后断连，审批预约命令的持久载体、唯一键及恢复接口 |
| 接管或撤销后在途外发 | 旧 Fence 拒绝写回，迟到观测交独立对账 | 旧会话延迟和旧进程发送注入，确认冻结且无盲目重派 |
| 新增 FK 在事务末尾取反向锁 | 源父键预锁，证据只能追加在 Event 之后 | 双连接验证父键、取消、撤销、接管、审计失败及多 Ledger 排序 |
| 只读许可被误用作发送授权 | 快照与权威 Gateway Lease 分离，保持受限角色 | 过期、撤销、接管后的快照不能触发外发；审查实际 LOGIN 分配和池回收 |
| Relay 测试共享领取集合 | 规划临时数据库和独立 Broker 验收 | 随机执行次序、并发隔离及资源清理；本轮保留原实现 |

证据存储的具名约束、来源分类与获准恢复主体权限须独立评审。无数据库变更或写入权限授予进入本轮。

## V3 阻断项与验收

[第三轮契约](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3.md)给出以下拟议控制。原清单保留作为 V2 评审记录。

| 阻断项 | V3 收敛方案 | 审批后必须验证 |
| --- | --- | --- |
| P1-A Permit 命令 | worker_permit_commands 在独立签发事务持久化原 Permit 和不可变版本，预约原子写 APPLIED | 并发签发与恢复、提交响应丢失、回滚重试、旧版本与取消并发、归档后去重 |
| P1-B 关闭证据 | 验证事实与不可变关闭凭据分表；复合键固化 Task、Permit、代次及 Event | 跨租户与跨代 FK、源事件权限、验证链、重复和冲突关闭、证据插入故障、保留与合规清理 |
| P1-C Recovery | 独立 LOGIN、按 Task 授权及专属关闭/对账入口 | 撤销 Gateway 后受限收尾、Recovery Grant 撤销、旧 Fence 证据路径、权限与出站拒绝 |
| Credential Epoch 切换 | 有界锁与事务超时、失败停止启用、确认撤销后按权威条件递增 Fence | 阻塞撤销与接管竞态、连接终止、部分失败、旧连接拒绝、已消费仍冻结 |
| Event 组合与全局锁 | 合法组合门控、Version 与 Sequence 原子对齐，新 FK 父键按序保护 | 双会话锁检测、约束和状态非法组合、迟到证据、事务故障注入 |

七年保留基线、超时预算及对象级 DDL 属于待批准设计。只读验收结论保持，写入尚待人工审批和独立工程验证。

## V3 FINAL 实施前复核

[最终补充审计](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md)固定下列契约。写入仍未获准。

| 项目 | 对应控制 | 获批后验收条件 |
| --- | --- | --- |
| P1-01 Evidence Fact | 独立真实登录、租户与 Task 授权、签名信任目录、只追加存储 | 伪造 verifier_id、跨租户、密钥退役与泄露撤销、失败转人工、UPDATE/DELETE 拒绝 |
| P1-02 Recovery Grant | 版本化授权及同主体锁仲裁，限制收尾与对账 | 并发撤销与收尾、历史 Gateway 已撤销、越权签发及外发拒绝 |
| P1-03 历史迁移 | 冻结写入口、真实全量预检、回填 Task、历史 FK 空值兼容 | 非空历史升级、异常中止、回滚及旧只读契约、非空降级拒绝 |
| P1-04 Actor 与序号 | 数据库派生 Actor/事件类型、原子 CAS 与序号 | 伪造 Actor 和非法组合拒绝、重复调用、审计故障回滚和旧 Fence 写回拒绝 |

密钥注册、Evidence Grant 和完整 DDL 需要单独工程审批。预检 SQL 本轮只作为评审材料。

## V3 FINAL 工程边界验收补充

| 项目 | 审批后验证 |
| --- | --- |
| FINAL-01 Grant 续发 | 双会话分别以撤销和续发先行，核验锁顺序、过期判定、旧版本不可恢复、更新与插入共同回滚，并确认无两个 ACTIVE |
| FINAL-02 历史预检 | 对照各类活跃身份、双 Fence、失效租约、终态 Task 和缺失关系；确认合法 CLOSED 历史仍通过，且异常不会触发迁移修复 |
| FINAL-03 Fact 恢复 | 注入 Fact 提交后、Event 提交前后和任务确认前的崩溃，核对唯一回执与 Version；过期待办可恢复，冲突事实隔离，未知结果继续冻结 |

## FINAL-04 / FINAL-05 验收及恢复检查

| 项目 | 审批后必须验证 |
| --- | --- |
| FINAL-04 Verifier Grant | 双连接复验撤销/登记、过期续发回滚、旧代来源拒绝、Provider 账号不匹配、撤销前已提交的事实仍可经独立授权读回 |
| FINAL-05 人工审批 | 自批与同人审批执行拒绝、摘要或版本变化拒绝、撤销和执行竞态、重复消费、审批无法绕过权威证据 |
| FINAL-03 待办恢复 | 领取代次失效、旧 Worker 回写、提交结果未知、预算用尽、告警及人工接管，核对既有 Fact 和 Event 未改写 |
| FINAL-02 Lease 唯一性 | 复核权威复合主键及 SQL 投影，证明历史租约不参与 JOIN，包含 CLOSED 旧身份和活跃错误关联双向样例 |

自动重试预算、告警阈值及新证据、审批对象和权限仍待实施审批。本轮未执行数据库检查 SQL。

## 最终锁序与数据库基线核验

以 [全局锁顺序审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 的 V3 FINAL 章节为唯一新增路径锁序。

| 核验项 | 静态结论及实施门槛 |
| --- | --- |
| Verifier / Recovery Grant | Verifier Grant 统一置于 Attempt 后以满足 FK；Recovery Grant 保持 Task 后。后续双会话覆盖授权续发、撤销与 Fact 登记、Recovery 收尾竞争 |
| Fact / Approval / Todo / Receipt | 以 Fact → Approval → Todo → Event → Close Evidence → Processing Receipt 为末段次序，独立 Todo 领取不回锁业务父级。实现后验证隐式 FK、锁权限和重复消费 |
| 数据库父键 | 已有 Task PK、Ledger 同 Task UNIQUE、Attempt 同 Ledger Generation PK；需要新增的完整 Permit、Event 代次、Verifier 主体和 Trust 目录约束必须先经前向 DDL 评审 |
| 证据范围 | 已有 RLS 与 Migration 18 查询边界来自静态源码。未验证运行库权限目录、SQL 预检结果或真实锁竞态 |

## 交付证据最终复核

- 主体固定排序为 Gateway → Recovery → Evidence Verifier → 其他（固定枚举），同类型按完整主键排序。含历史 Gateway 的 Recovery 关闭及 UNKNOWN_HANDOFF 先锁 Gateway K/S，再锁 Recovery S。缺主体时回滚，不允许反向补锁。完整业务矩阵见[全局锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)，后续以双会话覆盖续发、撤销、收尾、Verifier 写入、审批、Todo 与结果写回。
- Migration 16 降级直接丢弃 worker_intent_task_grants 及授权数据，后续须独立验证备份恢复与授权重建路径；17、18 降级移除对应入口与权限，15 对非空底座拒绝降级。这些是源码结论。
- 现有 ORM/Migration 已做静态核验，V3 FINAL 新对象和新权限尚未实施。运行库 RLS/有效权限及并发、死锁测试未在本轮执行，静态审计不能替代这些验证。

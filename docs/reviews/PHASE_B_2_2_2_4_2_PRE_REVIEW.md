# B.2.2.2-4.2-PRE 设计审计

交付 [可信执行授权](../architecture/harness/TRUSTED_EXECUTION_AUTHORIZATION_DESIGN.md)、[请求规范化](../architecture/harness/PROVIDER_REQUEST_CANONICALIZATION_DESIGN.md)、[审批及免审批决策](../architecture/harness/AUTHORIZATION_DECISION_DESIGN.md)。三份设计分别定义身份、ORM 与权限矩阵、不可变请求重推导、策略与人审生命周期。全部为拟议。

## 实际能力与契约映射

| 审计锚点 | 当前能力及差距 |
| --- | --- |
| Migration 14、16；Intent/Registry ORM、Repository 与 RequestFingerprinter | 已有 HMAC-SHA-256 指纹、算法及 Key 版本、业务及契约范围、Task/Event 绑定。Intent 的快照引用和 authorization_ref 尚未形成独立可信证明 |
| Migration 15、17、18；Ledger/Attempt ORM 与 Attempt 读仓储 | Ledger、Gateway Principal、权威 Lease、Attempt、审计与三个只读入口成立；已有账号和连接器引用，但缺实际编译产物及执行授权来源 |
| Migration 19、20 | Recovery 与 Verifier 主体和授权底座、Provider Trust Directory；Evidence 观察信任与执行签名信任用途不同，不复用签发角色 |
| Migration 21、22；Permit 和 Gateway Reservation 仓储 | Command 保留预约摘要，RESERVED 绑定原 Permit/Fence，provider_request_id 只关联；已应用预约读回无新发送权 |
| V3 原契约、V2 审计、V3 FINAL | 保留一次性消费、同代 CAS/Event、人工主体分离、锁序和未知结果冻结；新增证明、版本化产物与免审事实只是补充提案 |
| 4.1 验收与 4.2 前置审计 | 真实运行时结果仅支撑预约及锁行为。PUBLISHED 行形状检查不保证已发布不可逆；依赖其状态时需先取 SHARE 并重读 |

见 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md)、[V3](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3.md)、[V2](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md)、[锁审计](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)、[4.1](PHASE_B_2_2_2_4_1_ATTEMPT_RESERVATION_REVIEW.md)、[4.2](PHASE_B_2_2_2_4_2_PERMIT_CONSUMPTION_REVIEW.md)。

## 拟议故障矩阵

| 场景 | 预期拒绝或处置 | 约束与未来测试 |
| --- | --- | --- |
| 1 用户修改原参数 | 原快照 HMAC 不匹配停；新修订重新决策 | 快照唯一版本；重新序列化金额、原业务键与跨快照 FK 负向 |
| 2 Gateway 改写输出版 | 独立发送适配器重算后拒绝 | 认证出口和签名信封；改 path/body/业务头测试，无外发 |
| 3 Connector 升级 | 不替换旧版本；退役则旧证明拒绝 | 固定 build digest、目录锁；并发切换与消费双方顺序 |
| 4 供方账号替换 | 同租户也拒绝 | 账号复合 FK、账号/连接器等值；替换映射和恶意发送测试 |
| 5 审批已撤销 | 先撤销则拒绝；先消费保留审计并进入既有边界 | 同 Approval 锚行；双连接与阻塞证据 |
| 6 审批过期 | 锁后达到截止即拒绝 | 数据库时钟；行锁等待跨截止 |
| 7 免审政策撤销 | 当前指针失效则拒绝 | 02 政策指针锁；双连接撤销先提交 |
| 8 政策版本变化 | 需重新决策，禁止自动升级证明 | 完整版本键及当前指针；旧版随新版发布测试 |
| 9 重复 Proof | 返回历史用途状态；无第二次授权 | 使用回执 PK 和 Permit/代次 UNIQUE；DB 并发 |
| 10 不同 Gateway 消费同 Permit | 真实 LOGIN、原 Gateway 与双 Fence 不符拒绝 | 同租户 Attempt/Command FK、01 主体；两真实 LOGIN |
| 11 HMAC 正确但请求不同 | Artifact digest 或实际字节不符拒绝 | 绑定摘要和发布构件；静态变体与可信签名集成 |
| 12 编译后 Task 取消 | 06 Task 锁内复核，取消优先则拒绝 | 原 Task 绑定与取消状态；两方向并发 |
| 13 编译后 Gateway Fence 变化 | 拒绝旧代或旧 Fence，不补签/重派 | 12 Lease S、13 Attempt、同键版本；接管与消费真实阻塞 |
| 14 授权提交未知 | 立即冻结，原 Permit 查回执；历史结果无发送能力 | Permit/代次唯一回执；故障代理丢 COMMIT 响应，验证无重发 |
| 附加 | 跨 Tenant/Task、历史 Permit、缺签名、过期／失陷 Key、错误审批人均拒绝 | 独立 LOGIN/FORCE RLS、完整复合键、真实 KMS 签名、权限矩阵及事务回滚用例 |

## 最小前向计划与人工确认

预案为先审批新增锁子序及账号映射，再以独立前向迁移建立最小可信三层（快照/产物、决定、证明/回执），逐表加完整唯一与同租户 FK、FORCE RLS 和最小 EXECUTE。先仅验证写入、历史保留和权限；旧的不完整记录保持不可消费，不自动回填授权。消费、Event 与发送边界之后独立审批。本轮没有迁移、状态更新、真实签名、真实审批或运行态权限变更。

待人工决定：01 主体类型排序及新增子序、生产身份和审批责任主体、免审批首版范围与确切阈值、每家供方连接器固定输入/账号身份、签名域及 Key 管理、职责分离的授权出口、留存与失陷策略、证据回执和网络故障恢复方式。实施准入要求上述决策获批，先有真实受控生产者和供方端请求字节绑定，静态向量通过，再通过租户、锁竞争、真签名、真审批/免审、回滚、撤销和未知提交集成测试。RESERVE-01 仍为工程阻断。

## 静态验收记录

本轮实际验证四份 Markdown 的 11 个相对链接、Draft 2020-12 Schema、三个唯一 fixture ID 和规范化摘要向量、两个 Schema 负例，以及 git diff --check。与 4.2 评审包比对，22 个历史 Migration 文件逐字节一致。测试矩阵的 14 种行为是待实施验收用例，真实签名、审批、数据库权限和网络故障未运行。评审包内 changed-files.txt 仅列本轮修改，Git Status 保留完整现状。

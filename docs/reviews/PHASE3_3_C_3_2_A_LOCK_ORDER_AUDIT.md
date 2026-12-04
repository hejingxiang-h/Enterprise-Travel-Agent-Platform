# PHASE 3.3-C.3.2-A 全局锁顺序审计

## 规范与兼容例外

新业务事务统一按 **Gateway Principal（适用时） → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Gateway Lease → Ledger Attempt → Ledger Event** 取锁，可跳过无关级别。题设候选序漏掉已存在的 Relay 发布预约及新增 Operation Intent，需插入上述位置。任何业务锁前先建立可信租户上下文。既有命令 advisory lock 仅限 TaskManager 入口，并先于该入口持有的任何业务锁。业务元数据父表的 FK 核验视为外层只读引用，禁止并发硬删除或改父键。锁不跨外部连接。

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

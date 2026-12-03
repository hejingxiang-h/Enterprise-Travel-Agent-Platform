# PHASE 3.3-B 前置审计 · 3.3-A 数据库锁顺序

## 整改增量

人工重排先按全局事件 ID 与操作员租户绑定定位，再锁定 Outbox 行。锁内查询审批、现有幂等记录、可信回执证据与 Task 状态。成功时追加审计并更新同一 Outbox 行，保留 Task 状态和历史预约。证据写入方须先锁同一 Outbox 行。发布侧在领取、预约和跨调用边界前复核人工重排事件的回执证据。未知或过期证据默认拒绝。所有事务仅涉及 PostgreSQL，释放行锁后才允许进行网络调用。生产回执写入方及其最终竞态验收仍由 3.3-C 提供。

审计对象为 `cc9f8d5` 的应用代码与 20261203_02、20261203_03 迁移。以下为源码和 SQL 静态结论。运行时锁等待及故障矩阵另用独立 PostgreSQL 验证。

| 入口与调用关系 | 事务内锁顺序 |
| --- | --- |
| API 注入 TaskManager → tenant_transaction | Session 依赖提供独立连接工作单元。服务的 begin 与事务级 set_config 先于租户查询，提交或回滚释放锁，不负责锁业务行 |
| TaskManager._authorize → User/Tenant SELECT | 普通 MVCC 读，无显式行锁 |
| prepare_command → TaskRepository.lock_command → receipt | 取得租户、操作者、命令键的事务级 advisory lock，再普通读 agent_task_events。命中重放时提前返回，不写 Task 或 Outbox |
| TaskManager.create → Agent/Session 检查 → Task INSERT flush → append_event → add_task_created | 命令 advisory → 新 Task INSERT 与引用检查 → 新事件 INSERT（含命令回执）与 FK 检查 → 新 Outbox INSERT 与 FK 检查 → 同事务提交。Outbox 意图通过新 UUID 和新 Task 派生事件键创建 |
| TaskManager.execute → prepare_command → _task → decide → TaskRepository.apply → append_event | 命令 advisory → 普通读 Task → 带版本条件的非键列 UPDATE → 追加事件。成功、CAS 冲突和重放均无 Outbox 更新 |
| TaskManager.get/list_tasks/history → _authorize → _task / page / events | 普通 SELECT。TaskRepository.get/page/events 不使用 FOR UPDATE |
| TaskRepository.apply | 单条 UPDATE RETURNING，状态、版本、更新时间和取消标记均为非引用键列。未命中不追加事件 |
| Event Manager append_event | INSERT 并 flush，事件序号以任务版本分配；复合 FK 检查引用 Task、User，唯一键检查命令和序号 |
| OutboxRepository.add_task_created | 直接 INSERT，复合 FK 校验同租户 Task。无已存在 Outbox 行的主动锁定、查询或更新 |
| ORM Models / migrations | AgentTask 与 AgentTaskEvent 按租户复合引用。Outbox 与 Task 采用复合 FK，另引用 Tenant。FK 检查可能获取被引用行的 KEY SHARE，INSERT 还涉及表级锁和唯一索引竞争 |
| Worker 数据库探针 / session 与租户封装 | 会话、事务与连接回收独立。探针不访问 Harness Task/Outbox 行，测试夹具直接更新状态不属于生产路径 |

## 反向依赖与死锁边界

`create` 确实有 Task → Outbox 的写入顺序，但它只创建全新事件。新 Task 和新 Outbox 在同一事务提交前对 Relay 的正常 MVCC 扫描不可见，因此不会与 Relay 对**同一已提交事件**取得的 Outbox 锁构成反向边。全局唯一 ID 即使冲突也应拒绝事务，不得改成 upsert 复用既有事件。现有 `execute` 持 Task 更新锁期间不存在 Outbox 写入，Relay 等待该 Task 的路径没有返回 Outbox 的边。没有发现上述生产路径中的稳定锁环；唯一键异常、管理员 DDL 和超范围维护不在这个结论内。

在已存 Task 的修改路径上引入 Outbox 重排、已有意图 upsert、删除或类似外键级联，将可能导致 API 等 Outbox、消费端等 Task 的死锁。消费事务不得在持 Outbox 锁时进入会获取命令 advisory lock 的 TaskManager 入口。若未来存在多个事件指向同一 Task，消费事务只能取自己的事件锁，且取得 Task 锁后不得请求第二个事件锁。

## 最小调整与回归

3.3-A 不需要改写。保留 Task、事件、命令回执和首发 Outbox 的同事务插入，保留命令重放和现有 API。3.3-B 只对已提交事件执行 Outbox → 回执 → 预约 → Task CAS，并且不持数据库锁调用 Redis。3.3-C 推进任务应走不取命令 advisory lock 的受控 CAS 接口。

回归使用独立事务覆盖首发提交前不可领取、提交后可领取、原有任一步失败全部回滚、重放无第二条意图，以及持 Task 锁的旧命令与持 Outbox 锁的新事务并行等待后正确结束。真正消费端接口由 3.3-C 验收。

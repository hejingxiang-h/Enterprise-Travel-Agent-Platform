# C.2 数据库锁顺序审计

| 路径 | 锁顺序 |
| --- | --- |
| TaskManager.create → OutboxRepository.add_task_created | 写入新 Task 后插入同一事务内的新 Outbox，其他事务无法先锁住该未提交事件 |
| TaskManager.execute → 命令及任务仓储 | 任务 CAS 与审计写入，不更新既有 Outbox |
| Relay claim、预约、确认和人工重排 | 锁既有 Outbox，再更新 Publish Attempt。Receipt 与补偿接入仍留后续阶段 |
| WorkerLocator.resolve | 独立只读事务，结束后建立 Receipt 事务 |
| Receipt 登记及推进 | 先锁既有 Outbox，再插入或更新 Receipt。发布证据读取使用普通 SELECT。无 Task CAS |

已有 Task 路径未发现对既有 Outbox 的反向锁依赖。回执只引用 Outbox，不增加对 Task 的外键锁，任务归属由已验收的 Outbox 约束及锁内校验保证。当前事务不包含 Redis 调用。后续补偿和任务推进必须遵守 Outbox → Receipt → Publish Attempt → Task。

## 实施后复查

`ReceiptService.receive/transition` 先完成只读定位事务，再开启回执事务。`ReceiptRepository.apply` 调用 `relay_api.apply_receipt`，统一通过 Outbox 行锁保护资格核对和回执 CAS。外键引用同一 Outbox 行。证据检索、发布证明查询和 `ReceiptRepository.get` 只读取，因此无反向行锁。完成证据验证端口在租户事务和行锁之前调用。登记、变更和查询结束均由服务提交或回滚，再清理 ContextVar 与事务级租户设置。

当前没有 Receipt → Outbox 的写入路径。批量或跨事件事务仍需在引入时重新审查，避免同一事务以不同顺序锁多个事件。隔离测试持有 Outbox 行锁，在屏障释放多个 Worker 后以 `pg_stat_activity` 和 `pg_blocking_pids` 观察等待，再释放锁并校验唯一登记和 CAS 结果。

## 完成证据外键复查

迁移 13 保留业务写入的 Outbox → Receipt 顺序。完成更新后，PostgreSQL 外键检查会在匹配的证据行上取得键保护锁，保障并发删除与引用完整性。受限 Worker 函数无证据写入或删除权限。后续证据清理须遵守既有顺序，避免在持有证据行锁期间再获取对应 Outbox 或 Receipt 锁。证据仍被引用时，数据库拒绝删除。DDL 校验涉及历史表，部署窗口应考虑迁移锁等待。

# C.2 实施设计与 DDL 草案

每个全局 event_id 只对应一张回执，主键为 tenant_id 和回执 UUID，另设 UNIQUE(event_id) 和 Outbox 复合外键。事件中的 Task 绑定在锁内校验。保留最终回执及阶段时间，数据库不会自动清除记录。

评估了直授 DML 和受限函数两种方案。选择独立登录通过 worker_receipt_writer 组执行固定函数，数据库以管理员维护的登录租户映射约束租户。沿用 relay_function_owner 的 Outbox 行锁能力。普通 Runtime、Locator 登录与 PUBLIC 无回执写权限。回执表使用 FORCE RLS 和事务级租户策略。完成需要可信证据类型及标识，未来 Runtime 负责出具证据。

DDL 草案包含 worker_receipts、worker_receipt_tenants、回执状态与时间 CHECK，以及受限的读写函数。事务归应用服务管理。数据库状态条件更新与应用状态机共同拒绝非法转换。

```sql
-- 草案，完整列及策略以迁移 20261203_12 为准
CREATE TABLE public.worker_receipts (
  tenant_id uuid NOT NULL, id uuid NOT NULL, event_id uuid NOT NULL,
  task_id uuid NOT NULL, status text NOT NULL, received_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id), UNIQUE (event_id),
  FOREIGN KEY (tenant_id, event_id) REFERENCES public.outbox_events(tenant_id, id)
);
ALTER TABLE public.worker_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.worker_receipts FORCE ROW LEVEL SECURITY;
```

## 实现契约

| 对象 | 约束与权限 |
| --- | --- |
| `worker_receipts` | 主键 `(tenant_id,id)`，全局唯一 `event_id`，复合外键 `(tenant_id,event_id)` 指向 Outbox。按 `(tenant_id,task_id,received_at)` 建索引。 |
| `worker_receipt_tenants` | 运维预置每个专用登录的授权租户。只有管理员配置，函数所有者只读。租户以数据库 `session_user` 绑定及事务级上下文共同确认。 |
| `worker_receipt_evidence` | 主键 `(tenant_id,event_id,evidence_id)`，复合外键绑定 Outbox。启用 FORCE RLS，函数所有者按租户只读。当前只有隔离测试夹具登记完成证据。 |
| `relay_api.apply_receipt` | 受限登记与 CAS。锁 Outbox，核对 task_id、aggregate_id 和派发证据，然后插入或更新回执。 |
| `relay_api.read_receipt` | 根据可信租户及事件或回执 ID 查询，使用同一授权校验。 |
| `relay_api.require_receipt_tenant` | 内部授权校验，依赖数据库原始登录名及事务租户，两者必须一致。 |

完整 DDL 与回滚顺序见[迁移 20261203_12](../../../backend/migrations/versions/20261203_12_worker_receipts.py)。全局唯一事件索引已经覆盖登记和事件查询，无需额外租户事件唯一索引。回执表保留各状态时间与最终状态。当前无独立历史流水、保留清理任务或人工重开接口。降级会移除回执、绑定和证据，因此有回执的数据需要先归档。

`worker_receipt_writer` 是 NOLOGIN 组，仅获得两个受限函数的 EXECUTE。部署管理员为每个租户配置独立无特权登录和绑定，先运行[角色初始化 SQL](../../../deploy/compose/provision-relay-roles.sql)，再升级数据库。函数使用固定 search_path，并撤销 PUBLIC EXECUTE。既有 Locator 继续只读。严禁向专用登录额外授予表权限或所有者角色。当前仅在隔离测试库中配置这类登录。

`ReceiptService.receive` 通过 C.1 验证投递，再建立自动清理的事务和 ContextVar。重复登记返回已有回执，分别报告四种 ALREADY 状态。无效事件与可重试数据库故障分开报告。权限错误及契约错误抛出结构化异常。Repository 不提交外层事务。查询支持按事件或回执 ID 获取快照。

允许 RECEIVED → PROCESSING、RECEIVED → TERMINAL_REJECTED、PROCESSING → COMPLETED 和 PROCESSING → TERMINAL_REJECTED。进入 PROCESSING 的 Worker 标识用于校验后续转换。数据库使用旧状态条件更新，处理方需提供预期状态。拒绝原因使用有限枚举。完成操作需要应用内可信校验端口及数据库中同租户、同事件的证据。证据生产者仍待后续 Runtime 集成。当前仅在隔离环境测试完成转换。

租约恢复、业务幂等、任务状态推进和补偿仍属于后续范围。正式 Worker 队列保持关闭。指标只用固定名称，日志关联安全标识。

## 最终技术验收补充

迁移 [20261203_13](../../../backend/migrations/versions/20261203_13_receipt_completion_evidence.py) 为回执建立 `(tenant_id, event_id, evidence_id)` → `worker_receipt_evidence(tenant_id, event_id, evidence_id)` 外键。非完成状态继续通过 `MATCH SIMPLE` 接受空 evidence_id。完成状态的原有 CHECK 要求非空，外键校验对应证据确实存在，并以 `ON DELETE RESTRICT` 拒绝删除已被引用的证据。迁移验证历史行，发现缺失证据时中止，由管理员对账核实。降级只移除此约束。既有 Migration 12、受限函数和角色授权保持原样。

`worker_id` 是可信 Runtime 装配时绑定的执行实例标识。数据库角色负责租户内受限函数访问，函数对 PROCESSING 之后的转换匹配原实例标识，正常应用请求无法提供替代 worker_id。UUID 本身没有身份认证能力。持有租户回执数据库凭据的调用方能在该租户直接调用函数并提交已知的实例 UUID。因此凭据及装配代码都属于可信 Runtime 边界。当前没有为每个实例配置数据库账号，也没有在数据库层认证或签名 p_worker。跨租户范围仍由 session_user 绑定、事务上下文和 RLS 约束。

`ReceiptService.render_metrics()` 当前只提供进程内单实例计数及耗时文本，未接入端到端采集。C.1 隔离探针已经使用 `EntryMetrics.flush()` 原子写入实例指标文件。C.3 装配长期运行的 ReceiptService 后，可扩展现有快照写入器，将两个渲染结果合并到同一实例文件并复用现有采集链路。每个实例仅写自己的快照，无需新增 Prometheus 实例。event_id 与 tenant_id 不作指标标签。

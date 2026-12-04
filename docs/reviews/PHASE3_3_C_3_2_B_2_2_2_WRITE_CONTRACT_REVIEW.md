# PHASE 3.3-C.3.2-B.2.2.2 Attempt 写入契约评审

本稿供独立人工审批。当前批准的 Migration 18 仅开放 Attempt 查询。本文列出的写事务、角色与事件契约属于拟议实施范围。

## reserve_attempt

1. 用 SECURITY DEFINER 内的 `session_user` 定位唯一 Gateway Principal，核验可信租户事务、主体租户、ACTIVE、凭据版本、到期和撤销。锁定同一主体行并重新检查。请求中的 gateway_id 仅能用于等值断言。凭据撤销与读锁竞争按数据库提交顺序生效，旧连接也须重新检查。
2. 按全局顺序核验来源、Receipt 消费资格、Task 状态、取消状态、当前 Task Fence 与租约，再核验 Intent、指纹/版本、Registry 绑定及有效期。已确认的稳定业务身份不得由调用参数重建或替换。
3. 对已授权的 Ledger 行取非键更新锁。检查 PENDING、预期 version、当前代次、请求身份以及是否已有活跃许可。随后锁定同一 Ledger 的 Gateway Lease。用数据库时钟确认租约仍有效、未释放，确认其 gateway_id 与已经锁定的 Principal 一致，Gateway Fence 匹配当前持久值。检查 Task Fence 与此前锁内验证的值一致。许可截止时间不得超出相关租约与凭据的有效期。
4. 持锁从 Ledger 的 current_generation 分配下一代。在单次 CAS 更新中校验旧 version、旧 generation 和 PENDING，并将 version 与 generation 分别加一。禁止从 Attempt 表扫描最大代次。以新代次插入 RESERVED，持久保存可信 Principal 与 Task/Gateway Fence 快照、稳定供应商请求引用、时间和许可 ID。供应商键选择受既有 Provider 契约约束。
5. 在同一事务追加审计，sequence 等于新 Ledger version，generation 指向新 Attempt。预约保持 Ledger 为 PENDING，许可未消费时禁止发送。写入按 Ledger → Lease → Attempt → Event 获取锁。CAS、唯一键、插入或审计任何一步失败均回滚整个事务。调用方只在提交后获得可用快照。

同一 Ledger 的竞争者由行锁串行化，复合主键和活跃许可部分唯一索引提供最终防线。只将已识别的约束冲突归类为许可竞争。提交结果未知时，先按原许可 ID 或已持久业务身份核对现有行，再决定是否重试；不会盲目分配新代次。崩溃发生在提交前时整组回滚。提交后遗留的 RESERVED 可由获批恢复主体按未消费事实处理。AUTHORIZED 的消费时间意味着可能已发送，即使租约过期也须对账。

## close_attempt

| 当前许可 | 合法关闭前提 | Ledger 处理 |
| --- | --- | --- |
| RESERVED | 已核验取消或未消费许可过期 | 沿已验收状态边处理，未派发的过期许可可在 PENDING 下关闭 |
| AUTHORIZED | 已认证终局证据，或由受权恢复主体完成 UNKNOWN 交接 | 原子执行已验收的终局或 UNKNOWN 状态边，永远保留原消费时间 |
| CLOSED | 同一许可身份、原关闭原因和来源证据一致 | 重读原结果，无新增 version、Event 或副作用 |

UNKNOWN 属于 Ledger 知识状态。UNKNOWN_HANDOFF 表示关闭执行许可并交接对账，保持未知结果和冻结语义，直到获得权威证据。Gateway 写回必须匹配锁内的当前 Principal、Gateway Lease、Gateway Fence、Task Fence 和本代快照；旧代实例无权写回。专用恢复主体须独立授权，按已批准状态边处理失效许可；其迟到证据只能走对账路径。有效关闭须在同一事务 CAS 推进 Ledger version、按需要推进 Ledger 状态、写入不可逆的关闭字段和相同 sequence 的 Event，Generation 保持不变。关闭回滚后读取原代状态，重新核验权限与证据。关闭结果不明时按原许可及证据身份查回；冲突的关闭原因或来源拒绝覆盖。

## 锁顺序与数据库权限

沿用 [已验收锁顺序](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。按需取得 Gateway Principal → Outbox → Receipt → Relay Publish Attempt → Task → Operation Intent → Registry → Ledger → Gateway Lease → Ledger Attempt → Ledger Event 的锁。只读来源若需要锁或触发外键键保护，预先按全局顺序取得。多 Ledger 操作按稳定键排序，事务不跨外部网络。租约续期或释放若先持有 Lease，关闭和审计另起事务。

写函数拟使用独立 NOLOGIN、NOBYPASSRLS 所有者，固定 search_path，明确限定对象 schema。使用受限 EXECUTE 和角色专用 RLS 策略，保留 FORCE RLS。Gateway、恢复与普通 Worker 的数据库角色分离。表没有对普通 Worker 开放直接 DML；写接口及审计写权限须另行批准。

## 未决事项

- 审批写函数签名、审计事件类型、关闭证据身份的持久化表示及重复调用响应契约。
- 审批可信恢复主体、其 lease 失效后的关闭授权和 Task 授权边界。
- 复核授权、预算、取消、接管和旧 Fence 联合竞态，并在决定写迁移后做真实 PostgreSQL 事务和崩溃测试。

# B.2.2.2-4.2 最终执行授权评审

## 结论与实施边界

本轮核对 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md)、[V2 审计契约](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md)、[锁顺序](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 与 [4.1 验收报告](PHASE_B_2_2_2_4_1_ATTEMPT_RESERVATION_REVIEW.md)。当前 Alembic head 为 20261203_22。已补充独立前置验收；最终消费因下面的可信授权缺口停止，没有新增 Migration 23、消费权限、状态变更或外部执行路径。

## RESERVE-01 · 缺失可核验的执行级绑定

| 前置条件 | 已有实现 | 差距 |
| --- | --- | --- |
| 原业务指纹 | `idempotency_contracts.py` 生成领域分离 HMAC-SHA-256，使用业务类型、范围、规范参数和密钥版本；Intent 和 Registry 保存指纹 | 该指纹覆盖登记参数。当前没有受信连接器编译产物，从原快照推导最终供应商请求字节并把它绑定到同一命令、代次、账号与连接器版本 |
| 原命令绑定 | Migration 21 的 SHA-256 覆盖租户、目标、原 Task 版本、Gateway 和截止；Migration 22 在锁后复算 | 规范信封没有最终请求内容，也没有授权审批事实。校验原命令摘要不能证明当前供应商请求与审批一致 |
| 适用审批 | Intent 保存 `authorization_ref` 字符串；Permit 保存 `issued_by` | 数据库中没有可验证的、绑定目标、请求摘要、策略版本和有效期的审批事实，也没有可信的免审批决策入口。当前无法安全选出正向消费路径 |
| 请求标识 | Migration 22 写入随机 `provider_request_id` | 该值是请求关联标识，不是请求摘要、审批或签名 |

新增字段本身无法建立这些事实。继续前需确定可信生产者及独立权限，定义其如何重算业务 HMAC、验证原快照、生成最终请求表示及版本、绑定审批决策或明确免审批来源，并明确生命周期与撤销顺序。随后才有条件以前向迁移固化不可变证明和消费入口。Gateway 不能为自己写入证明，调用方不得提供两个摘要或批准布尔值来替代事实。

## 已核验边界

- RESERVE-02／03／06 补测使用真实 Gateway LOGIN、SQLAlchemy AsyncSession 以及独立事务，检查 claim、renew、reserve、回滚和原预约读回。已有 Lease 续租不能修改旧 Attempt 的截止和状态。测试不把历史读回当作执行授权。
- RESERVE-04 中，Migration 03 的 `delivery_state` CHECK 约束行形状，未约束 OLD → NEW 转换。Migration 05 的触发器约束发布尝试表；Migration 11 的审计重排入口只接收 FAILED，不能据此推断全库 PUBLISHED 不可逆。若最终消费依赖 PUBLISHED 状态，需在 03 等级初次取得 `FOR SHARE` 并锁后复核，仍处于 Receipt 和 Task 之前。
- PERMIT-02 保留历史 Attempt 原身份。正式 consume 未实现，历史、已授权或已关闭 Permit 的拒绝路径随实现单独验证。
- 预期消费保持 V3 的 01 Principal → 按需 Trust → 03 Outbox → 04 Receipt → 06 Task → 08 Intent → 09 Registry → 10 Ledger → 11 Command → 12 Lease → 13 Attempt → 审批 → 18 Event。首次消费、已有状态、明确拒绝和未知提交须有不同语义。

## 验收与下一阶段

消费的双 Fence、Ledger CAS、ATTEMPT_AUTHORIZED、一次性仲裁、失败注入及网络响应丢失没有执行，均为 NOT_RUN。现有角色权限保持不变。详见[测试证据](PHASE_B_2_2_2_4_2_TEST_EVIDENCE.md)。B.2.2.2-4.3 准入未满足。

后续闭合后的消费事务应在持有上述锁时复核原 RESERVED 的 `dispatch_authorized_at IS NULL`，核对 Command APPLIED 快照及当前 Ledger 代次和版本。V3 的预期原子写为 Attempt RESERVED → AUTHORIZED 并记录数据库授权时间、Ledger PENDING → EXECUTING 与 version CAS（保留 Generation）、追加同代 ATTEMPT_AUTHORIZED Event。提交成功与已存在授权必须由 API 使用不同返回语义；未知提交不进入发送分支。此处是待实施契约。

前置验收最终结果为 PostgreSQL 63 项通过（含 6 项新增用例），后端全回归 229 项通过、16 项降级相关用例 NOT_RUN，Compose Worker 运行时隔离通过。这些结果只证明现有预约内核及前置边界，B.2.2.2-4.2 消费实现仍阻断。

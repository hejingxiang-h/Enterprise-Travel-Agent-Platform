# B.2.2.2-4.1 Gateway Lease 与 Attempt 预约

## 实施范围与授权

Migration `20261203_22` 基于 `20261203_21` 前向扩展。按 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md)、[审计事件契约](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md) 和[全局锁顺序](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md) 实施。沿用已有 ORM、外键和 FORCE RLS；Gateway Repository 提供独立事务内的 claim、renew、reserve。

| 入口 | 行为 |
| --- | --- |
| claim_gateway_lease | 真实 Gateway 登录在绑定的已签发命令与有效 Task Fence 下领取。权威 Lease 仍按 `(tenant_id,ledger_id)` 定位；首次 Fence 为 1，已失效行接管递增，当前同持有者重试返回原行。当前实现只允许与命令绑定的 Gateway 接管。 |
| renew_gateway_lease | 先锁当前主体，再锁 Lease，复核身份、有效性和原 Fence。使用数据库时钟的 30 秒窗口，不恢复已失效的 Lease 或 Attempt。 |
| reserve_attempt | 独立事务确认命令、真实主体、同租户 Task、来源 Outbox 与 Receipt、Intent/Registry、Ledger、双 Fence 和有效时间。Ledger 状态保持 PENDING，CAS 递增 version 与 generation，写入同 Permit 的 RESERVED、ATTEMPT_RESERVED 事件和 APPLIED 命令结果。 |
| permit_api.read | 原 Harness Actor 仍需具有原 Gateway Scope。ISSUED 通过当前 Task 版本和摘要证明绑定；APPLIED 由已持久化的 Attempt 复核。历史查询不授予当前预约资格。 |

PERMIT-01 不新增命令冗余字段。新预约用真实 session_user 映射 Gateway，在锁内用 Task 当前 version、Ledger 的 Intent/Registry、命令截止和 Ledger expected_version 重算 v1 摘要。原签发版本已变化时不猜测原值，拒绝新预约。已应用的恢复读取比对 Attempt 的原 Gateway、Fence 与 Event 序号，不分配新 Permit 或 Generation。历史 Attempt 缺少绑定命令，不能成为预约凭证。

## 锁与权限

- 预约顺序为 01 Gateway Principal S → 03 Outbox K → 04 Receipt S → 06 Task U → 08 Intent S → 09 Registry S → 10 Ledger U → 11 Command U → 12 Lease S → 13 Attempt INSERT → 18 Event INSERT。Lease 领取在 12 取得 U；续租只锁 01 和 12。
- 仅锁本次会话主体。Lease 过往持有者不作为本次授权来源；接管不更新历史 Attempt。插入需要的 Gateway/Lease/Command/Attempt 父键已在锁序中保护。Ledger 锁与唯一活跃索引共同阻止重复代次。
- `gateway_reservation_owner` 为 NOLOGIN、NOSUPERUSER、NOBYPASSRLS，只持阶段所需表的读、锁定列、写和 RLS 策略。运行组 `gateway_reservation_runtime` 仅有函数 EXECUTE；真实 LOGIN 由部署方分配。PUBLIC 无 EXECUTE，普通 Worker 保持隔离。
- RESERVED 不构成外发许可。释放、关闭、最终消费、人审消费、供方访问和 Recovery 收尾保留给后续阶段；非本 Gateway 所属旧命令的 Lease 接管也不开放。

本阶段证据和未覆盖项见[测试证据](PHASE_B_2_2_2_4_1_TEST_EVIDENCE.md)，工程风险见[风险清单](HARNESS_ENGINEERING_RISKS.md)。B.2.2.2-4.2 等待独立人工技术评审。

## 阶段结果

真实 PostgreSQL 基线 46 项通过，后端全回归 212 项通过，16 项降级相关用例 NOT_RUN。最终 Migration 22 另经预约专项 24 项复验。数据库层原提交读回已验证，网络层提交响应丢失未执行；完整供应商指纹与审批校验仍属于后续许可消费。当前阶段没有面向外部的执行权限。

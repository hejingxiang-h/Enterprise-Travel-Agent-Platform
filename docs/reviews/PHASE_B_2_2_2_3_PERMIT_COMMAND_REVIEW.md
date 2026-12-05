# B.2.2.2-3 Permit Command 受限命令内核

## 契约与迁移

Alembic `20261203_21` 以前向方式扩展 `20261203_20`。依据 [V3 FINAL](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3_FINAL.md)、[命令字段表](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V3.md) 与[全局锁顺序](PHASE3_3_C_3_2_A_LOCK_ORDER_AUDIT.md)。

- 命令主键 `(tenant_id, permit_id)`。数据库分配稳定 Permit UUID；`(tenant_id, ledger_id, expected_version)` 是持久化命令幂等键。完整四列唯一键供 Attempt 引用。命令保存确认版本、签发主体与时间、规范摘要和有效期。状态约束为 ISSUED、APPLIED、SUPERSEDED，本阶段仅写入 ISSUED。
- 迁移在写入冻结事务下预检历史关系、活跃 Gateway 身份和租约、Task 执行资格与 Fence、Ledger 当前代次。FORCE RLS 一直开启，临时目录预检策略只向迁移角色开放并在同一事务删除。历史 Attempt 回填 Task 关联并标记 `legacy_without_command`，保留原身份，不伪造命令。新 Attempt 受复合 FK 和触发器保护。
- `permit_api.issue` 核对真实 `session_user`、可信 Task/Gateway Scope、Task 和 Ledger 版本、同租户 Intent/Registry、有效期、PENDING 及无活跃许可；SQL 重算规范 SHA-256 请求摘要。消息、客户端传入的身份或 Fence 不能代替数据库授权。
- 相同版本和摘要返回原 Permit。相同版本异参冲突。明确回滚后可重新签发；客户端超时先开新事务用 `permit_api.read` 查询同一 Ledger 和原始 expected_version。数据库结果尚未确定时继续查询或使用同一请求，保持去重键。
- 签发锁序为 01 Gateway Principal S → 01 Harness Scope S → 06 Task U → 08 Intent S → 09 Registry S → 10 Ledger U → 11 Command 插入。命令 Ledger FK 所需父键已被前置锁保护。读回不做授权写入，Gateway Lease、Task Fence 与 Attempt 写入留给预约事务。
- AUTH-01 前向补丁在最终主体变更前使用锁后时钟重查 Scope。AUTH-04 核对及遗留项见[工程风险清单](HARNESS_ENGINEERING_RISKS.md)。

## 角色与部署

| 角色 | 权限 |
| --- | --- |
| permit_command_owner | NOLOGIN、NOSUPERUSER、NOBYPASSRLS；受限函数所有者，限定读与锁定列、Command INSERT |
| permit_command_issuer | 独立 Harness LOGIN 实际获得该组的 EXECUTE，仍需部署侧配置匹配的租户、Task 与 Gateway Scope |
| 普通 Worker、PUBLIC | 无命令底表权限、无函数执行、不能切换至函数所有者 |

只读和签发函数固定 search_path，拒绝 PUBLIC；新表启用 ENABLE/FORCE RLS。Python Repository 仅调用受限函数，事务及提交由调用层负责。

## 准入

测试和真实运行结果见[证据报告](PHASE_B_2_2_2_3_TEST_EVIDENCE.md)。本阶段交付不授予预约、许可消费或外发能力。B.2.2.2-4 须人工评审迁移历史兼容、权限与并发证据，同时单独核准执行事务。

## 本轮结果

PostgreSQL 专项 33 项通过，后端回归 199 项通过、16 项降级相关用例 NOT_RUN。空库部署、非空历史升级和运行时凭据隔离通过。保留初次 Docker 连接失败日志。未知提交恢复覆盖事务确认后原版本读回，未注入网络层响应丢失。AUTH-02、AUTH-03 与生产准入项继续跟踪。

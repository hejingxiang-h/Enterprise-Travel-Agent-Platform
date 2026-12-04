# PHASE 3.3-C.3.2-B.2.2.2 Attempt 只读验收

## 实施范围

Alembic 原 head 为 20261203_17，本阶段追加 20261203_18。Migration 15、16、17 保持原样。现有数据库需先由可信部署身份执行更新后的角色预置脚本，再由迁移角色运行 Alembic。数据库管理员通过既有 Task 授权登记配置读取登录，不给登录角色分配函数所有者身份。

| 函数 | 行为 |
| --- | --- |
| read_attempt | 在指定租户、Task、Ledger 下按 Permit ID 或 Generation 查单条 |
| list_attempts | 在指定 Ledger 下按代次倒序列历史，可按状态过滤并按代次分页，每页最多 100 条 |
| read_current_attempt | 只读返回符合 Ledger 当前代次、许可期限和状态组合的快照，该快照不授予外发能力 |

函数以 session_user 匹配 Task 授权，显式匹配事务租户，再使用 Ledger 与 Attempt 的同租户关联读取。只返回许可身份、状态、时间和 Fence 快照。供应商请求标识或 Key 引用不在结果中。专用 NOLOGIN、NOBYPASSRLS 所有者使用列级 SELECT 和角色专用 RLS；执行登录只有受限 EXECUTE 与 schema USAGE。Repository 复用调用方事务，不分配代次、不提交事务。安全降级撤销查询函数与其专用策略和列权限，保留数据及 FORCE RLS。角色和空 schema 由部署脚本管理。

JSON Schema 校验在测试专用 Fixture Loader 中执行，使用 JSON Schema Draft 2020-12。现有台账样例从 mock_data 读取，类型、必填字段、额外字段、版本、非法 JSON、路径和无效 Schema 都有专项用例。依赖仅进入 dev 组。

## 验证

运行 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -AttemptRead -EvidenceRun final`。脚本使用独立临时 PostgreSQL 16.15（pgvector 0.8.6）和 Redis，注入一次性凭据，经真实登录验证授权与 RLS。集成测试使用管理员在隔离库准备历史数据，业务读取通过专用执行角色。

- 最终全量 Pytest 172 passed，独立 Attempt PostgreSQL 专项 1 passed。真实 PostgreSQL 测试覆盖 Permit ID 和 Generation 查询、历史状态与分页、当前许可、缺失记录、跨租户与跨 Task、未授权 session_user、无事务租户设置、直接读写拒绝、RLS/FORCE RLS 和函数 ACL。
- Migration 17 → 18 → 17 → 18 已在有两条 Attempt 记录的隔离库验证。降级保留两条历史记录，重新升级后读取恢复。旧迁移 15～17 的 Git 差异为空。
- 两轮早期回归分别为 171 通过、1 失败，日志完整保留。旧 Relay 端到端用例在共享测试库按全局顺序领取时遇到其他用例的待派发事件，随后对本事件的查询抛出 NoResultFound。仅改变测试顺序后仍可复现。最终显式把该用例的目标事件排在队首，保留既有断言与生产逻辑，最终全量回归通过。
- Ruff lint、Ruff format --check、git diff --check 均通过。新建源码及评审文档另行检查了行尾空白。原始执行日志保留原样。

## 交付与限制

源代码、SQL、测试及日志、Git 状态、差异和 SHA-256 清单见项目根目录评审 ZIP。根 AGENTS.md 的既存本地修改和历史未跟踪评审文件保留。评审 ZIP 中的根 AGENTS.md 为工作区快照。

Attempt 创建、关闭及 Ledger Generation 推进仍待审批。参见 [写入契约评审](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_REVIEW.md)。本阶段止于只读接口和测试夹具，等待人工技术验收。

## 后续部署边界与只读语义

worker_attempt_reader 仅授予确有读取需要的真实 Worker LOGIN，并按原授权表登记租户及 Task。app_runtime 继续采用默认拒绝。撤销访问时清除 Task 授权、撤销角色成员资格并回收目标登录的连接池。

read_current_attempt 返回当前代次中状态匹配且许可期限未过的快照。Attempt Lease 是一次许可的固定截止，Gateway Lease 是当前 Gateway 持有者、Fence 及可续租期限。快照供查询与恢复判断，外部 HTTP 需要独立 Gateway 授权。详见 [写入契约 V2](PHASE3_3_C_3_2_B_2_2_2_WRITE_CONTRACT_V2.md)。

# PHASE 3.3-C.3.2-B.2.1 操作意图仓储验收

## 实现与权限

`OperationIntentRepository` 按可信租户、Task 和精确槽位修订建立或读取意图，也支持按 operation_id 读回。数据库生成 UUID，Schema 拒绝调用方提供 operation_id。创建按源 Outbox → Task → Intent 取锁，采用槽位修订唯一键仲裁并发。修订通过前驱衔接，复用只核对不可变元数据、快照版本及历史 HMAC。仓储使用调用方的现有事务，不提交或重试外部操作。恢复必须由已授权的上游加载不可变业务快照、契约及历史密钥。本阶段不接入业务 Runtime。

Registry 已在独立事务登记后，仓储按 Intent → Registry 锁定读取，复算持久版本对应的两个 HMAC，数据库核对真实 Task、Event、精确操作摘要、版本、归属及生命周期。重绑、退休、过期和指纹不同均拒绝。只允许更新空的 registry_id，已验收复合 FK 仍是最终保障。没有创建或推进 Ledger、Attempt 或 Gateway Permit。

Migration 16 增加独立 NOLOGIN 函数所有者、调用组和 Task 授权映射。运行登录无直接 DML，受限函数固定 search_path，核验真实 session_user、事务租户和 Task 绑定。Task 授权由可信部署方预配，普通运行账号不能配置；运行期授权管理入口留待后续。父表的锁权限仅授给 NOLOGIN 函数所有者，维持既有角色权限。16 降级撤销入口和映射，保留已登记意图及绑定。已验收 Migration 12–15 未改动。本机 travel 只读检出为 20261203_03，未执行本轮迁移。

## 可观测性与复现

日志使用固定结果名称，不记录请求正文、指纹、参数引用或密钥。五项指标为进程内调用计数，不推断外层事务已提交；正式指标采集留待 Runtime 装配。

执行 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -OperationIntent`，使用 Docker 隔离 PostgreSQL、Redis 和真实运行角色。专项覆盖创建/复用、并发、Task 与租户拒绝、直接写拒绝、源 Event/Registry 冲突、指纹与快照冲突、进程恢复及连接端终止后的事务回滚和重试。

[完整运行日志](PHASE3_3_C_3_2_B_2_1_EVIDENCE/final-run.log) · [PostgreSQL 专项](PHASE3_3_C_3_2_B_2_1_EVIDENCE/operation-intent-postgresql.log) · [Ruff](PHASE3_3_C_3_2_B_2_1_EVIDENCE/ruff.log) · [升级 SQL](PHASE3_3_C_3_2_B_2_1_EVIDENCE/migration16-upgrade.sql) · [降级 SQL](PHASE3_3_C_3_2_B_2_1_EVIDENCE/migration16-downgrade.sql)

根 AGENTS.md 的既有本地改动与历史评审归档保持原状。Git 未提交或推送，未进入 B.2.2。

## 最终结果

全量 Pytest 161 项通过。真实 PostgreSQL 操作意图专项 5 项通过，其中实际新 Python 进程重连并恢复同一 operation_id。10 路并发创建只持久化一条意图，真实终止事务后可重新提交并恢复。Migration 16 的升级与降级、Ruff lint 和格式以及 git diff --check 通过。全量与专项使用相同应用和迁移代码，独立专项另外执行了新进程恢复断言。等待人工验收。

## 参数契约版本补充整改

OperationContract 增加独立 contract_version，格式为 1–120 个 ASCII 字母、数字、点、下划线或连字符，首字符为字母或数字。旧构造方式仍默认 v1。可信 Runtime 或受控注册中心按已确认业务契约明确选择版本。Repository 恢复入口收到无历史契约时明确拒绝，LLM 不参与选择。

创建先核对草案版本。复用、恢复和绑定使用同一校验，核对已保存的 parameter_contract_version 再复算指纹。参数契约版本、指纹算法版本和 HMAC 密钥版本独立。既有 Registry 指纹算法保持兼容，契约版本作为独立持久字段校验。Migration 15 和 16 字节保持原样。

[本轮完整回归日志](PHASE3_3_C_3_2_B_2_1_EVIDENCE/contract-version-final.log)

最终契约版本回归为全量 **163 passed**，原 161 个用例标识全部保留，另新增版本格式及真实 PostgreSQL 契约验证。Operation Intent 专项 **6 passed**，包括 V1 恢复与密钥轮换、V2 拒绝恢复及绑定、历史版本缺失拒绝、V2 新修订和 V1 原记录不变。Ruff lint、格式及 Git diff 检查通过。

# PHASE 3.3-C.3.2-B.2.2.1 Ledger 登记仓储验收

## 交付范围

Migration 17 新增独立 NOLOGIN、NOBYPASSRLS 函数所有者及受限运行组。运行角色仅能调用 create_or_read_ledger、read_ledger，不拥有台账/审计表直接查询或 DML，PUBLIC 不执行。函数固定 search_path，将真实 session_user 与事务租户及已授权 Task 绑定。Migration 15 和 16 未改变，所有 Ledger 表保持 FORCE RLS。降级撤销新增接口与授权，保留历史行和原有结构。

创建按 Outbox → Receipt → Task → Intent → Registry → Ledger → Event 取锁，以真实数据库 FK、唯一约束及既有受限 Intent–Registry 绑定为权威事实。仓储以持久的历史算法及密钥版本重算指纹，数据库复核 Intent 的持久指纹、快照/契约、Registry 派生键和生命周期。既有受限绑定已分别验证 Intent 与 Registry 的 HMAC，允许各自的密钥版本不同。供应商配置由可信应用固定，每次重放比对完整台账身份，读取只返回最小投影。租户内读仍限授权 Task，不提供无 Task 的横向扫描。

仅创建 PENDING 主记录及 sequence=1 的 CREATED 审计。两行同一个 PostgreSQL 事务，仓储不会提交外层事务。重复请求返回原 Ledger。没有通用状态更新、通用事件入口、Gateway、供应商访问或扩大后续模块范围。父 Ledger 编排和后续状态字段写入留待对应阶段。

## 复现和证据

运行 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -SideEffectRepository`，使用隔离 PostgreSQL、Redis 及独立无特权登录。迁移 17 仅应用于隔离验收库。

[完整运行日志](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/final-run.log) · [真实 PostgreSQL 仓储专项](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/ledger-repository-postgresql.log) · [迁移日志](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/migration.log) · [升级 SQL](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/migration17-upgrade.sql) · [降级 SQL](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/migration17-downgrade.sql) · [Ruff](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/ruff.log)

根 AGENTS.md 新增全项目 Mock 数据规范，同时保留既有本地修改。[Mock 迁移清单](../../mock_data/MIGRATION_INVENTORY.md) 记录本阶段集中数据、后续计划和保留的机制类夹具。仓储不访问 mock_data。Git 未提交或推送，未进入 B.2.2.2。

首轮全量复跑台账专项通过，旧 Relay 端到端用例在全局领取后查不到其预期事件的发布尝试，抛出 NoResultFound。保留 [失败日志](PHASE3_3_C_3_2_B_2_2_1_EVIDENCE/initial-relay-regression.log)。将新增仓储用例整组安排在历史 Relay 回归之后，保持旧测试与断言不变，再运行全量及独立专项。

## 最终结果

全量 Pytest **166 项通过**，原 163 个用例全部保留。真实 PostgreSQL 台账仓储专项 **3 项通过**。8 路并发与重复请求只产生一条 Ledger 及一条 CREATED。直接 SQL 提交错误指纹被拒绝。真实角色、FORCE RLS、PUBLIC EXECUTE、跨租户/任务、错误归属、过期/退休及事务回滚均有测试。注入首条审计失败后没有孤立 Ledger，恢复后可成功登记。17 → 16 → 17 往返保留已提交台账与审计。Ruff lint、格式及 Git diff 检查通过。

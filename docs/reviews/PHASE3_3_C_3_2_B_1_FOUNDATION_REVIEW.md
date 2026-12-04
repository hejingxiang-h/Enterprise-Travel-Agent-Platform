# PHASE 3.3-C.3.2-B.1 基础设施验收

## 交付范围

交付 Operation Intent、Side Effect、Attempt、Event、Gateway Principal、Gateway Lease 六个 ORM，以及独立 Migration 15。同步现有 Outbox、Receipt 和 Registry 的 ORM 约束，旧 Migration 12～14 保持原样。模型、外键、状态值、锁顺序以已验收第四轮方案为准。实际映射及阶段顺序见[实施计划](PHASE3_3_C_3_2_B_1_IMPLEMENTATION_PLAN.md)。

[Migration 15](../../backend/migrations/versions/20261203_15_side_effect_foundation.py) 拒绝数据库仍使用旧稿的 Migration 14 函数签名或缺少 Task 归属约束的实现。预检使用同一事务的临时可见性，检查 Receipt 和 Registry 的源事件与 Task，错误只返回分类计数并整体回滚。空表降级与非空拒绝沿用同类事务策略。迁移窗口须停止相关写入，避免长时间阻塞及已有事务反向等待。本次未扫描或修改现有部署数据库。

新增六表均启用并强制 RLS。主体配置组可登记及撤销，不能更新租户或实例 ID；Gateway 运行组没有表 DML 权限。B.1 不创建业务执行函数，主体签发/登录轮换、部署级会话清理、受限 Gateway 入口、权威状态转换及证据校验留待后续。这里验证的是物理约束和直接权限边界。

## 执行和复现

命令为 `pwsh -NoProfile -File tests/verify-phase3-3-b.ps1 -SideEffectFoundation`。验收服务器为隔离 PostgreSQL 16、pgvector 0.8.6 和 Redis，不触发供应商网络。旧阶段回归保持其已验收 Migration 14 基线，B.1 专项显式执行 Migration 15。首次尝试因迁移用户无权解析 idempotency_api schema 名称失败，更新为只读查询系统目录，未增加任何既有角色权限。原始失败日志保留。

[完整运行日志](PHASE3_3_C_3_2_B_1_EVIDENCE/final-run.log) · [首次失败日志](PHASE3_3_C_3_2_B_1_EVIDENCE/initial-migration-failure.log) · [离线升级 SQL](PHASE3_3_C_3_2_B_1_EVIDENCE/migration15-upgrade.sql) · [离线降级 SQL](PHASE3_3_C_3_2_B_1_EVIDENCE/migration15-downgrade.sql)

## 验收结果

- 全量 Pytest **155 通过**，其中新增真实 PostgreSQL 专项 2 项。历史不匹配测试同时注入一条 Receipt 和一条 Registry 错配，在 FORCE RLS 下仍正确检测，迁移停留 14，历史行及原权限保持。
- 合法历史数据升级到 15，验证实际同任务复合外键、非空 Registry 部分唯一索引、六张新表的 FORCE RLS，以及真实 Gateway 执行组和配置组的最小权限。非空降级拒绝，空表降级至 14、重新升级至 15 通过。
- 核对第四轮设计中的 39 个具名 PK、UNIQUE、FK 与部分唯一索引均在迁移中。Ruff lint、格式、Alembic 离线升级/降级 SQL 和 Git diff 检查通过。

[PostgreSQL 专项日志](PHASE3_3_C_3_2_B_1_EVIDENCE/side-effect-postgresql.log) · [Migration 日志](PHASE3_3_C_3_2_B_1_EVIDENCE/migration.log) · [Ruff 日志](PHASE3_3_C_3_2_B_1_EVIDENCE/ruff.log)

评审 ZIP 在项目根目录。Git 状态和范围内 Diff 均收录。保留原工作区 AGENTS.md 修改和旧归档，未提交或推送，等待人工验收。正式业务队列、供应商 API 与 C.3.2-B.2 后续实现未启用。

## 最终补充整改与 B.2 交接

ORM 与 Migration 15 现均通过数据库完整复合唯一键和外键保证 Intent、Registry、Ledger 的源 Event 一致性。Intent 可尚未绑定 Registry，Ledger 需要完整已绑定的身份。历史空来源 Registry 不会被补写，且不能绑定新 Intent。版本选择和约束列顺序见[实施计划](PHASE3_3_C_3_2_B_1_IMPLEMENTATION_PLAN.md)。

**Gateway Lease 与 Attempt 的运行时授权绑定尚未实现。** B.2 必须实现受限 consume_permit 数据库函数，在同一事务按已验收锁顺序校验 session_user 映射、Gateway Principal 状态、Credential Version、当前 Gateway Fence、Task Fence、Lease 有效期、Ledger Generation 和 Attempt 当前状态。必须使用真实 PostgreSQL 验证两个 Gateway 并发竞争及旧 Fence 拒绝。B.1 不提供 Gateway 执行授权或对外调用。

[完整补充回归日志](PHASE3_3_C_3_2_B_1_EVIDENCE/supplement-final.log) · [首轮 lint 失败日志](PHASE3_3_C_3_2_B_1_EVIDENCE/supplement-initial-lint.log) · [修订后升级 SQL](PHASE3_3_C_3_2_B_1_EVIDENCE/migration15-supplement-upgrade.sql) · [修订后降级 SQL](PHASE3_3_C_3_2_B_1_EVIDENCE/migration15-supplement-downgrade.sql)

补充整改最终结果：全量 Pytest **156 项通过**，按用例标识核对原有 155 项全部保留。真实 PostgreSQL B.1 专项 **3 项通过**。两种源事件错配各触发指定 FK，合法链可创建。未绑定 Intent 可创建，但不能被 Ledger 提前绑定；历史空源 Registry 得以保留且不能绑定非空源 Intent。原有迁移、RLS、角色权限和降级保护复验通过。Ruff lint、格式及 Git diff 检查通过。

补充首轮完整运行中的全量与 B.1 PostgreSQL 专项均已通过，随后独立复跑的旧 Celery 消费专项有一次等待超时。未调整测试或降低断言，保留 [Celery 超时原始日志](PHASE3_3_C_3_2_B_1_EVIDENCE/supplement-celery-timeout.log)。

保留上述单次超时后原样复跑，完整隔离验收退出码为 0。全量 156 项、B.1 专项 3 项及 Celery 专项均通过。

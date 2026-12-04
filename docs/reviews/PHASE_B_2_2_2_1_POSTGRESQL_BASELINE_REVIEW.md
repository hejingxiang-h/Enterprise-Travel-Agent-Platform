# PHASE B.2.2.2-1 PostgreSQL 工程基线验收

## 结论

设计检查、环境检查、隔离库正向部署与基线测试已完成。真实 PostgreSQL 11 项通过，0 失败，0 跳过。范围为现有结构、现行权限、真实租户访问和 PostgreSQL 锁机制。V3 FINAL 的拟议写入对象、运行权限与事务仍待独立批准和工程验证。

## 工程与连接环境

| 项目 | 实测情况 |
| --- | --- |
| Git 起点 | main 跟踪 origin/main，HEAD e3b598f。根 AGENTS.md 有既存本地修改，另有历史未跟踪评审材料；均保留 |
| 本机与测试配置 | Python 3.13.12，Pytest 9.0.2，anyio 插件使用 asyncio。backend/pyproject.toml 配置 tests、-ra、严格配置及标记。backend/tests 下现有 integration、unit、conftest 与 Fixture Loader |
| Docker | 客户端和服务端均为 29.7.2。现有 Compose PostgreSQL 容器处于 Exited，未启动或连接 |
| 数据库配置 | 工作区存在 .env；只核对了配置来源和变量名。Compose 使用 COMPOSE_DB_NAME 和凭据变量，默认库名 travel；未使用其凭据。验收脚本以进程内一次性连接配置覆盖 DATABASE_MIGRATION_URL，并连接临时映射的回环端口、固定 relay_test_baseline 数据库 |
| PostgreSQL | 实测 16.15，pgvector 0.8.6；镜像 pgvector/pgvector:0.8.6-pg16。容器用 tmpfs、无命名卷、退出时删除，验收后核对临时容器数量为 0 |
| Alembic | 在空隔离库正向 upgrade head；数据库 alembic_version、Alembic current 和仓库 head 均为 20261203_18。静态全链 18 个连续 revision，14 → 15 → 16 → 17 → 18 均对上实际 down_revision |

Migration 16 的 downgrade 在源码中直接丢弃 worker_intent_task_grants，无非空保护，存在丢失既有授权行的风险。本轮没有执行任何 downgrade。

## 实际表及 FORCE RLS

隔离库八张目标表的所有者均为 app_migrator。ENABLE RLS 和 FORCE RLS 均为 true。实际 catalog 没有 worker_operation_ledgers；现有 Ledger 表是 worker_side_effects。

| 实际表 | 策略或访问基线 |
| --- | --- |
| agent_tasks | tenant_scope 以事务级 app.tenant_id 限定 USING 和 WITH CHECK。app_runtime 对该表有 SELECT/INSERT/UPDATE，无 DELETE |
| worker_operation_intents | Intent 仓储作用域策略与 Ledger 父行读取/锁策略 |
| worker_side_effects | Ledger 创建与读取策略，Attempt 函数所有者读策略；无普通运行登录直接权限 |
| worker_gateway_principals | 主体配置管理员策略，UPDATE 仅 status、revoked_at |
| worker_gateway_leases | FORCE RLS，未定义普通业务角色策略 |
| worker_side_effect_attempts | 只有 Attempt 函数所有者的范围读取策略 |
| worker_side_effect_events | Ledger 初始 CREATED 审计插入策略 |
| worker_intent_task_grants | Intent、Ledger、Attempt 函数所有者的读取策略，按真实 session_user 和租户限定 |

角色成员关系、每张表的 USING/WITH CHECK、约束及有效权限尾列均保存在 [PostgreSQL 实验日志](PHASE_B_2_2_2_1_EVIDENCE/postgresql-tests.log)。

## 实际登录、权限和 SECURITY DEFINER

- LOGIN 为 postgres、app_migrator、app_runtime、baseline_reader、baseline_worker、relay_service、worker_dispatch_service。仅 postgres 有 SUPERUSER/BYPASSRLS，只作临时库基础配置和夹具写入。app_migrator 负责迁移及 catalog，也单独验证了非超级表所有者的 FORCE RLS。
- NOLOGIN 为 attempt_function_owner、dispatch_operator、gateway_principal_admin、idempotency_function_owner、intent_function_owner、ledger_function_owner、relay_function_owner、relay_resolver_owner、worker_attempt_reader、worker_gateway_executor、worker_idempotency_writer、worker_intent_writer、worker_ledger_writer、worker_receipt_writer。NOINHERIT 为 gateway_principal_admin、worker_gateway_executor、relay_service、worker_dispatch_service。成员关系和继承选项见日志。

| 身份 | Schema、表及函数权限 |
| --- | --- |
| baseline_reader | 继承 worker_attempt_reader，有 attempt_api USAGE 和三个查询函数 EXECUTE；真实 Task 授权仅租户 A。8 张目标表的直接 SELECT 被拒绝，Attempt INSERT/UPDATE/DELETE 及 SET ROLE attempt_function_owner 被拒绝 |
| baseline_worker | 无 Attempt EXECUTE 或直接访问。相同真实 SQL 请求返回 42501 |
| app_runtime | Task 表权限见上；其余七张目标表无直接表级 DML 权限，Attempt EXECUTE 被拒绝。按事务绑定 A 时只见 A；不设置租户时读不到目标行，row_security=off 被拒绝 |
| attempt_function_owner | NOLOGIN、NOSUPERUSER、NOBYPASSRLS；public schema USAGE；Grant、Ledger、Attempt 为列级 SELECT，无 DML |
| intent_function_owner / ledger_function_owner | 仅其部署 schema 与受限函数。Intent/Registry 绑定和 Ledger 初始写入由既有策略限定；父表锁列授权、策略和整个有效权限矩阵见日志 |
| gateway_principal_admin | 仅主体配置策略授权；运行方无 Gateway 写入接口 |
| app_migrator | 表所有者，按部署预置可 SET 指定函数所有者，未继承这些所有者权限。无租户上下文时 FORCE RLS 实测返回零行；A 上下文只读到 A |

attempt_api.read_attempt、list_attempts、read_current_attempt 均由 attempt_function_owner 持有，SECURITY DEFINER，固定 search_path=pg_catalog, pg_temp，PUBLIC 无 EXECUTE。其他已存在 intent_api、ledger_api、idempotency_api、relay_api、dispatch_api 对应函数所有者、EXECUTE 有效角色、私有辅助函数及 search_path 的完整目录见日志。实际调用测试覆盖 read_attempt 及拒绝路径，另两个函数的执行权限和所有者经 catalog 核验。

## 真实测试、差距及准入

- PASS：连接与迁移 1 项，真实读取/拒绝与跨 Tenant 1 项，实际非超级表所有者 FORCE RLS 1 项，双连接锁矩阵 7 项，反向取锁死锁检测 1 项。锁矩阵含 KEY SHARE 与 NO KEY UPDATE 兼容、SHARE 与 NO KEY UPDATE 冲突、UPDATE 与四种模式竞争、Task FK 隐式 KEY SHARE、300 ms 锁等待超时与回滚后 NOWAIT 重新取锁。
- 失败项目：最终执行无失败。预期拒绝与故障注入的 42501、55P03 和 40P01 均符合断言。
- 限制：同一共享 app_runtime SQL 登录若被允许任意设置 GUC，可把自身上下文切换至另一租户并读到其 Task。本轮确实观察到这一点。Task RLS 依赖可信调用者设置租户上下文；不能把 app_runtime 作为不可信 Worker 的原始 SQL 凭据。Attempt 专用读取登录即使自行切换 GUC，也被独立 session_user/Task Grant 拒绝。
- NOT_RUN：现有持久 Compose 库目录核验、全仓回归、迁移降级、list_attempts/read_current_attempt 独立执行复验，以及 V3 FINAL 拟议对象、写函数、权限、全事务竞态和死锁验收。本阶段未创建 Permit Command、Evidence Fact、Human Approval、Recovery Grant 或写入接口。
- 下一阶段准入：外部评审确认共享 runtime 凭据的信任边界、Migration 16 授权数据恢复策略及新写入对象/权限范围。批准后须用真实隔离角色验证拟议约束、行锁、重复提交、并发和审计回滚；本阶段 PostgreSQL 锁机制结果不授予写入实施权限。

测试从既有 mock_data 和 JSON Schema Loader 读取 fixture travel.side-effect.v1。边界、异常和关联行由隔离 PostgreSQL 真实生成。工作区的本轮变更为一份基线测试、一份可重复运行脚本、Mock README、两份报告、日志和归档。未改 ORM、Migration 或生产权限，未提交或推送。执行细节见 [测试证据](PHASE_B_2_2_2_1_TEST_EVIDENCE.md)。

## 最终补测与安全验收

上面的首次验收结果保留为历史基线；本节更新补测状态。见 [app_runtime 调用链审计](PHASE_B_2_2_2_1_APP_RUNTIME_SECURITY_AUDIT.md)。

**BASELINE-01 P1 BLOCKER（部署凭据）。** FastAPI 与普通 Compose Worker 当前均可取得 app_runtime 凭据。真实 Pytest 观察到共享 app_runtime 登录可自行设置租户 GUC；真实 Attempt 专用登录另受 Task Grant 约束。已测 HTTP 调用链在缺少主体时返回 401，固定 A 主体查询 B 返回 404；生产身份适配器与成员关系查询目前未接入，标为 NOT_RUN。单连接池中，正常请求、拒绝请求、异常回滚与下一租户请求复用同一物理连接，无租户残留，异常事务的版本写入被回滚。拟议修复限于分离普通 Worker 凭据和补齐可信成员鉴权，待批准。

**BASELINE-02～04 PASS。** 三个 Attempt 函数逐一测试授权行、跨租户、同租户不同 Task、无 Grant、改写 GUC、无上下文、普通 Worker、缺失 Ledger、返回字段及空结果。按函数现有语义，read_attempt 可按 Permit 读历史，list_attempts 返回当前和历史，read_current_attempt 只取当前代次；不存在 Permit 仅适用于 read_attempt。Migration 18 保持原样。

**BASELINE-05 / BASELINE-06。** 后端全目录收集使用独立 PostgreSQL、Redis 及 Celery Redis Broker。未配置其他消息代理，仓库所运行套件无独立 MQ 依赖。为遵守本轮限制，显式记录依赖在线或离线降级的用例为 NOT_RUN，并在运行入口阻断任何遗漏的 Alembic downgrade 调用。没有前端修改，TypeScript 检查不适用。运行器为每次验收保存独立 run_id、原始日志、命令和退出码，恢复原进程环境，核查本次容器删除，专项出现跳过即判定失败。

**BASELINE-07。** Migration 16 的 downgrade 会直接丢弃授权表。非空数据库未经批准不得降级，优先采用独立审批的前向修复。破坏性操作前须备份并确认恢复点，后续阶段在独立库验证备份恢复及 Task Grant 重建。本轮未执行 downgrade。

最终统计与失败证据见 [测试证据](PHASE_B_2_2_2_1_TEST_EVIDENCE.md)。安全验收因 P1 保持待审批，停在 B.2.2.2-1。

最终复跑为专项 **15 passed**，后端全目录收集 **187 项**，执行 **171 项全部通过**，**16 项 NOT_RUN**（降级限制），0 failed、0 errors、0 skipped、0 xfailed。Ruff lint 和 format --check 通过。首轮环节曾有 1 failed、2 errors，皆由临时 Redis 容器命名不满足既有测试隔离约束引起，修正验收脚本后通过，失败记录保留。回归结果不消除上文的生产部署凭据阻断项。

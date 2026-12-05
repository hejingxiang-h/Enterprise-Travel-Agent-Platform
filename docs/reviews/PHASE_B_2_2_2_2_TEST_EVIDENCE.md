# B.2.2.2-2 PostgreSQL 测试证据

所有写测试使用一次性 PostgreSQL 16.15、pgvector 0.8.6 和独立 Redis 容器。测试引导用管理员配置角色和父表，权限判定使用实际 LOGIN。回归禁止 Alembic 执行 downgrade；未执行条目由 `baseline_no_downgrade.py` 按节点记录，不作为通过或跳过计数。

## 可复现命令

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1
pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1
git diff --check
```

验收脚本记录真实命令、退出码、原始日志、JUnit、容器清理结果。测试进程在 finally 恢复原环境变量，不打印变量值。隔离 Compose 验收复用已存在的运行依赖镜像，重新装入当前源码。

## PostgreSQL 专项

| 用例 | 实际结果 |
| --- | --- |
| 空库升级、Head | `20261203_19` |
| 非空 rev18 前向升级 | `20261203_18 → 20261203_19`；租户哨兵行保留 |
| 现有 Attempt 三个只读接口 | 已授权及跨租户、同租户跨 Task、无 Grant、无上下文和自行切换 GUC 负向均通过 |
| Recovery LOGIN、Task 授权与回滚 | 已授权成功；跨租户和同租户跨 Task 拒绝；失败事务不留授权；已撤销主体读取失效 |
| Recovery Grant 过期和续发 | DB 时钟拒绝过期授信；保留旧版 SUPERSEDED，续发版递增 |
| Recovery 撤销与续发竞争 | 两条真实连接；`pg_blocking_pids` 确认续发阻塞于撤销，随后 SQLSTATE 55000，最终为 REVOKED |
| 主键、FK、ACTIVE 唯一性 | 实际 FK 拒绝 SQLSTATE 23503；部分唯一索引拒绝 SQLSTATE 23505 |
| FORCE RLS、ACL 与映射 | 七张表列清单与 ORM 一致并启用 FORCE；实际函数所有者 NOLOGIN/NOSUPERUSER/NOBYPASSRLS；PUBLIC 无 EXECUTE，普通 Worker 无访问权 |
| 既有锁机制 | 行锁兼容、FK 隐式键锁、死锁、锁超时和事务回滚释放锁通过 |
| Verifier 签发／撤销及 Trust Directory 运行访问 | NOT_RUN；没有受限管理接口，运行权限默认拒绝 |
| Permit Command、Attempt 变更、证据归约及人工审批 | NOT_APPLICABLE；本阶段禁止实施 |

## 原始证据

- [首轮 PostgreSQL 运行](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-213928-e3d3ca7acab1/commands.log) 的专项为 17 passed、2 errors，后端 183 passed、2 errors、16 NOT_RUN。报错源为新模块夹具未注册，日志和 JUnit 原样保留。
- [非空库验收](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-214054-e67f8bb6247d/commands.log) 真实专项 21 passed。
- [空库复验](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-214144-602e15de061a/commands.log) 真实专项 21 passed。
- [首轮 Compose 运行](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-214104-32632daa/commands.log) 中迁移容器成功退出，Worker 输出连接 Redis 且 ready；Compose 等待 Worker 健康超时，后续实际进程凭据探针未执行。项目容器和卷已独立清理。

## 后端回归

空库复验共收集 203 项，187 passed、0 failed、0 errors、0 skipped、0 xfailed、16 NOT_RUN。Ruff lint、Ruff format --check、`git diff --check` 均通过。前端没有变更，TypeScript 检查为 NOT_APPLICABLE。

非空库同轮后端回归为 186 passed、1 failed、16 NOT_RUN。失败用例为已有的 `test_isolated_celery_worker_receives_real_relay_messages`，抛出 `TimeoutError`。空库复验中同一用例通过，保留两轮原始日志和 JUnit。未据此归因到特定基础设施故障。

Migration 18 历史读取接口未修改。Migration 16 的既有降级数据风险继续跟踪，本轮没有执行降级。各 PostgreSQL run 的 `cleanup.log` 记录真实临时容器删除核验。

独立 Compose 复跑 [20261204-214802-890ef599](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-214802-890ef599/commands.log) 全部命令成功。普通 Worker 实际进程无数据库变量，处于 queue-only 网络，无法解析 PostgreSQL 服务名，Redis 任务成功。Beat 正常调度，Relay 使用 relay_service，FastAPI 使用 app_runtime 且未认证请求返回 401；专用 Dispatch LOGIN 直接查询 Task、切换角色均被拒绝。详见[脱敏探针](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-214802-890ef599/runtime-probes.log)。已核验该隔离 Compose 项目无残留容器或卷。

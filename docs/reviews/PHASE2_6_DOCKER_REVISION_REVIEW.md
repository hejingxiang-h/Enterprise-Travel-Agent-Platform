# 2.6 补充修订验收

## 修改原因与文件

原 Worker 只加入 `queue`，无法解析 `postgres`。本次补齐数据库访问，并在 Celery 5.6.3、Redis 8.4.0 和 PostgreSQL 16.15 上验证单个 Prefork 子进程丢失的行为。

| 文件 | 改动 |
| --- | --- |
| `compose.yaml` | Worker 加入 `database` 和 `queue`，独立注入运行角色连接配置，连接池上限配置为 1 且无溢出 |
| `deploy/compose/postgres-init.sh` | 新实例撤销 PUBLIC 的数据库临时建表权限。现有 `travel` 库已原地执行同一授权收紧操作 |
| `backend/app/workers/celery_app.py` | 开发验收开关下注册数据库探针及任务级重投对照 |
| `backend/app/workers/deployment_probe.py` | 用短期 Redis 键记录执行次数、子进程 PID 和父进程 PID |
| `backend/app/workers/deployment_database_probe.py` | 验证运行角色、连接中断、Session 释放及事务租户清理 |
| `deploy/compose/verify_worker_revision.py` | 投递探针、注入故障、检查结果并清理验收键和 Celery 结果 |
| `backend/app/core/logging.py`、`backend/tests/unit/test_workers.py` | 增加 PostgreSQL URL 脱敏，保留 Redis URL 脱敏并验证两者 |

## Worker 网络与数据库权限

实测 Worker 仅连接 `database` 和 `queue`，`database` 为 internal，PostgreSQL 5432 未发布到宿主机。Worker 可解析 `postgres`，使用 `app_runtime` 执行 `SELECT 1`。Worker 环境无迁移 URL，Compose 只给独立 `migrate` 服务提供迁移角色连接配置。数据库拒绝运行角色读取 `alembic_version`、切换到 `app_migrator`、在 public 创建表以及创建临时表。三项实际写入或切换尝试均返回 SQLSTATE `42501`。

探针在同一个 PostgreSQL 后端连接上依次使用两个由服务端生成的测试租户，确认事务内设置正确、连接归还后租户上下文为空。仅终止标有本次探针 ID 的数据库连接，得到 `DATABASE_CONNECTION_LOST`，连接池借出计数回到 0，随后重新连通。业务任务接入时仍需从 PostgreSQL 中的可信任务或 Outbox 记录重建租户授权，再绑定事务上下文。此次探针未创建业务表，也未验证未来业务表的 RLS 策略。

## Prefork 子进程故障与 ACK

两个对照均在并发 2、`task_acks_late=true`、`task_acks_on_failure_or_timeout=true`、`worker_prefetch_multiplier=1`、`visibility_timeout=120s` 下执行。脚本等待任务写入子进程 PID，校验父子关系后只向该子进程发送 SIGKILL。两次均保持容器不变、主进程 PID 7 存活，且之后新投递的 `system.health_check` 成功。

| 策略 | Celery ID | 业务测试 ID | 观察结果 |
| --- | --- | --- | --- |
| 默认不重投 | `8e026093-003e-47ba-bde4-530e916b55b1` | `5b2f434b-e237-4839-a011-3ddd77082ed9` | PID 8 被终止，尝试 1 次，结果 `FAILURE`，Celery 报告 `WorkerLostError` |
| 探针启用任务级重投 | `0d44858d-e82d-4f82-b994-d225831d0403` | `32b4995c-1bba-4dcf-9c2d-37ca4841beeb` | PID 30 被终止，替代子进程以相同的两个标识再次执行，尝试 2 次，结果 `SUCCESS` |

默认配置下，存活的主进程在子进程丢失后确认原消息并记录失败，因此尚未完成的工作可能丢失。任务级 `reject_on_worker_lost=true` 让主进程拒绝并重新入队原消息，因此即使 Celery ID 相同，已经执行的步骤仍可能重复。此前整容器终止后通过 Redis 恢复未确认消息属于另一条路径，重投时点受可见性窗口和恢复扫描影响。

本次保留全局 `task_reject_on_worker_lost=false`。任务基类仍只对明确的暂时性只读故障做有限退避重试。后续有副作用的任务需要以 `(tenant_id, operation_key)` 去重并持久化执行凭证，通过 Outbox、Lease 和 Fencing Token 恢复。外部结果未知时先对账。通过幂等和崩溃恢复验证后，才能逐任务启用子进程丢失重投。

## 回归与安全

- Compose 配置校验通过。Frontend、FastAPI、PostgreSQL、Redis、Worker、Beat 的健康状态及 Migration 退出码见本地部署复核。
- Nginx 代理的 FastAPI readiness 返回 PostgreSQL 和 Redis 均可用。pgvector 仍为 0.8.6，Alembic 仍为 `20261202_01`。已有备份恢复样本行仍返回向量 `[1,2,3]`。
- Redis 从原 AOF 加载，AOF 写入和 RDB 保存状态均为 `ok`。PostgreSQL、Redis、Beat 三个命名卷均保留。
- 验收后关闭探针，实测 Worker 仅注册 `system.health_check`。正常 Worker 日志扫描未发现部署密码或 Redis、PostgreSQL URL。应用级任务失败沿用结构化错误码，无法执行任务本身错误处理的 SIGKILL 由 Celery 父进程报告原生异常类型。
- 后端 Pytest 38 项通过。后端及新增验证脚本通过 Ruff lint 和格式检查。

## 遗留问题、Git 与结论

Compose 的 internal 网络隔离控制宿主机和跨网络访问。网络内数据库的操作范围由 PostgreSQL 运行角色控制。真实业务表 RLS、业务幂等账本和未知结果恢复留待相应阶段验收。

Git 位于 `main`，基线为 `8b92d46`。工作区包含既有 2.6 交付文件和本次新增修订，等人工验收后再提交。既有 `AGENTS.md` 末尾多余空行触发全仓 `git diff --check`，本次保留原有编辑。

本次 2.6 补充验收通过，等待人工验收。

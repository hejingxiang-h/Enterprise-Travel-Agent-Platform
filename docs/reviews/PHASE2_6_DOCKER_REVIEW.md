# 第二阶段 2.6 Docker Compose 容器化验收

## 环境与镜像

已核对仓库、前后端规则、数据库设计和 2.3～2.5 验收记录。backend/app 及 workers 沿用父目录规范。起始 Git 工作区干净。Docker Desktop 原已安装，启动后确认 Docker Engine **29.7.2**、Docker Compose **5.3.1**、Linux WSL2 内核 **6.18.33.2**。容器验收使用 Linux Redis 和 Prefork。宿主机 Node 20.13.1 未参与镜像构建，前端在 Node 24 容器中完成构建。

| 用途 | 镜像或版本 |
| --- | --- |
| 前端构建及运行 | node:24.22.3-bookworm-slim、nginx:1.28.0-alpine，产物 enterprise-travel-frontend:2.6 |
| 后端构建及运行 | ghcr.io/astral-sh/uv:0.13.12、python:3.13.12-slim-bookworm，产物 enterprise-travel-backend:2.6 |
| PostgreSQL | pgvector/pgvector:0.8.6-pg16，固定验收镜像摘要，实测 PostgreSQL 16.15 与 pgvector 0.8.6 |
| Redis | redis:8.4.0-alpine，固定验收镜像摘要，实测 Redis 8.4.0 |

前端以 npm ci 安装锁定依赖，构建产物进入 Nginx，支持 History fallback 与 /api 反向代理。后端用 uv.lock 安装运行依赖，以 UID 10001 运行。构建上下文排除 .env、宿主虚拟环境、便携 Redis 和 Git 历史。后端入口用 exec 启动目标进程，Compose init 负责信号传递与回收子进程。

## 服务、网络和持久化

| 服务 | 职责及健康门槛 | 网络 |
| --- | --- | --- |
| frontend | Nginx 提供 Vue 页面，实际 HTTP 检查 | web |
| backend | FastAPI 监听 0.0.0.0:8000，live 和 ready 均成功才健康 | web、database、queue |
| postgres | PostgreSQL + pgvector，TCP pg_isready | database |
| redis | Broker、结果与应用 Redis，认证 PING | queue |
| worker | Celery Prefork，inspect ping 指定 Worker | queue |
| beat | 独立调度，核查 PID 对应进程及调度文件 | queue |
| migrate | Postgres 健康后用迁移角色执行 Alembic，输出当前修订，失败退出非零 | database |

仅 Nginx 绑定宿主回环端口 8080。database 和 queue 为内部网络。实测 Worker 能解析 Redis 服务名，无法解析 PostgreSQL 服务名。Backend 和 Worker 等待 migrate 成功后启动。 [Compose 健康与启动顺序](https://docs.docker.com/compose/how-tos/startup-order/)

| 命名卷 | 内容 |
| --- | --- |
| postgres-data | PostgreSQL 集群及逻辑表 |
| redis-data | AOF 文件和 RDB 快照 |
| beat-data | 单实例 Celery Beat 调度状态 |

Redis DB 0/1/2 分别用于应用、Broker 和短期结果。启用 AOF 每秒同步，RDB 配置为 60 秒内有写入时保存，128 MB 上限使用 noeviction。结果与队列均不能替代 PostgreSQL 的业务状态。 [Redis 持久化机制](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)

## 配置和凭据

本地 .env 从示例填写四个独立随机口令。Postgres 初始化独立的 app_runtime 与 app_migrator。查询 pg_roles 确认两者都没有 SUPERUSER、BYPASSRLS、CREATEROLE 或 CREATEDB。只有 migrate 容器有迁移连接。Redis 口令写入容器权限受限的临时配置，健康检查使用 REDISCLI_AUTH。验收检查了日志，无原始 Redis URL 或本地口令。使用 config --quiet 可避免把插值后的配置打印到终端。生产配置应通过独立覆盖文件对接 Docker Secrets 或企业密钥系统，Postgres 可用其原生 *_FILE 入口，应用和 Redis 则由部署适配器读取挂载凭据。

## PostgreSQL、迁移与备份恢复

实测 UTF8。首次 Postgres 初始化只准备角色及 pgvector。已用普通迁移角色在 DBA 预装 0.8.6 的库上成功升级，重复运行 upgrade head 成功。在独立测试库，使用有扩展管理权限的身份验证了从未安装到创建扩展。迁移校验 0.8.x 与 public schema。降级保留扩展和依赖数据，避免删除 DBA 管理或已被数据引用的扩展。平台业务库只包含基础设施迁移。 [pgvector 项目文档](https://github.com/pgvector/pgvector)

脚本生成 pg_dump custom 格式，命名为数据库名、UTC 时间及随机后缀，JSON 旁文件记录时间、服务端和扩展版本。验收用独立样本表生成备份，并用 pg_restore 恢复到新测试库。样本向量 [1,2,3]、扩展版本及 PostgreSQL 重启后的数据均核对一致。恢复要求目标以 restore_test_ 开头且尚未存在。

~~~sh
python deploy/compose/postgres_backup.py backup travel
python deploy/compose/postgres_backup.py restore-test restore_test_manual <备份路径>
~~~

## Redis 持久化及后台任务

实测 Redis 写入后停止并重启，日志确认从 AOF 载入且键值恢复。另用 RDB 快照启动独立 Redis 实例读取同一键。Beat 独立调度，日志确认投递 system.health_check。

Worker 实测运行 celery.concurrency.prefork:TaskPool，并发 2。配置为 task_acks_late=true、task_acks_on_failure_or_timeout=true、task_reject_on_worker_lost=false 和 worker_prefetch_multiplier=1，默认软、硬超时分别为 10、15 秒。默认可见性 120 秒，故障验收缩短为 25 秒。重投时间还取决于 Kombu 的恢复扫描，实测约 100 秒后重投。 [Celery Redis 可见性配置](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)

| 故障实验 | 实测结果 |
| --- | --- |
| 任务开始后 SIGKILL 整个 Worker 容器，再启动 | 同一 Celery ID 1b9758d6-113e-4737-9bf2-28f1939b0ccb 与测试业务 ID 2f701664-e659-4177-aaa8-6e2366017243 完成。诊断计数为 2，证明可能重复执行 |
| Prefork 软超时 | 2 秒触发，结果为 FAILURE 和 EXECUTION_TIMEOUT |
| Prefork 硬超时 | 隔离探针忽略软超时信号，3 秒触发硬限制并记录 TimeLimitExceeded |
| 工作中发送 SIGTERM | 当前任务完成后容器退出，诊断计数为 1。重启后健康检查恢复 |

重投现象说明业务副作用仍需 PostgreSQL 的幂等凭证与对账。测试探针默认关闭，且生产环境不注册。

## 测试与操作

| 检查 | 结果 |
| --- | --- |
| Compose config、Dockerfile build、Nginx 语法 | 通过，前端构建仍有既有入口包体积警告 |
| Compose 服务健康 | frontend、backend、postgres、redis、worker、beat 均 healthy，migrate 退出码 0 |
| HTTP | /、/login、/api/v1/health/live、/ready、/redis（同一 health 前缀）均返回 200 |
| 后端 Pytest | 38 项通过 |
| Ruff | 后端与部署脚本检查及格式检查通过 |

~~~sh
docker compose config --quiet
docker compose build
docker compose up -d --wait
docker compose ps -a
docker compose logs --tail 100
docker compose logs migrate
docker compose down
~~~

down 停止并移除当前项目的容器及网络，保留命名卷。down -v 还会删除命名卷及其数据。已实测 down 后重新 up，恢复库样本仍为 [1,2,3]，迁移日志显示 20261202_01 (head)，就绪检查返回 200。故障脚本只能在隔离开发栈运行，使用 CELERY_DEPLOYMENT_PROBE=true 启用探针。交付时探针已关闭，visibility timeout 恢复为 120 秒，开发栈保留运行供人工验收。

## 遗留与 Git 状态

生产密钥平台和恢复时限需要独立验收。Python 3.12/3.13 CI 矩阵、Element Plus 按需加载和浏览器交互留到 2.7。业务表与业务恢复按后续阶段实施。

阶段 2.6 文件保留在 main 工作区待人工验收，未提交 Git，未进入 2.7。

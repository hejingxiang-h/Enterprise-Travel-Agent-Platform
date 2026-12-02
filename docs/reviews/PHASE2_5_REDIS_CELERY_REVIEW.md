# 第二阶段 2.5 Redis 与 Celery 验收

## 环境与代码范围

起始 Git 工作区干净。已核对根与 backend 的 AGENTS.md、总体架构、Harness 架构及阶段 2.4 验收。workers 原先为空，目录内无额外 AGENTS.md。新增 Redis 连接基础设施和独立 Worker 入口、Celery 工厂、任务基类及系统任务。同步更新应用生命周期、健康检查、环境示例和依赖锁文件。

| 组件 | 版本 |
| --- | --- |
| Redis 服务端 | 8.12.0，Windows 社区便携构建，仅用于本地验收 |
| Python / redis-py | 3.13.12 / 6.4.0 |
| Celery / Kombu / Billiard | 5.6.3 / 5.7.0 / 4.3.2 |
| Pytest / Ruff | 9.0.2 / 0.15.4 |

最初未发现 Redis 客户端或默认端口监听。便携包下载至 `backend/.venv/redis-local/runtime`，SHA-256 与发布记录一致。验收使用两个仅监听回环地址、启用随机口令的临时实例。一个提供 Broker 和结果后端，另一个供探针使用，以便单独验证断线。安装文件、日志和本地测试配置均在 Git 跟踪范围之外。 [Windows 便携包发布记录](https://github.com/redis-windows/redis-windows/releases/tag/8.12.0) · [Redis Windows 部署文档](https://redis.io/docs/latest/operate/oss_and_stack/install/install-redis/install-redis-on-windows/)

## 配置与连接管理

| 变量 | 用途与默认值 |
| --- | --- |
| REDIS_URL | 应用及系统任务的 Redis 端点，示例为空 |
| CELERY_BROKER_URL | 任务消息端点，示例为空 |
| CELERY_RESULT_BACKEND | 短期结果端点，示例为空 |
| REDIS_CONNECT_TIMEOUT / REDIS_SOCKET_TIMEOUT | 连接和读写超时，均默认 1 秒，最大 5 秒 |
| REDIS_MAX_CONNECTIONS | 应用与 Celery 各自连接池的限制配置，默认 20 |
| CELERY_RESULT_EXPIRES | 默认 3600 秒，允许 60～86400 秒 |
| CELERY_HEALTH_INTERVAL | Beat 的健康任务间隔，默认 60 秒 |

URL 从 Settings 读取并以 SecretStr 持有，支持 `redis://` 和 `rediss://`。TLS 客户端要求验证证书和主机名，部署侧证书链仍需实测。建议为应用、Broker 和结果采用独立逻辑 DB 或独立实例。FastAPI Lifespan 创建并关闭异步 Redis 池，探针遇到临时连接故障最多重试一次，认证失败直接返回错误。同步 Worker 的探针关闭本任务的 Redis 客户端，Celery 分别管理 Broker 和结果池。

`GET /api/v1/health/redis` 执行实际 PING，未配置返回 50304，连接失败返回 50305。综合 `ready` 要求 PostgreSQL 和 Redis 都可用，`live` 仅代表应用进程存活。

## 独立启动、发现与执行

在 backend 同步依赖并填好三个连接变量，然后在不同终端分别启动。下面为 Windows 本地验收命令。每套调度只运行一个 Beat 实例。

~~~powershell
uv sync --extra dev --locked
uv run --no-sync python -m app.workers worker --pool=solo --concurrency=1 --without-gossip --without-mingle --without-heartbeat
uv run --no-sync python -m app.workers beat --pidfile=
~~~

应用工厂自动发现 `app.workers.tasks`，注册 `system.health_check`。默认路由到 `travel.system`，Beat 按配置投递该任务，过期的周期消息按 Celery 策略废弃。Beat 状态文件位于 backend/.celery。HTTP 进程的 Lifespan 只管理应用资源。生产 Worker 池及其关闭、超时和被强制终止后的恢复需在目标环境验证。 [Celery Beat 单实例说明](https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html) · [Celery Worker 超时](https://docs.celeryq.dev/en/stable/userguide/workers.html#time-limits)

## 重试、超时和状态

任务参数经 Pydantic 校验，仅接受 `probe=redis`。任务 ID 使用 Celery UUID。每次执行记录开始与结束时间、技术状态、尝试序号和错误码。软、硬超时配置为 10 / 15 秒，Windows solo 验收实际使用 Redis I/O 超时约束执行，软超时分支通过注入异常验证。

| 条件 | 处理 |
| --- | --- |
| 短暂网络故障或依赖暂不可用 | 只读任务最多重试两次，退避 1 秒和 2 秒，重试沿用相同任务 ID |
| 认证、权限、参数或内部错误 | 立即失败并提供稳定错误码 |
| 执行期限用尽 | 记录 EXECUTION_TIMEOUT，终止此次执行，避免重复启动 |
| 副作用结果未知 | 记录 UNKNOWN_OUTCOME，进入对账。基础类禁止自动重放写入型动作 |

Celery 技术状态分别为 PENDING（未有可读状态，含结果过期）、STARTED（已开始）、RETRY（等待重试）、SUCCESS（执行成功）、FAILURE（执行失败）和 REVOKED（投递已撤销或过期）。Redis 结果有 TTL。业务状态、Outbox、执行凭证和 Harness Checkpoint 的权威数据由 PostgreSQL 保存。

## 幂等与失败隔离

当前任务仅执行 PING，重复投递可能重复探测，业务数据无副作用。队列启用延迟 ACK，预取为 1，Redis visibility timeout 为 120 秒。Celery 的成功结果去重仅覆盖同 ID、可识别的重复投递及结果仍在期限内的情况。未来有副作用的任务先按 tenant_id 与业务操作键读取 PostgreSQL 执行凭证，原子申请租约和 fencing token。已完成复用回执，未知先对账，同键异参拒绝。业务任务 ID、操作键和执行凭证独立于 Celery ID。

本阶段设计应用级失败隔离。认证、参数、权限、未知结果或重试耗尽均终止当前执行。当前可按 Celery ID 和结构化日志检查错误，结果过期后只依赖保留的日志。后续由业务调度层将终态写入 PostgreSQL 任务事件和失败待处理记录，关联 tenant_id、任务与 Outbox ID、Celery ID、错误码、尝试次数和凭证状态。人工操作先校验权限、租约和原动作结果，再提交审计与新的 Outbox 事件。重投沿用业务操作键。Redis Broker 的当前配置未提供原生 DLQ，本阶段没有自动人工重投入口。 [Celery Redis 投递行为](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)

## 日志、追踪与租户

独立入口复用结构化日志并关闭包含 Broker 地址的启动横幅，日志格式化器移除 Redis URL。任务日志使用 task_id、task_name、attempt、task_status、error_code 与时间，失败结果只包含安全错误码。系统探针没有租户参数或业务权限。后续 Worker 必须用经过校验的派发记录在 PostgreSQL 重建主体和权限，再使用可信 AuthenticatedTenant 与 RLS 事务，交给 Harness 验证恢复事件与 Checkpoint。队列中的任意 tenant_id 或用户字段无法直接赋权。

## 测试结果

| 检查 | 结果 |
| --- | --- |
| Pytest | 38 项通过，覆盖连接池参数、断线处理、任务注册、执行超时分支、权限与参数错误、有限退避、任务 ID、重复探测、日志脱敏与 HTTP 健康检查 |
| Ruff、格式、uv 锁文件与依赖完整性 | 通过 |
| 真实 Redis 探针 | HTTP 200 → 断线 503 → 重启后同一应用连接池恢复 200 |
| 真实 Celery Worker | Redis Broker 投递成功，结果 ID 与日志一致。验证无效参数立即失败，真实连接故障同一 ID 重试两次后 FAILURE |
| 真实结果后端和独立 Beat | 结果键带配置 TTL，Beat 独立投递并产生 Worker 结果，Worker 收到关闭指令后退出 |

## 遗留问题与 Git 状态

Docker 及目标平台的 Redis 持久化、TLS、ACL、Worker prefork 硬超时与强制终止恢复需在对应阶段验证。业务 Outbox、失败持久化、人工重投和断点恢复留待 Harness 与业务阶段。本次仅在 Windows solo 下实测消息链路。

本次变更在 main 工作区待人工验收，范围为后端、环境示例和本报告。前端与第一阶段设计保持原样，未提交 Git，未进入 2.6。

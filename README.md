# Enterprise Travel Agent Platform

企业差旅智能 Agent 平台。项目计划让员工通过自然语言发起差旅需求，核对企业政策，比较机票和酒店，提交申请，并在人工审批和预订确认后创建订单。

## 当前状态

**Evidence + Recovery 已完成隔离工程验收，待统一人工评审。** 当前 Alembic Head 为 `20261203_39`。真实 PostgreSQL 专项 94 项通过，后端全量回归 320 项通过，16 项降级用例为 NOT_RUN。真实供应商、生产 Evidence、生产对账和 IAM/KMS 仍待上线验证。[阶段验收](PHASE_ACCEPTANCE.md) · [测试证据](docs/reviews/PHASE_B_2_2_2_EVIDENCE_RECOVERY_TEST_EVIDENCE.md)

## Docker Compose 本地启动

Windows 使用已启动的 Docker Desktop、WSL 2 后端和 Linux 容器模式。其他平台可使用 Docker Engine 和 Compose 插件。用 `docker info`、`docker compose version` 核对服务可用。容器模式由镜像提供 Node 和 Python；宿主机单独开发需要下文列出的运行时。

首次在仓库根目录复制 `.env.example` 为 `.env`，填写四个独立随机的 `COMPOSE_*_PASSWORD`，Redis 口令仅使用字母、数字、横线和下划线。此配置用于本地开发。

```sh
docker compose config --quiet
docker compose build
docker compose up -d --wait
docker compose ps -a
docker compose logs migrate
```

打开 [本地工作台](http://127.0.0.1:8080/) 或 [就绪检查](http://127.0.0.1:8080/api/v1/health/ready)。`migrate` 成功后退出，其余六项服务应通过健康检查。停止并移除容器用 `docker compose down`，命名卷保留。使用 `docker compose down -v` 会同时删除 PostgreSQL、Redis 和 Beat 数据卷。

### 日常运维与恢复

- 日常启动用 `docker compose up -d --wait`。代码或依赖变更后可加 `--build`。暂停服务用 `docker compose stop`。查看日志用 `docker compose logs --tail 100`，可在命令末尾指定 `backend`、`worker` 或 `migrate`。
- Compose 启动时由独立 `migrate` 服务执行 `alembic upgrade head` 并输出当前修订。检查历史用 `docker compose logs migrate`。手动应用迁移前，审查 SQL 并确认已备份目标库。
- PostgreSQL 备份用 `python deploy/compose/postgres_backup.py backup travel`，其中 `travel` 为数据库名。脚本输出备份归档路径及版本元数据。
- 用 `python deploy/compose/postgres_backup.py restore-test restore_test_manual <归档路径>` 恢复到一个尚不存在的验收库。检查修订、扩展、记录量和查询结果后再制定正式恢复窗口。
- Redis 常规恢复用 `docker compose restart redis`，基于原卷加载 AOF。检查 Redis 日志、健康状态及业务方允许核对的键。验证 RDB 时，从快照副本启动独立实例并核对内容，保留原卷。
- 若页面无法访问，先检查 Docker 引擎和 `COMPOSE_FRONTEND_PORT`，再检查 frontend 的端口映射。若就绪返回 503，查看 backend、postgres 和 redis 的健康状态。已有卷的数据库角色口令需要通过受控改密流程轮换，修改 `.env` 只会改变容器后续使用的配置。

| 环境变量 | 用途 |
| --- | --- |
| `COMPOSE_DB_NAME`、`COMPOSE_FRONTEND_PORT` | 本地数据库名和入口端口，默认 `travel` 和 `8080` |
| `COMPOSE_POSTGRES_PASSWORD`、`COMPOSE_APP_RUNTIME_PASSWORD`、`COMPOSE_APP_MIGRATOR_PASSWORD` | 分别用于数据库管理、API/Worker 和迁移 |
| `COMPOSE_REDIS_PASSWORD` | Redis 应用、Broker 和结果后端认证 |
| `CELERY_DEPLOYMENT_PROBE`、`CELERY_VISIBILITY_TIMEOUT` | 隔离验收探针默认关闭，可见性默认 120 秒 |
| `DATABASE_URL`、`DATABASE_MIGRATION_URL`、`REDIS_URL`、`CELERY_BROKER_URL`、`CELERY_RESULT_BACKEND` | 宿主机单独运行依赖时的连接配置 |
| `VITE_API_BASE_URL` | 前端公开 API 前缀，默认 `/api`，Compose 由 Nginx 同源代理 |

## 技术栈与目录

前端采用 Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router 和 Axios，使用 ESLint 与 Prettier 检查代码。后端采用 Python、FastAPI、Uvicorn 和 Pydantic，使用 SQLAlchemy 2.x 与 asyncpg 连接 PostgreSQL，通过 Alembic 管理迁移。异步任务使用 Celery 与 Redis。依赖由 uv 管理，测试使用 Pytest 与 HTTPX，代码检查使用 Ruff。Agent 计划使用 LangGraph 和 LangChain，配合 Tool Gateway 和 MCP。可观测性计划采用 OpenTelemetry、Langfuse、Prometheus 和 Grafana。

| 路径 | 职责 |
| --- | --- |
| `frontend/` | 页面、路由、状态、HTTP 客户端和前端测试 |
| `backend/` | 模块化单体应用、Worker、迁移和后端测试 |
| `mcp-servers/` | 独立 Mock MCP 服务目录 |
| `tests/` · `deploy/` | 端到端测试与夹具，以及本地部署和遥测配置 |
| `docs/` · [AGENTS.md](AGENTS.md) | 设计、评审及全局开发规范 |

## 本地运行前端

使用 Node.js 22.13 或更高的 22.x 版本，或 Node.js 24 及以上。已在 Node.js 24.22.3 和 npm 10.5.2 下验证。先用 `node --version` 检查当前终端使用的版本。

```sh
cd frontend
npm ci
npm run dev
```

保持终端运行，打开 Vite 输出的地址，默认是 [工作台](http://localhost:5173/) 和 [登录占位页](http://localhost:5173/login)。页面统计和最近任务使用标记的演示数据。启动演示无需配置后端或凭据。

在 `frontend/` 目录可运行 `npm run build`、`npm run type-check`、`npm run lint` 和 `npm run format:check`。生产构建完成后，运行 `npm run preview`，默认在 [本地预览](http://localhost:4173/) 查看。

浏览器联调前先启动 Compose，再从 `frontend/` 运行 `npx playwright install chromium` 和 `npx playwright test tests/integration.spec.ts`。默认访问 `http://127.0.0.1:8080`，可通过 `TEST_BASE_URL` 指定联调地址，或设置 `TEST_BROWSER_CHANNEL=msedge` 使用本机 Edge。

## 本地运行后端

准备 Python 3.12 或更高版本及 uv。阶段 2.3 在 Python 3.13.12 和 uv 0.13.12 上验证。

```sh
cd backend
uv sync --extra dev --locked --no-python-downloads
uv run --no-sync python -m app.main
```

默认监听 `127.0.0.1:8000`。可访问 [Swagger UI](http://127.0.0.1:8000/docs)、[存活检查](http://127.0.0.1:8000/api/v1/health/live)、[就绪检查](http://127.0.0.1:8000/api/v1/health/ready) 和 [Redis 检查](http://127.0.0.1:8000/api/v1/health/redis)。就绪检查要求 PostgreSQL 查询与 Redis PING 均成功，依赖未配置或不可用时返回 503。Windows 项目内 uv 的调用方式见 [后端验收报告](docs/reviews/PHASE2_3_BACKEND_REVIEW.md)。

在 `backend/` 目录运行 `uv run --no-sync pytest`、`uv run --no-sync ruff check .` 和 `uv run --no-sync ruff format --check .` 可复核测试与代码质量。

### 数据库配置与迁移

参照 [环境变量示例](.env.example) 配置运行时的 `DATABASE_URL` 和独立的 `DATABASE_MIGRATION_URL`。两者均支持 `postgresql://` 和 `postgresql+asyncpg://`。应用使用普通数据库角色，执行扩展迁移需使用具备对应授权的角色。

在 `backend/` 运行 `uv run --no-sync alembic upgrade head --sql` 可离线预览。确认目标数据库支持 pgvector 并审查 SQL 后，运行 `uv run --no-sync alembic upgrade head` 应用迁移。阶段 2.4 的迁移启用 pgvector，业务表将在后续阶段创建。 [数据库验收报告](docs/reviews/PHASE2_4_DATABASE_REVIEW.md)

### Redis、Worker 与 Beat

参照 [环境变量示例](.env.example) 设置 `REDIS_URL`、`CELERY_BROKER_URL` 与 `CELERY_RESULT_BACKEND`。在 Windows 从 `backend/` 打开两个终端，分别执行下面的 Worker 和 Beat 命令。每套调度只运行一个 Beat。

```powershell
uv run --no-sync python -m app.workers worker --pool=solo --concurrency=1 --without-gossip --without-mingle --without-heartbeat
uv run --no-sync python -m app.workers beat --pidfile=
```

Beat 默认每 60 秒投递一次只读 `system.health_check`，结果默认保留 3600 秒。Redis 结果记录用于短期执行查询，业务任务状态由 PostgreSQL 持久化。 [Redis 与 Celery 验收报告](docs/reviews/PHASE2_5_REDIS_CELERY_REVIEW.md)

## 阶段更新日志

按阶段从新到旧记录已交付的内容。后续计划见[开发路线图](docs/DEVELOPMENT_ROADMAP.md)。

后续评审 ZIP 和原始验收日志保存在本地，仓库保留源码、测试、评审 Markdown 和复现脚本。

### Evidence + Recovery · 证据登记、接管与对账

- Migration 32～39 建立证据、待办与回执存储，交付独立验签、受限登记、Recovery 领取与过期接管，以及重试历史。
- 隔离只读查单支持可信成功和封存拒绝归约，证据不足时保持 UNKNOWN。人工审批按独立身份申请、批准和执行，并保留撤销与消费审计。
- 在临时 PostgreSQL 验证锁竞争、重复回执读回、子进程崩溃回滚和非空历史库前向升级。[工程评审](docs/reviews/PHASE_B_2_2_2_EVIDENCE_RECOVERY_REVIEW.md)

### 阶段 B.2.2.2-4 · 可信授权与执行内核

- M24～M29 交付权威事实发布、版本切换与撤销、人工审批、不可变 Execution Decision、Ed25519 Proof 签发及独立验签。
- M30～M31 交付许可原子消费、持久回执、受控 Mock HTTP 发送及 Attempt 关闭。真实 HTTP 验证覆盖成功、明确拒绝、响应丢失和超时；未知结果冻结自动重派。
- 隔离环境完成空库及非空历史库前向升级验证。工程评审入口见 [执行内核报告](docs/reviews/PHASE_B_2_2_2_4_EXECUTION_KERNEL_REVIEW.md)，恢复工程上下文从 [项目状态](PROJECT_STATE.md) 和 [当前任务](CURRENT_TASK.md) 开始。

### 阶段 B.2.2.2-4.2-A · 可信业务快照与供应商请求编译

- Migration 23 新增不可变业务快照、编译产物及生产者与连接器权限边界。实现原业务对象 HMAC 复核、连接器版本绑定和隔离请求规范化。
- 验证空库部署、历史升级、Worker 凭据隔离及 PostgreSQL 权限。最终专项 70 项、后端回归 236 项通过，16 项降级测试记为 NOT_RUN。 [测试证据](docs/reviews/PHASE_B_2_2_2_4_2_A_TEST_EVIDENCE.md)

### 阶段 B.2.2.2-4.2 与 4.2-PRE · 许可消费前置审计

- 完成许可消费前置权限与锁行为审计，明确可信业务快照、请求编译、审批及授权证明的交接契约。许可消费仍待后续实施。 [前置审计](docs/reviews/PHASE_B_2_2_2_4_2_PRE_REVIEW.md)

### 阶段 B.2.2.2-4.1 · Gateway Lease 与 Attempt 预约

- Migration 22 新增受限 Lease 领取、续期、接管及预约函数。Ledger 版本和代次、RESERVED Attempt、审计 Event 和 APPLIED 命令在同一事务提交。
- 预约专项 24 项、全回归 212 项通过，16 项降级相关用例记为 NOT_RUN。 [验收报告](docs/reviews/PHASE_B_2_2_2_4_1_ATTEMPT_RESERVATION_REVIEW.md)

### 阶段 B.2.2.2-3 · Permit Command

- Migration 21 增加受限命令签发和按原版本查询，保留既有 Attempt 的历史身份。完成数据库级幂等和 AUTH-01 锁后有效期复核。 [验收报告](docs/reviews/PHASE_B_2_2_2_3_PERMIT_COMMAND_REVIEW.md)

### 阶段 B.2.2.2-2.1 · 受限授权管理闭环

- Migration 20 补齐 Recovery 与 Verifier 主体、Verifier Grant 和 Provider 信任目录管理。 [验收报告](docs/reviews/PHASE_B_2_2_2_2_1_AUTHORIZATION_CLOSURE_REVIEW.md)

### 阶段 B.2.2.2-2 · 受限写入基础

- Migration 19 建立受限授权表、FORCE RLS、最小权限和 Recovery Grant 接口。 [验收报告](docs/reviews/PHASE_B_2_2_2_2_RESTRICTED_WRITE_FOUNDATION_REVIEW.md)

### 阶段 B.2.2.2-1.1 · Worker 运行时安全加固

- 普通 Celery Worker 移除 app_runtime 和迁移凭据，网络仅连接 Redis 队列；FastAPI 与 Relay 保留各自的数据库身份。
- 独立 Compose 验证 Worker、FastAPI、Relay 和 Beat，后端回归 182 项通过，16 项降级相关用例保留为 NOT_RUN。 [安全评审](docs/reviews/PHASE_B_2_2_2_1_1_RUNTIME_SECURITY_REVIEW.md) · [评审 ZIP](PHASE_B_2_2_2_1_1_RUNTIME_SECURITY_REVIEW_PACKAGE.zip)


### 阶段 B.2.2.2-1 · PostgreSQL 工程基线

- 在隔离 PostgreSQL 验证 Migration 18、真实角色、RLS、三个 Attempt 读接口、双连接锁和连接池租户上下文。最终专项 15 项通过，后端回归 171 项通过，16 项 NOT_RUN。 [基线报告](docs/reviews/PHASE_B_2_2_2_1_POSTGRESQL_BASELINE_REVIEW.md) · [评审 ZIP](PHASE_B_2_2_2_1_POSTGRESQL_BASELINE_FINAL_PACKAGE.zip)

### 阶段 3.3-C.3.2-B.2.2.2 · Attempt 只读仓储与写入契约

- Migration 18 新增按 Permit、Ledger 或当前代次查询的三个受限函数，验证 Task 授权、租户隔离、FORCE RLS 和安全降级。
- Mock Fixture Loader 增加 JSON Schema 与版本校验。全量 Pytest 172 项通过，真实 PostgreSQL Attempt 专项 1 项通过。
- V3 FINAL 归档统一锁顺序、历史兼容与权限边界。写入实施待审批。 [只读评审 ZIP](PHASE3_3_C_3_2_B_2_2_2_REVIEW_PACKAGE.zip) · [最终设计 ZIP](PHASE3_3_C_3_2_B_2_2_2_WRITE_DESIGN_FINAL_PACKAGE.zip)

### 阶段 3.3-C.3.2-B.2.2.1 · 副作用台账仓储

- Migration 17 增加受限台账创建与查询函数。新建 PENDING 台账与首条 CREATED 审计在同一事务提交，重复请求复用原台账。
- 新增独立 Mock 数据目录、Schema 与测试 Fixture Loader。
- 全量 Pytest 166 项通过，真实 PostgreSQL 台账仓储专项 3 项通过。 [验收报告](docs/reviews/PHASE3_3_C_3_2_B_2_2_1_LEDGER_REVIEW.md) · [评审 ZIP](PHASE3_3_C_3_2_B_2_2_1_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.3.2-B.2.1 · 操作意图仓储

- 交付 Operation Intent Repository、Schema 和 Migration 16 的受限数据库接口。支持并发创建、精确修订恢复与 Registry 绑定。
- 创建、恢复和绑定分别核对契约版本。验证历史意图在密钥轮换后仍可恢复，错误版本或缺失的历史契约会被拒绝。
- 全量 Pytest 163 项、真实 PostgreSQL 专项 6 项通过。 [验收报告](docs/reviews/PHASE3_3_C_3_2_B_2_1_INTENT_REVIEW.md) · [评审 ZIP](PHASE3_3_C_3_2_B_2_1_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.3.2-B.1 · 业务副作用台账数据库基础

- 交付 Operation Intent、Side Effect、Attempt、Event、Gateway Principal 和 Gateway Lease 六个 ORM，以及 Migration 15。落实复合外键、RLS 和最小角色权限。
- 在数据库中强制 Intent、Registry 和 Side Effect 的源 Event 一致。验证历史错配拒绝升级、非空台账拒绝降级及空表迁移往返。
- 全量 Pytest 156 项、真实 PostgreSQL 专项 3 项通过。保留复验日志和 B.2 执行授权交接。 [验收报告](docs/reviews/PHASE3_3_C_3_2_B_1_FOUNDATION_REVIEW.md) · [评审 ZIP](PHASE3_3_C_3_2_B_1_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.3.2-A · 业务副作用台账设计

- 定义业务操作身份、不可变请求指纹、台账状态机与供应商重试契约。外部结果未知时冻结重放并转对账。
- 完成 Migration 15 约束草案，补齐 Receipt 与 Task、Intent 与 Registry 的复合外键，明确历史数据预检和回滚条件。
- 确定 Gateway 独立租约、每实例每租户的登录映射和全局锁顺序。测试矩阵待实施验证。 [设计评审](docs/reviews/PHASE3_3_C_3_2_A_DESIGN_REVIEW.md) · [评审 ZIP](PHASE3_3_C_3_2_A_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.3.1 · 幂等键注册中心

- 增加稳定操作键、版本化 HMAC-SHA256 请求指纹和租户范围内的唯一约束。同键同参返回原登记，同键异参拒绝。
- Migration 14 加入 Task 归属校验和降级数据保护。有登记数据时拒绝降级，空表可完成迁移往返。
- 全量 Pytest 153 项、真实 PostgreSQL 专项 9 项通过，覆盖 RLS、角色权限及 2、10、100 个并发请求。 [验收报告](docs/reviews/PHASE3_3_C_3_1_IDEMPOTENCY_REVIEW.md) · [技术评审包](PHASE3_3_C_3_1_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.2 · 消费回执与完成证据

- 新增回执持久化、重复消费识别和状态 CAS。通过真实 PostgreSQL 验证 2 个和 10 个 Worker 并发登记时，同一事件只创建一条回执。
- 新增迁移 12 和 13，实施租户隔离、专用角色、完成证据复合外键及引用保护。验证不同 Worker 的状态推进边界和单实例指标隔离。
- 全量 Pytest 135 项、回执专项 8 项通过。保留迁移往返、RLS、并发及早期失败证据。 [验收报告](docs/reviews/PHASE3_3_C_2_RECEIPT_REVIEW.md) · [技术评审包](PHASE3_3_C_2_REVIEW_PACKAGE.zip)

### 阶段 3.3-C.1 · Worker 消费入口与身份验证

- 交付隔离 Celery 消费入口。复用 Relay 消息契约，校验 Celery 任务 ID 与原事件 ID，使用专用数据库角色和既有 Locator 验证事件及租户。
- 增加独立 Redis 端点白名单和实例 ID 启动校验。明确入口返回后清理 TenantContext 的交接规则，新增 Worker 模块开发规范。
- 在真实 PostgreSQL、Redis 和 Celery 测试合法消息、跨租户拒绝、Broker 身份不匹配及数据库中断。全量 Pytest 111 项通过，Ruff 通过，未新增 Migration。 [架构设计](docs/architecture/harness/WORKER_RUNTIME_DESIGN.md) · [验收报告](docs/reviews/PHASE3_3_C_1_WORKER_ENTRY_REVIEW.md) · [技术评审包](PHASE3_3_C_1_REVIEW_PACKAGE.zip)

### 阶段 3.3-B · Outbox Relay

- 交付独立 Relay、并发领取和租约令牌、持久发布预约、Celery/Redis 派发及未知结果恢复。新增全局事件 ID 唯一约束和受限数据库函数，保留租户复合主键。
- 实现带独立角色、审批、幂等和审计的人工重排。重排沿用原事件 ID，并保留历史预约与失败记录。
- 真实 PostgreSQL、Redis 和隔离 Compose 验证 Lease 并发失败回写、优雅停机、强制终止后接管及 Broker 故障。全量 Pytest 93 项通过，Redis 专项复跑 3 项通过。
- 归档 25 个验收条目。消费回执及补偿留到 3.3-C，长期容量与吞吐单独验收。 [最终验收报告](docs/reviews/PHASE3_3_B_RELAY_REVIEW.md) · [故障复验报告](docs/reviews/PHASE3_3_B_FAILURE_TEST_REPORT.md) · [技术评审包](PHASE3_3_B_REVIEW_PACKAGE.zip)

### 阶段 3.3-A · Transactional Outbox

- 接入任务创建事务，重复命令只保留一份任务、事件和首次派发意图。
- 迁移 `20261203_03` 落地租户复合约束、RLS/FORCE RLS 和最小权限。验证了既有数据库升级、隔离库升降级及三类故障回滚。
- 真实 PostgreSQL 上 67 项 Pytest 全部通过，Ruff 通过。 [验收报告与执行证据](docs/reviews/PHASE3_3_A_OUTBOX_REVIEW.md)

### 阶段 3.2 · Task State Kernel

- 新增六个任务 API，支持创建、查询、分页、暂停意图、恢复意图和取消。事务内提交任务状态、事件及命令回执。
- 通过迁移 `20261203_02` 落地租户复合键、任务 RLS/FORCE RLS 和运行角色权限。实测升级、降级、再升级及有数据时拒绝降级。
- 在真实 PostgreSQL 验证命令去重、双连接 CAS、跨租户隔离与断连恢复。61 项 Pytest 全部通过，Ruff 通过。 [技术验收报告与复跑说明](docs/reviews/PHASE3_2_TASK_STATE_KERNEL_REVIEW.md)

#### 阶段 3.2 补充技术验收

- 真实 FastAPI 和 PostgreSQL 验证暂停、恢复及执行中取消均返回 HTTP 200，恢复后仍为 `PAUSED`，执行中取消后进入 `CANCELLING`。
- `app_runtime` 在租户 B 的事务中直接按租户 A 的任务 ID 查表，返回 0 行。全量 Pytest 63 项通过，Ruff 通过。
- 明确生产身份、`input_ref` 资源授权、事件审计、分页和 Outbox 的后续验收要求。 [补充验收报告](docs/reviews/PHASE3_2_TASK_STATE_KERNEL_REVIEW.md#补充技术验收与后续边界)

### 阶段 3.1 · Agent Harness 架构与状态机设计

- 明确 Harness 与 LangGraph 的职责，设计业务任务、Agent Run、Tool Call 和审批四套状态机。
- 补充正常执行、审批恢复和 Worker 崩溃接管时序，定义 Outbox、租约、Fencing Token、业务幂等、未知结果对账及 PostgreSQL 检查点的边界。
- 补齐租户隔离、核心数据模型与 3.2～3.8 验收计划。 [Harness 架构](docs/architecture/HARNESS_ARCHITECTURE.md) · [阶段 3.1 验收报告](docs/reviews/PHASE3_1_HARNESS_DESIGN_REVIEW.md)

#### 阶段 3.1 V1.2 · Harness 设计最终修订

- 对齐 ER 图、数据字典和 SQL 示例，统一租户唯一约束及任务命令的 `actor_id`。
- 细化旧 Worker 延迟发送的处理。若无法排除旧 Gateway 外发或在途请求，即使查单为空，也须冻结意图并继续对账。
- 增加预算与状态组合测试、3.6 和 3.8 故障验收，以及 3.2 人工技术验收材料要求。 [V1.2 最终评审报告](docs/reviews/PHASE3_1_FINAL_REVIEW_V1_2.md)

#### 阶段 3.1 V1.1 · Harness 设计深度评审修订

- 区分全局制品与租户发布，明确跨任务凭证复用条件、Checkpoint 发布和异常隔离，以及 RLS 与 Saver 的验收边界。
- 补齐六个任务 API、幂等与 CAS 契约和五层预算。将审批决定、报价有效期与外部执行许可分开，并明确 Skill 内每次工具调用均经 Tool Gateway。
- 为 3.4 增加 LangGraph/Saver 版本锁定和安全 PoC 门槛。 [V1.1 修订验收报告](docs/reviews/PHASE3_1_HARNESS_DESIGN_REVIEW_V1_1.md)

### 阶段 2.7 · 全工程联调

- 通过真实就绪接口联通 Dashboard、Axios、Nginx 与 FastAPI，增加可重复的浏览器验收。
- Element Plus 按页面导入并保留路由懒加载，入口 JS 从 1,070.77 kB 降至 113.19 kB，Gzip 从 353.54 kB 降至 44.37 kB。
- 修复 Redis 原地重启失败，验证 Compose 启停后数据卷保留、PostgreSQL 备份恢复和 Prefork 故障处理。
- 提交 `643341b` 推送后触发 GitHub Actions。Python 3.12 和 3.13 均通过锁定依赖安装、Pytest、Ruff lint、格式检查和 FastAPI 应用导入。 [Python 3.12 Job](https://github.com/hejingxiang-h/Enterprise-Travel-Agent-Platform/actions/runs/47003084806/job/143900759329) · [Python 3.13 Job](https://github.com/hejingxiang-h/Enterprise-Travel-Agent-Platform/actions/runs/47003084806/job/143900759748)
- 部署、恢复及回归结果详见 [全工程联调验收报告](docs/reviews/PHASE2_7_INTEGRATION_REVIEW.md)。

### 阶段 2.6 · Docker Compose 容器化部署

- 使用 Node 和 Nginx 多阶段镜像交付前端，后端、Worker、Beat 和迁移复用非 root Python 镜像。
- 独立迁移支持 DBA 预装或由迁移创建的 pgvector，降级保留扩展。PostgreSQL、Redis 与 Beat 使用命名卷。
- 提供备份与隔离恢复脚本、Redis 持久化和 Worker 故障实验。 [容器化验收报告](docs/reviews/PHASE2_6_DOCKER_REVIEW.md)

#### 阶段 2.6 补充修订 · Worker 数据库访问与 Prefork 故障验证

- Worker 仅接入数据库和队列网络，通过 `app_runtime` 访问 PostgreSQL。实测普通建表、临时建表和切换迁移角色均被拒绝。
- 主动断开验收连接后，Worker 释放 Session 并成功重连。复用连接时未残留前一个任务的租户上下文。
- 单独终止 Prefork 子进程后，默认策略只执行一次并记录失败；任务级重投以相同的 Celery ID 和测试业务 ID 执行两次后成功。主进程持续运行，全局重投策略保持关闭。
- Compose 校验、6 个常驻服务健康检查、38 项 Pytest 和 Ruff 检查通过。 [补充修订验收报告](docs/reviews/PHASE2_6_DOCKER_REVISION_REVIEW.md)

### 阶段 2.5 · Redis 与 Celery

- 接入 Redis 连接池、依赖健康检查，以及独立运行的 Celery Worker 和 Beat。
- 注册只读系统探针，加入任务 ID、执行日志、有限重试和结果 TTL，明确失败隔离与业务幂等的职责。
- 38 项测试通过。使用 Redis 8.12.0 和 Celery 5.6.3 实测断线恢复、投递、重试耗尽、结果 TTL 和独立调度。 [Redis 与 Celery 验收报告](docs/reviews/PHASE2_5_REDIS_CELERY_REVIEW.md)

### 阶段 2.4 · PostgreSQL 数据库基础设施

- 接入 SQLAlchemy 异步连接池、请求级 Session、独立迁移连接和 PostgreSQL 就绪探针。
- 增加 pgvector 版本检查、向量类型、可回滚的扩展迁移，以及事务级租户上下文和 RLS 模板。
- 24 项测试和 Ruff 检查通过。用真实 PostgreSQL 验证迁移升级与回滚、跨租户读写隔离和连接复用时的上下文清理。 [数据库验收报告](docs/reviews/PHASE2_4_DATABASE_REVIEW.md)

### 阶段 2.3 · FastAPI 后端基础工程

- 搭建应用工厂、版本化路由、Lifespan、Settings 和 OpenAPI，使用 `pyproject.toml` 与 `uv.lock` 管理依赖。
- 加入统一响应与异常处理、CORS、Request ID、结构化日志和请求耗时记录。提供应用存活与就绪检查。
- 14 项 Pytest 测试、Ruff 和依赖检查通过。使用 Uvicorn 实测两个健康接口均返回 200。 [后端验收报告](docs/reviews/PHASE2_3_BACKEND_REVIEW.md)

### 阶段 2.2 · Vue 3 前端工程

- 初始化 Vue 3、Vite 和 TypeScript strict，集成 Element Plus、Pinia 与 Vue Router，并加入 ESLint、Prettier 和 npm 锁文件。
- 增加工作台、登录占位页、标注为演示数据的业务统计和最近任务。预留会话校验入口，统一 Axios 请求配置与错误处理。
- 通过构建、类型、Lint 和格式检查，并核对本地 HTTP 预览及三层 AGENTS.md 加载。 [前端验收报告](docs/reviews/PHASE2_2_FRONTEND_REVIEW.md)

### 阶段 2.1 · 项目骨架与开发规范

- 建立前端、后端、Mock MCP、测试和部署目录，保留模块化单体的后端发布边界。
- 新增 10 份全局及模块级 AGENTS.md、Git 忽略规则和安全环境变量示例。
- 核对前端、Agent、Harness 和 RAG 四个开发场景的规范继承。 [骨架验收报告](docs/reviews/PHASE2_1_PROJECT_SKELETON_REVIEW.md)

### 第一阶段 V1.2 · 最终设计修订

- 细化预算流水与申请的同租户一致性约束、向量维度校验和按模型版本隔离的索引。
- 明确 MVP 与企业级扩展边界，将 Mock 政策检索切换为真实 RAG 后的完整回归纳入路线图。 [V1.2 最终评审](docs/reviews/PHASE1_FINAL_REVIEW.md)

### 第一阶段 V1.1 · 架构评审修订

- 补齐预算流水、历史汇率、任务事件、工具路由、审批意图和文档处理任务。
- 细化租户约束、审批步骤、Checkpoint 目录与 Saver 分工，补充 MCP 出站安全及模型网关的数据处理规则。 [V1.1 架构评审](docs/reviews/PHASE1_ARCHITECTURE_REVIEW.md)

### 第一阶段 V1.0 · 初版需求与架构设计

- 定义企业差旅 MVP、用户角色和核心流程，确定模块化单体、Agent Harness、Tool Gateway、RAG 及评测的职责。
- 编写初版数据库设计、项目目录、15 阶段路线图和架构决策索引。 [产品需求](docs/requirements/PRD.md) · [总体架构](docs/architecture/SYSTEM_ARCHITECTURE.md)

## MVP 计划

员工提出差旅需求 → 检索政策与校验规则 → 查询机票和酒店 → 确认方案并提交申请 → 人工审批 → 再次确认预订 → 创建 Mock 订单 → 查询任务结果与 Trace。

首版计划采用一个主 Agent、约 15 个 Mock Tools、2 个 Mock MCP Server、4 个基础 Skill，并建立 100 条评测用例。政策知识库支持 PDF、Word 和图片 OCR。火车票、订单取消、完整费用、Excel、真实供应商、支付、自动退款和复杂多级审批属于后续扩展。

## 第一阶段交付

| 文档 | 内容 |
| --- | --- |
| [产品需求](docs/requirements/PRD.md) | 用户角色、差旅流程、MVP 边界与验收条件 |
| [总体架构](docs/architecture/SYSTEM_ARCHITECTURE.md) | 模块化单体、多租户隔离、模块依赖与安全边界 |
| [Agent Harness](docs/architecture/HARNESS_ARCHITECTURE.md) | 任务状态、执行保护、人工审批、检查点与恢复 |
| [注册中心](docs/architecture/REGISTRY_ARCHITECTURE.md) · [政策知识库](docs/architecture/RAG_ARCHITECTURE.md) | Tool Gateway、工具路由、政策证据与结构化规则 |
| [可观测性与评测](docs/architecture/OBSERVABILITY_AND_EVALUATION.md) | Trace、Span、Metrics 和独立 Agent Evaluation |
| [ER 图](docs/database/ER_DIAGRAM.md) · [数据字典](docs/database/DATA_DICTIONARY.md) | 44 张逻辑表、租户约束、预算一致性与向量索引边界 |
| [项目目录](docs/architecture/PROJECT_STRUCTURE.md) · [开发路线图](docs/DEVELOPMENT_ROADMAP.md) · [ADR 索引](docs/decisions/ADR_INDEX.md) | 目录和开发约定、15 个阶段及其验收关卡、架构决策 |
| [V1.1 评审](docs/reviews/PHASE1_ARCHITECTURE_REVIEW.md) · [V1.2 最终评审](docs/reviews/PHASE1_FINAL_REVIEW.md) | 修订记录、静态检查结果及待验证事项 |

第一阶段文档提交为 [`693fc98`](https://github.com/hejingxiang-h/Enterprise-Travel-Agent-Platform/commit/693fc98fe9751e5e6bdbe01cfb6415b257c932fa)，包含产品需求、总体与专项架构、数据库设计、路线图、ADR 和两份评审记录。

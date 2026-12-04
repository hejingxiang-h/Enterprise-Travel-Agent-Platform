# PHASE B.2.2.2-1.1 Runtime Security Boundary Hardening

## 修复范围

修复前，compose.yaml 同时给 backend 和普通 Celery Worker 注入 COMPOSE_APP_RUNTIME_PASSWORD。共享入口将其转换为 app_runtime DATABASE_URL；Worker 可持有该值，即使非生产数据库探针未运行。Beat 只依赖 Redis；Relay 使用独立数据库角色。前阶段已实测任意 SQL 的 app_runtime 会话可设置 app.tenant_id，Task RLS 因此依赖可信服务端的事务级上下文。本轮保留该测试及边界说明。

修复后，普通 Worker 不注入数据库密码、数据库名、连接池或迁移配置，只连接 queue 网络并只依赖 Redis。Beat 同样显式声明无数据库。共享 Docker 入口在 Redis-only 服务发现数据库 DSN、密码或受支持的凭据文件变量时拒绝启动，错误消息不带配置值。Celery 工厂拒绝显式普通及迁移数据库配置，CLI 与默认工厂不读取共享 .env。Compose 的 .env 用于变量替换；worker/beat 无 env_file、数据库 secret 或凭据挂载。Worker 没有卷挂载，Beat 只持有调度状态目录。部署测试启用旧 probe 开关，凭据隔离仍然成立。

| 服务 | 实际连接身份与边界 |
| --- | --- |
| FastAPI backend | 保留可信进程的 app_runtime，数据库访问经应用工厂、独立 Session 与事务租户；无迁移 DSN |
| 普通 Celery Worker | Redis Broker、结果后端和健康任务；不持数据库身份、没有数据库网络。独立受限入口与普通 Worker 不共用配置 |
| Beat | Redis，按期调度既有健康任务，无数据库配置 |
| Relay | 隔离测试 profile 继续使用 relay_service 和独立 Broker 配置；数据库与队列网络均保持 |
| Migration / bootstrap | 仅已隔离的迁移和基础配置服务使用 app_migrator 或初始化角色，普通 Worker 无法切换为这些身份 |
| 既有专用消费入口 | worker_dispatch_service 继续通过现有 Locator 与入口配置使用，普通 Worker 不持有专用 LOGIN 密码。现有角色只接受受限定位，不新增 DML 或授权 |

旧的 system.deployment_database_probe 曾用共享 DSN 做 PostgreSQL 断连和 DDL 权限诊断。它只在非生产探针开关下注册，本阶段不改变其开关。当前普通 Worker 不再有 DSN，故旧探针不能作为数据库验收入口。若将来要运行专用诊断，须按获批角色另行部署与验收，不恢复通用凭据或扩权。

## 生产身份认证与剩余风险

TaskPrincipal 仍仅来自 request.state 的服务端注入，缺少类型匹配主体时返回 401。未找到正式身份供应商适配器或租户成员服务，因此保留默认拒绝，生产认证、签名/时效/issuer/audience、成员撤销和真实生产用户授权全链路均为 NOT_RUN。APP 用户/租户目录模型与 Task 主体模型不等于认证适配器。现有测试用受控主体驱动真实 TaskManager 和真实 PostgreSQL 验证授权读取，禁止把该测试替身视作生产身份认证。后续独立范围包括配置受信发行者和受众、验签/密钥轮换、服务端 Tenant 成员查询与撤销、主体构造、401/403/404 和跨租户验收。

已经部署过旧配置的环境，应经审批停用并重建旧 Worker，核对没有残余容器和子进程。由运维生成新的 app_runtime 凭据，仅注入 FastAPI，新旧切换期间暂停或隔离旧 Worker 出站。提交密码更改后终止旧会话、销毁旧连接池，确认旧凭据无法重连且新 API 正常。核查密钥投递、镜像与日志留存，按范围撤销旧凭据。密码轮换不会自动结束已建立连接；本轮未操作任何现有持久环境。

## 修改清单和部署准入

源码修改限于 compose.yaml、backend/docker-entrypoint.py、Celery 工厂与 CLI。补充凭据隔离单元测试、专用 LOGIN 权限测试、真实容器探针及隔离 Compose 脚本；基线回归复用既有 runner。生产代码未加载任何新 Fixture。Migration、数据库结构和既有角色权限未变动。容器验收只在一次性库为现有专用 LOGIN 设置临时测试密码。

测试成绩及容器证据见 [执行证据](PHASE_B_2_2_2_1_1_TEST_EVIDENCE.md)。当前生产身份准入仍未完成；写入模块和 B.2.2.2-2 需外部技术评审及独立授权。

## 实际部署验收结论

在独立 Compose 项目中复用缓存的运行依赖镜像，复制当前工作树的应用、入口和 Migration 源码，正向部署到一次性 PostgreSQL。使用随机测试凭据，未挂载或读取现有部署的 .env。Backend、Worker、Beat、Relay 均健康，Migration 初始化成功。

- Worker 与 Beat 的 Docker 环境、网络和挂载通过只读检查。Worker 主进程和两个 Prefork 子进程无数据库变量，仅加入队列网络，无法解析 PostgreSQL 服务名。开启原部署探针开关时仍无默认数据库配置，既有 Redis 健康任务返回 SUCCESS。
- FastAPI 就绪返回 200，匿名任务请求返回 401。使用同一镜像的实际 app_runtime 连接及 TaskManager、受控测试主体读取成功。
- Relay 的就绪接口返回 200，运行进程仅持有专用连接配置，pg_stat_activity 见 relay_service 实际会话。Beat 记录按期派发既有健康任务。
- 已有 worker_dispatch_service 真实 LOGIN 无法直接读取 Task，也无法 SET ROLE app_runtime 或 app_migrator，均 42501。最终项目容器和卷均经核验清理。

**SEC-01 修复通过隔离环境部署验证。** SEC-02 生产认证仍为准入缺口，持久环境旧凭据轮换待批准。B.2.2.2-2 不进入。

最终 PostgreSQL 专项 16 项通过，后端全目录 198 项中 182 项通过、16 项 NOT_RUN（禁止 downgrade），0 失败、错误、跳过及 Xfailed。Ruff lint 和格式校验通过。首次部署探针与首轮回归的失败如实归档，修订测试夹具和进程定位后通过。

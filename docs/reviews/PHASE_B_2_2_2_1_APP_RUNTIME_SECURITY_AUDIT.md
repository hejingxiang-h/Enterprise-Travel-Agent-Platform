# BASELINE-01 app_runtime 调用链与安全判定

## 结论

**P1 BLOCKER（部署凭据）**。目前 Compose 普通 Celery Worker 与 FastAPI backend 都注入 COMPOSE_APP_RUNTIME_PASSWORD，backend/docker-entrypoint.py 把该值重编为 app_runtime 的 DATABASE_URL。即使部署探针关闭，Worker 进程仍持有数据库凭据。已知真实 PostgreSQL 行为是持有该登录的任意 SQL 进程可以自行设置 app.tenant_id，并读取另一个租户的 Task。独立登录 baseline_worker 不能越权这一实测结论不代表现有 Compose Worker 已隔离。

**未观察到 HTTP 调用方通过参数切换租户。** 仓库 Task HTTP 现有鉴权入口只读取受信 request.state.task_principal，未安装身份适配器时默认 401。静态搜索没有发现生产代码向该属性赋值；成员关系生产适配器未接入，实际身份供应端、多租户成员查询及正式部署请求链标为 NOT_RUN。专项测试只用由测试代码固定的服务端 Principal 验证既有依赖与真实数据访问。

## 凭据和 AuthenticatedTenant 边界

| 路径 | 现状与依据 |
| --- | --- |
| FastAPI backend | compose.yaml 注入口令。docker-entrypoint.py 设置 DATABASE_URL。Settings.postgres_url → bootstrap.application.lifespan → create_database 保存应用级引擎和 Session Factory。get_database_session 每请求借独立 Session |
| Task HTTP 鉴权和成员关系 | api.tasks.get_task_principal 从 request.state 获取 TaskPrincipal；无正式装配。输入模型拒绝额外字段，租户或权限不来自 HTTP header、query 或 body。TaskManager 从 principal.tenant_id 创建 AuthenticatedTenant，TaskRepository 再按 tenant_id 和 actor_id 限定访问 |
| 普通 Celery Worker | compose.yaml 当前明确注入同一口令，入口脚本生成 DATABASE_URL。非生产开关下 deployment_database_probe 调用 create_database；该探针另有 AuthenticatedTenant(uuid4())，用于隔离测试，未证明真实用户授权。普通任务的默认 Redis 路径不消除进程持有凭据的风险 |
| Worker 隔离消费入口 | entry_probe 使用 worker_entry_database_url、独立测试 Broker 和 worker_dispatch_service；entry_identity 可信 Locator 核对数据库结果和租户，entry_context.worker_tenant 从 LocatedEvent 建立 AuthenticatedTenant，退出清除 ContextVar。回执及幂等服务接收受信作用域并在事务内使用专用角色；未将这条隔离路径等同于普通 Worker 的部署配置 |
| Gateway | Migration 15、18 与部署 SQL 含主体管理/执行组或读取角色基础。当前没有生产 Gateway Lease/Attempt 写执行进程或独立 Gateway 真实 LOGIN 的端到端部署测试。Gateway 写入身份、凭据隔离及实际出站为 NOT_RUN |
| Relay、后台任务与 Beat | Relay 入口只用 relay_service 对应的 RELAY_DATABASE_URL。Beat 仅 Redis；无独立的通用后台 SQL 路径。普通 Celery Worker 与部署探针按上述边界判定 |
| MCP、Agent、LLM、Registry | 在相关目录和应用路由中未发现生产 SQL 工具、任意 SQL 执行入口或向模型传递数据库密码。相关业务集成尚未实现，不能用缺少入口推断未来授权正确 |
| 连接池 | create_database 拒绝高级角色，会话边界关闭并回滚。tenant_transaction 使用事务本地 GUC。回池回调先 rollback，再 RESET ROLE 并清理会话级租户值，清理失败交由连接池丢弃失效连接 |

## 实际验证与修复申请

真实 ASGI → get_task_principal → TaskManager → tenant_transaction → TaskRepository 调用链在隔离 PostgreSQL 运行。匿名伪造头、查询或请求体得到 401；注入固定 A 主体后请求 B 得到 404，A 本人正常读取。真实单连接池记录同一 backend PID，完成正常请求后、抛 500 回滚后及切换固定 B 主体后均无残留租户，事务内版本修改未提交。测试不替代生产成员关系认证。

建议人工批准后先从普通 Worker 环境删除共享 app_runtime，按功能分配受限 LOGIN 和最小权限；仅确需数据库的受信独立进程获得其专用凭据。部署验收检查实际进程环境和数据库会话，证明 Worker 无法继承或切换 app_runtime。Task HTTP 生产接入独立验证签名和有效期的身份适配器，以后端成员关系查验派生 TaskPrincipal，并做跨租户负向测试。Gateway 使用专用独立角色和进程、最小权限及出站约束。本轮仅审查与测试，未改部署或架构。

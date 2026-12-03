# Worker Runtime · 3.3-C.1 消费入口

基线为 `8bf14ea` 与 Alembic `20261203_11`。本阶段复用 3.3-B 的事件、预约和 Locator，并将验证结果限定在隔离入口。

## 消息契约

复用 Relay 的 Pydantic `EventMessage`，仅接收 JSON 关键字参数 `event`，字段为 `event_id`、`event_type=task.created`、`aggregate_type=TASK`、`aggregate_id`、整数 `schema_version=1`。事件标识和聚合标识均为规范 UUID 字符串。Celery request ID 必须逐字等于 event_id；aggregate_id 是业务任务标识。追踪使用入口本地产生的相关 ID 和 event_id，Broker 头不会扩大授权。未知字段、额外位置参数、非 JSON 值均拒绝。

独立应用只注册 `harness.relay_test`，只消费 `travel.harness.relay_test`。需要显式隔离开关、`relay_test_` 数据库、指定租户和独立 Broker。使用 solo 模式使每次验证和本地指标文件共用进程，生产 Celery 配置及 Relay 发布配置保持原样。测试队列传输确认与生产业务消费分开。

启动门禁要求 `WORKER_ENTRY_BROKER_ALLOWLIST` 为独立测试端点的 JSON 数组，例如 `["127.0.0.1:6380"]`。只接受显式端口，以及环回地址或 RFC 1918 的 IPv4 字面地址，拒绝 DNS、通配地址、公共地址和 URL 查询参数覆盖。`WORKER_ENTRY_BROKER_RUN_ID` 由测试部署控制面独立提供。Worker 在目标通过白名单检查后，用受控 Redis 凭据读取 `INFO server` 并比对 `run_id`。缺配置、拒绝访问、实例不匹配均返回 `WorkerRuntimeNotReady`，日志不披露 URL 或凭据。Redis 重启会改变 run_id，重启后的探针需由控制面重新确认身份。该校验在启动前执行，测试部署须保持运行期间端点绑定稳定。

## 信任链与事务

1. 消费入口先校验队列、任务标识与消息格式，再访问数据库。
2. 定位使用独立、只读事务及 `worker_dispatch_service`。同时验证 PostgreSQL session_user 与 current_user、特权位及是否拥有其他角色成员关系。连接异常与认证/权限异常分别分类。
3. 调用 `dispatch_api.resolve_outbox(:event)`。全局唯一键确保该参数对应至多一个事件。现有函数返回 tenant_id、aggregate_id、event_type、aggregate_type、schema_version、eligible，因此原事件 ID 由 Locator 查询参数和唯一索引绑定。逐项验证返回字段和投递资格。
4. Locator 角色属于跨租户基础设施。消费入口再次将返回租户与本机受信配置绑定比较，防止把其他租户的定位结果暴露给该实例的执行上下文。消息不能指定该租户绑定。
5. 只从成功的 Locator 结果建立 ContextVar，用于 C.1 入口验证。入口用 token 在 finally 重置，并在 Celery 单次调用的事件循环内关闭数据库连接。`validate_delivery` 返回 `LocatedEvent` 时上下文已清理，后续操作必须显式建立自己的作用域。

## 3.3-C.2 TenantContext 交接

先完成可信 Locator 校验并获取 `LocatedEvent`，再在受控执行作用域内建立 TenantContext。在同一租户事务内创建 Receipt、重新验证事件状态和消费资格，校验成功后提交，失败则回滚。退出作用域时清理 ContextVar；不得将上下文传入脱离受控生命周期的子任务。

ContextVar 只提供进程内关联。数据库授权仍由真实数据库角色、RLS 和受控的事务级上下文实施。`AuthenticatedTenant` 只作为内部验证结果的载体，不接受外部构造的实例作为授权凭证。本阶段未实现 Receipt。

## 拒绝行为与观测

格式、事件类型、版本及标识错误为永久输入错误；不存在或不匹配的事件单独分类；角色或租户不匹配为权限错误；连接失败为临时数据库故障；缺少隔离配置或请求正式执行为能力未就绪。日志只记录结构化分类、安全事件关联和定位时延，不输出消息、连接串及租户明文。Prometheus 文本文件按进程原子更新，记录入口、校验、身份、Locator 失败及耗时，不使用事件或租户作为标签。

本阶段不新增 Migration，不实现 Receipt、业务幂等、Task CAS、补偿或正式执行。

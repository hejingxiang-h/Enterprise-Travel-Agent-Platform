# Worker 模块开发规范

- 只接受已注册路由的 JSON 消息。按 Relay 公开契约严格校验字段、版本和 UUID，核对 Celery ID 与 event_id。消息载荷和消息头均不能授予租户权限。
- 隔离入口必须使用独立测试 Broker、受信 IP 与端口白名单和独立配置的 Redis 实例 ID。启动时先检查地址再检查实例，验证失败关闭入口。正式业务队列保持关闭。
- 使用最小权限的 worker_dispatch_service 调用既有可信 Locator。使用参数化查询及独立只读事务。禁止用 Runtime、Relay、超级用户或 BYPASSRLS 角色绕过定位。定位返回后还须核对本实例的受信租户绑定。
- TenantContext 仅在受控作用域内建立，退出时重置 ContextVar。禁止上下文逃逸至脱离生命周期的子任务。数据库权限须由真实角色、RLS 和受控租户事务提供，不能以 ContextVar 或外部可构造的数据类代替授权。
- 区分永久消息错误、身份拒绝、短期数据库故障和系统未就绪。日志只使用安全 ID、分类及时延。禁止输出 Broker URL、连接串、凭据、原始消息或未验证头部。指标标签不得含事件、租户等高基数标识。
- Worker 遵循 Harness 的阶段和执行边界。3.3-C.1 只验证入口，不实现 Receipt、业务幂等、Task CAS、消息补偿或业务副作用。

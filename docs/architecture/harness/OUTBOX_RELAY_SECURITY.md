# Relay 身份与信任边界

跨租户集中扫描可发现无人访问的租户和积压。采用专用 Relay 登录角色配合受限数据库函数。函数所有者使用独立 NOLOGIN 角色，既不拥有 Outbox 表，也无 SUPERUSER、BYPASSRLS、CREATEROLE 或可登录服务持有的角色成员关系。FORCE RLS 保留。单独以角色限定的政策允许函数所有者读取和更新必要 Outbox 行。RLS 独立限制对象范围，函数再限制候选谓词、竞争令牌与返回数据。全局范围只开给已评审的窄函数，不开放任意跨租户查询。

| 角色 | Outbox 与函数权限 | 其他访问 |
| --- | --- | --- |
| app_runtime | 保持 3.3-A 本租户 SELECT、九列 INSERT；无 Relay EXECUTE、UPDATE、DELETE | 原任务权限 |
| app_migrator | 现有迁移专用所有者。提议由部署管理员预建函数所有者及授权 | 无运行连接池 |
| relay_service | LOGIN，仅 CONNECT、受控 schema USAGE 及明确签名的 claim/authorize_publish/confirm/fail 和受控计数 EXECUTE | 无表直连 SELECT/UPDATE，无 SET ROLE 到函数所有者 |
| relay_function_owner | NOLOGIN。仅在 Outbox 必要列上 SELECT、派发字段 UPDATE，以及未来派发记账所需最小权限，角色定向 RLS；只拥有 Relay 函数 | 无任务、账号、审核表访问 |
| worker_dispatch_service（3.3-C） | 仅执行专用单事件定位。函数所有者与 Relay 分离 | 业务读取走当前租户 Runtime 事务，回执权限另审 |
| dispatch_operator | 单独人工重排接口与审批流程 | 留下审计，禁止直接改行 |
| PUBLIC | 受控 schema 无 CREATE，无函数 EXECUTE | 不授予跨租户操作 |

受控 schema 禁止普通角色 CREATE。SECURITY DEFINER 函数固定 `search_path = pg_catalog, pg_temp`（所有业务对象显式 schema 限定）。取消默认 PUBLIC EXECUTE 与按确切签名授予在同一个迁移事务完成，并为所有者预设受限默认权限。使用静态 SQL、类型化参数、有界批量、有限错误码、无动态标识符或表达式。不可相信调用者的 GUC、角色名、claimed_by 或租户键。实例 ID 用于诊断，角色加不可预测令牌和 CAS 提供权限与代次保护。竞争实例或凭据泄漏仍可滥用被授予的派发操作，需独立凭据、限速、连接网络隔离及轮换审计。窄函数不具备防御数据库超级用户或宿主机失陷的能力。 [PostgreSQL 16 安全编写 SECURITY DEFINER](https://www.postgresql.org/docs/16/sql-createfunction.html)

3.3-C resolver 仅传入 event_id 定位且不支持范围扫描，可信结果只包含租户、任务、类型、版本及可核对的派发资格。Worker 在新的租户事务中再次读权威记录，以此验证未取消、未过期、权限及业务幂等。UUID 本身不鉴别消息来源。Broker 应用认证、最小访问网络及按环境可用的 ACL，测试缺失、篡改、重放和错误路由。若发布与消费边界不能充分隔离，再评估消息认证及密钥轮换。没有权威记录或权限时不得执行。

Resolver 所有者单独使用 NOLOGIN 角色，仅授予必要列 SELECT 与定向 RLS 策略，无 UPDATE。返回字段限 tenant_id、aggregate_id（任务 ID）、event_type、aggregate_type、schema_version 与派发资格，event_id 已作为输入。禁止返回载荷、错误细节、凭据和审计字段。只有 worker_dispatch_service 有该签名的 EXECUTE，普通 Worker 业务事务仍以 app_runtime 执行可信租户上下文。无匹配或不合资格返回统一无结果。

权限回归须用真实登录身份与数据库目录双重验证。对函数所有者分别检验允许列、非授权列、其他租户业务表、NOLOGIN 与 FORCE RLS 下的策略作用域。验证 Relay 直接 UPDATE 拒绝、PUBLIC 无 EXECUTE、app_runtime 和 relay_service 调用 Resolver 拒绝。检查角色成员链、继承及 SET ROLE，确保不存在通过上级角色获得函数所有者或迁移角色权限的路径。

预约表启用 ENABLE/FORCE RLS，租户复合外键保持隔离。角色策略默认拒绝。只有独立的 NOLOGIN relay_function_owner 获得预约必要列 SELECT、INSERT 和受控 UPDATE 策略，且不拥有表，不得 DELETE、TRUNCATE 或切换到迁移角色。app_migrator 管 DDL 和保留维护，业务身份 app_runtime、relay_service、Resolver 所有者、worker_dispatch_service、PUBLIC 均无预约表直连权限。Worker 由窄 Resolver 获取派发资格，预约证据仅供受控只读复验，Resolver 如需判断预约，委托独立窄判定函数只返回布尔结果。人工重排经审计函数，不直接写历史预约。按签名收紧 EXECUTE，并验证跨租户、直接 DML、角色继承及旧令牌写入拒绝。

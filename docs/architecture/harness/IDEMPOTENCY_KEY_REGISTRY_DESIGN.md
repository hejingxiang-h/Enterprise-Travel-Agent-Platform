# C.3.1 幂等键注册中心设计

事件 ID 标识一条投递，回执 ID 标识一次事件的消费记录，任务 ID 标识业务流程。幂等键标识任务内一个独立且稳定的业务动作。一个任务可以有多个操作 ID，后继事件可以携带同一个已分配的操作 ID。

## 键与指纹

比较两种分配方式。随机键必须另建操作到键的持久映射才能可靠重读。第一版选择由信任边界内持久保存的操作 UUID 及租户、操作类型和作用域确定性生成版本化 Key。调用方在首次动作建模时分配操作 UUID，后续复用。Key Provider 对 Job、消息和模型均不开放自定义 Key。数据库只保存 Key 摘要及版本，支持按已知操作描述重建。当前不提供业务操作 ID 分配器。

唯一范围为 (tenant_id, operation_type, operation_scope, key_digest)。作用域作为稳定业务子空间，可为不同执行契约分隔键。仅允许受控契约设置作用域，不采用请求中的自由文本。高熵操作 UUID 参与键派生。Key 和请求指纹使用独立算法。请求指纹采用 HMAC-SHA256，保存算法版本和密钥版本。字段由操作契约声明，未知字段拒绝，仅保留专用 trace_id 元数据例外。对象键排序，数组保序，数字按无损十进制规范化，时间统一 UTC。敏感业务字段参与 HMAC，不落库。

## DDL 设计

worker_idempotency_keys 按 (tenant_id,id) 建主键，按业务作用域和 Key 摘要唯一。owner_task_id 与可选 owner_event_id 分别通过同租户复合外键绑定 Task、Outbox。保存 created_at、expires_at 和 retired_at，校验时间与摘要长度。独立 NOLOGIN 函数所有者拥有最小列权限，独立 NOLOGIN 调用组仅获得受限函数执行权。管理员维护登录与租户绑定。公开函数同时校验 session_user 与事务级租户，表开启 FORCE RLS。

统一保留窗口默认 90 天。过期或退休后的重复登记仍按原键查到记录并拒绝。此处过期表示有效期结束，历史登记继续防止使用旧键启动新业务。自动清理与归档不在本阶段。将来按操作类别制定窗口及归档策略前，需要先证明不会删除已承诺的去重记录。

事务使用现有 tenant_transaction，数据库保证唯一性，Repository 不提交外层事务。

## 实施接口与授权

`IdempotencyRegistry.register_key` 接受可信 AuthenticatedTenant、已分配操作 UUID、业务字段契约及解析后的请求。在单独的 READ COMMITTED 事务内登记，重复项以持久化算法版本和密钥版本重新计算指纹。相同指纹返回原记录。相同键而参数或所有任务发生变化时返回 IDEMPOTENCY_CONFLICT。正常重复登记以 created=false 表达，无需抛出已存在异常。旧密钥缺失时拒绝校验。当前 Key 派生只实现版本 1，版本在操作身份和数据库中显式保存，未来版本必须保留旧版重建能力。

操作字段的文本按 Unicode 码点保留，数组按顺序，字典字段顺序无关。小数和整数按无损系数与指数表示，拒绝浮点、非有限及无时区时间。如果操作的业务语义要求 Unicode 归一化、集合排序、金额舍入或省略字段默认值，必须在上游契约解析层明确后再生成指纹。HMAC 密钥通过受信代码注入 SecretBytes，最少 32 字节。代码库没有内置默认密钥。历史密钥撤销前应检查活跃登记是否仍依赖它。

通过[角色预配 SQL](../../../deploy/compose/provision-relay-roles.sql) 建立 `idempotency_function_owner` 与 `worker_idempotency_writer`。后者只获得 `idempotency_api.register_key` 和 `idempotency_api.lookup_key` 的执行权限。函数固定 search_path、撤销 PUBLIC EXECUTE，校验数据库登录与事务租户。登录租户映射由管理员维护。普通 Runtime、Relay、Locator 与 Receipt 角色没有新授权。管理员为每个部署租户选择并绑定专用受限登录。禁止给该登录叠加已有服务角色或表权限。

`IdempotencyRegistryRepository.get_key_by_operation` 在既有租户事务内查询，指定 retire 时原子写入首次退休时间。重复退休维持原时间。完成真实业务、登记过期与后台归档职责分离。覆盖已有登记的参数与直接删除登记均未授权。仅保留主键和作用域唯一索引，当前无清理扫描及按 Task 列表接口。

[Migration 14](../../../backend/migrations/versions/20261203_14_worker_idempotency_keys.py) 包含完整 DDL。所有日志仅包含安全运行标识、受控操作名、结果与耗时。指标为单实例渲染文本，采集端点和正式队列装配留待后续阶段。

## 二次整改

`lookup_key(uuid,text,text,bytea,uuid,boolean)` 的新增 UUID 参数为 `p_task`。Repository 从可信操作身份传入 owner_task_id，查询与退休同时核对任务归属。任务不匹配统一返回空结果。登记冲突读取也复用归属约束，避免通过登记函数读取其他 Task 的记录。数据库专用登录仍由可信 Runtime 持有，调用前由 Runtime 绑定真实 Task 身份。

Migration 14 降级先持有注册表的 ACCESS EXCLUSIVE 锁，防止空表检查与删除之间插入新登记。FORCE RLS 会隐藏迁移角色看不到的记录，因此仅在降级事务内为当前迁移角色建立临时 SELECT 策略，检查真实记录。发现任一行时以 SQLSTATE 55000 中止，临时策略和版本更新均随事务回滚。空表正常回滚到 13，临时策略与空表一起删除。已运行旧版 Migration 14 的数据库不会因替换本文件自动更新函数，生产升级路径需单独评审。

空表降级至 13 会移除 Registry 专用的租户映射表。重新升级恢复函数授权、RLS 和表结构后，部署管理员需重新配置可信租户登录绑定。默认拒绝未重新绑定的写入。空表往返专项验证了默认拒绝及重新绑定后恢复写入。

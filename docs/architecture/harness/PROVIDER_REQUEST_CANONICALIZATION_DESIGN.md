# 供应商请求规范化设计（拟议）

## 业务快照

可信 Harness 从认证用户、租户任务授权、已校验操作契约持久化原始参数。采用加密不可变对象版本及数据库索引，引用只接受受控定位符，不允许裸 URL 或 latest。已有 parameter_snapshot_ref 和 authorization_ref 只是核对线索；历史原件或版本验证不通过时拒绝，禁止补造。原业务指纹沿用 RequestFingerprinter 的 travel-fingerprint-v1、版本化规范参数和领域分离 HMAC-SHA-256；核对业务类型、操作范围、参数契约、算法、密钥版本和 Intent／Registry 指纹。trace_id 排除；金额先按契约解析 Decimal，输入未知字段拒绝。更改参数产生新快照及 Intent 修订并重新决策。轮换保留授权范围内的旧 HMAC 验证能力；缺 Key 或失陷冻结旧证明，历史只读。

拟议 business_execution_snapshots：UUID tenant_id、snapshot_id、task_id、ledger_id、operation_id、registry_id、producer_id；TEXT object_version_ref、operation_type、operation_scope、parameter_contract_version；BIGINT snapshot_version、fingerprint_key_version；SMALLINT normalization_version、fingerprint_version；BYTEA object_sha256、business_fingerprint；TIMESTAMPTZ captured_at。PK (tenant_id,snapshot_id)，UNIQUE (tenant_id,task_id,ledger_id,snapshot_id) 和 (tenant_id,operation_id,snapshot_version)。FK 到同租户 Task/Ledger、现有 Intent 的完整租户/任务/操作/Registry 键及同租户 Registry，锁内复核源事件及同 Task 关联。若落地时需要新增完整 Ledger 复合 UNIQUE，先审查列顺序；不引用部分索引。

## 固定编译产物

可信编译器在无供方调用、无数据库长事务的环境中读取原快照，复核 HMAC，再解析固定 Connector ID／Version／构件摘要、Provider ID、Provider Account ID、Operation Type 和 Canonical Request Version。模板、金额规则、日期规则、报价版本等输入全部版本化；禁止隐式随机值、当前时间或账号默认值改变业务请求。发送端仅最后装配动态认证字段。版本变化不得替换原产物；若旧版本仍允许且摘要一致，可以按原证明审核；退役、失陷、构件变化或账号替换拒绝旧证明，新版本重新编译和决策。

V1 提案采用带域分离的有序 JSON 信封，UTF-8、确定字段顺序、数组保序、禁止重复键、NaN、浮点和未知字段。金额使用契约归一化十进制字符串，时间 UTC 固定精度。编译结果保存稳定业务字节；信封绑定 method、受控目标模板、path/query、业务头 allowlist、body SHA-256、快照摘要、账号和构件版本。所有影响业务身份的幂等字段纳入。Authorization、Cookie、传输签名、trace 和凭据排除，且不允许它们改变实际目标、账号或业务参数。发送适配器在受控出口重算业务字节和最终绑定；Gateway 无法用不同请求替换。Provider Request ID 仅关联。存储只用加密不可变对象引用，数据库无原始凭据或可执行 URL。

拟议 compiled_provider_requests：UUID tenant_id、artifact_id、task_id、ledger_id、snapshot_id、compiler_id；TEXT provider_id、provider_account_id、connector_id、connector_version、operation_type、artifact_version_ref；SMALLINT canonical_version；BYTEA connector_build_digest、envelope_digest、request_digest；TIMESTAMPTZ compiled_at。PK (tenant_id,artifact_id)，UNIQUE (tenant_id,task_id,ledger_id,snapshot_id,artifact_id)；该键的前四列 FK 到 Snapshot；账号完整租户键需正式目录映射。身份来自编译者受信 LOGIN；同 ID 异内容拒绝，不允许原位改写。独立验证者读取不可变对象，重算原 HMAC 和请求字节摘要。证明签发前核验账号、部署构件、版本和原产物，使用确定性 golden vectors 和负向篡改用例复验。见[执行证明设计](TRUSTED_EXECUTION_AUTHORIZATION_DESIGN.md)。

# B.2.2.2-4.2-A 可信请求基础评审

## 实施范围

Migration 20261203_23 在 22 之后增加生产者 Task Scope、固定账号与连接器目录、Business Execution Snapshot、Compiled Provider Request。使用 SQLAlchemy 2.x 映射、两个参数化 SECURITY DEFINER 登记入口、可信生产者 Repository 以及离线 mock-travel 1.0.0 编译器。本阶段停在产物登记。RESERVE-01 仍依赖审批决策、Proof、消费与发送边界。

## 身份、证据和存储

- 可信 Harness 生产者和编译器使用各自专用数据库 LOGIN。函数从 session_user 和受控 Task Scope 派生身份，核对租户、能力、到期和撤销。配置 Scope 及目录为部署职责。普通 Worker、Gateway 没有执行组或底层写权。不可变对象由受信服务取回并在 SQL 入口之前校验。生产原件服务、部署凭据独立性、真实对象加密、IAM 和生产 KMS 为 NOT_RUN。
- 已持久账号由 worker_provider_trust_accounts 引用。Connector ID、Version、Provider、账号、Operation Type 和实际模块构件摘要共同确定隔离编译配置，目录撤销与登记在目录行锁串行。
- 快照登记从版本化原对象实际解析参数，用既有 RequestFingerprinter 重算 Intent 与 Registry 两条 HMAC，沿用它们各自算法和历史 Key 版本。SQL 比较已持久事实、版本、业务范围和原绑定。数据库不会取得 HMAC Key。可信生产者 LOGIN 必须只交给执行此编排的服务，不能直接下发给普通调用方。现有裸引用、缺失的历史 Key 或对象保持不可授权。编译时校验原对象摘要等于已登记快照；编译产物以另一内容地址保存。
- 存储接口使用以租户为命名空间的 sha256 内容地址，拒绝 URL、latest、缺失及字节替换。隔离适配器仅在测试内，未验证生产存储。生产适配器必须加密、访问控制、禁止原位改写并保持历史版本。对象在 DB 行锁前取得或写入。数据库失败时对象可能孤立，后续以租户清单和登记引用作标记清扫，带最小保留期和上传中的保护，二次对照后才允许删除。数据库已登记而对象缺失时拒绝恢复/编译，记录脱敏引用告警；不得伪造。未实现自动清理。
- Business Fingerprint 是既有领域分离 HMAC-SHA-256。Provider Request Digest 是规范业务路由、目标、账号、固定 header 和字节体 SHA-256。Artifact Envelope Digest 单独绑定产物摘要、源对象、租户、快照和构件。未来 Proof Payload Digest 属于签名信封，当前无字段或工件。

## 可执行规范化 v1

隔离样例只接收 amount、currency 和 operation_key。严禁额外键、重复键、整数金额、浮点、NaN、负零及大于两位的 CNY 小数；金额先解析 Decimal，固定两位小数。幂等键限制为 ASCII 受控标识，其他 Unicode 输入与未定义时间字段拒绝。UTF-8 JSON 固定紧凑编码，body 对象键排序，数组顺序不变，UTF-8 Unicode 校验不隐式替换。该样例不接受任何时间字段，未来扩展只能使用显式 UTC 精度版本。路由固定 POST /mock/travel/quote，不接受输入 path/query、重定向、动态目标或 header。空 query 数组，有序 header 只有小写 content-type 与固定 application/json，调用方不能额外传入动态认证字段。真实供方的编码/排序/重复 query/header 和时间策略须在独立版本中审批，不能继承为已支持的能力。

## 权限及正式锁矩阵

| 事务 | 本阶段取锁顺序 |
| --- | --- |
| 快照登记 | 01 生产者 Scope S → 06 Task K → 08 Intent S → 09 Registry S → 10 Ledger U → 10a Snapshot 插入/唯一冲突读回 |
| 产物登记 | 01 编译者 Scope S → 02a 账号 K、02b 连接器目录 S → 06 Task K → 08 Intent S → 09 Registry S → 10 Ledger U → 10a Snapshot K → 10b Artifact 插入/唯一冲突读回 |
| 部署 Scope 与目录配置 | 维护主体依次保护 01 和 02 上游账号、06 Task 等实际 FK 父键；独立事务，不回取业务子记录 |

00 仅在实际引用 Tenant 元数据父键时取；本阶段登记使用既有复合父键，不新增 Tenant 直连 FK。01 完整主体集合先确定；同级按固定类型和完整主键排序。外键引用前先取对应键保护，Ledger U 串行化同一业务，唯一键是最终仲裁。同身份同内容读回，异参冲突。外键、权限、摘要不匹配或事务异常都整体回滚。对象 I/O 和编译不得在持有数据库业务锁时执行。11～20 保持现有顺序，Decision、Proof、Use Receipt 子序留到相应阶段。

新表开启 ENABLE/FORCE RLS、PUBLIC 无表权限或函数 EXECUTE。NOLOGIN/NOSUPERUSER/NOBYPASSRLS owner 使用固定 pg_catalog, pg_temp。仅 owner 经过租户 RLS 读取及追加；必要的父对象列 UPDATE 仅为取得行锁，RLS WITH CHECK false 禁止改写。所有业务 FK 采用完整 PK/UNIQUE 同序列、ON DELETE RESTRICT。无 UPDATE/DELETE 登记路径。迁移不回填历史对象、不变更业务历史或后续授权表。

[测试证据](PHASE_B_2_2_2_4_2_A_TEST_EVIDENCE.md)。生产可信来源、账号/连接器发布流程和存储策略仍待接入。4.2-B 需人工评审与独立批准。

## 本轮验收

最终 PostgreSQL 专项 70 项、后端全回归 236 项通过，16 项降级相关用例 NOT_RUN。隔离 Compose 空库升级与 Worker 凭据隔离通过。自动清扫、生产可信原件集成和双编译者并发重放未单独验收。阶段材料等候人工验收。

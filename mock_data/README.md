# Mock 数据

本目录仅供测试。数据必须虚构，禁止存储真实 Token、订单、凭据和个人证件。生产入口和业务 Repository 不加载此目录。

| 文件 | 来源与版本 | 用途 |
| --- | --- | --- |
| travel/side_effect.json | 手工虚构，v1 | 支持台账登记的真实 PostgreSQL 测试；只提供虚构参数，数据库、角色和权限均真实 |
| schemas/side_effect.schema.json | v1 结构契约 | 描述对应数据字段与约束 |

测试通过测试目录中的 Fixture Loader 读取 JSON。机制类故障注入和真实数据库记录生成保留在测试代码。现有数据迁移范围见 [迁移清单](MIGRATION_INVENTORY.md)。

Fixture Loader 使用独立的 Draft 2020-12 Schema，调用方显式指定 Schema 文件和预期版本。数据路径限定在本目录，Schema 路径限定在 schemas/，远程 Schema 引用无法联网解析。

## PostgreSQL 基线验收样例

- Fixture ID 为 travel.side-effect.v1，继续复用 travel/side_effect.json 和 schemas/side_effect.schema.json。用途为普通 Ledger 参数的正常输入；Fixture Loader 只在测试路径导入。
- 边界和异常场景使用测试在隔离 PostgreSQL 生成真实关联行，包括跨租户、缺少授权、锁超时及反向取锁。生成的 UUID、连接和故障时序属于测试机制，沿用既有 Loader 和目录。本轮无拟议 Evidence 表的模拟验收。

- 4.2-PRE 静态向量：travel/execution_authorization_vectors.json，Schema 为 schemas/execution_authorization_vectors.schema.json。fixture_id 唯一，正常、金额篡改及账号替换数据均为虚构。向量只验证有序字段摘要差异，不是完整供方协议、HMAC、签名或审批证明。

- 4.2-A 隔离 mock-travel 真实编译契约向量位于 travel/trusted_request_fixture.json，对应 schemas/trusted_request_fixture.schema.json。固定请求摘要可用单元/集成测试复算；构件摘要由实际测试连接器模块产生。

- 4.2-BC 的 `travel/execution_proof_v1.json` 使用 `schemas/execution_proof_v1.schema.json`。向量 ID 为 `travel.execution-proof.ed25519.v1`，包含虚构授权字段、固定正文摘要、公钥和真实签名，仅用于规范化与验签测试。生成签名的临时私钥未保存。

- `travel/execution_authority_fixture.json` 使用同名 Schema。`travel.isolated.execution-authority.v1` 提供虚构预算、角色、预订方案、报价与规则。预订请求摘要固定为独立 `mock-flight-booking` 连接器的黄金向量。专项测试使用独立 LOGIN、隔离数据库和可信对象夹具，未发出 HTTP 请求。

## Evidence + Recovery 夹具入口

- [Evidence](evidence/README.md)
- [Recovery](recovery/README.md)
- [Reconciliation](reconciliation/README.md)
- [人工审批](manual_approval/README.md)
- [固定向量](golden_vectors/README.md)

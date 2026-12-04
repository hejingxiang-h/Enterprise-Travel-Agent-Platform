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

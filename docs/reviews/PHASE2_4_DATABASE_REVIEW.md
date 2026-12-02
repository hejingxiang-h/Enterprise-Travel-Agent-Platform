# 第二阶段 2.4 数据库基础设施验收

## 执行前检查与本地环境

起始 Git 工作区干净。已核对根目录与 backend 的 AGENTS.md、项目目录设计、总体架构、2.3 验收报告及 V1.2 ER 图与数据字典。infrastructure 目录原先为空。

最初未发现 PostgreSQL 客户端、标准安装目录、已注册服务或 5432 监听。经授权，用 Micromamba 2.10.0 从 conda-forge 安装 Windows 便携运行环境，路径为 `backend/.venv/pg-local/runtime`。隔离验收实例使用回环地址 `127.0.0.1:55424` 和 SCRAM 认证，验收完成后已停止。安装、测试数据、随机口令及日志均在 Git 跟踪范围之外。未安装 Windows 服务或使用 Docker。 [Micromamba 安装文档](https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html) · [conda-forge pgvector 包](https://api.anaconda.org/package/conda-forge/pgvector)

| 组件 | 实测版本 |
| --- | --- |
| PostgreSQL 服务端 | 16.15 |
| pgvector 服务端扩展 | 0.8.6 |
| pgvector Python 包 | 0.4.2 |
| Python / uv | 3.13.12 / 0.13.12 |
| SQLAlchemy asyncio / asyncpg | 2.0.48 / 0.31.0 |
| Alembic / pydantic-settings | 1.18.4 / 2.13.1 |

## 数据库目录结构

~~~text
backend/
├── alembic.ini
├── app/infrastructure/
│   └── database/
│       ├── base.py
│       ├── naming.py
│       ├── session.py
│       ├── dependencies.py
│       ├── tenant_context.py
│       └── vectors.py
├── migrations/
│   ├── env.py
│   ├── script.py.mako
│   ├── rls_policy.sql.template
│   └── versions/20261202_01_enable_pgvector.py
└── tests/
    ├── unit/test_database.py
    ├── unit/test_migrations.py
    └── integration/test_http.py
~~~

## Settings、SQLAlchemy 与 Session 生命周期

`DATABASE_URL` 供应用运行时使用，`DATABASE_MIGRATION_URL` 供 Alembic 在线连接，两者均由 Settings 读取并以 SecretStr 保存。连接串需明确角色与数据库，支持 `postgresql://` 和 `postgresql+asyncpg://`，统一转为 asyncpg 驱动。示例配置留空。

每个 FastAPI Lifespan 最多创建一个异步 Engine 和 Session 工厂。池默认大小 5，溢出 5，池等待 5 秒，连接建立 3 秒，就绪探针 2 秒，均可配置。连接惰性建立，池启用 pre-ping，应用退出释放 Engine。每次依赖调用获取独立 Session，业务层控制事务提交，关闭时回滚未完成的事务并归还连接。连接错误转换为脱敏诊断及 HTTP 503，日志不展开密码、连接串或原始数据库异常消息。 [SQLAlchemy 连接池](https://docs.sqlalchemy.org/en/20/core/pooling.html)

`Base.metadata` 提供 PK、FK、唯一约束、索引和检查约束的命名规则。当前 Metadata 无业务表。未来的租户模型按 V1.2 使用租户复合主外键和租户范围唯一索引。

## pgvector 与迁移

`VECTOR` 注册为 PostgreSQL 可反射的 SQLAlchemy 类型。扩展检查从 PostgreSQL 目录区分服务端可安装版本与数据库已装版本。暂不指定 Embedding 模型或维度。后续在模型注册和文档索引组内记录模型名称、版本及维度，按租户、索引版本、模型版本和维度隔离检索与索引。固定维度列用 `VECTOR(n)`；共享存储时按数据字典校验 `vector_dims`，物理索引仅覆盖单一模型版本和维度。验收中的三维向量仅是测试样本。 [pgvector Python 类型](https://github.com/pgvector/pgvector-python)

Alembic 从 Settings 获取独立迁移身份，使用 NullPool。env.py 接入 Base.metadata，注册向量类型渲染，排除 Metadata 未管理表的差异比较。自动生成结果需审查后应用。离线 SQL 可用 `alembic upgrade head --sql` 和 `alembic downgrade head:base --sql` 预览。

修订 `20261202_01` 在执行前检查 `pg_available_extensions`，确认 vector 可用才创建。已存在的扩展触发失败并要求核对归属。降级使用 `DROP EXTENSION vector RESTRICT`，有依赖时拒绝删除。已在隔离数据库执行升级、降级、重新升级和 `alembic check`，Metadata 比较未发现待生成操作。安装扩展可能需要单独的扩展管理权限，验收以专用本地管理身份执行。 [Alembic 异步配置](https://alembic.sqlalchemy.org/en/latest/cookbook.html#using-asyncio-with-alembic)

## 租户上下文与 RLS

未来后端鉴权或经过验证的 Worker 才可产生 `AuthenticatedTenant`。客户端提交的租户 ID 不进入可信上下文。调用方使用 `tenant_transaction` 开启工作单元，以参数绑定的 `set_config('app.tenant_id', …, true)` 在事务内注入 UUID。事务结束时局部值失效。每次归还连接再回滚事务、重置角色、清空会话级租户值，清理失败时丢弃连接。 [PostgreSQL 配置作用域](https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADMIN-SET)

- **表 Owner** 使用专用所有者角色，建议 NOLOGIN，持有 schema 与表。
- **Migration Role** 使用独立受控登录身份，在需要时切换至对象所有者执行 DDL。扩展管理权限单独控制。
- **Runtime Role** 仅获业务所需权限，不拥有业务表、不加入 Owner 或可提升权限的角色。连接建立时拒绝具有 SUPERUSER、BYPASSRLS、CREATEROLE 或 CREATEDB 的运行身份。

可复用 SQL 模板适用于后续各租户表。启用并强制 RLS，限制性隔离策略要求行与事务租户相等，并检查写入。运行角色需要显式权限与允许策略。缺失或为空的租户值默认拒绝，应用层过滤不能替代 RLS。当前模板未进入版本链，真实验证只使用隔离的两租户测试表。 [PostgreSQL 行级安全策略](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

## 健康检查与测试结果

`GET /api/v1/health/live` 仍表示进程存活。`GET /api/v1/health/ready` 在应用未启动、数据库未配置或查询失败时返回 503，只有借到运行时连接并成功执行 `SELECT 1` 才报告 PostgreSQL 可用。

| 检查 | 结果 |
| --- | --- |
| Pytest | 24 项全部通过，覆盖异步 Engine、独立 Session、连接配置及失败、租户上下文、Alembic、向量类型与 HTTP 就绪状态 |
| Ruff check / format --check | 通过 |
| PostgreSQL 与 pgvector | 实测普通角色连接、扩展版本查询、向量参数绑定与结果读取 |
| Alembic 在线验证 | 升级 → 回滚 → 再升级通过，`alembic check` 无待生成操作 |
| RLS 与连接池 | 两租户读隔离、跨租户写入拒绝、无上下文默认拒绝。复用同一 PostgreSQL 后端连接时，已清除人为遗留的会话级租户值 |
| 健康检查及 FastAPI 依赖 | 正常角色返回 200，错误口令和高权限运行身份返回 503；数据库依赖遇到错误口令也返回 503 |

## 遗留问题与 Git 状态

后续需在正式部署环境校验服务端版本、生产角色授权、SSL 和备份恢复。实际业务表的 RLS、复合约束、真实鉴权接入、Embedding 模型维度及索引切换留待对应阶段。

变更保留在当前 main 工作区，包含后端数据库基础设施、环境示例及本报告。前端、已验收 ER 图和数据字典保持原样。本阶段待人工验收，未进入 2.5。

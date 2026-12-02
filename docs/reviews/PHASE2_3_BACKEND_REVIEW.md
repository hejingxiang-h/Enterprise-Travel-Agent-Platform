# 第二阶段 2.3 后端工程验收

## 执行前检查

起始 Git 工作区干净，backend 已有模块目录和模块规范，尚无 Python 源码、pyproject.toml、uv 或项目虚拟环境。已阅读根目录与 backend 的 AGENTS.md、PRD、项目目录、总体架构及 2.1、2.2 验收报告。backend/app 下无单独的 AGENTS.md，Agent 等模块原有规范继续作用于各自目录。

## 目录结构

~~~text
backend/
├── AGENTS.md
├── .gitignore
├── pyproject.toml
├── uv.lock
├── .venv/                            本地忽略
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── config.py
│   ├── api/                          __init__.py、router.py、health.py
│   ├── bootstrap/                    __init__.py、application.py
│   ├── core/                         __init__.py、responses.py、errors.py、
│   │                                 logging.py、middleware.py
│   └── identity、travel、policy、agent、harness、registry、
│       rag、observability、evaluation、workers、infrastructure
├── migrations/                       预留
└── tests/
    ├── conftest.py
    ├── integration/test_http.py
    └── unit/test_config.py
~~~

模块目录遵循 V1.2 的统一应用发布边界。core 承担跨模块 HTTP 基础能力。空目录在本地保留，含实际文件后由 Git 跟踪。

## Python、依赖和虚拟环境

实测 Python 3.13.12，项目要求 Python 3.12 及以上。初始用系统已有 Python 创建 backend/.venv，pip 为 25.3。随后按授权下载 uv 0.13.12 至 .venv/uv-tool/bin/uv.exe，用现有 Python 生成 uv.lock 并同步开发依赖。没有升级系统 Python或全局安装工具。已验证 .venv 下的 Python、uv 和缓存路径均被 Git 忽略。

| 类别 | 实际安装版本 |
| --- | --- |
| 应用服务 | FastAPI 0.135.1、Uvicorn 0.41.0、Starlette 1.10.0 |
| 配置与校验 | Pydantic 2.12.5、pydantic-settings 2.13.1、pydantic-core 2.41.5、python-dotenv 1.2.4 |
| 持久化预留 | SQLAlchemy 2.0.48、Alembic 1.18.4 |
| 测试与代码质量 | Pytest 9.0.2、HTTPX 0.28.1、AnyIO 4.16.0、Ruff 0.15.4 |

直接依赖版本写在 [pyproject.toml](../../backend/pyproject.toml)，包含传递依赖的完整解析结果见 [uv.lock](../../backend/uv.lock)。环境兼容性检查通过。

## 应用结构与启动

`app.main` 读取 Settings 并启动 Uvicorn。`app.bootstrap.application.create_app()` 装配元信息、路由、异常处理和中间件，Lifespan 设置与清理就绪状态。API 聚合器挂载到 `/api/v1`。Swagger UI 和 ReDoc 默认在开发环境开启、在生产环境关闭，仍使用 FastAPI 原生 OpenAPI。

若 uv 已在 PATH，从 backend 执行 `uv sync --extra dev --locked`，然后执行 `uv run --no-sync python -m app.main`。本机项目内安装的 uv 可在 PowerShell 通过 `.\.venv\uv-tool\bin\uv.exe` 调用。项目环境已同步时，也可从 backend 直接执行 `.\.venv\Scripts\python.exe -m app.main`。

## Settings 配置

进程环境覆盖 .env。仓库根及当前工作目录的 .env 均支持 UTF-8，当前目录文件优先。无效配置在启动时返回字段或配置约束错误。

| 变量 | 默认值或要求 |
| --- | --- |
| APP_NAME / APP_ENV / DEBUG | Enterprise Travel Agent Platform、local、false |
| API_V1_PREFIX / HOST / PORT | /api/v1、127.0.0.1、8000 |
| LOG_LEVEL / LOG_FORMAT | INFO 兼容现有 APP_LOG_LEVEL，开发默认 text，生产默认 json |
| CORS_ALLOWED_ORIGINS / CORS_ALLOW_CREDENTIALS | JSON 数组，默认空列表，凭证默认 false |
| DOCS_ENABLED | 未指定时按环境决定 Swagger UI 和 ReDoc |
| DATABASE_URL / REDIS_URL | 默认为空，以 SecretStr 保管，当前不建立连接 |
| SECRET_KEY | 本地可缺省，生产需独立生成且符合启动时的长度与弱值校验 |

生产环境同时要求关闭 DEBUG。使用通配来源时禁止携带凭证。

## 响应与异常

成功和错误使用 Pydantic 定义的 `code`、`message`、`data`、`request_id` 响应信封。成功码为 0。错误 data 为空，HTTP 状态码独立保留。业务异常使用显式公开文案与错误码。请求参数异常返回 HTTP 422 和 40001，HTTP 异常使用安全状态短语并保留必要响应头。未知异常返回 HTTP 500 和 50000，不包含堆栈、SQL 或原异常信息。CORS 预检由 Starlette 按协议处理。

## 日志和中间件

请求上下文位于 CORS 和错误处理外层。为每个请求生成 UUID v4 并通过 X-Request-ID 返回，访问日志记录请求 ID、路由模板、状态码和耗时。日志包含时间、级别、模块与结构化字段，应用工厂复用日志 Handler。异常日志保留异常类型和堆栈位置，省略原始异常文本、源码行和局部变量。默认启动入口关闭 Uvicorn 原始访问日志。OpenTelemetry 后续可在此边界接入。

## 健康检查

| 探针 | 行为 |
| --- | --- |
| GET /api/v1/health/live | 200，data.status 为 alive |
| GET /api/v1/health/ready | Lifespan 启动后返回 200，仅含 application=initialized；未就绪时返回 503 |

## AGENTS.md 实际加载

从 backend/app/api 使用 Codex CLI 0.167.0 的 `codex debug prompt-input` 生成本地输入并检查规则标记。根规范中的「关键业务逻辑使用中文注释」与 backend 规范中的「API 与 Worker 共用应用服务」均实际进入提示。Agent 模块的节点规则未进入 API 目录作用域。该检查无需连接模型。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| uv sync --extra dev / uv lock --check | 通过 |
| uv pip check | 通过 |
| Ruff check / Ruff format --check | 通过，16 个 Python 文件格式符合要求 |
| Pytest + HTTPX ASGITransport | 14 项通过，无跳过或警告 |
| Uvicorn 本地冒烟 | 实际启动应用，live 与 ready 均返回 200，核验 Request ID 和就绪内容后关闭临时进程 |

测试覆盖应用工厂和文档、Lifespan、响应模型、请求 ID、业务与 HTTP 异常、输入错误、未知异常及日志脱敏、CORS、设置来源、生产密钥和重复 Handler。

## 遗留问题与 Git 状态

PostgreSQL、Redis、真实依赖就绪探针、迁移和遥测集成待对应阶段实施。本次在 Python 3.13.12 验证，Python 3.12 环境的执行验证尚未开展。

变更留在当前 main 工作区，包含后端基础工程文件与本报告。前端及第一阶段设计文档保持原样。本阶段待人工验收，下一阶段尚未启动。

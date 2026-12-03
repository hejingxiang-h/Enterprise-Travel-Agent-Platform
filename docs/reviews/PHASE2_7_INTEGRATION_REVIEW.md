# 2.7 全工程联调与最终验收

## 架构与服务

浏览器通过 Nginx 访问 Vue 3 静态文件和 FastAPI API。FastAPI 与 Celery Worker 复用后端应用包，分别运行。应用和 Worker 使用 PostgreSQL 运行角色。Redis 分别承担应用探针、Celery Broker 和有限期限结果存储。独立 Beat 投递系统探针，独立 Migration 使用迁移角色推进 Alembic。

| 服务 | 验收边界 |
| --- | --- |
| frontend | Nginx 在宿主机 `127.0.0.1:8080` 提供 SPA、刷新回退及 `/api/` 代理 |
| backend | FastAPI 启动，PostgreSQL 与 Redis 就绪检查 |
| postgres | PostgreSQL 16.15、pgvector 0.8.6、独立运行角色与迁移角色 |
| redis | Redis 8.4.0、AOF 和 RDB，持久化挂载 |
| worker | Celery 5.6.3、Prefork 并发 2，连接 database 与 queue |
| beat | 独立进程，调度结果由 Worker 执行，调度文件持久化 |
| migrate | Alembic 一次性服务，修订 `20261202_01`，退出码 0 |

## 浏览器与前端性能

使用 Playwright 1.65.2 驱动 Windows 上的 Edge 访问 Compose 内的 Nginx。5 项通过。Dashboard、演示表格、Pinia 访客状态、登录占位、双向导航及两条路由刷新均正常。正常交互无 console error 和未捕获页面异常。实际 Axios 请求经 Nginx 到达 FastAPI，返回 Request ID 和 PostgreSQL、Redis 可用状态。

401、403、404、500 由 Playwright 在浏览器网络边界注入，实测经过 Axios 拦截器及页面反馈，内部响应文本未展示。真实会话鉴权与业务授权留在后续阶段。首次在 Compose 容器切换时运行的浏览器连接被拒绝，就绪后全量重跑通过。

移除 Element Plus 全量注册和全量样式，仅在 Dashboard 引入表格、列、标签、配置组件及对应样式。路由继续按页面动态导入，登录页和布局各自保持独立分包。Element Plus 表格相关依赖及此次使用的 Axios 随 Dashboard 加载。

| Vite 6.4.6 产物 | 优化前原始 / Gzip | 优化后原始 / Gzip |
| --- | --- | --- |
| 入口 JS | 1,070.77 / 353.54 kB | 113.19 / 44.37 kB |
| 入口 CSS | 366.23 / 49.40 kB | 2.73 / 1.10 kB |
| Dashboard JS | 1.77 / 1.01 kB | 271.92 / 97.42 kB |
| Dashboard CSS | 合并于入口 | 43.25 / 6.70 kB |

入口 JS 原始体积减少约 89.4%，Gzip 减少约 87.5%。Dashboard 是最大的异步包，优化后未触发 500 kB 分包警告。数据采用 Vite 输出的压缩后原始大小与 Gzip 大小，后者属于构建估算。改动前在本机默认 Node 20.13.1 复现已有产物和警告，最终构建在 Node 24.22.3 及容器复核一致。前端 build、类型检查、ESLint、Prettier 全部通过。

## Python 兼容性与后端

| 隔离 Linux 环境 | uv 锁定依赖 | Pytest | Ruff lint / format | 应用工厂与 OpenAPI |
| --- | --- | --- | --- | --- |
| CPython 3.12.16 | 通过 | 38 通过 | 通过 | 通过 |
| CPython 3.13.12 | 通过 | 38 通过 | 通过 | 通过 |

原始导入命令误用了全局 ASGI 对象名称，两种 Python 均出现同一 ImportError。实际进程入口通过现有应用工厂创建 FastAPI。修正命令后，两环境均重新执行完整检查。GitHub Actions 已加入 3.12/3.13 矩阵，本地隔离运行与工作流使用相同锁定依赖和验证命令。工作流尚待提交后由远程触发。

## Docker 与数据持久化

Docker Engine 29.7.2、Compose 5.3.1 下执行 `config --quiet`、`build`、`up -d --wait`、`ps -a`、`logs --tail 100`。6 个常驻容器健康，Migration 退出 0。执行 `down` 后重新 `up -d --wait`，三个原有命名卷保留，Redis 标记仍可读取，既有 PostgreSQL 恢复库向量仍为 `[1,2,3]`。验收标记已删除。

使用既有隔离样本库生成新 PostgreSQL 备份，恢复到全新验收库并复查向量。仅清理此次新建恢复库及临时备份。核对应用库 Alembic 修订仍为 `20261202_01`，pgvector 0.8.6。

FastAPI 容器内使用统一 Settings 创建异步 Session，实际查询确认 `current_user = app_runtime` 且 `SELECT 1` 成功。Session 归还后借出连接数为 0，探针正常销毁连接池。Nginx 配置语法检查通过。

Worker 数据库探针 `1d0884a9-f4aa-48e9-bb6d-e7524764b778` 实测 DNS 与 `SELECT 1` 可用，普通建表、临时建表和切换迁移角色均返回 `42501`，无迁移连接配置及版本表读取权限。复用同一连接验证事务租户清理。由 PostgreSQL 终止专用测试连接后，捕获 `DATABASE_CONNECTION_LOST`，借出连接数归零并成功重连。

## Redis 与 Celery

首次原地重启 Redis 失败。启动脚本试图覆盖上次启动后由 Redis 用户拥有的配置文件，导致权限拒绝。将 Redis 的 `/tmp` 改为 tmpfs 后，使用相同的 Redis 容器和 FastAPI 容器实测就绪状态从 200 到 503 再回到 200。重新加载 AOF 后保留短期标记，并从 RDB 快照副本启动独立实例读回同一标记。验收数据已清理。

Beat 独立投递 `system.health_check`，Prefork Worker 消费并记录 `SUCCESS`。复用后端测试覆盖网络临时错误有界重试、参数和权限错误直接失败、软超时及未知结果分类。一次高负载联调中 Worker 和 Beat 的探针在启动阶段超时，Beat 的进程检查移除了 Celery 导入，Worker 检查继续使用 Broker ping，并扩大了宿主机调度余量。

整容器 SIGKILL 实测，隔离验收临时使用 25 秒可见性窗口。同一 Celery ID `d6e5fafb-9710-4e06-bc3c-022c1f54955d` 和测试业务 ID `4e3118d6-2c40-424e-9be1-6bc3cf22f85f` 重投后成功，计数为 2。Prefork 软超时返回 `EXECUTION_TIMEOUT`，硬超时报告 `TimeLimitExceeded`。

正常退出测试中，正在运行的任务执行 1 次并成功完成，Worker 停止后重新启动并恢复健康。

| 单个 Prefork 子进程 SIGKILL | Celery ID | 实测 |
| --- | --- | --- |
| 默认策略 | `cb9d758d-19f9-4894-b306-20c4bd58df87` | 尝试 1 次，`FAILURE`，随后成功执行新健康任务 |
| 验收探针任务级重投 | `9b76f5b8-547a-459d-ae97-3f75c54c0dce` | 相同 Celery ID 和测试业务 ID 尝试 2 次，`SUCCESS`，随后成功执行新健康任务 |

两次均保持原 Worker 主进程。验收结束后恢复可见性 120 秒，保持全局 `task_reject_on_worker_lost=false`，关闭探针。最终远程任务注册查询只返回 `system.health_check`，六个常驻服务健康，迁移退出 0。

## Git、规范与历史事项

起始 `main` 同步至 `origin/main` 的 `53c5aca`，根 `AGENTS.md` 已有未提交规范补充。本次仅收尾该文件多余空行，保留规则内容。核查了根、前后端、前端 API 规范和基础设施设计，以及 2.1 至 2.6 的历史评审。变更留在工作区等人工验收。

`git diff --check` 通过。`.env` 已忽略且未被跟踪，改动及新增文件与本地部署口令比对未发现匹配，构建和浏览器结果目录被忽略。浏览器测试和 Python 测试未加入跳过逻辑。

| 历史事项 | 2.7 处置 |
| --- | --- |
| 2.1 骨架和空目录 | 保持模块边界，Git 自然只跟踪实际文件 |
| 2.2 包体积与浏览器检查 | 按需导入并完成真实浏览器验证，真实登录和业务权限后续处理 |
| 2.3 Python 3.12 | 新增 3.12/3.13 CI 矩阵，两个隔离环境通过 |
| 2.4 数据库与恢复 | 已验证本地真实数据库和备份恢复，正式环境角色授权、SSL、业务表 RLS、复合约束和向量索引切换待后续 |
| 2.5 Redis 与 Celery | 复核本地持久化、Prefork 和重试，部署 TLS/ACL、失败持久化和人工重投仍待对应环境与业务阶段 |
| 2.6 部署与补充修订 | 完成 Compose 启停、数据卷保留和故障复核，生产密钥平台和恢复时限待正式部署 |

完整业务 RLS、幂等账本、Outbox、Lease、Fencing Token、LangGraph Checkpoint、Tool Routing、RAG 多模态、MCP SSRF、生产级 Trace/Span/Metrics 与 Agent Evaluation 保留在后续阶段。

## 启动与恢复

首次配置 `.env` 后构建镜像并执行 `docker compose up -d --wait`。日常检查 `docker compose ps -a`、`docker compose logs --tail 100` 和浏览器就绪状态。用 `docker compose down` 停止并保留卷。数据库归档恢复到新验收库，Redis 从原卷 AOF 恢复，RDB 使用快照副本隔离验证。完整变量说明、浏览器复跑命令及运维步骤见 [README](../../README.md)。

## 验收结论

阶段 2.7 本地工程底座联调通过，已保留运行中的开发栈供人工验收。GitHub Actions 远程运行需在提交后触发。阶段 2.7 文件尚未提交，第三阶段尚未开始。

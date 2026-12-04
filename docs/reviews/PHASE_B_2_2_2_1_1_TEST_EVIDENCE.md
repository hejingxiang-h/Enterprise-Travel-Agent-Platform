# PHASE B.2.2.2-1.1 测试证据

## 实际 Compose、进程和 LOGIN

执行 `pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1`。脚本用独立 Compose project、一次性卷与随机测试凭据；环境变量原值由 finally 恢复。只读检查输出变量名的内部判断、公开角色名、布尔值及脱敏日志。镜像基于缓存运行依赖和本轮工作树源码，未使用现有持久库。

- 首次部署已正常启动，首次 Worker 检查误选了 exec 前仍带原始参数的包装进程，未获取已转换的 Redis 配置，探针错误退出。保留[失败日志](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212027-915aa5af/runtime-probes.log)。探针改按实际 Python 模块 argv 定位服务进程，业务断言保持。
- 复跑 [容器清单](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212319-79d95c77/compose.log)、[真实进程与权限证据](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212319-79d95c77/runtime-probes.log)、[服务输出](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212319-79d95c77/services.log)、[命令与退出码](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212319-79d95c77/commands.log)和[清理](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261204-212319-79d95c77/cleanup.log)。
- Compose 验收单独在隔离库为已有 worker_dispatch_service 设置临时密码，不改变其权限。检查进程通过一次性环境连接；普通 Worker 未接收这份凭据。真实 ACL 拒绝查询 Task、切换 app_runtime 与 app_migrator，SQLSTATE 42501。

## 基线和全目录回归

复用 `tests/verify-phase-b-2-2-2-1.ps1`。专项增加真实 worker_dispatch_service 检查，保留三个 Attempt 函数、同租户与跨租户、GUC、连接池、回滚、匿名 FastAPI 和共享 app_runtime 的历史信任边界断言。新单元测试验证 7 类误注入、共享 dotenv 忽略和显式运行/迁移 DSN 拒绝。

首轮专项 16 通过。首轮全目录实际 171 passed、11 errors、16 NOT_RUN，11 个既有 Redis 单元测试的 Fixture 意外继承验收进程的迁移环境，触发新增的安全拒绝。修订该 Fixture，明确 Redis-only 设置没有普通或迁移 DSN，保留既有断言与[首轮回归日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-211643-84367e008752/full-pytest.log)及 JUnit。

现有守卫继续显式记录 16 个 downgrade 相关用例 NOT_RUN，真实执行日志没有降级操作。生产身份转换与 Gateway 写入不是本轮执行内容。

| 最终 run 20261204-212321-7dbb0a8ccd29 | 收集 | Passed | Failed | Errors | Skipped | Xfailed | NOT_RUN |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| PostgreSQL 专项 | 16 | 16 | 0 | 0 | 0 | 0 | 0 |
| 后端全目录 | 198 | 182 | 0 | 0 | 0 | 0 | 16 |

专项也属于全目录结果，数量不叠加。两条 Pytest 均退出 0，Ruff lint 与 format --check 均通过。前端未变更，TypeScript 检查不适用。[专项](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-212321-7dbb0a8ccd29/postgresql-tests.log) · [全目录回归](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-212321-7dbb0a8ccd29/full-pytest.log) · [命令及退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-212321-7dbb0a8ccd29/commands.log) · [环境恢复](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-212321-7dbb0a8ccd29/environment-restore.log) · [临时容器清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-212321-7dbb0a8ccd29/cleanup.log)

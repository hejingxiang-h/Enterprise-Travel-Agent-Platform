# B.2.2.2-3 测试证据

运行命令

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18
pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1
git diff --check
```

测试使用一次性 Docker PostgreSQL 和 Redis，降级相关项按限制标记 NOT_RUN。初次运行 `20261205-104008-70b69cf30002` 因 Docker Linux Engine 未启动而在容器创建前失败，原始日志保留。

## PostgreSQL 专项与历史升级

[20261205-104345-e35ae7627d52](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-104345-e35ae7627d52/commands.log) 实际执行 PostgreSQL 专项 33 项，全部通过。历史库按 18 → 19 → 20 → 21 前向升级，回填前后的历史身份与业务字段按排序后的完整行指纹比对一致，新增三列单独核对。历史 Attempt 的命令绑定为空，命令表没有被回填。Migration 18 的三个 Attempt 只读入口回归通过。Migration 01～20 与上一阶段验收 ZIP 源码逐字节一致。

- 真库批次涵盖签发、回滚、原版本读回、相同摘要重放、异参冲突、错误父对象、Task 旧版本、底表写入拒绝和 SET ROLE 拒绝。
- 两连接通过 pg_blocking_pids 确认真实等待。并发同请求返回同一 Permit；撤销领先时拒绝并且无新增命令；AUTH-01 Scope 锁等待期间到期后收到 SQLSTATE 42501，原主体保持 ACTIVE。
- 系统目录验证函数所有者为 NOLOGIN、NOSUPERUSER、NOBYPASSRLS，PUBLIC 无 EXECUTE，两张新表开启 FORCE RLS。触发器拒绝把新 Attempt 改为历史记录。

后端全目录回归收集 215 项，执行 199 项且全部通过，另外 16 项降级相关用例为 NOT_RUN。Ruff lint、Ruff format --check 与 git diff --check 均通过。退出码、JUnit 和隔离 PostgreSQL／Redis 清理结果均保留。验收脚本在 finally 恢复进程环境变量，当前运行未单列恢复结果日志。

## 空库部署与 Worker 回归

[隔离 Compose 20261205-105034-8b315e7d](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261205-105034-8b315e7d/commands.log) 使用空数据库和当前源码，迁移容器成功退出。普通 Worker 实际进程没有数据库配置，仍处于 queue-only 网络并成功执行 Redis 任务。专用 Dispatch LOGIN 无 Task 直读或高权限角色切换，FastAPI 和 Relay 使用独立角色。隔离容器和卷清理均通过。本轮镜像构建复用既有依赖底图。

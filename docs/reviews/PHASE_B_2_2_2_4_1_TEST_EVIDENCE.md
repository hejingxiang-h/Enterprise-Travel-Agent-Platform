# B.2.2.2-4.1 真实 PostgreSQL 测试证据

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18 -InvalidPermitHistoryOnly
pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1
git diff --check
```

每次数据库验收使用独立临时 PostgreSQL 和 Redis 容器。原始命令、退出码、JUnit、角色和真实阻塞证据随包交付。测试不执行降级，16 项相关用例记为 NOT_RUN。

真实 PostgreSQL 的事务回滚与同一命令提交后读回属于数据库层验证。网络层提交响应丢失标记 NOT_RUN，未模拟成真实断网通过。后续还能补充多个 Gateway 的原命令换绑授权，以及全部 Lease／Task 写竞争排列。

## 前向升级、并发与回滚

[非空库与全目录运行 20261205-111153-538bd4f0c1a8](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-111153-538bd4f0c1a8/commands.log) 的 PostgreSQL 专项为 46 passed。Migration 22 应用后对历史记录进行排序 SHA-256 比较，Migration 21 的新增历史列单独核对，历史未伪造命令。既有三个 Attempt 读取接口回归通过。

真实双连接用 `pg_blocking_pids` 确认同命令阻塞和同一预约结果。任务锁超时用例观测实际阻塞及 SQLSTATE 55P03。四个真实写入故障分别在 Ledger CAS、Attempt INSERT、Event INSERT、Command UPDATE 前注入，验证没有遗留命令、代次、审计或部分 Lease 变更。另包含同 Actor 异 Gateway Scope、真实 AsyncSession 签发/读回/回滚，以及 Task 版本变化后摘要拒绝。

后端全目录回归共收集 228 项，212 项通过，16 项降级相关用例 NOT_RUN。Ruff lint、Ruff format --check 与 git diff --check 通过。

[PERMIT-06 隔离负向运行 20261205-111940-5f4251a3f711](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-111940-5f4251a3f711/commands.log) 在独立 Migration 20 库制造活跃历史 Task 已请求取消。升级 21 返回非零且诊断为 ACTIVE_TASK_QUALIFICATION。实际目录仍显示 20，历史 Attempt 指纹相同，Permit 表、新 Attempt 字段和临时 RLS 策略无残留。

[隔离 Compose 20261205-112049-db9b69dd](PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261205-112049-db9b69dd/commands.log) 在空库运行迁移容器，API、Worker、Relay、Beat 健康检查和实际进程探针通过。普通 Worker 无数据库环境变量、所在网络无法解析 PostgreSQL 服务名、Redis 任务成功。容器及卷清理通过。

[最终预约运行 20261205-112231-2c26dcd06969](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-112231-2c26dcd06969/commands.log) 在新空库执行最新 Migration 22，预约专项 24 passed。覆盖同命令读回、Lease 续期/接管竞争、主体撤销、Task 取消及 Fence 推进、Ledger 并发版本变化，以及过期、SUPERSEDED、摘要篡改和 SQLAlchemy Scope 回归。该运行保留独立 JUnit、隔离容器清理和环境变量恢复校验。

[PERMIT-06 最终复跑 20261205-112358-27c4246ce468](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-112358-27c4246ce468/commands.log) 再次通过历史快照、revision 20、无新结构或临时策略、容器清理和环境变量恢复校验。首次数据库断言通过但脚本恢复校验退出非零，原日志保留。

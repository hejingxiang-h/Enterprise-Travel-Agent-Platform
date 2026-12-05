# B.2.2.2-2.1 真实 PostgreSQL 与部署测试证据

## 命令

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-2-1-stability.ps1
git diff --check
```

数据库为独立临时实例。后端全目录回归按要求禁止降级，相关项目在日志标为 NOT_RUN；Ruff lint、Ruff format --check 与 JUnit 原始日志随包交付。没有使用真实供应商或生产数据。

## 已有证据

- 首轮 `20261204-215719-7013449b5b23` 专项 23 项通过；全回归随后暴露专项和回归重复使用同一真实 LOGIN 的测试隔离问题，导致两项唯一约束失败。原始证据保留。测试改为每个用例创建独立临时 LOGIN，保留所有断言。
- 历史库运行 `20261204-215956-f25869d90e2f` 验证 18 → 19 → 20。对 Tenant、Task、Intent、Registry、Ledger、Gateway Principal、Gateway Lease、Attempt、Event、Task Grant、Outbox 和 Receipt 比较排序后的完整行 SHA-256。同时在 19 创建并对照保留了 Recovery Principal 与 Grant 授权历史。
- 并发用例使用真实的 `pg_blocking_pids` 屏障。覆盖 Recovery 撤销/续发双方向、并发初次签发、并发续发、旧版本撤销、主体撤销与签发/读取、回滚。Verifier 覆盖撤销先持锁时续发拒绝。对照证据为 `postgresql-tests.log` 和 JUnit。
- 部署脚本仅构建一次性源码审计镜像，依赖使用已有运行镜像，逐轮清理独立容器及卷。Celery 定向测试保存脱敏后的 Worker 标准输出、Broker 实际消费与 Relay 发布结果。未改变测试超时和断言。

## 最终 PostgreSQL 专项

[最终隔离运行 20261204-220220-6b8a63650bef](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-220220-6b8a63650bef/commands.log) 专项 28 passed，0 failed、0 errors、0 skipped。历史升级三个快照逐表匹配，既有 Attempt 三个读取接口回归通过。专项新增的登录隔离、Verifier 撤销竞争、密钥轮换、普通 Worker 直接访问拒绝及真实函数 ACL 均有断言。Migration 19 已与上一轮 ZIP 字节比对一致，01～18 无工作区差异。

最终后端回归共收集 210 项，194 passed、0 failed、0 errors、0 skipped、0 xfailed、16 NOT_RUN。第二轮旧测试隔离问题的结果为 192 passed、2 failed、16 NOT_RUN，保留原始证据。Ruff lint、Ruff format --check 和 git diff --check 均通过。

## 三组独立稳定性复验

| 轮次 | Celery 真实发布与消费 | Compose 健康与运行进程验收 |
| --- | --- | --- |
| 1 | `20261204-220454-b264eb2de6ed`，59.785 秒，通过 | `20261204-220553-f16a0824`，71.491 秒，通过 |
| 2 | `20261204-220704-588b01fcc593`，32.949 秒，通过 | `20261204-220737-965022f5`，69.513 秒，通过 |
| 3 | `20261204-220846-7ebd5835dcf0`，32.611 秒，通过 | `20261204-220919-4d363bfd`，74.157 秒，通过 |

[复验汇总](PHASE_B_2_2_2_2_1_EVIDENCE/20261204-220451-7c2bab73/results.log) 的耗时包含一次性环境启动和清理。各 Celery 运行保留 Broker 已连接、Worker ready、两次 Relay 发布和原始脱敏诊断；ready 原始日志行没有时间戳，首条结构化消费记录及 Compose 的 Worker ready 均有时间戳。各 Compose 运行保留健康检查、Worker 运行进程无数据库凭据、Redis 任务通过、Relay 使用受限角色、Beat 调度、FastAPI 未认证返回 401 及清理记录。

上一阶段的 Celery 超时与 Compose Worker 健康检查超时在三组独立复验中均未复现。证据不足以判断两项历史超时的根因。

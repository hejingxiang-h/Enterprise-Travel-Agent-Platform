# PHASE B.2.2.2-1 真实 PostgreSQL 测试证据

## 复现命令

从项目根目录运行：

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1
```

脚本经 Docker 启动回环绑定的独立临时库，执行角色预置、pgvector 初始化及 `python -m alembic upgrade head`。随后复核 `alembic current`、`alembic heads`，从 backend 运行以下命令：

```powershell
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s tests/integration/test_postgresql_engineering_baseline.py
```

连接凭据由脚本进程注入。管理员仅负责库准备及夹具写入，Worker 与 Runtime 查询使用真实 LOGIN。数据库锁测试的两个事务均使用 app_runtime 独立会话。脚本有 finally 清理容器，最终只读核查确认基线容器为 0，既有项目 PostgreSQL 容器保持停止。

## 原始日志与结论

| 证据 | 结果 |
| --- | --- |
| [bootstrap.log](PHASE_B_2_2_2_1_EVIDENCE/bootstrap.log) | PostgreSQL 16.15、pgvector 0.8.6、独立角色配置 |
| [migration.log](PHASE_B_2_2_2_1_EVIDENCE/migration.log) | current 和 head 均为 20261203_18 |
| [postgresql-tests.log](PHASE_B_2_2_2_1_EVIDENCE/postgresql-tests.log) | 最终 11 passed，目录、角色授权、RLS 和双连接的实际输出 |
| [initial-postgresql-tests.log](PHASE_B_2_2_2_1_EVIDENCE/initial-postgresql-tests.log) | 首轮 10 passed；补测实际表所有者 FORCE RLS 前的原始结果 |
| [cleanup.log](PHASE_B_2_2_2_1_EVIDENCE/cleanup.log) | 最终容器停止输出 |
| [ruff.log](PHASE_B_2_2_2_1_EVIDENCE/ruff.log) | 新增测试的 lint 与格式检查通过 |

## 双连接结果与锁序判断

日志包含执行 SQL、A/B 的 PID、期望与实际 SQLSTATE、耗时、死锁标记和回滚结果。普通单行锁竞争和父行 FK 保护与 V3 FINAL 对应锁模式兼容；它们只验证数据库机制。反向加锁条目故意违反 V3 FINAL 同级稳定主键顺序，用数据库 pg_blocking_pids 确认 A 已等待 B，再让 B 反向申请锁。实际 PostgreSQL 中止一个事务，SQLSTATE 40P01，另一事务继续。

~~~text
LOCK A=122 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR KEY SHARE] B=123 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE] expected=00000 actual=00000 elapsed_ms=10.5 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=125 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR SHARE] B=126 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE] expected=55P03 actual=55P03 elapsed_ms=307.7 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=128 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] B=129 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR KEY SHARE] expected=55P03 actual=55P03 elapsed_ms=305.9 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=131 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] B=132 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR SHARE] expected=55P03 actual=55P03 elapsed_ms=305.4 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=134 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] B=135 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE] expected=55P03 actual=55P03 elapsed_ms=306.2 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=137 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] B=138 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] expected=55P03 actual=55P03 elapsed_ms=307.1 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
LOCK A=140 [INSERT INTO public.agent_tasks (tenant_id,id,session_id,agent_id,actor_id,previous_task_id,thread_id,status, version,deadline,input_ref,version_snapshot) SELECT tenant_id,$3,session_id,agent_id,actor_id,id,$3::uuid::text,status, version,deadline,input_ref,version_snapshot FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2] B=141 [SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE] expected=55P03 actual=55P03 elapsed_ms=333.7 deadlock=no; A/B ROLLBACK -> B NOWAIT successful
DEADLOCK A=144 397c32df-0b19-42d6-9fac-ffa70c2b862c->a6dd75ac-73a5-4160-a796-0f4c4f52e230; B=145 a6dd75ac-73a5-4160-a796-0f4c4f52e230->397c32df-0b19-42d6-9fac-ffa70c2b862c; SQL=[SELECT id FROM public.agent_tasks WHERE tenant_id=$1 AND id=$2 FOR UPDATE]; expected=40P01/00000 actual=['40P01', '00000']; elapsed_ms=1022.3; deadlock=yes; deliberately violates same-rank stable ordering
~~~

## 最终补测命令、留痕与统计口径

运行 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1`。脚本为每次执行生成 run_id，在 PHASE_B_2_2_2_1_EVIDENCE/runs 下保存所有原始输出、脱敏 JUnit、commands.log、清理与 Ruff 证据。原始 11 项验收日志保留。专项与全目录收集均使用 PostgreSQL 16.15、pgvector 0.8.6 及 Redis 8.4 测试容器，数据库 CLI 只执行正向 upgrade、current、heads。

全目录收集通过 `python tests/baseline_no_downgrade.py -p no:cacheprovider -vv --capture=tee-sys` 调用既有用例。NOT_RUN 是用户禁止执行 downgrade 后的显式筛除，包含间接依赖 deployment fixture 的用例及直接降级（含离线 SQL）用例。具体 16 个节点 ID 均保存在全量日志中。入口另阻断任何遗漏的 Alembic downgrade 调用。未跳过任何本轮专项。

- 首次补测专项 **15 passed**。全目录回归 **168 passed、1 failed、2 errors、16 NOT_RUN**。既有 Redis 重启和 Worker 身份用例拒绝首轮脚本分配的容器名，保留 [首轮回归及失败证据](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210238-9ea9bced3cae/full-pytest.log)。
- 脚本改用既有测试明确允许的隔离 Redis 名称，未修改原断言。第二轮全目录 **171 passed、16 NOT_RUN**，失败及错误均为 0，见 [第二轮回归](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210417-af4998a1dff5/full-pytest.log)。这两次 commands.log 的 NOT_RUN 计数少一是因 Pytest 在首条标签前追加 collection 提示。原报告原样保留，按 Pytest 汇总及逐项标签复核为 16。最终脚本已修正该计数。
- 专项新增三项 Attempt 函数矩阵和一项 HTTP/连接池事务测试。真实查询 PID、HTTP 401／404／500、旧租户不可见以及回滚后的原版本值均在测试中断言。HTTP 500 是隔离测试主动注入，用于验证回滚。

| 最终运行 20261204-210651-9d80af22e7f3 | 总数 | Passed | Failed | Skipped | Xfailed | Errors | NOT_RUN |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| PostgreSQL 专项 | 15 | 15 | 0 | 0 | 0 | 0 | 0 |
| 后端全目录 | 187 | 171 | 0 | 0 | 0 | 0 | 16 |

两份 Pytest 日志均退出 0。专项 15 项也包含在全目录统计中；不合并计数。全仓 Ruff lint 与 format --check 通过。最终执行还在同一 PowerShell 进程验证执行前传入的 DATABASE_URL 与 PG_BASELINE_PORT 哨兵值恢复，PostgreSQL 和 Redis 容器均清理并核验不存在。

[最终专项](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210651-9d80af22e7f3/postgresql-tests.log) · [最终全目录回归](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210651-9d80af22e7f3/full-pytest.log) · [命令与退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210651-9d80af22e7f3/commands.log) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210651-9d80af22e7f3/cleanup.log) · [环境恢复](PHASE_B_2_2_2_1_EVIDENCE/runs/20261204-210651-9d80af22e7f3/environment-restore.log)

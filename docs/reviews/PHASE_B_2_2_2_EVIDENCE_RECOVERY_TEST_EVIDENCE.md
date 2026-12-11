# Evidence + Recovery 测试证据

## M39 正式交付运行

`20261211-155218-72ae00d1c0f4` 使用 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18`。隔离 PostgreSQL 非空历史升级到 M39，历史行和授权摘要一致。PostgreSQL 专项 **94 项通过**，后端全量 **320 项通过**。两套测试均为 0 failed、0 errors、0 skipped、0 xfailed。16 项降级用例为 NOT_RUN。Ruff 两项通过，临时容器已清理，运行前环境已恢复并验证。

[命令与退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-155218-72ae00d1c0f4/commands.log) · [PostgreSQL 日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-155218-72ae00d1c0f4/postgresql-tests.log) · [PostgreSQL JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-155218-72ae00d1c0f4/postgresql-tests.xml) · [全量日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-155218-72ae00d1c0f4/full-pytest.log) · [全量 JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-155218-72ae00d1c0f4/full-pytest.xml)

## M39 并发专项与首轮全量回归

执行 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18`，运行标识 `20261211-154604-1ff1501165cd`。隔离 PostgreSQL 16.15/pgvector 0.8.6 非空历史库前向升级到 M39，历史记录和授权摘要一致。

PostgreSQL 综合专项 **94 passed**，0 failed、0 errors、0 skipped、0 xfailed。真实双连接观测 Verifier Key 撤销、Gateway 撤销、人工批准撤销和并发归约的数据库锁等待。Recovery 子进程在数据库写入后、提交前被终止，原写入整体回滚，原领取代次续跑并只形成一份回执。

真实 loopback Mock 验证查询是在持久领取提交后发起，原预订请求保持一次。可信成功和持久封存拒绝均完成两步归约，普通拒绝未提供封存查询证据，缺证及未知继续冻结。历史回执读回不触发重新查询或外发。M31 四种原有 Mock HTTP 路径均通过。

[命令及退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/commands.log) · [迁移](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/migration.log) · [PostgreSQL 日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/postgresql-tests.log) · [PostgreSQL JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/postgresql-tests.xml)

首轮全量 319 项通过、1 项失败、16 项降级用例 NOT_RUN。既有 Worker 入口测试读取 `live.prom` 时遇到 Windows 原子替换文件的短暂共享冲突。读取端在原有 25 秒时限内等待同一计数，保留全部指标、权限及行为断言。[失败日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/full-pytest.log) · [失败 JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-154604-1ff1501165cd/full-pytest.xml)

## 整改增量测试

- M33 专项 2 项通过，验证非空历史升级、Head 断言、署名证据登记、异内容冲突与原子待办。[原始运行](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-152304-c71bcd227698/commands.log)
- M34 专项 2 项通过，验证双登录领取、过期接管、旧代拒绝和回执复用。[原始运行](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-152546-8775f16c037c/commands.log)
- M35、M36 和 M37 专项分别 3、4、5 项通过。M36 观测真实 PostgreSQL 等待 Gateway 撤销。M37 验证请求者与审批人分离、撤销、消费及历史读回。[M35](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-152922-7915fde70aa2/commands.log) · [M36](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-153240-2c630a2c32fa/commands.log) · [M37](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-153532-2626670431c6/commands.log)
- M38 专项 6 项通过，包括实际 Recovery 子进程在事务提交前被终止、续跑无孤立回执及封存拒绝终局。[原始日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-153826-ae7e741a138b/evidence-registration-tests.log)
- 一次整改中途回归在临时库升级到 M34 后，测试进程读取了已前进到 M35 的源码。旧库与新源码错配被 Head 断言检出，有 1 项失败。该运行仅用于保留迁移漂移证据。[失败记录](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-152646-2f84287c77d3/full-pytest.log)

## M32 首轮冻结历史

冻结基线为 `b0ad39d` 加当前 M32 工作区，Alembic Head 为 `20261203_32`。测试使用脚本创建并清理的独立临时容器，PostgreSQL 16.15 和 pgvector 0.8.6。没有执行数据库降级。

## 当前阶段独立专项

执行 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18 -RecoveryEvidenceStorageOnly`，运行标识 `20261211-151256-fdf746046e5b`。历史记录摘要在前向升级到 M32 后一致。真实 PostgreSQL 专项 **4 passed**，0 failed、0 errors、0 skipped、0 xfailed。

专项检查已启用 FORCE RLS、七条经校验的复合外键指向完整唯一目标，以及 app_runtime、专用 Evidence Verifier、专用 Recovery 登录均无法直接访问未公开的新表。容器已清理，脚本恢复并验证进程环境变量。

[执行命令](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151256-fdf746046e5b/commands.log) · [迁移](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151256-fdf746046e5b/migration.log) · [原始日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151256-fdf746046e5b/recovery-evidence-storage-tests.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151256-fdf746046e5b/recovery-evidence-storage-tests.xml)

## 基线专项与全量回归

执行 `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18`，运行标识 `20261211-151233-f1704ea97172`。临时非空历史库升级到 M32，历史记录摘要一致。

既有 PostgreSQL 基线专项 **82 passed、1 failed**，0 errors、0 skipped、0 xfailed。失败项为 `test_catalog_and_migration_head`，测试预期仍固定为 M31，数据库实际为 M32。未修改断言。

[执行命令](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/commands.log) · [PostgreSQL 原始日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/postgresql-tests.log) · [PostgreSQL JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/postgresql-tests.xml)

后端全量回归 **311 passed、1 failed**，0 errors、0 skipped、0 xfailed。16 项降级相关用例为 NOT_RUN。唯一失败为同一个 Head 断言。Ruff lint、Ruff format --check 和 Git diff --check 通过。临时容器已清理，进程环境变量已恢复并复核。

[全量原始日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/full-pytest.log) · [全量 JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/full-pytest.xml) · [Ruff](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/ruff.log) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261211-151233-f1704ea97172/cleanup.log)

## 阶段端到端证据缺口

Evidence 登记与撤销竞争、Todo 认领与旧代拒绝、Recovery 过期接管、UNKNOWN 对账终局、人工职责分离、重复归约和进程故障恢复均为 **NOT_RUN**。当前工作树未提供这些闭环的运行写入口。M31 的实际 Mock HTTP 成功、拒绝、响应丢失和超时仅用于核对已验收执行基线。

本轮基线复测再次记录四种 Mock HTTP 结果。每种场景实际发出一次请求，成功、响应丢失、超时各产生一次模拟副作用，明确拒绝产生零次。响应丢失和超时均停在 UNKNOWN。基线锁测试使用双连接核对旧路径的锁兼容、锁等待与回滚释放；新阶段缺少运行写入口，因此没有 Evidence 及 Recovery 锁序、并发或重试幂等的实际验证证据。

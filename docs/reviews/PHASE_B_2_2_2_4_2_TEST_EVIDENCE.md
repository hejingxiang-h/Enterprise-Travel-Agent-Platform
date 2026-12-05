# B.2.2.2-4.2 测试证据

本轮验证前置安全边界，不执行供应商调用，不执行降级。命令如下。

```powershell
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18
pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1
pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -ConsumptionPrerequisitesOnly
git diff --check
```

第三条仅重复定向专项。数据库和 Broker 使用独立临时 Docker 容器，原始日志、JUnit、角色目录、退出码和清理记录随包交付。

| 场景 | 边界 |
| --- | --- |
| 真实数据库、Gateway LOGIN 与 AsyncSession | claim、renew、reserve、事务回滚和已提交预约读回属于现有接口 |
| Lease 续期与失效预约 | 验证预约截止、Task 取消、Task Fence 和 Command 截止变化后保留历史且不产生消费审计 |
| Outbox 状态与锁 | 使用隔离维护连接测 KEY SHARE 与 SHARE 的真实锁差异，使用 pg_blocking_pids 确认等待 |
| consume_permit、ATTEMPT_AUTHORIZED、消费失败注入、网络响应丢失 | NOT_RUN，执行授权证明来源和适用审批仍缺失 |

## 隔离 PostgreSQL 数据库证据

20261205-115834-3e69a35aa08f（本地证据路径 `PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-115834-3e69a35aa08f/commands.log`） 的 PostgreSQL 专项为 **63 passed**，其中本轮新增前置用例 6 项。真实维护 UPDATE 能将测试 Outbox 从 PUBLISHED 改为 PENDING；在 KEY SHARE 下完成，在 SHARE 下由真实阻塞以及 SQLSTATE 55P03 证实被阻止。这证明数据库形状约束不等同于状态不可逆约束。该测试不为生产角色增加写权限。

Gateway 的真实 AsyncSession 验证 claim、renew、reserve、回滚、提交和历史读回。Lease 续期后，过期 Attempt、已取消 Task、变化的 Task Fence、过期 Command 均没有产生 ATTEMPT_AUTHORIZED；现有预约数据保持历史读取语义。现有 18 → 19 → 20 → 22 的迁移链及历史数据比较通过，21 由最终 Upgrade 链路经过。

## 首轮回归与部署

首轮全回归 227 passed、2 failed、16 NOT_RUN。两个失败均位于既有 Relay Broker Stop 模块。发现新增 KEY SHARE 用例将临时 PENDING 行提交到了共用隔离库，导致后续 Relay 扫描干扰。修正为事务显式回滚，并在同一用例内由第三连接确认 Outbox 恢复到 PUBLISHED。首轮失败日志原样保留。

空库隔离 Compose 20261205-120530-0a7c234e（本地证据路径 `PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261205-120530-0a7c234e/commands.log`） 的服务部署、实际 Worker 进程凭据隔离、Redis 任务、FastAPI、Relay 与 Beat 探针通过，容器和卷清理通过。Compose 运行使用上一轮一致的业务源码；之后的修改仅限隔离 PostgreSQL 测试回滚。

## 最终工作区源码回归

最终运行 20261205-120722-1f6d82dde682（本地证据路径 `PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-120722-1f6d82dde682/commands.log`） 使用修正后的测试，PostgreSQL 专项 **63 passed**，后端全目录 **229 passed／16 NOT_RUN**，0 failed、0 errors、0 skipped。此前两个 Relay 用例均通过。Ruff lint、Ruff format --check、git diff --check、隔离容器清理和进程环境变量恢复验证均通过。

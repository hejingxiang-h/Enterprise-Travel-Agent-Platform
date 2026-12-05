# B.2.2.2-4.2-A 测试证据

在独立临时 Docker PostgreSQL/Redis 执行；历史业务库不参与。16 项降级相关用例按原规则计为 NOT_RUN。

- 历史升级、PostgreSQL 专项及全回归命令为 pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18。
- 空库与 Worker 隔离命令为 pwsh -NoProfile -File tests/verify-runtime-security-deployment.ps1。
- 原始日志、JUnit XML、退出码与清理证据随本地评审包保存。

首轮 20261205-153025-c0cb07d5b6df（本地证据路径 `PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-153025-c0cb07d5b6df/commands.log`） 确认 18 → 19 → 20 → 23 历史升级链（21 和 22 在升级 head 时依次执行）、旧行摘要一致、PostgreSQL 专项 67 passed 和后端全量 234 passed、16 NOT_RUN。该轮专项与全量收集时间不同，之后又补充了对象故障及会话范围用例，另做最终整体验证。目录和临时环境清理均有记录。Draft 2020-12 Fixture 校验和旧 Migration 01～22 逐字节核验通过。

空库隔离 Compose 20261205-153803-47b7e0ab（本地证据路径 `PHASE_B_2_2_2_1_1_EVIDENCE/runs/20261205-153803-47b7e0ab/commands.log`） 的迁移容器、后端、Worker、Relay、Beat、真实进程凭据和网络隔离探针均通过，容器与数据卷清理通过。运行底图复用既有依赖。未连接生产对象存储或真实供应商。

最终运行 20261205-153952-2762f470d0b2（本地证据路径 `PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-153952-2762f470d0b2/commands.log`） PostgreSQL 专项 70 项通过，后端全目录 236 项通过、16 项 NOT_RUN，0 failed、0 errors、0 skipped。覆盖真实独立身份、原对象 HMAC 与旧 Key 拒绝、固定 golden vector、底层改写拒绝、跨作用域 GUC 拒绝、目录撤销与登记的真实锁竞争、数据库回滚遗留隔离对象及对象缺失/替换拒绝。Ruff lint、Ruff format --check、git diff --check、容器清理和进程环境恢复验证通过。

本轮同一快照并发使用真实阻塞证据；编译登记的同 ID 重放已验证。双编译者并发重放、独立的同 ID 异内容竞争以及自动清扫流程未单独执行，保留为后续验收项。生产存储、IAM 和真实供应商 NOT_RUN。

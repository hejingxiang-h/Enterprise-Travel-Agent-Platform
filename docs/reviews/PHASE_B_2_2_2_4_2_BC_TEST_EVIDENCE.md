# B.2.2.2-4.2-BC 已执行测试证据

在工作区执行，数据库专项复用隔离 Docker 基线脚本。使用临时数据目录，未连接现有业务数据库。

| 范围 | 命令 | 证据 |
| --- | --- | --- |
| 可信请求 PostgreSQL 专项 | `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -TrustedRequestsOnly` | 9 passed，包含两个真实阻塞用例。[命令及退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160329-2ecae0bb05d0/commands.log) · [日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160329-2ecae0bb05d0/trusted-request-tests.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160329-2ecae0bb05d0/trusted-request-tests.xml) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160329-2ecae0bb05d0/cleanup.log) |
| Ed25519 与正文规范化 | `python -m pytest -p no:cacheprovider -q tests/unit/test_execution_proof_crypto.py` | 39 passed。[命令及退出码](PHASE_B_2_2_2_4_2_BC_EVIDENCE/runs/20261205-160848-59ee2efdf2f7/commands.log) · [日志](PHASE_B_2_2_2_4_2_BC_EVIDENCE/runs/20261205-160848-59ee2efdf2f7/proof.log) · [JUnit](PHASE_B_2_2_2_4_2_BC_EVIDENCE/runs/20261205-160848-59ee2efdf2f7/proof.xml) |
| 历史升级、PostgreSQL 权限与并发专项 | `pwsh -NoProfile -File tests/verify-phase-b-2-2-2-1.ps1 -FromPopulated18` | 非空隔离库从 18 前向升级到 23，历史数据摘要一致。专项 72 passed。[迁移日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/migration.log) · [专项日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/postgresql-tests.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/postgresql-tests.xml) |

签名向量测试覆盖错误公钥、截断签名、字段改写、时区归一化和无效有效期。数据库授权、Key 撤销、Proof 写入、审批过期及跨租户决策需要后续数据库实现与真实测试。

同一 `-FromPopulated18` 运行的全量回归收集 293 项，277 passed，0 failed、errors、skipped 或 xfailed，16 项降级用例 NOT_RUN。Ruff lint、Ruff format --check 及 `git diff --check` 通过。原始执行证据包含临时容器清理及进程环境恢复日志。[命令和退出码](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/commands.log) · [全量日志](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/full-pytest.log) · [JUnit](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/full-pytest.xml) · [清理](PHASE_B_2_2_2_1_EVIDENCE/runs/20261205-160803-2aab355202fd/cleanup.log)

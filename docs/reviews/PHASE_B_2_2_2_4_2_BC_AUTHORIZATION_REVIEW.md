# B.2.2.2-4.2-BC 工程检查点

状态为部分完成。当前 Alembic Head 为 `20261203_23`。本轮只有签名格式及其测试、4.2-A 双编译者并发补测和相关文档变更。

## 已完成

签名正文 v1 使用 `enterprise-travel/execution-authorization-proof/v1` 加一个 NUL 字节作为域前缀。正文为 UTF-8 紧凑 JSON，对象键排序，UUID 使用小写标准形式，二进制摘要使用小写十六进制，时间统一为 UTC 微秒精度。Ed25519 签署完整字节串，SHA-256 另行生成 Proof Payload Digest。业务 HMAC、供应商请求摘要、Artifact 信封摘要及 Proof 正文摘要独立保存和比较。Golden Vector 只含签名、公钥和虚构正文。实现使用 `cryptography` 的 Ed25519 接口。

两个独立编译 LOGIN 映射到同一可信编译主体。真实 PostgreSQL 双连接观察到阻塞后，同内容登记读回原 ID，异内容登记产生 `23505`。首次请求摘要和信封摘要均保持不变。[测试证据](PHASE_B_2_2_2_4_2_BC_TEST_EVIDENCE.md)

## 受影响的授权入口

[现有决策契约](../architecture/harness/AUTHORIZATION_DECISION_DESIGN.md) 要求政策精确匹配角色、金额、币种、预算和报价版本。`trusted_request.py` 的固定参数契约只接受金额、币种及业务幂等键。Migration 23 的 Snapshot 和 Artifact 可证明当前内容绑定，但没有可独立核对的预算、报价版本或本次操作适用角色。`agent_tasks.actor_id` 提供发起身份，Permit 的 `issued_by` 提供签发身份，两者没有提供审批人职责或实际执行主体的身份。Gateway ID 仍是工作负载身份。禁止从调用参数、可填写的引用字段或登录组名推定这些授权事实。

建议明确两项契约。第一项是隔离样例的最小政策适用范围，明确预算、报价和角色在隔离场景是否必需。第二项是实际审批和策略授权所需的权威事实来源及其版本绑定。确认后可以在受限 Migration 内实现身份映射、政策指针、审批、Decision、Proof 和撤销锚点，并真实验证 RLS、权限和锁竞争。

Migration 20 的 `authorization_api.manage_signing_key` 管理供应商证据信任 Key，按 Verifier 和供应商账号授权。这套目录不能直接充当内部 Proof 签发公钥的信任根。继续实施时需沿用设计中的独立 Issuer、Verifier 与凭据代，且在可信签发事务中重验锁外计算所用的原件、Artifact、Key、决策与双 Fence。

## 未验收

审批与免审批决策、Proof 的受限签发和验签登记、撤销、密钥目录、数据库锁矩阵及新角色权限均为 NOT_RUN。当前独立加密函数只能验证字节签名。它们没有接入运行时签发或授权入口。生产 IAM、KMS、存储及真实供应商为 NOT_RUN。阶段验收条件缺失，未生成名为 VERIFIED 的完成评审包。

## 工作区变更

- `backend/app/workers/execution_proof_crypto.py`、`backend/pyproject.toml`、`backend/uv.lock`：签名正文、Ed25519 实现及锁定依赖。
- `backend/tests/unit/test_execution_proof_crypto.py`、`backend/tests/integration/test_trusted_request_postgres.py`：单元验签与真实 PostgreSQL 竞争测试。
- `mock_data/travel/execution_proof_v1.json`、`mock_data/schemas/execution_proof_v1.schema.json`、`mock_data/README.md`、`mock_data/MIGRATION_INVENTORY.md`：向量、Schema 和样例说明。
- 本报告、测试证据、`HARNESS_ENGINEERING_RISKS.md` 及本轮 run ID 目录。

本地 `main` 的 HEAD 仍为 `67706db`。原有 `AGENTS.md` 修改及历史产物保留在工作区。

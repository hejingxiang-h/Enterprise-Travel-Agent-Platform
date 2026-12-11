# 签名测试向量

既有执行许可 Ed25519 固定向量保留在 [travel/execution_proof_v1.json](../travel/execution_proof_v1.json)，版本 1，通过 Fixture Loader 和 [Schema](../schemas/execution_proof_v1.schema.json) 加载。Recovery 测试复用固定绑定字段，通过真实临时 Ed25519 密钥验证证据签名和篡改拒绝。

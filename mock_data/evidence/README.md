# 隔离 Evidence 夹具

`query_inconclusive.json` 是 v1 的查询结果样例。它只表达结果不明确，不能用于释放 UNKNOWN 冻结。

通过现有 `fixture_loader.load_fixture` 加载，使用 `schemas/recovery_evidence_query.schema.json` 和固定版本 1。真实登录、对象引用、签名密钥及并发屏障由隔离测试生成。

# backend/app/observability 开发规范

## 模块职责

负责 Trace、Span、Metrics、日志与遥测出口。

## 允许依赖

OpenTelemetry、Langfuse、Prometheus 适配器及模块发布的脱敏事件。

## 禁止依赖

业务状态写入、Agent 内部控制流、未经脱敏的文档或凭据仓储。

## 开发规范

关联 task_id 和 trace_id，跨异步阶段传播上下文或建立 Span Link。分别记录三项工具路由与执行指标。

## 安全要求

先脱敏再导出。Metrics 标签禁止高基数或敏感数据，task_id、trace_id 等标识用于日志和追踪关联。

## 测试要求

验证跨 Worker 关联、脱敏、标签基数、采样及事件无法导出时的降级。

## 文档要求

记录埋点、指标分母、保留期和字段脱敏规则。

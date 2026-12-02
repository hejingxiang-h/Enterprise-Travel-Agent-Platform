# 第一阶段架构评审报告 V1.1

## 原始设计评审结果

评审确认保留模块化单体、LangGraph 与 Harness 分工、Tool Gateway 统一调用和 Tool/Function Calling/MCP/Skill 分层。继续采用 Outbox、Lease、Fencing Token、Checkpoint，外部订单幂等与未知结果对账，RAG 与结构化规则分工，OpenTelemetry、Langfuse、Prometheus，独立 Agent Evaluation，以及 tenant_id、RBAC、ABAC、RLS。

## 发现的问题与修订

原设计缺少预算与汇率可追溯记录、完整任务事件、工具路由诊断、审批步骤授权及文档处理状态。补充数据契约、约束示例和归属关系。将任务事件与安全审计分工，并明确 Saver 与应用检查点目录的职责。路由候选命中、最终选择准确与执行成功独立计量。

## 数据库变更

新增 travel_budget_transactions、agent_task_events、exchange_rates、tool_routing_records、approval_intents、document_processing_jobs。approvals 补充按序审批、指定人或角色与动作绑定。ER 图和数据字典描述复合主外键、租户内幂等唯一性、默认拒绝 RLS 与可信上下文。

## 安全设计变更

MCP 增加出站白名单、私网与元数据地址限制、DNS 解析和连接绑定、重定向限制、服务认证、凭据约束、超时及不可信响应校验。模型网关按数据分类与供应商准入脱敏和路由。Worker 与 Saver 在各自连接验证并绑定租户。

## MVP 范围

员工发起需求，经意图识别、政策检索和规则核验、机酒比较、方案确认、申请及人工审批，随后再次确认预订并创建 Mock 订单，Trace 可关联任务完成。首版包含一主 Agent、约 15 个 Mock Tools、2 个 Mock MCP Server、4 个基础 Skill、PDF/Word/图片 OCR、PostgreSQL + pgvector、基础多模型网关和 100 条评测用例。生产供应商、支付、火车、费用和复杂审批等按后续阶段评审。

## 尚未解决的问题

Saver 版本与实际存储隔离、连接池复用和故障恢复行为需验证。出站代理、模型准入与密钥设施待决策。审批矩阵、汇率来源、保留期、性能及评测阈值待业务确认与校准。

## 最终验收结论

V1.1 文档修订提交人工验收。SQL、Mermaid 和运行方案的实际环境验证留待获准的后续阶段。阶段 2 尚未启动。

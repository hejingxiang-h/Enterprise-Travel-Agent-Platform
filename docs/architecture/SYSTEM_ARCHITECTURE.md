# 系统总体架构

模块化单体，单一后端代码库，API 与 Celery Worker 按负载分进程部署。Docker Compose 用于本地开发与集成验证。

~~~mermaid
flowchart LR
    U["Vue 3 工作台"] --> API["FastAPI 应用"]
    API --> B["差旅应用服务"]
    API --> H["Harness 应用入口"]
    H --> PG[("PostgreSQL / pgvector")]
    H --> W["Celery Worker"]
    W --> G["Harness Runtime / LangGraph"]
    G --> T["Tool Gateway"]
    G --> M["模型网关"]
    T --> B
    T --> R["RAG 检索与规则"]
    T --> X["MCP / Mock 供应商适配器"]
    G --> S["Skill Registry"]
    T --> TR["Tool / MCP Registry"]
    M --> MR["Model / Prompt Registry"]
    B --> PG
    R --> PG
    W --> Q[("Redis broker / 限流缓存")]
    G --> O["OpenTelemetry / Langfuse"]
    O --> P["Prometheus / Grafana"]
    E["独立评测模块"] --> H
    E --> PG
~~~

## 各层职责

- 前端采用 Vue 3、TypeScript、Element Plus、Pinia、Vue Router 和 Axios。按员工、审批、运营工作台组织路由，统一身份拦截、错误反馈和任务进度。MVP 轮询带版本的任务状态，审批使用明确的操作标识和版本。
- 后端采用 FastAPI、Pydantic、SQLAlchemy 与 Alembic，按组织权限、差旅、政策、运行及平台能力定义应用接口。事务由应用服务控制，HTTP、Worker 与工具适配器复用应用服务。业务模块独立拥有表及迁移。
- LangChain 提供模型适配，LangGraph 描述图节点和推进。Harness 管任务、授权、重试、Checkpoint、恢复和审批，统一编排执行。
- Registry 保存可调用定义与版本，Gateway 校验并执行 Tool。MCP Registry 管连接与发现，Skill Registry 管经授权的组合，Model Registry 与模型网关负责能力及调用策略。
- RAG 将解析、OCR、Embedding 与索引置于异步队列。Gateway 的政策工具通过 Policy Retrieval Port 获取检索证据，结构化政策由规则引擎确定。阶段 7～8 可注入 Mock 适配器，阶段 9～10 完成真实 RAG 并在切换后完整回归。
- OpenTelemetry 采集跨 API、Worker 和工具链路。Langfuse 追踪模型和评测相关事件，Prometheus 聚合指标，Grafana 展示。
- 独立 Evaluation 模块用隔离环境调用同一 Harness，管理数据集、断言、人工评审和版本差异。

Skill 是可复用业务能力与流程组合，由 Harness 在当前任务和可信主体上下文中执行。Skill 本身没有可授予权限的身份，也不直接持有供应商密钥。其内部每个工具调用独立通过 Tool Gateway 校验 Schema、身份、权限、审批和幂等，并验证执行结果。Tool Gateway 拒绝时，Skill 无法经其他入口执行该调用。

## 数据流与依赖

请求经认证得到租户主体，业务申请直接进入差旅应用服务。Agent 请求先落 Task 和 Outbox，由 Celery 消费并取租约，Harness 装载版本和上下文，图经 Gateway 访问业务、RAG 和边界适配器。结果验证后由 API 查询。人工审批产生业务决策和恢复事件，Worker 重载校验后继续。文档上传由知识模块落文档元数据并派发接入任务，索引完成后原子发布。遥测导出与核心事务解耦。

依赖方向为接口层 → 应用服务 → 领域与端口 ← 基础设施。Agent 图依赖 Harness 执行端口，Harness 依赖 Registry、授权、持久化和工具端口，Gateway 通过适配器调用差旅与 RAG。评测调用 Harness 公共入口，业务模块只发事件，无需导入 Agent。跨模块通过应用接口及稳定 ID 协作，禁止跨模块 ORM 写入。

## 十项重点设计审查

| 议题 | 推荐及理由 |
| --- | --- |
| LangGraph 与 Harness | 图负责局部推进和 Interrupt，Harness 持有任务状态与执行政策，使治理适用于所有入口 |
| Tool、Function Calling、MCP、Skill | 分别负责可调用契约、模型请求格式、远程协议、可复用编排，避免权限有多套入口 |
| Gateway 绕行 | 节点与 Skill 只注入 Gateway 能力，供应商凭据与网络能力只给适配器，通过导入约束与集成测试验证 |
| Checkpoint 与事务 | 分别提交，业务使用事务内 Outbox 和持久执行凭证，对账解决提交前后断点 |
| 外部订单 | 持久业务意图、供应商幂等键和状态查询防重复，补偿是单独可审核动作 |
| RAG 隔离 | SQL 候选限制、RLS 和出库复检，防止重排器、引用与缓存收到越权内容 |
| 幻觉与规则 | 规则提供可重算的决定，模型仅用已授权证据解释和规划，冲突进入人工处理 |
| Trace 与任务 | task_id 关联多次 Trace，通过传播或 Span Link 关联异步阶段，便于任务级查证 |
| Celery 与 Agent | 队列派发短执行片段，PostgreSQL 存生命周期和租约，暂停时释放 Worker |
| 版本 | 首次运行锁定可执行版本与配置摘要，恢复复核启用状态及权限，确保追溯且支持紧急撤销 |

Celery 消息确认配置需通过 Worker 强制终止测试验证。恢复依赖持久任务和 Outbox 扫描。 [Celery 任务文档](https://docs.celeryq.dev/en/stable/userguide/tasks.html)

## V1.1 出站与供应商安全

MCP 连接、发现及认证使用集中出站策略。仅允许管理员审核的协议、主机、端口和必要路径，通过受控代理及网络策略限制出站。解析并复核 CNAME、A 和 AAAA，拒绝环回、链路本地、云元数据、私网、保留或其他非允许地址，涵盖 IPv4 映射 IPv6。绑定已验证的实际连接地址并按域名校验 TLS，重连前重新解析验证，防止 DNS 重绑定。默认禁用重定向，授权例外逐跳校验且禁止向跨源目标转发凭据。MVP Mock MCP 采用显式登记的隔离网络服务例外，仅允许指定服务和端口，生产通用连接器保持默认限制。

MCP 服务端身份由证书及受信任 issuer/audience 校验，协议和环境允许时使用 mTLS 或受控 OAuth。凭据存于受管密钥设施，登记 secret_ref，按租户与服务发放最小权限、支持轮换并从日志剔除。Gateway 设连接、读取和全链路超时，限制响应尺寸及并发。返回结果按不可信数据解析、验证 Schema 和资源权限、过滤敏感字段，内容本身无法更改指令或授权。

模型网关按租户、任务数据分类、允许供应商与模型、地区、保留约定以及用途选择。发送前仅保留必要字段，移除凭据、证件、联系方式及无关上下文，必要字段使用占位符并在本地合并。数据出境或外部发送未获授权时走获准的本地或 Mock 路线，或明确终止。降级也执行同一策略，审计记录发送类别、供应商及版本，使用脱敏元数据。详细租户约束和 Worker/Saver 边界见 [数据字典](../database/DATA_DICTIONARY.md)。

# 数据库实体关系

Agent 运行关系的阶段 3.1 增量子图见 [Harness 核心 ER 图](../architecture/harness/HARNESS_ER_DIAGRAM.md)。

图中展示逻辑实体、租户归属及同租户外键。公共字段、索引及保留策略见 [数据字典](DATA_DICTIONARY.md)。除 TENANTS 归属线外，每条关系标签中的字段均与 tenant_id 组合，引用父表 (tenant_id, id)。每个租户实体的 tenant_id 与 id 共同组成主键。预算和向量关系的额外复合外键列见图与图后说明。可空性见关系及字段表。

~~~mermaid
erDiagram
    TENANTS {
        uuid id PK
    }
    USERS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    DEPARTMENTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid parent_id FK
    }
    EMPLOYEES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid user_id FK
        uuid department_id FK
    }
    ROLES {
        uuid id PK
        uuid tenant_id PK, FK
    }
    PERMISSIONS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    USER_ROLES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid user_id FK
        uuid role_id FK
        uuid department_id FK
    }
    ROLE_PERMISSIONS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid role_id FK
        uuid permission_id FK
    }
    TRAVEL_POLICIES {
        uuid id PK
        uuid tenant_id PK, FK
    }
    POLICY_RULES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid policy_id FK
        uuid document_id FK
    }
    TRAVEL_REQUESTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid employee_id FK
        uuid policy_id FK
        uuid budget_id FK
    }
    TRAVEL_BUDGETS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid department_id FK
    }
    TRAVEL_ORDERS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid request_id FK
    }
    TRAVEL_EXPENSES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid request_id FK
        uuid order_id FK
    }
    APPROVALS {
        int approval_sequence
        text action_type
        jsonb approval_policy_snapshot
        text intent_hash
        uuid id PK
        uuid tenant_id PK, FK
        uuid approval_intent_id FK
        uuid approver_user_id FK
        uuid approver_role_id FK
        uuid request_id FK
        uuid task_id FK
        uuid expense_id FK
        uuid actor_id FK
    }
    AGENTS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    AGENT_SESSIONS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid user_id FK
    }
    AGENT_TASKS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid session_id FK
        uuid agent_id FK
        uuid actor_id FK
    }
    AGENT_CHECKPOINTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
    }
    MEMORIES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid user_id FK
        uuid session_id FK
        uuid task_id FK
    }
    TOOL_EXECUTIONS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid tool_id FK
        uuid order_id FK
        uuid approval_id FK
    }
    SKILL_EXECUTIONS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid skill_id FK
    }
    OUTBOX_EVENTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
    }
    MCP_SERVERS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    TOOL_REGISTRY {
        uuid id PK
        uuid tenant_id PK, FK
        uuid permission_id FK
        uuid mcp_server_id FK
    }
    SKILL_REGISTRY {
        uuid id PK
        uuid tenant_id PK, FK
        uuid permission_id FK
    }
    MODEL_REGISTRY {
        int embedding_dimension
        uuid id PK
        uuid tenant_id PK, FK
    }
    PROMPT_VERSIONS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    KNOWLEDGE_DOCUMENTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid policy_id FK
    }
    DOCUMENT_CHUNKS {
        text index_version FK
        int embedding_dimension FK
        vector embedding
        uuid id PK
        uuid tenant_id PK, FK
        uuid document_id FK
        uuid embedding_model_id FK
    }
    RAG_RETRIEVALS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid trace_id FK
    }
    TRACES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid actor_id FK
    }
    SPANS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid trace_id FK
        uuid parent_id FK
        uuid model_id FK
        uuid prompt_id FK
    }
    AUDIT_LOGS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid actor_id FK
        uuid task_id FK
    }
    EVALUATION_DATASETS {
        uuid id PK
        uuid tenant_id PK, FK
    }
    EVALUATION_CASES {
        uuid id PK
        uuid tenant_id PK, FK
        uuid dataset_id FK
    }
    EVALUATION_RUNS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid dataset_id FK
        uuid baseline_id FK
    }
    EVALUATION_RESULTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid run_id FK
        uuid case_id FK
        uuid task_id FK
    }
    TRAVEL_BUDGET_TRANSACTIONS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid budget_id FK
        uuid travel_request_id FK
        uuid operator_id FK
        text transaction_type
        numeric amount
        char currency
        numeric before_amount
        numeric after_amount
        text idempotency_key
        timestamptz created_at
    }
    EXCHANGE_RATES {
        uuid id PK
        uuid tenant_id PK, FK
        char base_currency
        char quote_currency
        numeric exchange_rate
        timestamptz effective_at
        text source
        int version
        timestamptz created_at
    }
    APPROVAL_INTENTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid requester_id FK
        uuid supersedes_id FK
        text intent_key
        text intent_hash
        text action_type
        jsonb approval_policy_snapshot
        timestamptz superseded_at
        timestamptz created_at
    }
    AGENT_TASK_EVENTS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid actor_id FK
        uuid command_id
        uuid trace_id FK
        text event_type
        text previous_status
        text current_status
        jsonb event_payload
        bigint event_sequence
        timestamptz created_at
    }
    TOOL_ROUTING_RECORDS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid task_id FK
        uuid trace_id FK
        uuid selected_tool_id FK
        text user_intent
        jsonb candidate_tools
        jsonb rerank_scores
        text selected_tool
        int selected_version
        text selection_reason
        timestamptz created_at
    }
    DOCUMENT_PROCESSING_JOBS {
        uuid id PK
        uuid tenant_id PK, FK
        uuid document_id FK
        text parser_version
        text index_version
        uuid embedding_model_id FK
        int embedding_dimension
        text status
        text ocr_status
        text error_category
        int retry_count
        jsonb quality_result
        text publish_status
        timestamptz created_at
    }
    TENANTS ||--o{ USERS : tenant_id
    TENANTS ||--o{ DEPARTMENTS : tenant_id
    TENANTS ||--o{ EMPLOYEES : tenant_id
    TENANTS ||--o{ ROLES : tenant_id
    TENANTS ||--o{ PERMISSIONS : tenant_id
    TENANTS ||--o{ USER_ROLES : tenant_id
    TENANTS ||--o{ ROLE_PERMISSIONS : tenant_id
    TENANTS ||--o{ TRAVEL_POLICIES : tenant_id
    TENANTS ||--o{ POLICY_RULES : tenant_id
    TENANTS ||--o{ TRAVEL_REQUESTS : tenant_id
    TENANTS ||--o{ TRAVEL_BUDGETS : tenant_id
    TENANTS ||--o{ TRAVEL_ORDERS : tenant_id
    TENANTS ||--o{ TRAVEL_EXPENSES : tenant_id
    TENANTS ||--o{ APPROVALS : tenant_id
    TENANTS ||--o{ AGENTS : tenant_id
    TENANTS ||--o{ AGENT_SESSIONS : tenant_id
    TENANTS ||--o{ AGENT_TASKS : tenant_id
    TENANTS ||--o{ AGENT_CHECKPOINTS : tenant_id
    TENANTS ||--o{ MEMORIES : tenant_id
    TENANTS ||--o{ TOOL_EXECUTIONS : tenant_id
    TENANTS ||--o{ SKILL_EXECUTIONS : tenant_id
    TENANTS ||--o{ OUTBOX_EVENTS : tenant_id
    TENANTS ||--o{ MCP_SERVERS : tenant_id
    TENANTS ||--o{ TOOL_REGISTRY : tenant_id
    TENANTS ||--o{ SKILL_REGISTRY : tenant_id
    TENANTS ||--o{ MODEL_REGISTRY : tenant_id
    TENANTS ||--o{ PROMPT_VERSIONS : tenant_id
    TENANTS ||--o{ KNOWLEDGE_DOCUMENTS : tenant_id
    TENANTS ||--o{ DOCUMENT_CHUNKS : tenant_id
    TENANTS ||--o{ RAG_RETRIEVALS : tenant_id
    TENANTS ||--o{ TRACES : tenant_id
    TENANTS ||--o{ SPANS : tenant_id
    TENANTS ||--o{ AUDIT_LOGS : tenant_id
    TENANTS ||--o{ EVALUATION_DATASETS : tenant_id
    TENANTS ||--o{ EVALUATION_CASES : tenant_id
    TENANTS ||--o{ EVALUATION_RUNS : tenant_id
    TENANTS ||--o{ EVALUATION_RESULTS : tenant_id
    DEPARTMENTS ||--o{ DEPARTMENTS : parent_id
    USERS |o--o{ EMPLOYEES : user_id
    DEPARTMENTS ||--o{ EMPLOYEES : department_id
    USERS ||--o{ USER_ROLES : user_id
    ROLES ||--o{ USER_ROLES : role_id
    DEPARTMENTS |o--o{ USER_ROLES : department_id
    ROLES ||--o{ ROLE_PERMISSIONS : role_id
    PERMISSIONS ||--o{ ROLE_PERMISSIONS : permission_id
    TRAVEL_POLICIES ||--o{ POLICY_RULES : policy_id
    KNOWLEDGE_DOCUMENTS |o--o{ POLICY_RULES : document_id
    EMPLOYEES ||--o{ TRAVEL_REQUESTS : employee_id
    TRAVEL_POLICIES |o--o{ TRAVEL_REQUESTS : policy_id
    TRAVEL_BUDGETS |o--o{ TRAVEL_REQUESTS : budget_id
    DEPARTMENTS ||--o{ TRAVEL_BUDGETS : department_id
    TRAVEL_REQUESTS ||--o{ TRAVEL_ORDERS : request_id
    TRAVEL_REQUESTS ||--o{ TRAVEL_EXPENSES : request_id
    TRAVEL_ORDERS ||--o{ TRAVEL_EXPENSES : order_id
    TRAVEL_REQUESTS |o--o{ APPROVALS : request_id
    AGENT_TASKS |o--o{ APPROVALS : task_id
    TRAVEL_EXPENSES |o--o{ APPROVALS : expense_id
    USERS |o--o{ APPROVALS : actor_id
    USERS ||--o{ AGENT_SESSIONS : user_id
    AGENT_SESSIONS ||--o{ AGENT_TASKS : session_id
    AGENTS ||--o{ AGENT_TASKS : agent_id
    USERS ||--o{ AGENT_TASKS : actor_id
    AGENT_TASKS ||--o{ AGENT_CHECKPOINTS : task_id
    USERS ||--o{ MEMORIES : user_id
    AGENT_SESSIONS |o--o{ MEMORIES : session_id
    AGENT_TASKS |o--o{ MEMORIES : task_id
    AGENT_TASKS ||--o{ TOOL_EXECUTIONS : task_id
    TOOL_REGISTRY ||--o{ TOOL_EXECUTIONS : tool_id
    TRAVEL_ORDERS |o--o{ TOOL_EXECUTIONS : order_id
    APPROVALS |o--o{ TOOL_EXECUTIONS : approval_id
    AGENT_TASKS ||--o{ SKILL_EXECUTIONS : task_id
    SKILL_REGISTRY ||--o{ SKILL_EXECUTIONS : skill_id
    AGENT_TASKS |o--o{ OUTBOX_EVENTS : task_id
    PERMISSIONS ||--o{ TOOL_REGISTRY : permission_id
    MCP_SERVERS |o--o{ TOOL_REGISTRY : mcp_server_id
    PERMISSIONS ||--o{ SKILL_REGISTRY : permission_id
    TRAVEL_POLICIES |o--o{ KNOWLEDGE_DOCUMENTS : policy_id
    KNOWLEDGE_DOCUMENTS ||--o{ DOCUMENT_CHUNKS : document_id
    MODEL_REGISTRY ||--o{ DOCUMENT_CHUNKS : embedding_model_id
    AGENT_TASKS |o--o{ RAG_RETRIEVALS : task_id
    TRACES |o--o{ RAG_RETRIEVALS : trace_id
    AGENT_TASKS |o--o{ TRACES : task_id
    USERS |o--o{ TRACES : actor_id
    TRACES ||--o{ SPANS : trace_id
    SPANS |o--o{ SPANS : parent_id
    MODEL_REGISTRY |o--o{ SPANS : model_id
    PROMPT_VERSIONS |o--o{ SPANS : prompt_id
    USERS |o--o{ AUDIT_LOGS : actor_id
    AGENT_TASKS |o--o{ AUDIT_LOGS : task_id
    EVALUATION_DATASETS ||--o{ EVALUATION_CASES : dataset_id
    EVALUATION_DATASETS ||--o{ EVALUATION_RUNS : dataset_id
    EVALUATION_RUNS |o--o{ EVALUATION_RUNS : baseline_id
    EVALUATION_RUNS ||--o{ EVALUATION_RESULTS : run_id
    EVALUATION_CASES ||--o{ EVALUATION_RESULTS : case_id
    AGENT_TASKS |o--o{ EVALUATION_RESULTS : task_id
    APPROVAL_INTENTS ||--o{ APPROVALS : approval_intent_id
    USERS |o--o{ APPROVALS : approver_user_id
    ROLES |o--o{ APPROVALS : approver_role_id
    TENANTS ||--o{ TRAVEL_BUDGET_TRANSACTIONS : tenant_id
    TRAVEL_BUDGETS ||--o{ TRAVEL_BUDGET_TRANSACTIONS : budget_id
    TRAVEL_REQUESTS ||--o{ TRAVEL_BUDGET_TRANSACTIONS : "travel_request_id + budget_id"
    USERS ||--o{ TRAVEL_BUDGET_TRANSACTIONS : operator_id
    TENANTS ||--o{ EXCHANGE_RATES : tenant_id
    TENANTS ||--o{ APPROVAL_INTENTS : tenant_id
    USERS ||--o{ APPROVAL_INTENTS : requester_id
    APPROVAL_INTENTS |o--o{ APPROVAL_INTENTS : supersedes_id
    TENANTS ||--o{ AGENT_TASK_EVENTS : tenant_id
    AGENT_TASKS ||--o{ AGENT_TASK_EVENTS : task_id
    USERS |o--o{ AGENT_TASK_EVENTS : actor_id
    TRACES |o--o{ AGENT_TASK_EVENTS : trace_id
    TENANTS ||--o{ TOOL_ROUTING_RECORDS : tenant_id
    AGENT_TASKS ||--o{ TOOL_ROUTING_RECORDS : task_id
    TRACES |o--o{ TOOL_ROUTING_RECORDS : trace_id
    TOOL_REGISTRY |o--o{ TOOL_ROUTING_RECORDS : selected_tool_id
    TENANTS ||--o{ DOCUMENT_PROCESSING_JOBS : tenant_id
    KNOWLEDGE_DOCUMENTS ||--o{ DOCUMENT_PROCESSING_JOBS : document_id
    MODEL_REGISTRY ||--o{ DOCUMENT_PROCESSING_JOBS : "embedding_model_id + embedding_dimension"
    DOCUMENT_PROCESSING_JOBS ||--o{ DOCUMENT_CHUNKS : "document_id + index_version + embedding_model_id + embedding_dimension"
~~~

- 流水的 `(tenant_id, travel_request_id, budget_id)` 引用申请的 `(tenant_id, id, budget_id)`。
- 文档处理任务以 `(tenant_id, embedding_model_id, embedding_dimension)` 引用模型版本及维度。片段通过 `(tenant_id, document_id, index_version, embedding_model_id, embedding_dimension)` 引用对应处理任务，并校验实际向量维度。

"""创建任务状态内核和所需租户引用，启用默认拒绝的 RLS。"""

from alembic import op

revision = "20261203_02"
down_revision = "20261202_01"
branch_labels = None
depends_on = None

_TABLES = (
    "tenants",
    "users",
    "agents",
    "agent_sessions",
    "agent_tasks",
    "agent_task_events",
)
_DDL = (
    """
    CREATE TABLE tenants (
        id UUID NOT NULL,
        name VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_tenants PRIMARY KEY (id)
    )
    """,
    """
    CREATE TABLE agents (
        code VARCHAR NOT NULL,
        version INTEGER NOT NULL,
        graph_ref VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_agents PRIMARY KEY (tenant_id, id),
        CONSTRAINT uq_agents_tenant_id_code_version UNIQUE (tenant_id, code, version),
        CONSTRAINT fk_agents_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id)
    )
    """,
    """
    CREATE INDEX ix_agents_tenant_status_code ON agents (tenant_id, status, code)
    """,
    """
    CREATE TABLE users (
        subject VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_users PRIMARY KEY (tenant_id, id),
        CONSTRAINT uq_users_tenant_id_subject UNIQUE (tenant_id, subject),
        CONSTRAINT fk_users_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id)
    )
    """,
    """
    CREATE TABLE agent_sessions (
        user_id UUID NOT NULL,
        status VARCHAR NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_agent_sessions PRIMARY KEY (tenant_id, id),
        CONSTRAINT fk_agent_sessions_tenant_id_user_id_users FOREIGN KEY(tenant_id, user_id)
            REFERENCES users (tenant_id, id),
        CONSTRAINT fk_agent_sessions_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants
            (id)
    )
    """,
    """
    CREATE INDEX ix_agent_sessions_tenant_expires ON agent_sessions (tenant_id, expires_at)
    """,
    """
    CREATE INDEX ix_agent_sessions_tenant_user_created ON agent_sessions (tenant_id, user_id,
        created_at)
    """,
    """
    CREATE TABLE agent_tasks (
        session_id UUID NOT NULL,
        agent_id UUID NOT NULL,
        actor_id UUID NOT NULL,
        previous_task_id UUID,
        thread_id VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        version INTEGER NOT NULL,
        deadline TIMESTAMP WITH TIME ZONE NOT NULL,
        input_ref VARCHAR NOT NULL,
        result_ref VARCHAR,
        version_snapshot JSONB NOT NULL,
        counters JSONB DEFAULT '{}'::jsonb NOT NULL,
        cancel_requested BOOLEAN DEFAULT false NOT NULL,
        fence BIGINT DEFAULT 0 NOT NULL,
        lease_until TIMESTAMP WITH TIME ZONE,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_agent_tasks PRIMARY KEY (tenant_id, id),
        CONSTRAINT fk_agent_tasks_tenant_id_session_id_agent_sessions FOREIGN KEY(tenant_id,
            session_id) REFERENCES agent_sessions (tenant_id, id),
        CONSTRAINT fk_agent_tasks_tenant_id_agent_id_agents FOREIGN KEY(tenant_id, agent_id)
            REFERENCES agents (tenant_id, id),
        CONSTRAINT fk_agent_tasks_tenant_id_actor_id_users FOREIGN KEY(tenant_id, actor_id)
            REFERENCES users (tenant_id, id),
        CONSTRAINT fk_agent_tasks_tenant_id_previous_task_id_agent_tasks FOREIGN KEY(tenant_id,
            previous_task_id) REFERENCES agent_tasks (tenant_id, id),
        CONSTRAINT uq_agent_tasks_tenant_id_thread_id UNIQUE (tenant_id, thread_id),
        CONSTRAINT ck_agent_tasks_task_status CHECK (status IN ('PENDING', 'RUNNING', 'VALIDATING',
            'WAITING_USER', 'WAITING_TOOL', 'WAITING_APPROVAL', 'PAUSED', 'CANCELLING', 'COMPLETED',
            'REJECTED', 'FAILED', 'CANCELLED')),
        CONSTRAINT ck_agent_tasks_task_version CHECK (version >= 1),
        CONSTRAINT fk_agent_tasks_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id)
    )
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_actor_id ON agent_tasks (tenant_id, actor_id, id)
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_agent ON agent_tasks (tenant_id, agent_id)
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_previous ON agent_tasks (tenant_id, previous_task_id)
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_session_created ON agent_tasks (tenant_id, session_id,
        created_at)
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_status_deadline ON agent_tasks (tenant_id, status, deadline)
    """,
    """
    CREATE INDEX ix_agent_tasks_tenant_status_lease ON agent_tasks (tenant_id, status, lease_until)
    """,
    """
    CREATE TABLE agent_task_events (
        task_id UUID NOT NULL,
        event_sequence BIGINT NOT NULL,
        actor_id UUID,
        command_id UUID,
        request_hash VARCHAR,
        event_type VARCHAR NOT NULL,
        previous_status VARCHAR,
        current_status VARCHAR NOT NULL,
        event_payload JSONB NOT NULL,
        tenant_id UUID NOT NULL,
        id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        CONSTRAINT pk_agent_task_events PRIMARY KEY (tenant_id, id),
        CONSTRAINT fk_agent_task_events_tenant_id_task_id_agent_tasks FOREIGN KEY(tenant_id,
            task_id) REFERENCES agent_tasks (tenant_id, id),
        CONSTRAINT fk_agent_task_events_tenant_id_actor_id_users FOREIGN KEY(tenant_id, actor_id)
            REFERENCES users (tenant_id, id),
        CONSTRAINT uq_agent_task_events_tenant_id_task_id_event_sequence
            UNIQUE (tenant_id, task_id, event_sequence),
        CONSTRAINT uq_agent_task_events_tenant_id_actor_id_command_id
            UNIQUE (tenant_id, actor_id, command_id),
        CONSTRAINT ck_agent_task_events_command_actor CHECK (command_id IS NULL OR actor_id IS NOT
            NULL),
        CONSTRAINT ck_agent_task_events_event_sequence CHECK (event_sequence >= 1),
        CONSTRAINT ck_agent_task_events_current_status CHECK (current_status IN ('PENDING',
            'RUNNING', 'VALIDATING', 'WAITING_USER', 'WAITING_TOOL', 'WAITING_APPROVAL', 'PAUSED',
            'CANCELLING', 'COMPLETED', 'REJECTED', 'FAILED', 'CANCELLED')),
        CONSTRAINT fk_agent_task_events_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants
            (id)
    )
    """,
)


def upgrade() -> None:
    """创建不可变迁移快照，引用目录仅给予 Runtime 查询权限。"""
    for ddl in _DDL:
        op.execute(ddl)
    for table in _TABLES:
        tenant_column = "id" if table == "tenants" else "tenant_id"
        check = f"{tenant_column} = nullif(current_setting('app.tenant_id', true), '')::uuid"
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON {table} USING ({check}) WITH CHECK ({check})")
        op.execute(f"GRANT SELECT ON {table} TO app_runtime")
    op.execute("GRANT INSERT, UPDATE ON agent_tasks TO app_runtime")
    op.execute("GRANT INSERT ON agent_task_events TO app_runtime")


def downgrade() -> None:
    """仅回滚空内核。含数据时失败并回滚整个迁移，避免误删。"""
    for table in reversed(_TABLES):
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"""
        DO $guard$ BEGIN
            IF EXISTS (SELECT 1 FROM {table}) THEN
                RAISE EXCEPTION 'Task kernel downgrade requires empty tables';
            END IF;
        END $guard$
        """)
        op.drop_table(table)

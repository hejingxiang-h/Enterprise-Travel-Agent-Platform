"""保留租户复合主键，为派发协议增加全局事件 ID 唯一性。"""

from alembic import op

revision = "20261203_04"
down_revision = "20261203_03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """先排查历史冲突，再并发建索引，最终绑定约束。"""
    # FORCE RLS 保持启用。临时策略仅在迁移事务内对执行身份可见，不对运行角色开放。
    op.execute("""
        CREATE POLICY outbox_global_id_preflight ON public.outbox_events
        FOR SELECT TO CURRENT_USER USING (true)
    """)
    op.execute("""
        DO $guard$ BEGIN
            IF EXISTS (SELECT id FROM public.outbox_events GROUP BY id HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'Duplicate outbox event IDs require manual reconciliation'
                    USING ERRCODE = '23505';
            END IF;
        END $guard$
    """)
    op.execute("DROP POLICY outbox_global_id_preflight ON public.outbox_events")

    # 并发建索引会复查预检后的写入。失败遗留的候选索引由单实例迁移重跑时清理。
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS public.ix_outbox_events_global_id_build")
        op.execute("""
            CREATE UNIQUE INDEX CONCURRENTLY ix_outbox_events_global_id_build
            ON public.outbox_events (id)
        """)
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        ALTER TABLE public.outbox_events ADD CONSTRAINT uq_outbox_events_id
        UNIQUE USING INDEX ix_outbox_events_global_id_build
    """)


def downgrade() -> None:
    """仅撤销全局约束，保留租户主键与历史事件。"""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint("uq_outbox_events_id", "outbox_events", schema="public", type_="unique")

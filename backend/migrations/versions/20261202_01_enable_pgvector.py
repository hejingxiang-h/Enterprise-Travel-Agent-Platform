"""为数据库启用 pgvector 扩展，供后续向量字段使用。"""

from alembic import op

revision = "20261202_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """校验服务端扩展包可用，再由本修订创建并登记扩展。"""
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_available_extensions
                WHERE name = 'vector' AND default_version IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'pgvector extension package is not available on this server';
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_extension WHERE extname = 'vector'
            ) THEN
                RAISE EXCEPTION 'pgvector already installed; review extension ownership first';
            END IF;
        END
        $$;
        """
    )
    # 显式创建可确保回滚只移除由本修订管理的扩展。
    op.execute("CREATE EXTENSION vector WITH SCHEMA public")


def downgrade() -> None:
    """仅在没有依赖对象时移除由本修订创建的扩展。"""
    op.execute("DROP EXTENSION vector RESTRICT")

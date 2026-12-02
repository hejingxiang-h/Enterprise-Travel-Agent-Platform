"""为数据库启用 pgvector 扩展，供后续向量字段使用。"""

from alembic import op

revision = "20261202_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """接受兼容的 DBA 预装扩展，缺失时按权限创建。"""
    op.execute(
        """
        DO $$
        DECLARE
            installed text;
            extension_schema text;
            available text;
        BEGIN
            SELECT e.extversion, n.nspname INTO installed, extension_schema
              FROM pg_catalog.pg_extension AS e
              JOIN pg_catalog.pg_namespace AS n ON n.oid = e.extnamespace
             WHERE e.extname = 'vector';
            IF installed IS NULL THEN
                SELECT default_version INTO available
                  FROM pg_catalog.pg_available_extensions WHERE name = 'vector';
                IF available IS NULL OR available !~ '^0[.]8[.][0-9]+$' THEN
                    RAISE EXCEPTION 'Install an available pgvector 0.8.x package before migrating';
                END IF;
                CREATE EXTENSION vector WITH SCHEMA public;
            ELSIF installed !~ '^0[.]8[.][0-9]+$' OR extension_schema <> 'public' THEN
                RAISE EXCEPTION 'Expected pgvector 0.8.x in schema public';
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """保留共享扩展与依赖数据，回滚仅改变 Alembic 修订记录。"""

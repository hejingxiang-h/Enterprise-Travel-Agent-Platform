"""保护已完成 Worker 回执引用的同租户、同事件证据。"""

from alembic import op

revision = "20261203_13"
down_revision = "20261203_12"
branch_labels = None
depends_on = None
_CONSTRAINT = "fk_worker_receipts_completion_evidence"


def upgrade() -> None:
    """验证已有引用。若历史证据缺失则阻止升级，由管理员核对真实证据。"""
    op.create_foreign_key(
        _CONSTRAINT,
        "worker_receipts",
        "worker_receipt_evidence",
        ["tenant_id", "event_id", "evidence_id"],
        ["tenant_id", "event_id", "evidence_id"],
        source_schema="public",
        referent_schema="public",
        match="SIMPLE",
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    """仅移除新增外键，保留回执和完成证据。"""
    op.drop_constraint(_CONSTRAINT, "worker_receipts", schema="public", type_="foreignkey")

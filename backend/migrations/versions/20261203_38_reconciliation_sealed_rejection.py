"""对账拒绝仅接受隔离供方的持久拒绝封存证明。"""

# ruff: noqa: E501
from importlib import import_module

from alembic import op

revision = "20261203_38"
down_revision = "20261203_37"
branch_labels = None
depends_on = None

_SUCCESS = import_module("migrations.versions.20261203_35_reconciliation_success")._SUCCESS
_OWNER = "reconciliation_function_owner"


def _sealed_rejection() -> str:
    """要求供方持久封存稳定操作，迟到请求也无法在该键下创建订单。"""
    sql = _SUCCESS.replace("resolve_success(", "resolve_sealed_rejection(")
    sql = sql.replace(
        "f.outcome<>'SUCCEEDED' OR f.observed_at<n-interval '15 minutes'",
        """f.outcome<>'FAILED_CONFIRMED' OR f.observed_at<n-interval '15 minutes'
        OR f.source_kind<>'AUTHENTICATED_PROVIDER_QUERY'
        OR f.provider<>'mock-flight' OR f.contract_version<>'1.0.0'
        OR f.source_ref IS DISTINCT FROM ('sealed-rejection.'||l.operation_id::text)""",
    )
    conflict = (
        "(x.outcome='FAILED_CONFIRMED' OR\n"
        "          (x.outcome='SUCCEEDED' AND x.external_reference IS DISTINCT FROM f.external_reference))"
    )
    assert sql.count(conflict) == 1
    sql = sql.replace(conflict, "x.outcome='SUCCEEDED'")
    sql = sql.replace(
        "IF FOUND THEN RETURN v_sequence; END IF;",
        """IF FOUND THEN RETURN v_sequence; END IF;
        IF EXISTS(SELECT 1 FROM public.worker_manual_reconciliation_approvals x
          WHERE (x.tenant_id,x.ledger_id,x.generation)=(p_tenant,p_ledger,f.generation))
        THEN RAISE insufficient_privilege; END IF;""",
    )
    return sql.replace("effect_status='SUCCEEDED'", "effect_status='FAILED_CONFIRMED'").replace(
        "'RECONCILIATION_REQUIRED','SUCCEEDED'", "'RECONCILIATION_REQUIRED','FAILED_CONFIRMED'"
    )


def upgrade() -> None:
    """隔离拒绝证明只开放给带对账 Grant 的 Recovery LOGIN。"""
    op.execute(f"SET LOCAL ROLE {_OWNER}")
    op.execute(_sealed_rejection())
    name = "reconciliation_api.resolve_sealed_rejection(uuid,uuid,uuid,uuid,bigint)"
    op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO worker_recovery")
    op.execute("RESET ROLE")


def downgrade() -> None:
    """拒绝封存已用于终态判定，保留原审计契约。"""
    raise RuntimeError("Sealed rejection history is forward-only")

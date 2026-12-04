"""操作意图仓储数据契约，仅供可信 Harness 内部调用。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class IntentDraft(BaseModel):
    """调用端必须从已授权的业务修订构建草案，UUID 由数据库生成。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action_slot: str = Field(min_length=1, max_length=240)
    origin_event_id: UUID
    intent_revision: int = Field(ge=1, le=2**63 - 1)
    parameter_contract_version: str = Field(min_length=1, max_length=120)
    parameter_snapshot_ref: str = Field(min_length=1, max_length=240, repr=False)
    authorization_ref: str = Field(min_length=1, max_length=240, repr=False)
    parameter_snapshot_version: int = Field(ge=1, le=2**63 - 1)
    supersedes_operation_id: UUID | None = None


class IntentSnapshot(IntentDraft):
    """持久行快照，指纹和参数定位不出现在对象 repr 中。"""

    tenant_id: UUID
    task_id: UUID
    operation_id: UUID
    operation_type: str
    operation_scope: str
    key_version: int
    fingerprint_version: int
    fingerprint_key_version: int
    request_fingerprint: bytes = Field(repr=False)
    registry_id: UUID | None
    created_at: datetime


class IntentConflict(Exception):
    """固定消息用于区分无法继续的持久冲突。"""


class IntentFingerprintConflict(IntentConflict):
    """版本或参数无法证明与历史输入一致。"""


class IntentBindingConflict(IntentConflict):
    """目标登记不可绑定、已失效或原绑定不同。"""

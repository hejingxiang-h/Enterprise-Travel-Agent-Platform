"""回执状态校验、数据库错误和受限持久化接口。"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.entry_identity import LocatedEvent
from app.workers.receipt_models import ReceiptRejection, ReceiptStatus


class ReceiptError(Exception):
    """错误码可安全写入日志，原始驱动异常留在数据库端。"""

    @property
    def code(self) -> str:
        """返回结构化错误码。"""
        return type(self).__name__


class ReceiptNotFound(ReceiptError):
    """回执不存在。"""


class InvalidReceiptTransition(ReceiptError):
    """状态边非法或 CAS 不匹配。"""


class ReceiptIdentityMismatch(ReceiptError):
    """事件与任务或派发资格不匹配。"""


class ReceiptTenantMismatch(ReceiptError):
    """受控事务与定位结果不一致。"""


class ReceiptDatabaseUnavailable(ReceiptError):
    """连接失败或数据库超时。"""


class ReceiptUniqueConstraintConflict(ReceiptError):
    """不能通过读取既有回执恢复的唯一键冲突。"""


class ReceiptPermissionDenied(ReceiptError):
    """数据库拒绝服务身份或租户访问。"""


class ReceiptTransactionConflict(ReceiptError):
    """事务被 PostgreSQL 中止。"""


class ReceiptDatabaseError(ReceiptError):
    """未分类数据库错误，需要检查部署配置或代码。"""


@dataclass(frozen=True, slots=True)
class CompletionEvidence:
    """受信 Runtime 在执行提交后提供的内部凭证引用，禁止由消息构造。"""

    evidence_id: UUID


@dataclass(frozen=True, slots=True)
class ReceiptTransition:
    """调用侧先校验状态边，数据库再以预期旧状态执行 CAS。"""

    expected: ReceiptStatus
    target: ReceiptStatus
    reason: ReceiptRejection | None = None
    evidence: CompletionEvidence | None = None

    def __post_init__(self) -> None:
        if (
            (self.expected, self.target)
            not in {
                (ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING),
                (ReceiptStatus.RECEIVED, ReceiptStatus.TERMINAL_REJECTED),
                (ReceiptStatus.PROCESSING, ReceiptStatus.COMPLETED),
                (ReceiptStatus.PROCESSING, ReceiptStatus.TERMINAL_REJECTED),
            }
            or (self.target == ReceiptStatus.COMPLETED) != (self.evidence is not None)
            or (self.target == ReceiptStatus.TERMINAL_REJECTED) != (self.reason is not None)
            or (self.reason is not None and not isinstance(self.reason, ReceiptRejection))
            or (
                self.evidence is not None
                and (
                    not isinstance(self.evidence, CompletionEvidence)
                    or not isinstance(self.evidence.evidence_id, UUID)
                    or self.evidence.evidence_id.int == 0
                )
            )
        ):
            raise InvalidReceiptTransition


@dataclass(frozen=True, slots=True)
class Receipt:
    """返回持久化快照，调用者无法通过修改 ORM 实例写入状态。"""

    id: UUID
    tenant_id: UUID
    event_id: UUID
    task_id: UUID
    status: ReceiptStatus
    worker_id: UUID
    received_at: datetime
    updated_at: datetime
    processing_started_at: datetime | None
    completed_at: datetime | None
    rejected_at: datetime | None
    rejection_code: str | None
    evidence_id: UUID | None


_APPLY = text("""
    SELECT (a.receipt).*, a.created
    FROM relay_api.apply_receipt(:tenant, :event, :task, :target,
                                :worker, :expected, :reason, :evidence) a
""")
_READ = text("SELECT * FROM relay_api.read_receipt(:tenant, :event, :receipt)")


class ReceiptRepository:
    """只通过受限函数访问表，事务由服务建立及提交。"""

    def __init__(self, session: AsyncSession, located: LocatedEvent, worker_id: UUID) -> None:
        self._session = session
        self._located = located
        self._worker_id = worker_id

    async def apply(self, change: ReceiptTransition | None = None) -> tuple[Receipt, bool]:
        """登记首次投递或推进回执，数据库在冲突后返回既有回执。"""
        result = await self._session.execute(
            _APPLY,
            {
                "tenant": self._located.tenant_id,
                "event": self._located.event_id,
                "task": self._located.aggregate_id,
                "worker": self._worker_id,
                "expected": change.expected if change else None,
                "target": change.target if change else ReceiptStatus.RECEIVED,
                "reason": change.reason if change else None,
                "evidence": change.evidence.evidence_id if change and change.evidence else None,
            },
        )
        row = dict(result.mappings().one())
        created = row.pop("created")
        row["status"] = ReceiptStatus(row["status"])
        return Receipt(**row), created

    async def get(self, receipt_id: UUID | None = None) -> Receipt | None:
        """按租户内回执 ID 查询，缺省按定位事件查询。"""
        result = await self._session.execute(
            _READ,
            {
                "tenant": self._located.tenant_id,
                "event": self._located.event_id if receipt_id is None else None,
                "receipt": receipt_id,
            },
        )
        row = result.mappings().one_or_none()
        if row is None:
            return None
        values = dict(row)
        values["status"] = ReceiptStatus(values["status"])
        return Receipt(**values)

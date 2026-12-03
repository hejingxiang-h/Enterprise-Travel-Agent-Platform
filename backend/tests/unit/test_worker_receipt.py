"""回执状态机和脱敏数据库异常分类的快速回归。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.workers.receipt_models import ReceiptRejection, ReceiptStatus
from app.workers.receipt_repository import (
    CompletionEvidence,
    InvalidReceiptTransition,
    ReceiptTransition,
)
from app.workers.receipt_service import database_error


@pytest.mark.parametrize(
    ("expected", "target", "reason", "evidence"),
    [
        (ReceiptStatus.RECEIVED, ReceiptStatus.PROCESSING, None, None),
        (
            ReceiptStatus.RECEIVED,
            ReceiptStatus.TERMINAL_REJECTED,
            ReceiptRejection.EVENT_REVOKED,
            None,
        ),
        (ReceiptStatus.PROCESSING, ReceiptStatus.COMPLETED, None, CompletionEvidence(uuid4())),
        (
            ReceiptStatus.PROCESSING,
            ReceiptStatus.TERMINAL_REJECTED,
            ReceiptRejection.EXECUTION_NOT_PERMITTED,
            None,
        ),
    ],
)
def test_receipt_legal_edges(expected, target, reason, evidence):
    assert ReceiptTransition(expected, target, reason, evidence).target is target


@pytest.mark.parametrize(
    ("expected", "target"),
    [
        (ReceiptStatus.RECEIVED, ReceiptStatus.COMPLETED),
        (ReceiptStatus.PROCESSING, ReceiptStatus.COMPLETED),
        (ReceiptStatus.RECEIVED, ReceiptStatus.TERMINAL_REJECTED),
        (ReceiptStatus.COMPLETED, ReceiptStatus.PROCESSING),
        (ReceiptStatus.TERMINAL_REJECTED, ReceiptStatus.RECEIVED),
    ],
)
def test_receipt_illegal_edges(expected, target):
    with pytest.raises(InvalidReceiptTransition):
        ReceiptTransition(expected, target)


@pytest.mark.parametrize(
    ("sqlstate", "expected"),
    [
        ("42501", "ReceiptPermissionDenied"),
        ("28P01", "ReceiptPermissionDenied"),
        ("08006", "ReceiptDatabaseUnavailable"),
        ("40001", "ReceiptTransactionConflict"),
        ("23505", "ReceiptUniqueConstraintConflict"),
        ("P3201", "ReceiptIdentityMismatch"),
        ("P3203", "ReceiptNotFound"),
    ],
)
def test_database_error_uses_safe_code(sqlstate, expected):
    error = DBAPIError(None, None, SimpleNamespace(sqlstate=sqlstate))
    assert database_error(error).code == expected

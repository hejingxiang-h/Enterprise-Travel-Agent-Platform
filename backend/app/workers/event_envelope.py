"""按实际 Relay 消息契约验证 Celery 隔离投递。"""

from pydantic import ValidationError

from app.harness.relay_publisher import EventMessage
from app.workers.entry_errors import (
    EventIdentityMismatch,
    InvalidEventEnvelope,
    UnsupportedEventType,
    UnsupportedSchemaVersion,
)

ENTRY_QUEUE = "travel.harness.relay_test"
ENTRY_TASK = "harness.relay_test"
_FIELDS = frozenset(EventMessage.model_fields)


def validate_envelope(event: object, task_id: object) -> EventMessage:
    """验证原始 JSON 对象，不接受 Python 模型实例或隐式类型转换。"""
    if (
        type(event) is not dict
        or any(type(name) is not str for name in event)
        or event.keys() != _FIELDS
    ):
        raise InvalidEventEnvelope
    if not all(type(event[name]) is str for name in _FIELDS - {"schema_version"}):
        raise InvalidEventEnvelope
    if event["event_type"] != "task.created":
        raise UnsupportedEventType
    if type(event["schema_version"]) is not int or event["schema_version"] != 1:
        raise UnsupportedSchemaVersion
    try:
        payload = EventMessage.model_validate(event)
    except (ValidationError, ValueError):
        raise InvalidEventEnvelope from None
    if type(task_id) is not str or task_id != payload.event_id:
        raise EventIdentityMismatch
    return payload

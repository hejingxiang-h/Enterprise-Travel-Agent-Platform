"""隔离消费入口的固定错误分类，避免回传底层凭据信息。"""


class EntryError(Exception):
    category = "message"


class InvalidEventEnvelope(EntryError):
    pass


class UnsupportedEventType(EntryError):
    pass


class UnsupportedSchemaVersion(EntryError):
    pass


class EventNotFound(EntryError):
    pass


class EventIdentityMismatch(EntryError):
    pass


class TenantResolutionFailed(EntryError):
    category = "identity"


class WorkerIdentityUnauthorized(EntryError):
    category = "identity"


class DatabaseLocatorUnavailable(EntryError):
    category = "transient"


class WorkerRuntimeNotReady(EntryError):
    category = "configuration"

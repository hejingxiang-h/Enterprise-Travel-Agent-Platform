"""验证隔离 Worker 的启动门禁在连接前执行。"""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.workers import entry_broker
from app.workers.entry_errors import WorkerRuntimeNotReady
from app.workers.entry_probe import ProbeSettings, create_entry_app


@pytest.mark.parametrize(
    ("case", "should_connect", "should_start"),
    [
        ("matching", True, True),
        ("production", False, False),
        ("no_identity", False, False),
        ("no_allowlist", False, False),
        ("mismatch", True, False),
        ("query_override", False, False),
    ],
)
def test_worker_broker_startup_guards(monkeypatch, tmp_path, case, should_connect, should_start):
    run_id = "a" * 40
    addresses = ("127.0.0.1:6379",)
    url = "redis://:test-fixture@127.0.0.1:6379/0"
    if case == "production":
        url = "redis://:test-fixture@redis.production.example:6379/0"
        addresses = ("redis.production.example:6379",)
    if case == "query_override":
        url += "?host=redis.production.example"
    client = MagicMock()
    client.__enter__.return_value.info.return_value = {
        "run_id": "b" * 40 if case == "mismatch" else run_id
    }
    connect = MagicMock(return_value=client)
    monkeypatch.setattr(entry_broker.Redis, "from_url", connect)
    settings = ProbeSettings(
        worker_entry_isolated=True,
        worker_entry_database_url=SecretStr(
            "postgresql+asyncpg://worker_dispatch_service@localhost/relay_test_unit"
        ),
        worker_entry_broker_url=SecretStr(url),
        worker_entry_broker_allowlist=() if case == "no_allowlist" else addresses,
        worker_entry_broker_run_id=SecretStr("" if case == "no_identity" else run_id),
        worker_entry_tenant_id=uuid4(),
        worker_entry_metrics_path=tmp_path / "entry.prom",
    )
    if should_start:
        app = create_entry_app(settings)
        try:
            assert app.conf.accept_content == ["json"]
        finally:
            app.close()
    else:
        with pytest.raises(WorkerRuntimeNotReady) as rejected:
            create_entry_app(settings)
        assert "test-fixture" not in str(rejected.value)
    assert connect.called is should_connect

"""在禁止执行 downgrade 的验收窗口中调用现有 Pytest 套件。"""

import sys

import pytest
from alembic import command

_DENIED = {
    "test_alembic_revision_and_offline_upgrade_downgrade",
    "test_migration_roundtrip_preserves_populated_c2",
    "test_downgrade_refuses_nonempty_registry_without_partial_ddl",
}


class NoDowngrade:
    """保留收集范围，显式报告依赖降级的用例，不修改原测试。"""

    def pytest_collection_modifyitems(self, config, items):
        allowed, denied = [], []
        for item in items:
            if "deployment" in item.fixturenames or item.originalname in _DENIED:
                print(f"NOT_RUN downgrade prohibited: {item.nodeid}", flush=True)
                denied.append(item)
            else:
                allowed.append(item)
        items[:] = allowed
        config.hook.pytest_deselected(items=denied)


def _reject_downgrade(*args, **kwargs):
    raise AssertionError("Alembic downgrade is prohibited in this run")


if __name__ == "__main__":
    command.downgrade = _reject_downgrade
    sys.exit(pytest.main(sys.argv[1:], plugins=[NoDowngrade()]))

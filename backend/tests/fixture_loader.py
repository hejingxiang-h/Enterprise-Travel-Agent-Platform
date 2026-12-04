"""从专用目录读取并验证测试数据。"""

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry

_ROOT = Path(__file__).resolve().parents[2] / "mock_data"


def _read(relative_path: str, root: Path) -> tuple[Path, Any]:
    path = (root / relative_path).resolve()
    if not path.is_relative_to(root) or path.suffix != ".json":
        raise ValueError(f"{relative_path}: expected a JSON path under {root.name}")
    try:
        return path, json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def load_fixture(relative_path: str, *, schema: str, expected_version: int) -> dict[str, object]:
    """检查版本和结构，错误包含文件、字段及 Schema 定位。"""
    path, data = _read(relative_path, _ROOT)
    schema_path, contract = _read(schema, (_ROOT / "schemas").resolve())
    try:
        Draft202012Validator.check_schema(contract)
        # 禁止从网络检索 Schema，测试数据必须可离线复现。
        validator = Draft202012Validator(contract, registry=Registry())
        error = next(validator.iter_errors(data), None)
    except Exception as exc:
        raise ValueError(f"{schema_path}: {exc}") from exc
    if error is not None:
        raise ValueError(f"{path} {error.json_path} ({schema_path}): {error.message}")
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != expected_version
    ):
        raise ValueError(f"{path} $.version: expected version {expected_version}")
    return {key: value for key, value in data.items() if key != "version"}

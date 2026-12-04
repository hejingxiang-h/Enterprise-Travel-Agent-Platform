"""只供验收代码使用的结构化 Fixture Loader。"""

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2] / "mock_data"


def load_fixture(relative_path: str, *, expected_version: int) -> dict[str, object]:
    """读取固定测试目录中的 JSON 并核对版本，拒绝路径逃逸。"""
    path = (_ROOT / relative_path).resolve()
    if not path.is_relative_to(_ROOT) or path.suffix != ".json":
        raise ValueError("fixture must be a JSON file under mock_data")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.pop("version", None) != expected_version:
        raise ValueError("fixture version mismatch")
    return data

"""验证 Schema 夹具加载，并保持错误定位。"""

import json
from pathlib import Path

import fixture_loader
import pytest

SCHEMA = "side_effect.schema.json"
FIXTURE = "travel/side_effect.json"


def test_load_versioned_fixture():
    assert fixture_loader.load_fixture(FIXTURE, schema=SCHEMA, expected_version=1)["provider"]
    with pytest.raises(ValueError, match=r"\$\.version"):
        fixture_loader.load_fixture(FIXTURE, schema=SCHEMA, expected_version=2)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"provider": 1}, r"\$\.provider"),
        ({"provider": None}, "required property"),
        ({"extra": 1}, "Additional properties"),
    ],
)
def test_invalid_fixture(monkeypatch, tmp_path, change, message):
    source = fixture_loader._ROOT
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas" / SCHEMA).write_bytes((source / "schemas" / SCHEMA).read_bytes())
    data = json.loads((source / FIXTURE).read_text(encoding="utf-8"))
    for field, value in change.items():
        if value is None:
            del data[field]
        else:
            data[field] = value
    (tmp_path / "sample.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(fixture_loader, "_ROOT", tmp_path)
    with pytest.raises(ValueError, match=f"sample.json.*{message}"):
        fixture_loader.load_fixture("sample.json", schema=SCHEMA, expected_version=1)


def test_invalid_paths_and_json(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(fixture_loader, "_ROOT", tmp_path)
    (tmp_path / "schemas").mkdir()
    for path, message in (("../escape.json", "escape.json"), ("missing.json", "missing.json")):
        with pytest.raises(ValueError, match=message):
            fixture_loader.load_fixture(path, schema=SCHEMA, expected_version=1)
    data = tmp_path / "sample.json"
    data.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="sample.json.*line 1"):
        fixture_loader.load_fixture("sample.json", schema=SCHEMA, expected_version=1)
    data.write_text('{"version":1}', encoding="utf-8")
    with pytest.raises(ValueError, match="escape.json"):
        fixture_loader.load_fixture("sample.json", schema="../escape.json", expected_version=1)
    (tmp_path / "schemas" / SCHEMA).write_text('{"type":11}', encoding="utf-8")
    with pytest.raises(ValueError, match="side_effect.schema.json"):
        fixture_loader.load_fixture("sample.json", schema=SCHEMA, expected_version=1)

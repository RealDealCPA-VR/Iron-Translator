import json
from pathlib import Path

import pytest

from irontranslator.models import Contract, Discovery, Policy


@pytest.mark.parametrize("cls", [Contract, Discovery, Policy])
def test_published_schemas_are_current(cls):
    path = Path(__file__).parents[1] / "schemas" / f"{cls.__name__.lower()}.schema.json"
    assert json.loads(path.read_text(encoding="utf-8")) == cls.model_json_schema(), "Run `iron schema`."

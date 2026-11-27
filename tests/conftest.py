"""Small builders so each test states only the schema fragment it is about."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.compare import compare
from app.impact import assess
from app.models import Manifest
from app.openapi import read_contract

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def obj(properties: dict, required: list[str] | None = None) -> dict:
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def json_body(schema: dict) -> dict:
    return {"content": {"application/json": {"schema": schema}}}


def doc(paths: dict, version: str = "3.1.0") -> dict:
    return {"openapi": version, "info": {"title": "t", "version": "1"}, "paths": copy.deepcopy(paths)}


def op(responses: dict[str, dict] | None = None, request: dict | None = None) -> dict:
    """responses: status -> schema; request: schema."""
    operation: dict = {"responses": {s: {"description": s, **json_body(schema)} for s, schema in (responses or {}).items()}}
    if request is not None:
        operation["requestBody"] = json_body(request)
    return operation


def step(**overrides) -> dict:
    base = {"id": "s1", "name": "Step", "method": "GET", "path": "/things/{id}",
            "response_status": "200", "reads_response_fields": [], "sends_request_fields": []}
    base.update(overrides)
    return base


def manifest(*steps: dict, workflow_id: str = "wf", name: str = "Workflow") -> dict:
    return {"workflows": [{"id": workflow_id, "name": name, "steps": list(steps)}]}


def run(old: dict, new: dict, deps: dict):
    """Full pipeline on Python objects; returns (changes, workflows, summary)."""
    old_c, new_c = read_contract(old, "old_contract"), read_contract(new, "new_contract")
    return assess(compare(old_c, new_c), old_c, new_c, Manifest.model_validate(deps))


def checks_of(workflows, step_id: str = "s1"):
    return [c for w in workflows for s in w.steps if s.id == step_id for c in s.checks]


def example_texts(name: str) -> dict[str, str]:
    folder = EXAMPLES / name
    return {"old_contract": (folder / "before.json").read_text(encoding="utf-8"),
            "new_contract": (folder / "after.json").read_text(encoding="utf-8"),
            "dependencies": (folder / "workflows.json").read_text(encoding="utf-8")}


@pytest.fixture
def store_example() -> dict[str, str]:
    return example_texts("store-api-upgrade")


def dumps(value) -> str:
    return json.dumps(value)

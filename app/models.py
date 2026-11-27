"""Input and output formats for Contract Radar.

Inputs arrive as three raw JSON strings (old contract, new contract, dependency
manifest) so that parse errors can be attached to the field that caused them.
The manifest is validated with the Pydantic models below; the OpenAPI documents
are read by `app.openapi`.
"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HTTP_METHODS = ("GET", "PUT", "POST", "DELETE", "OPTIONS", "HEAD", "PATCH", "TRACE")

# Dot-separated object path such as "invoice.total". Array segments are out of scope.
FIELD_PATH = re.compile(r"^[A-Za-z0-9_\-$@]+(\.[A-Za-z0-9_\-$@]+)*$")
STATUS_CODE = re.compile(r"^[1-5][0-9]{2}$")


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _check_field_paths(values: list[str]) -> list[str]:
    for value in values:
        if not FIELD_PATH.match(value):
            raise ValueError(
                f"'{value}' is not a supported field path. Use dot-separated object keys "
                "such as 'invoice.total'; array segments like 'items[0]' are not supported."
            )
    return _dedupe(values)


# ---------------------------------------------------------------- request ----


class CompareRequest(BaseModel):
    """Body of POST /api/compare: three raw JSON documents as text."""

    model_config = ConfigDict(extra="forbid")

    old_contract: str
    new_contract: str
    dependencies: str


# --------------------------------------------------------------- manifest ----


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    method: str
    path: str = Field(min_length=1, max_length=2000)
    response_status: str | None = None
    reads_response_fields: list[str] = Field(default_factory=list)
    sends_request_fields: list[str] = Field(default_factory=list)

    @field_validator("method")
    @classmethod
    def _method(cls, value: str) -> str:
        upper = value.upper()
        if upper not in HTTP_METHODS:
            raise ValueError(f"'{value}' is not an HTTP method ({', '.join(HTTP_METHODS)})")
        return upper

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("path must start with '/', for example '/invoices/{id}'")
        return value

    @field_validator("response_status")
    @classmethod
    def _status(cls, value: str | None) -> str | None:
        if value is not None and not STATUS_CODE.match(value):
            raise ValueError(
                f"'{value}' is not an explicit HTTP status code; use a value like '200'. "
                "Wildcards such as '2XX' and 'default' are not supported."
            )
        return value

    @field_validator("reads_response_fields", "sends_request_fields")
    @classmethod
    def _fields(cls, values: list[str]) -> list[str]:
        return _check_field_paths(values)

    @model_validator(mode="after")
    def _status_needed(self) -> Step:
        if self.reads_response_fields and self.response_status is None:
            raise ValueError("response_status is required when reads_response_fields is not empty")
        return self


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_steps(self) -> Workflow:
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise ValueError(f"duplicate step id '{step.id}' in workflow '{self.id}'")
            seen.add(step.id)
        return self


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflows: list[Workflow]

    @model_validator(mode="after")
    def _unique_workflows(self) -> Manifest:
        seen: set[str] = set()
        for workflow in self.workflows:
            if workflow.id in seen:
                raise ValueError(f"duplicate workflow id '{workflow.id}'")
            seen.add(workflow.id)
        return self


# ----------------------------------------------------------------- result ----


class Rule(str, Enum):
    OPERATION_REMOVED = "A"
    REQUEST_FIELD_REQUIRED = "B"
    RESPONSE_FIELD_REMOVED = "C"


RULE_TITLES = {
    Rule.OPERATION_REMOVED: "Operation removed",
    Rule.REQUEST_FIELD_REQUIRED: "Request field became required",
    Rule.RESPONSE_FIELD_REMOVED: "Response field removed",
}


class Excerpt(BaseModel):
    """A small, pretty-printed fragment of one contract plus its JSON pointer."""

    pointer: str
    snippet: str


class StepRef(BaseModel):
    workflow_id: str
    step_id: str


class Change(BaseModel):
    id: str
    rule: Rule
    rule_title: str
    method: str
    path: str
    status: str | None = None
    field: str | None = None
    condition: str | None = None  # parent path that must be sent for the rule to apply
    needs_review: bool = False  # the rule could not classify the change (e.g. response gone)
    message: str
    old: Excerpt
    new: Excerpt
    affected_steps: list[StepRef] = Field(default_factory=list)


class Outcome(str, Enum):
    IMPACTED = "impacted"
    NEEDS_REVIEW = "needs_review"
    CLEAR = "clear"


class Check(BaseModel):
    """One declared dependency of a step and what the analysis concluded about it."""

    kind: str  # "operation" | "request" | "response_field"
    subject: str
    outcome: Outcome
    reason: str
    action: str | None = None
    change_id: str | None = None
    pointer: str | None = None


class StepResult(BaseModel):
    id: str
    name: str
    method: str
    path: str
    response_status: str | None
    outcome: Outcome
    checks: list[Check]


class WorkflowResult(BaseModel):
    id: str
    name: str
    outcome: Outcome
    steps: list[StepResult]


class Summary(BaseModel):
    workflows: int
    impacted: int
    no_impact: int
    needs_review: int
    changes: int


class CompareResult(BaseModel):
    summary: Summary
    changes: list[Change]
    workflows: list[WorkflowResult]


class InputErrorItem(BaseModel):
    input: str  # "old_contract" | "new_contract" | "dependencies" | "request"
    message: str
    location: str | None = None

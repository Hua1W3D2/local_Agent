"""Task contracts and verification receipts, independent of model providers."""
from typing import Literal

from pydantic import ConfigDict, Field

from domain.base import DomainModel


class TaskSpec(DomainModel):
    kind: Literal["algorithm", "deep_learning", "debug", "general"] = "general"
    deliverable: Literal["explanation", "code", "patch", "files"] = "explanation"
    constraints: list[str] = Field(default_factory=list, max_length=30)
    acceptance: list[str] = Field(default_factory=list, max_length=20)
    code_only: bool = False
    language: str = ""
    requires_execution: bool = False
    execution_forbidden: bool = False
    output_files: list[str] = Field(default_factory=list, max_length=20)


class AcceptanceCriterion(DomainModel):
    id: str = Field(min_length=1, max_length=80)
    description: str


class AcceptanceResult(DomainModel):
    criterion_id: str = Field(min_length=1, max_length=80)
    status: Literal["passed", "failed", "unverified"] = "unverified"
    reason: str = "尚未核验。"
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)


class OutputCheck(DomainModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["stdout", "pytest", "unittest", "json"]
    expected: str = Field(default="", max_length=32000)


class PlannedCheck(DomainModel):
    id: str = Field(min_length=1, max_length=80)
    acceptance_ids: list[str] = Field(min_length=1, max_length=20)
    command: str = Field(min_length=1, max_length=64000)
    check: OutputCheck
    artifacts: list[str] = Field(min_length=1, max_length=50)


class VerificationResult(DomainModel):
    status: Literal["passed", "failed", "unverified"] = "unverified"
    reason: str = "尚未验收。"
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)
    method: Literal["execution", "review", "none"] = "none"
    checks: list[AcceptanceResult] = Field(default_factory=list, max_length=20)


class Evidence(DomainModel):
    tool_call_id: str
    run_id: str
    step_id: str | None = None
    status: Literal["passed", "failed", "unverified"]
    reason: str
    source_revision: str | None = None
    source_unchanged: bool = False
    artifacts: dict[str, str] = Field(default_factory=dict)
    check_id: str | None = None
    checks: list[AcceptanceResult] = Field(default_factory=list, max_length=20)

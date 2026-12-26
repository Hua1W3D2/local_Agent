from enum import Enum
from typing import Any, Literal

from pydantic import Field, StrictBool

from domain.base import DomainModel, new_id, now
from domain.task import AcceptanceCriterion, Evidence, PlannedCheck, TaskSpec, VerificationResult


class AgentMode(str, Enum):
    REACT = "react"
    PLANNING = "planning"


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    LIMIT_REACHED = "limit_reached"


TERMINAL_STATUSES = {
    RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED,
    RunStatus.INTERRUPTED, RunStatus.LIMIT_REACHED, RunStatus.PARTIAL,
}


class StepDraft(DomainModel):
    title: str = Field(min_length=1, max_length=200)
    instruction: str = Field(min_length=1, max_length=4000)
    requires_execution: bool = False
    kind: Literal["work", "acceptance"] = "work"
    acceptance_ids: list[str] = Field(default_factory=list, max_length=20)
    checks: list[PlannedCheck] = Field(default_factory=list, max_length=20)


class PlanDraft(DomainModel):
    summary: str = Field(min_length=1, max_length=4000)
    steps: list[StepDraft] = Field(min_length=1)


class StepOutcome(DomainModel):
    completed: StrictBool
    result: str = Field(min_length=1, max_length=8000)
    evidence_ids: list[str] = Field(default_factory=list)


class ReplanDecision(DomainModel):
    action: Literal["revise", "stop", "finish"]
    reason: str = Field(min_length=1, max_length=4000)
    steps: list[StepDraft] = Field(default_factory=list)
    invalidate_step_ids: list[str] = Field(default_factory=list)


class PlanStep(StepDraft):
    id: str = Field(default_factory=new_id)
    status: Literal["pending", "running", "completed", "failed", "skipped"] = "pending"
    result: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class Plan(DomainModel):
    version: int
    summary: str
    steps: list[PlanStep]


class RunEvent(DomainModel):
    seq: int
    type: str
    data: dict[str, Any]
    created_at: str = Field(default_factory=now)


class Run(DomainModel):
    id: str = Field(default_factory=new_id)
    session_id: str
    mode: AgentMode
    status: RunStatus = RunStatus.QUEUED
    created_at: str = Field(default_factory=now)
    finished_at: str | None = None
    model_calls: int = 0
    replans: int = 0
    plans: list[Plan] = Field(default_factory=list)
    events: list[RunEvent] = Field(default_factory=list)
    error: str | None = None
    task: TaskSpec | None = None
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list, max_length=20)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    verification: VerificationResult = Field(default_factory=VerificationResult)
    evidence: list[Evidence] = Field(default_factory=list)
    verification_attempts: int = 0
    phase: Literal["executing", "finalizing"] = "executing"
    stop_reason: Literal["timeout", "call_budget", "repeated_failure", "planner_timeout"] | None = None
    output_artifacts: dict[str, str] = Field(default_factory=dict)

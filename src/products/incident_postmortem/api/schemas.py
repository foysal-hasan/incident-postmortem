"""Request and response shapes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from products.incident_postmortem.application.actions import ActionView
from products.incident_postmortem.application.incidents import MAX_SOURCE_TEXT, IncidentView
from products.incident_postmortem.application.ports import DraftStatus, IncidentStatus
from products.incident_postmortem.domain.drafting import Draft
from products.incident_postmortem.domain.review import (
    ActionStatus,
    Finding,
    NewAction,
    Report,
    Severity,
    Text,
)
from products.incident_postmortem.domain.timeline import Kind, Lead, Metrics, Source

Version = Annotated[int, Field(description="The `report_version` you read. A newer one means somebody saved first.")]
Run = Annotated[int, Field(description="The `draft_run` you read. A newer one means the draft has changed.")]


class SourceIn(BaseModel):
    name: Text = Field(min_length=1, max_length=60)
    text: Text = Field(max_length=MAX_SOURCE_TEXT, description="Chat, a Slack JSON export, or logs with ISO times")
    day: date | None = Field(default=None, description="The first day, when lines show only a time")
    utc_offset: float = Field(default=0, ge=-14, le=14, description="Hours from UTC of times without a zone")

    def source(self) -> Source:
        return Source(self.name.strip(), self.text, self.day, self.utc_offset)


class IncidentIn(BaseModel):
    title: Text = Field(min_length=1, max_length=200)
    severity: Severity = Severity.SEV3
    sources: list[SourceIn] = Field(min_length=1, max_length=20)


class IncidentInfoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    severity: Severity
    status: IncidentStatus
    created_by: str
    created_at: datetime
    actions: int
    open_actions: int


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    number: int
    at: datetime
    kind: Kind
    who: str
    text: str
    source: str
    count: int
    last_at: datetime | None


class KindIn(BaseModel):
    kind: Kind
    was: Kind = Field(description="The kind you saw. Another one means somebody changed it first.")


class ReportChange(BaseModel):
    version: Version
    report: Report


class Approval(ReportChange):
    run: Run


class DraftRequest(BaseModel):
    run: Run
    feedback: Text = Field(default="", max_length=5000, description="What to change in the waiting draft")


class ActionIn(BaseModel):
    title: Text = Field(min_length=1, max_length=500)
    owner: Text | None = Field(default=None, max_length=100)
    due: date | None = None

    def action(self) -> NewAction:
        return NewAction(self.title, self.owner, self.due)


class ActionChange(ActionIn):
    status: ActionStatus
    version: int = Field(description="The `version` you read. A newer one means somebody else saved first.")


class ActionOut(BaseModel):
    id: UUID
    incident_id: UUID
    incident: str
    title: str
    owner: str | None
    due: date | None
    status: ActionStatus
    event_id: str | None
    version: int
    updated_by: str
    problems: list[str]

    @classmethod
    def of(cls, view: ActionView) -> ActionOut:
        return cls(**vars(view.action), problems=view.problems)


class ActionCountsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    open: int
    overdue: int


class IncidentOut(BaseModel):
    id: UUID
    title: str
    severity: Severity
    status: IncidentStatus
    error: str | None = Field(description="Why the timeline could not be built")
    events: int
    skipped: list[str] = Field(description="First lines that had no usable time")
    skipped_count: int
    redacted: int = Field(description="Likely secrets that were removed before saving")
    metrics: Metrics
    leads: list[Lead]
    report: Report
    report_version: int
    report_by: str | None
    wording: list[Finding]
    actions: list[ActionOut]
    draft_status: DraftStatus
    draft_run: int
    draft: Draft | None
    draft_error: str | None = Field(description="Why there is no new AI draft")
    created_by: str
    created_at: datetime

    @classmethod
    def of(cls, view: IncidentView) -> IncidentOut:
        actions = [ActionOut.of(a) for a in view.actions]
        return cls(**{**vars(view.incident), "metrics": view.metrics, "wording": view.wording, "actions": actions})

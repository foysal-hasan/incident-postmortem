"""Storage the reviews need. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.incident_postmortem.domain.drafting import Draft
from products.incident_postmortem.domain.review import ActionStatus, NewAction, Report, Severity
from products.incident_postmortem.domain.timeline import Event, Kind, Lead, Moment, Source


class IncidentStatus(StrEnum):
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"


class DraftStatus(StrEnum):
    NONE = "none"
    DRAFTING = "drafting"
    WAITING = "waiting"


class ActionFilter(StrEnum):
    ALL = "all"
    OPEN = "open"
    OVERDUE = "overdue"


@dataclass(frozen=True)
class IncidentInfo:
    id: UUID
    title: str
    severity: Severity
    status: IncidentStatus
    created_by: str
    created_at: datetime
    actions: int
    open_actions: int


@dataclass(frozen=True)
class Incident:
    id: UUID
    title: str
    severity: Severity
    status: IncidentStatus
    error: str | None
    events: int
    skipped: list[str]
    skipped_count: int
    redacted: int
    people: list[str]
    leads: list[Lead]
    report: Report
    report_version: int
    report_by: str | None
    draft_status: DraftStatus
    draft_run: int
    draft: Draft | None
    draft_error: str | None
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Built:
    """What the timeline job found."""

    events: Sequence[Event]
    actions: Sequence[NewAction]
    leads: Sequence[Lead]
    people: Sequence[str]
    skipped: Sequence[str]
    skipped_count: int


@dataclass(frozen=True)
class Action:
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


@dataclass(frozen=True)
class ActionCounts:
    open: int
    overdue: int


class IncidentStore(Protocol):
    async def plan(self) -> str: ...
    async def lock_storage(self) -> None: ...
    async def stored_items(self) -> int:
        """Reviews and timeline events together."""

    async def add_incident(
        self, title: str, severity: Severity, sources: Sequence[Source], redacted: int, actor: str
    ) -> UUID: ...
    async def incidents(self, before: UUID | None, limit: int) -> list[IncidentInfo]: ...
    async def incident(self, incident_id: UUID) -> Incident | None: ...
    async def delete_incident(self, incident_id: UUID) -> bool: ...

    async def sources(self, incident_id: UUID) -> list[Source] | None:
        """None when the timeline is already built."""

    async def finish_building(self, incident_id: UUID, built: Built, actor: str) -> bool: ...
    async def fail_building(self, incident_id: UUID, error: str, skipped: Sequence[str], skipped_count: int) -> bool:
        """Both ways to finish also delete the pasted sources."""

    async def events(self, incident_id: UUID, after: int, limit: int | None) -> list[Event]: ...
    async def milestones(self, incident_id: UUID) -> list[Moment]: ...
    async def set_kind(self, incident_id: UUID, number: int, was: Kind, kind: Kind, actor: str) -> bool: ...

    async def save_report(self, incident_id: UUID, version: int, report: Report, actor: str) -> bool:
        """Only if `version` is still the current one."""

    async def start_draft(self, incident_id: UUID, run: int) -> int | None:
        """Return the new run. None if `run` is no longer the current one or a draft is being written."""

    async def finish_draft(self, incident_id: UUID, run: int, draft: Draft | None, error: str | None) -> bool:
        """Without a new draft, an older one stays in review."""

    async def approve_draft(self, incident_id: UUID, run: int, version: int, report: Report, actor: str) -> bool: ...
    async def discard_draft(self, incident_id: UUID, run: int) -> bool: ...

    async def actions(
        self, before: UUID | None, limit: int, show: ActionFilter, today: date, incident_id: UUID | None = None
    ) -> list[Action]: ...
    async def action_counts(self, today: date) -> ActionCounts: ...
    async def add_action(self, incident_id: UUID, action: NewAction, actor: str) -> UUID: ...
    async def action(self, action_id: UUID) -> Action | None: ...
    async def update_action(
        self, action_id: UUID, version: int, action: NewAction, status: ActionStatus, actor: str
    ) -> bool: ...
    async def delete_action(self, action_id: UUID) -> bool: ...


class IncidentUnit(Protocol):
    @property
    def store(self) -> IncidentStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class IncidentUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[IncidentUnit]: ...

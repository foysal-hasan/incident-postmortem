"""Creating reviews, correcting timelines and writing reports."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound
from foundation.domain.plans import PLANS
from foundation.domain.redaction import redact
from products.incident_postmortem.domain.render import to_markdown
from products.incident_postmortem.domain.review import Factor, Finding, Report, Severity, Wording
from products.incident_postmortem.domain.timeline import Event, Kind, Metrics, Source, clean_source, measure

from .actions import MAX_ACTIONS, ActionView, today_utc, view_action
from .ports import ActionFilter, Incident, IncidentInfo, IncidentStore, IncidentUnits

BUILD_JOB = "incidents.build"
EVENTS_PER_ITEM = 20
DRAFT_JOB = "incidents.draft"
MAX_SOURCE_TEXT = 500_000


@dataclass(frozen=True)
class IncidentView:
    incident: Incident
    metrics: Metrics
    actions: list[ActionView]
    wording: list[Finding]


class Incidents:
    def __init__(self, units: IncidentUnits, wording: Wording):
        self._units, self._wording = units, wording

    async def create(
        self, org_id: UUID, actor: str, title: str, severity: Severity, sources: Sequence[Source]
    ) -> UUID:
        """Secrets are removed here, before the text is saved. The timeline is built in the background."""
        if not title.strip():
            raise InvalidInput("The review needs a title.")
        if sum(len(s.text) for s in sources) > MAX_SOURCE_TEXT:
            raise InvalidInput(f"Paste at most {MAX_SOURCE_TEXT:,} characters together. Keep the relevant part.")
        title, clean, removed = await asyncio.to_thread(_clean, title.strip(), sources)
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            limit = storage_limit(await unit.store.plan())
            if await unit.store.stored_items() >= limit:
                raise LimitReached(storage_message(limit))
            incident_id = await unit.store.add_incident(title, severity, clean, removed, actor)
            await unit.jobs.add(BUILD_JOB, {"incident_id": str(incident_id), "actor": actor}, org_id)
        return incident_id

    async def list(self, org_id: UUID, before: UUID | None, limit: int) -> list[IncidentInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.incidents(before, limit)

    async def view(self, org_id: UUID, incident_id: UUID) -> IncidentView:
        today = today_utc()
        async with self._units(org_id) as unit:
            incident = await existing(unit.store, incident_id)
            moments = await unit.store.milestones(incident_id)
            actions = await unit.store.actions(None, MAX_ACTIONS, ActionFilter.ALL, today, incident_id)
        findings = await asyncio.to_thread(self._wording.check, incident.report.texts(), incident.people)
        views = [view_action(a, self._wording, today) for a in reversed(actions)]
        return IncidentView(incident, measure(moments), views, findings)

    async def timeline(self, org_id: UUID, incident_id: UUID, after: int, limit: int) -> Sequence[Event]:
        async with self._units(org_id) as unit:
            await existing(unit.store, incident_id)
            return await unit.store.events(incident_id, after, limit)

    async def markdown(self, org_id: UUID, incident_id: UUID) -> str:
        view = await self.view(org_id, incident_id)
        async with self._units(org_id) as unit:
            events = await unit.store.events(incident_id, 0, None)
        rows = [(v.action.title, v.action.owner, v.action.due, v.action.status.value, v.problems) for v in view.actions]
        return await asyncio.to_thread(
            to_markdown, view.incident.title, view.incident.severity.value, view.metrics, view.incident.report,
            view.incident.leads, events, rows, view.wording,
        )

    async def delete(self, org_id: UUID, incident_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_incident(incident_id):
                raise NotFound("There is no such review.")

    async def set_kind(self, org_id: UUID, actor: str, incident_id: UUID, number: int, was: Kind, kind: Kind) -> None:
        async with self._units(org_id) as unit:
            incident = await existing(unit.store, incident_id)
            if not 1 <= number <= incident.events:
                raise NotFound("There is no such event.")
            if not await unit.store.set_kind(incident_id, number, was, kind, actor):
                raise Conflict("Someone else changed this event. Load the review again.")

    async def save_report(self, org_id: UUID, actor: str, incident_id: UUID, version: int, report: Report) -> None:
        async with self._units(org_id) as unit:
            incident = await existing(unit.store, incident_id)
            clean = await asyncio.to_thread(clean_report, report, incident.events)
            if not await unit.store.save_report(incident_id, version, clean, actor):
                raise Conflict("Someone else saved this report. Copy your text and load the review again.")

    async def ask_for_draft(self, org_id: UUID, incident_id: UUID, run: int, feedback: str) -> None:
        """With feedback, the waiting draft is rewritten. It stays in review if that fails."""
        feedback, _ = redact(feedback.strip())
        async with self._units(org_id) as unit:
            incident = await existing(unit.store, incident_id)
            if feedback and incident.draft is None:
                raise Conflict("No draft is waiting for review.")
            new_run = await unit.store.start_draft(incident_id, run)
            if new_run is None:
                raise Conflict("The timeline is not ready, or someone else just asked for a draft.")
            payload = {"incident_id": str(incident_id), "run": new_run, "feedback": feedback}
            await unit.jobs.add(DRAFT_JOB, payload, org_id)

    async def approve_draft(
        self, org_id: UUID, actor: str, incident_id: UUID, run: int, version: int, report: Report
    ) -> None:
        async with self._units(org_id) as unit:
            incident = await existing(unit.store, incident_id)
            clean = await asyncio.to_thread(clean_report, report, incident.events)
            if not await unit.store.approve_draft(incident_id, run, version, clean, actor):
                raise Conflict("This draft or the report has changed. Someone may have handled it already.")

    async def discard_draft(self, org_id: UUID, incident_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            await existing(unit.store, incident_id)
            if not await unit.store.discard_draft(incident_id, run):
                raise Conflict("This draft has changed. Load the review again.")


def _clean(title: str, sources: Sequence[Source]) -> tuple[str, list[Source], int]:
    title, total = redact(title)
    clean = []
    for source in sources:
        (name, a), (text, b) = redact(source.name), clean_source(source.text)
        clean.append(replace(source, name=name, text=text))
        total += a + b
    return title, clean, total


def clean_report(report: Report, events: int) -> Report:
    missing = {i for f in report.factors for i in f.event_ids if int(i[1:]) > events}
    if missing:
        raise InvalidInput(f"These events do not exist: {', '.join(sorted(missing)[:10])}")
    return Report(
        summary=_short(report.summary), impact=_short(report.impact), went_well=_short(report.went_well),
        factors=[
            Factor(category=redact(f.category)[0][:100], statement=redact(f.statement)[0][:2000], event_ids=f.event_ids)
            for f in report.factors
        ],
    )


def _short(text: str) -> str:
    return redact(text)[0][:10_000]  # A mark can be longer than the secret it replaces.


async def existing(store: IncidentStore, incident_id: UUID) -> Incident:
    incident = await store.incident(incident_id)
    if incident is None:
        raise NotFound("There is no such review.")
    return incident


def storage_limit(plan: str) -> int:
    """Events are small and one log has thousands, so they count for less than other stored items."""
    return PLANS[plan].storage_items * EVENTS_PER_ITEM


def storage_message(limit: int) -> str:
    return f"Your plan includes {limit:,} reviews and timeline events together. Delete old reviews or upgrade."

"""Review storage in Postgres. Row-level security limits every query to one organization; queries
also name `org_id`, so they use the right index and stay correct on their own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.incident_postmortem.application.ports import (
    Action,
    ActionCounts,
    ActionFilter,
    Built,
    DraftStatus,
    Incident,
    IncidentInfo,
    IncidentStatus,
)
from products.incident_postmortem.domain.drafting import Draft
from products.incident_postmortem.domain.review import ActionStatus, NewAction, Report, Severity
from products.incident_postmortem.domain.timeline import Event, Kind, Lead, Moment, Source

INCIDENT = """id, title, severity, status, error, events, skipped, skipped_count, redacted, people, leads, report,
    report_version, report_by, draft_status, draft_run, draft, draft_error, created_by, created_at"""
ACTION = """a.id, a.incident_id, i.title AS incident, a.title, a.owner, a.due, a.status, a.event_id, a.version,
    a.updated_by"""
FILTERS = {
    ActionFilter.ALL: "",
    ActionFilter.OPEN: " AND a.status <> 'done'",
    ActionFilter.OVERDUE: " AND a.status <> 'done' AND a.due < %(today)s",
}


class PostgresIncidents(OrganizationStore):
    async def lock_storage(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('incident:' || %(org)s::text, 0))")

    async def stored_items(self) -> int:
        row = await self._one(
            "SELECT count(*) + coalesce(sum(events), 0) AS n FROM incident_reviews WHERE org_id = %(org)s"
        )
        return int(row["n"]) if row else 0

    # Reviews

    async def add_incident(
        self, title: str, severity: Severity, sources: Sequence[Source], redacted: int, actor: str
    ) -> UUID:
        row = await self._one(
            """INSERT INTO incident_reviews (org_id, title, severity, sources, redacted, created_by)
               VALUES (%(org)s, %(title)s, %(severity)s, %(sources)s, %(redacted)s, %(actor)s) RETURNING id""",
            title=title, severity=severity.value, redacted=redacted, actor=actor,
            sources=Jsonb([vars(s) | {"day": s.day.isoformat() if s.day else None} for s in sources]),
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def incidents(self, before: UUID | None, limit: int) -> list[IncidentInfo]:
        rows = await self._all(
            """SELECT i.id, i.title, i.severity, i.status, i.created_by, i.created_at, n.actions, n.open_actions
               FROM incident_reviews i CROSS JOIN LATERAL (
                   SELECT count(*) AS actions, count(*) FILTER (WHERE status <> 'done') AS open_actions
                   FROM incident_actions WHERE org_id = %(org)s AND incident_id = i.id) n
               WHERE i.org_id = %(org)s AND (%(before)s::uuid IS NULL OR i.id < %(before)s)
               ORDER BY i.id DESC LIMIT %(limit)s""",
            before=before, limit=limit,
        )
        return [
            IncidentInfo(**{**r, "severity": Severity(r["severity"]), "status": IncidentStatus(r["status"])})
            for r in rows
        ]

    async def incident(self, incident_id: UUID) -> Incident | None:
        row = await self._one(
            f"SELECT {INCIDENT} FROM incident_reviews WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=incident_id,
        )
        if row is None:
            return None
        values: Row = row | {
            "severity": Severity(row["severity"]), "status": IncidentStatus(row["status"]),
            "leads": [Lead.model_validate(x) for x in row["leads"]], "report": Report.model_validate(row["report"]),
            "draft_status": DraftStatus(row["draft_status"]),
            "draft": Draft.model_validate(row["draft"]) if row["draft"] else None,
        }
        return Incident(**values)

    async def delete_incident(self, incident_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM incident_reviews WHERE org_id = %(org)s AND id = %(id)s", id=incident_id
        )

    # Building

    async def sources(self, incident_id: UUID) -> list[Source] | None:
        row = await self._one(
            "SELECT sources FROM incident_reviews WHERE org_id = %(org)s AND id = %(id)s AND status = 'building'",
            id=incident_id,
        )
        if row is None:
            return None
        return [Source(**{**s, "day": date.fromisoformat(s["day"]) if s["day"] else None}) for s in row["sources"]]

    async def finish_building(self, incident_id: UUID, built: Built, actor: str) -> bool:
        done = await self._changed(
            """UPDATE incident_reviews SET status = 'ready', sources = '[]', events = %(events)s, people = %(people)s,
               leads = %(leads)s, skipped = %(skipped)s, skipped_count = %(skipped_count)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'building'""",
            id=incident_id, events=len(built.events), people=list(built.people),
            leads=Jsonb([x.model_dump() for x in built.leads]), skipped=list(built.skipped),
            skipped_count=built.skipped_count,
        )
        if not done:
            return False
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO incident_events
                       (org_id, incident_id, number, at, kind, who, body, source, count, last_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (self._org, incident_id, e.number, e.at, e.kind.value, e.who, e.text, e.source, e.count, e.last_at)
                    for e in built.events
                ],
            )
        for action in built.actions:
            await self.add_action(incident_id, action, actor)
        return True

    async def fail_building(self, incident_id: UUID, error: str, skipped: Sequence[str], skipped_count: int) -> bool:
        return await self._changed(
            """UPDATE incident_reviews SET status = 'failed', sources = '[]', error = %(error)s, skipped = %(skipped)s,
               skipped_count = %(count)s WHERE org_id = %(org)s AND id = %(id)s AND status = 'building'""",
            id=incident_id, error=error, skipped=list(skipped), count=skipped_count,
        )

    # Timeline

    async def events(self, incident_id: UUID, after: int, limit: int | None) -> list[Event]:
        rows = await self._all(
            """SELECT number, at, kind, who, body AS text, source, count, last_at FROM incident_events
               WHERE org_id = %(org)s AND incident_id = %(incident)s AND number > %(after)s
               ORDER BY number LIMIT %(limit)s""",
            incident=incident_id, after=after, limit=limit,
        )
        return [Event(**{**r, "kind": Kind(r["kind"])}) for r in rows]

    async def milestones(self, incident_id: UUID) -> list[Moment]:
        rows = await self._all(
            """SELECT number, at, kind FROM incident_events WHERE org_id = %(org)s AND incident_id = %(incident)s
               AND kind IN ('impact', 'detected', 'mitigated', 'resolved') ORDER BY number""",
            incident=incident_id,
        )
        return [Moment(r["number"], r["at"], Kind(r["kind"])) for r in rows]

    async def set_kind(self, incident_id: UUID, number: int, was: Kind, kind: Kind, actor: str) -> bool:
        return await self._changed(
            """UPDATE incident_events SET kind = %(kind)s, kind_by = %(actor)s
               WHERE org_id = %(org)s AND incident_id = %(incident)s AND number = %(number)s AND kind = %(was)s""",
            incident=incident_id, number=number, was=was.value, kind=kind.value, actor=actor,
        )

    # Report and draft

    async def save_report(self, incident_id: UUID, version: int, report: Report, actor: str) -> bool:
        return await self._changed(
            """UPDATE incident_reviews SET report = %(report)s, report_version = report_version + 1,
               report_by = %(actor)s
               WHERE org_id = %(org)s AND id = %(id)s AND report_version = %(version)s AND status = 'ready'""",
            id=incident_id, version=version, report=_json(report), actor=actor,
        )

    async def start_draft(self, incident_id: UUID, run: int) -> int | None:
        row = await self._one(
            """UPDATE incident_reviews SET draft_status = 'drafting', draft_run = draft_run + 1, draft_error = NULL
               WHERE org_id = %(org)s AND id = %(id)s AND draft_run = %(run)s AND draft_status <> 'drafting'
               AND status = 'ready' RETURNING draft_run""",
            id=incident_id, run=run,
        )
        return row["draft_run"] if row else None

    async def finish_draft(self, incident_id: UUID, run: int, draft: Draft | None, error: str | None) -> bool:
        return await self._changed(
            """UPDATE incident_reviews SET draft = coalesce(%(draft)s::jsonb, draft), draft_error = %(error)s,
               draft_status = CASE WHEN coalesce(%(draft)s::jsonb, draft) IS NULL THEN 'none' ELSE 'waiting' END
               WHERE org_id = %(org)s AND id = %(id)s AND draft_run = %(run)s AND draft_status = 'drafting'""",
            id=incident_id, run=run, draft=_json(draft) if draft else None, error=error,
        )

    async def approve_draft(self, incident_id: UUID, run: int, version: int, report: Report, actor: str) -> bool:
        return await self._changed(
            """UPDATE incident_reviews SET report = %(report)s, report_version = report_version + 1,
               report_by = %(actor)s, draft = NULL, draft_status = 'none', draft_error = NULL
               WHERE org_id = %(org)s AND id = %(id)s AND report_version = %(version)s AND draft_run = %(run)s
               AND draft_status = 'waiting'""",
            id=incident_id, run=run, version=version, report=_json(report), actor=actor,
        )

    async def discard_draft(self, incident_id: UUID, run: int) -> bool:
        return await self._changed(
            """UPDATE incident_reviews SET draft = NULL, draft_status = 'none', draft_error = NULL,
               draft_run = draft_run + 1
               WHERE org_id = %(org)s AND id = %(id)s AND draft_run = %(run)s AND draft_status <> 'none'""",
            id=incident_id, run=run,
        )

    # Actions

    async def actions(
        self, before: UUID | None, limit: int, show: ActionFilter, today: date, incident_id: UUID | None = None
    ) -> list[Action]:
        filters = FILTERS[show] + (" AND a.incident_id = %(incident)s" if incident_id else "")
        filters += " AND a.id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {ACTION} FROM incident_actions a JOIN incident_reviews i ON i.id = a.incident_id
                WHERE a.org_id = %(org)s AND i.org_id = %(org)s{filters} ORDER BY a.id DESC LIMIT %(limit)s""",  # noqa: S608
            incident=incident_id, before=before, limit=limit, today=today,
        )
        return [_action(r) for r in rows]

    async def action_counts(self, today: date) -> ActionCounts:
        row = await self._one(
            """SELECT count(*) AS open, count(*) FILTER (WHERE due < %(today)s) AS overdue
               FROM incident_actions WHERE org_id = %(org)s AND status <> 'done'""",
            today=today,
        )
        return ActionCounts(row["open"], row["overdue"]) if row else ActionCounts(0, 0)

    async def add_action(self, incident_id: UUID, action: NewAction, actor: str) -> UUID:
        row = await self._one(
            """INSERT INTO incident_actions (org_id, incident_id, title, owner, due, event_id, updated_by)
               VALUES (%(org)s, %(incident)s, %(title)s, %(owner)s, %(due)s, %(event)s, %(actor)s) RETURNING id""",
            incident=incident_id, title=action.title, owner=action.owner, due=action.due, event=action.event_id,
            actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def action(self, action_id: UUID) -> Action | None:
        row = await self._one(
            f"""SELECT {ACTION} FROM incident_actions a JOIN incident_reviews i ON i.id = a.incident_id
                WHERE a.org_id = %(org)s AND i.org_id = %(org)s AND a.id = %(id)s""",  # noqa: S608
            id=action_id,
        )
        return _action(row) if row else None

    async def update_action(
        self, action_id: UUID, version: int, action: NewAction, status: ActionStatus, actor: str
    ) -> bool:
        return await self._changed(
            """UPDATE incident_actions SET title = %(title)s, owner = %(owner)s, due = %(due)s, status = %(status)s,
               version = version + 1, updated_by = %(actor)s, updated_at = now()
               WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s""",
            id=action_id, version=version, title=action.title, owner=action.owner, due=action.due,
            status=status.value, actor=actor,
        )

    async def delete_action(self, action_id: UUID) -> bool:
        return await self._changed("DELETE FROM incident_actions WHERE org_id = %(org)s AND id = %(id)s", id=action_id)


def _json(model: Report | Draft) -> Any:
    return Jsonb(model.model_dump(mode="json"))


def _action(row: Row) -> Action:
    values: Row = row | {"status": ActionStatus(row["status"])}
    return Action(**values)


@dataclass(frozen=True)
class IncidentSession:
    store: PostgresIncidents
    jobs: PostgresJobs


class PostgresIncidentUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[IncidentSession]:
        async with self._database.transaction(org_id) as connection:
            yield IncidentSession(PostgresIncidents(connection, org_id), PostgresJobs(connection))

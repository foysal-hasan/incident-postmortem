"""Follow-up actions of every review."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, NotFound
from foundation.domain.redaction import redact
from products.incident_postmortem.domain.review import ActionStatus, NewAction, Wording

from .ports import Action, ActionCounts, ActionFilter, IncidentUnits

MAX_ACTIONS = 200


@dataclass(frozen=True)
class ActionView:
    action: Action
    problems: list[str]


def view_action(action: Action, wording: Wording, today: date) -> ActionView:
    problems = wording.action_problems(action.title, action.owner, action.due, action.status, today)
    return ActionView(action, problems)


class Actions:
    def __init__(self, units: IncidentUnits, wording: Wording):
        self._units, self._wording = units, wording

    async def list(self, org_id: UUID, before: UUID | None, limit: int, show: ActionFilter) -> list[ActionView]:
        today = today_utc()
        async with self._units(org_id) as unit:
            actions = await unit.store.actions(before, limit, show, today)
        return [view_action(a, self._wording, today) for a in actions]

    async def counts(self, org_id: UUID) -> ActionCounts:
        async with self._units(org_id) as unit:
            return await unit.store.action_counts(today_utc())

    async def add(self, org_id: UUID, actor: str, incident_id: UUID, action: NewAction) -> ActionView:
        action = _clean(action)
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            if await unit.store.incident(incident_id) is None:
                raise NotFound("There is no such review.")
            there = await unit.store.actions(None, MAX_ACTIONS, ActionFilter.ALL, today_utc(), incident_id)
            if len(there) >= MAX_ACTIONS:
                raise InvalidInput(f"A review holds at most {MAX_ACTIONS} actions.")
            action_id = await unit.store.add_action(incident_id, action, actor)
        return await self._view(org_id, action_id)

    async def update(
        self, org_id: UUID, actor: str, action_id: UUID, version: int, action: NewAction, status: ActionStatus
    ) -> ActionView:
        action = _clean(action)
        async with self._units(org_id) as unit:
            if await unit.store.action(action_id) is None:
                raise NotFound("There is no such action.")
            if not await unit.store.update_action(action_id, version, action, status, actor):
                raise Conflict("Someone else changed this action. Load the page again.")
        return await self._view(org_id, action_id)

    async def delete(self, org_id: UUID, action_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_action(action_id):
                raise NotFound("There is no such action.")

    async def _view(self, org_id: UUID, action_id: UUID) -> ActionView:
        async with self._units(org_id) as unit:
            action = await unit.store.action(action_id)
        if action is None:
            raise NotFound("There is no such action.")
        return view_action(action, self._wording, today_utc())


def _clean(action: NewAction) -> NewAction:
    title = " ".join(action.title.split())
    if not title:
        raise InvalidInput("Say what should be done.")
    owner = redact((action.owner or "").strip())[0][:100]
    return replace(action, title=redact(title)[0][:500], owner=owner or None)


def today_utc() -> date:
    return datetime.now(UTC).date()

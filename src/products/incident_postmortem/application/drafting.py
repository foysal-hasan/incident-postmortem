"""The background job that drafts a report. A person approves, changes or discards every draft."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import LimitReached, Unavailable
from products.incident_postmortem.domain.drafting import (
    INSTRUCTIONS,
    AiDraft,
    Draft,
    build_prompt,
    check_draft,
    choose_events,
)
from products.incident_postmortem.domain.review import Wording
from products.incident_postmortem.domain.timeline import Event

from .ports import DraftStatus, IncidentUnits

PRODUCT = "incident-postmortem"
MAX_ATTEMPTS = 2


class Drafting:
    def __init__(self, units: IncidentUnits, model: LanguageModel, wording: Wording):
        self._units, self._model, self._wording = units, model, wording

    async def draft(self, org_id: UUID, incident_id: UUID, run: int, feedback: str) -> None:
        async with self._units(org_id) as unit:
            incident = await unit.store.incident(incident_id)
            if incident is None or incident.draft_status is not DraftStatus.DRAFTING or incident.draft_run != run:
                return
            events = await unit.store.events(incident_id, 0, None)
            plan = await unit.store.plan()
        chosen = choose_events(events)
        previous = incident.draft.as_written() if feedback and incident.draft else None
        wish = f"The reviewer said:\n{feedback}" if feedback else ""
        draft, error = await self._write(org_id, plan, chosen, previous, wish)
        if draft:
            draft.left_out = len(events) - len(chosen)
        async with self._units(org_id) as unit:
            await unit.store.finish_draft(incident_id, run, draft, error)

    async def _write(
        self, org_id: UUID, plan: str, events: Sequence[Event], previous: AiDraft | None, wish: str
    ) -> tuple[Draft | None, str | None]:
        """Try once more, with the reasons, when a factor failed its checks."""
        draft, feedback = None, wish
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                previous = await self._model.structured(
                    org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                    prompt=build_prompt(events, previous, feedback), schema=AiDraft,
                )
            except (LimitReached, Unavailable) as e:
                return draft, None if draft else e.message
            draft = await asyncio.to_thread(check_draft, events, previous, self._wording, attempt)
            if not draft.rejected:
                break
            problems = "\n".join(draft.rejected + draft.warnings)
            feedback = f"{wish}\n\nFix these problems from the last draft:\n{problems}".strip()
        return draft, None

    async def give_up(self, org_id: UUID, incident_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_draft(incident_id, run, None, "The app failed while drafting. Try again.")

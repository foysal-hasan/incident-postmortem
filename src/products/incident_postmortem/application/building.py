"""The background job that turns pasted sources into one timeline."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID

from products.incident_postmortem.domain.review import find_actions
from products.incident_postmortem.domain.timeline import MAX_SKIPPED, Signals, Source, merge, parse, people_in

from .incidents import storage_limit, storage_message
from .ports import Built, IncidentUnits

MAX_EVENTS = 5000
NO_TIMES = "No timestamps were found. For messages that show only a time, set the date."
TOO_MANY = f"This makes more than {MAX_EVENTS:,} events. Paste only the relevant part of the logs."


class Building:
    def __init__(self, units: IncidentUnits, signals: Signals):
        self._units, self._signals = units, signals

    async def build(self, org_id: UUID, incident_id: UUID, actor: str) -> None:
        async with self._units(org_id) as unit:
            sources = await unit.store.sources(incident_id)
        if sources is None:
            return
        built = await asyncio.to_thread(build_timeline, sources, self._signals)
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            limit = storage_limit(await unit.store.plan())
            error = NO_TIMES if not built.events else TOO_MANY if len(built.events) > MAX_EVENTS else None
            if error is None and await unit.store.stored_items() + len(built.events) > limit:
                error = f"This timeline has {len(built.events)} events. {storage_message(limit)}"
            if error:
                await unit.store.fail_building(incident_id, error, built.skipped, built.skipped_count)
            else:
                await unit.store.finish_building(incident_id, built, actor)

    async def give_up(self, org_id: UUID, incident_id: UUID) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_building(incident_id, "The app failed while building this timeline.", [], 0)


def build_timeline(sources: Sequence[Source], signals: Signals) -> Built:
    parsed = [(s.name, parse(s)) for s in sources]
    events = merge((entry for _, p in parsed for entry in p.entries), signals)
    return Built(
        events=events, actions=find_actions(events), leads=signals.leads(events), people=people_in(events),
        skipped=[f"{name}: {line}" for name, p in parsed for line in p.skipped][:MAX_SKIPPED],
        skipped_count=sum(p.skipped_count for _, p in parsed),
    )

"""Connects the parts of incident reviews and hands them to the service."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.actions import Actions
from .application.building import Building
from .application.drafting import PRODUCT, Drafting
from .application.incidents import BUILD_JOB, DRAFT_JOB, Incidents
from .domain.review import Wording
from .domain.timeline import Signals
from .infrastructure.store import PostgresIncidentUnits

DATA = Path(__file__).parent / "data"


def load_signals() -> Signals:
    return Signals(json.loads((DATA / "signals.json").read_text(encoding="utf-8")))


def load_wording() -> Wording:
    return Wording(json.loads((DATA / "blame.json").read_text(encoding="utf-8")))


def create(services: Services) -> ProductModule:
    units, wording = PostgresIncidentUnits(services.database), load_wording()
    building = Building(units, load_signals())
    drafting = Drafting(units, services.model, wording)

    async def build(job: Job) -> None:
        await building.build(_org(job), UUID(job.payload["incident_id"]), job.payload["actor"])

    async def stop_building(job: Job) -> None:
        await building.give_up(_org(job), UUID(job.payload["incident_id"]))

    async def draft(job: Job) -> None:
        payload = job.payload
        await drafting.draft(_org(job), UUID(payload["incident_id"]), payload["run"], payload["feedback"])

    async def stop_drafting(job: Job) -> None:
        await drafting.give_up(_org(job), UUID(job.payload["incident_id"]), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="Incident postmortem",
        summary="Turn chat and logs into a timeline, a blameless review and follow-ups that get done.",
        router=build_router(Incidents(units, wording), Actions(units, wording)),
        jobs={BUILD_JOB: build, DRAFT_JOB: draft},
        failed_jobs={BUILD_JOB: stop_building, DRAFT_JOB: stop_drafting},
    )


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id

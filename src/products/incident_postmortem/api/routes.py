"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from foundation.api.dependencies import PrincipalDep
from products.incident_postmortem.application.actions import Actions
from products.incident_postmortem.application.incidents import Incidents
from products.incident_postmortem.application.ports import ActionFilter

from .schemas import (
    ActionChange,
    ActionCountsOut,
    ActionIn,
    ActionOut,
    Approval,
    DraftRequest,
    EventOut,
    IncidentIn,
    IncidentInfoOut,
    IncidentOut,
    KindIn,
    ReportChange,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return items older than this id")]


def build_router(incidents: Incidents, actions: Actions) -> APIRouter:
    router = APIRouter(tags=["Incident postmortem"])

    async def show(who: PrincipalDep, incident_id: UUID) -> IncidentOut:
        return IncidentOut.of(await incidents.view(who.org_id, incident_id))

    @router.get("/incidents")
    async def list_incidents(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[IncidentInfoOut]:
        """Your reviews, newest first, with their number of open actions."""
        return [IncidentInfoOut.model_validate(i) for i in await incidents.list(who.org_id, before, limit)]

    @router.post("/incidents", status_code=202)
    async def create_incident(body: IncidentIn, who: PrincipalDep) -> IncidentOut:
        """Likely secrets are removed before saving. The timeline is built in the background: read the
        incident until its status is no longer `building`."""
        sources = [s.source() for s in body.sources]
        return await show(who, await incidents.create(who.org_id, who.actor, body.title, body.severity, sources))

    @router.get("/incidents/{incident_id}")
    async def get_incident(incident_id: UUID, who: PrincipalDep) -> IncidentOut:
        """The review: response times, leads, report, AI draft and actions."""
        return await show(who, incident_id)

    @router.delete("/incidents/{incident_id}", status_code=204)
    async def delete_incident(incident_id: UUID, who: PrincipalDep) -> None:
        """Deletes the review with its timeline and actions."""
        await incidents.delete(who.org_id, incident_id)

    @router.get("/incidents/{incident_id}/events")
    async def list_events(
        incident_id: UUID, who: PrincipalDep,
        after: Annotated[int, Query(ge=0, le=1_000_000, description="Return events after this number")] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> list[EventOut]:
        """The timeline in order of time."""
        return [EventOut.model_validate(e) for e in await incidents.timeline(who.org_id, incident_id, after, limit)]

    @router.patch("/incidents/{incident_id}/events/{number}")
    async def change_kind(incident_id: UUID, number: int, body: KindIn, who: PrincipalDep) -> IncidentOut:
        """Correct what an event was. The response times follow."""
        await incidents.set_kind(who.org_id, who.actor, incident_id, number, body.was, body.kind)
        return await show(who, incident_id)

    @router.put("/incidents/{incident_id}/report")
    async def save_report(incident_id: UUID, body: ReportChange, who: PrincipalDep) -> IncidentOut:
        """Saves the report. The answer lists blaming words to change."""
        await incidents.save_report(who.org_id, who.actor, incident_id, body.version, body.report)
        return await show(who, incident_id)

    @router.get("/incidents/{incident_id}/report.md")
    async def export(incident_id: UUID, who: PrincipalDep) -> Response:
        """The review as Markdown."""
        content = await incidents.markdown(who.org_id, incident_id)
        headers = {"Content-Disposition": f'attachment; filename="incident-{incident_id}.md"'}
        return Response(content, media_type="text/markdown", headers=headers)

    @router.post("/incidents/{incident_id}/draft", status_code=202)
    async def ask_for_draft(incident_id: UUID, body: DraftRequest, who: PrincipalDep) -> IncidentOut:
        """Runs in the background and never changes the report. With feedback, the waiting draft is rewritten."""
        await incidents.ask_for_draft(who.org_id, incident_id, body.run, body.feedback)
        return await show(who, incident_id)

    @router.post("/incidents/{incident_id}/draft/approve")
    async def approve_draft(incident_id: UUID, body: Approval, who: PrincipalDep) -> IncidentOut:
        """Save your edited version of the draft as the report."""
        await incidents.approve_draft(who.org_id, who.actor, incident_id, body.run, body.version, body.report)
        return await show(who, incident_id)

    @router.delete("/incidents/{incident_id}/draft", status_code=204)
    async def discard_draft(incident_id: UUID, run: Annotated[int, Query()], who: PrincipalDep) -> None:
        """Discards a waiting draft, or stops one that is being written."""
        await incidents.discard_draft(who.org_id, incident_id, run)

    @router.post("/incidents/{incident_id}/actions", status_code=201)
    async def add_action(incident_id: UUID, body: ActionIn, who: PrincipalDep) -> ActionOut:
        """Adds a follow-up. The answer says what is missing, such as an owner."""
        return ActionOut.of(await actions.add(who.org_id, who.actor, incident_id, body.action()))

    @router.get("/actions")
    async def list_actions(
        who: PrincipalDep, show: ActionFilter = ActionFilter.ALL, before: Before = None, limit: Limit = 50
    ) -> list[ActionOut]:
        """Follow-ups of every review, newest first."""
        return [ActionOut.of(a) for a in await actions.list(who.org_id, before, limit, show)]

    @router.get("/actions/counts")
    async def count_actions(who: PrincipalDep) -> ActionCountsOut:
        """How many follow-ups are open and overdue."""
        return ActionCountsOut.model_validate(await actions.counts(who.org_id))

    @router.put("/actions/{action_id}")
    async def update_action(action_id: UUID, body: ActionChange, who: PrincipalDep) -> ActionOut:
        """Changes the text, owner, due date and status of a follow-up."""
        view = await actions.update(who.org_id, who.actor, action_id, body.version, body.action(), body.status)
        return ActionOut.of(view)

    @router.delete("/actions/{action_id}", status_code=204)
    async def delete_action(action_id: UUID, who: PrincipalDep) -> None:
        """Deletes one follow-up."""
        await actions.delete(who.org_id, action_id)

    return router

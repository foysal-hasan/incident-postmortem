import asyncio
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from tests.conftest import World
from tests.unit.test_incident_postmortem import CHAT, DRAFT, LOG

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/incident-postmortem"
BODY: dict[str, Any] = {
    "title": "Checkout", "severity": "SEV2", "sources": [{"name": "chat", "text": CHAT}, {"name": "log", "text": LOG}]
}
BAD = DRAFT.model_dump()
GOOD = BAD | {"summary": "Checkout calls timed out.", "impact": "Not recorded.", "went_well": [],
              "factors": BAD["factors"][:1]}
REPORT = {"summary": "Edited.", "factors": [{"category": "Capacity", "statement": "Pool limit", "event_ids": ["E7"]}]}


async def ready(world: World, email: str = "sam@example.com") -> tuple[httpx.AsyncClient, str]:
    client = await world.sign_up(email, email)
    response = await client.post(f"{BASE}/incidents", json=BODY)
    assert response.status_code == 202 and response.json()["status"] == "building", response.text
    await world.work()
    return client, f"{BASE}/incidents/{response.json()['id']}"


async def read(client: httpx.AsyncClient, url: str) -> Any:
    return (await client.get(url)).json()


async def draft(world: World, client: httpx.AsyncClient, url: str, feedback: str = "") -> Any:
    run = (await read(client, url))["draft_run"]
    response = await client.post(f"{url}/draft", json={"run": run, "feedback": feedback})
    assert response.status_code == 202 and response.json()["draft_status"] == "drafting", response.text
    await world.work()
    return await read(client, url)


async def test_from_chat_and_logs_to_a_report(world: World) -> None:
    client, url = await ready(world)
    incident = await read(client, url)
    assert incident["status"] == "ready" and incident["metrics"]["time_to_mitigate"] == 28.3
    events = await read(client, f"{url}/events?limit=5")
    rest = await read(client, f"{url}/events?after={events[-1]['number']}")
    assert [e["number"] for e in events + rest] == list(range(1, incident["events"] + 1))
    mitigated = incident["metrics"]["milestones"]["mitigated"][1:]
    change = {"kind": "note", "was": "mitigated"}
    changed = await client.patch(f"{url}/events/{mitigated}", json=change)
    assert changed.json()["metrics"]["time_to_mitigate"] is None
    assert (await client.patch(f"{url}/events/{mitigated}", json=change)).status_code == 409
    assert (await client.patch(f"{url}/events/999", json=change)).status_code == 404
    blaming = {"version": 1, "report": {"summary": "Tom caused it"}}
    saved = (await client.put(f"{url}/report", json=blaming)).json()
    assert saved["wording"][0]["rule"] == "person-as-cause" and saved["report_by"] == "sam@example.com"
    unknown = {"version": 2, "report": {"factors": [REPORT["factors"][0] | {"event_ids": ["E99"]}]}}
    assert (await client.put(f"{url}/report", json=unknown)).status_code == 422
    export = await client.get(f"{url}/report.md")
    assert "Wording to fix" in export.text and "Time to resolve: 43.3 min" in export.text


async def test_secrets_are_never_stored_or_sent(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    chat = "[2026-03-04 14:00] A: down, DB_PASSWORD=hunter2\n[2026-03-04 14:20] B: resolved"
    body = {"title": "token=hunter2", "sources": [{"name": "chat", "text": chat}]}
    created = (await client.post(f"{BASE}/incidents", json=body)).json()
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
        assert "hunter2" not in str(await (await db.execute("SELECT payload FROM jobs")).fetchall())
    async with world.services.database.transaction(org) as db:
        row = await (await db.execute("SELECT * FROM incident_reviews")).fetchone()
        assert "hunter2" not in str(row) and "removed" in str(row["sources"]) and row["redacted"] == 2
    await world.work()
    url = f"{BASE}/incidents/{created['id']}"
    world.model.answers = [GOOD | {"factors": []}]
    await draft(world, client, url)
    assert "[removed: secret]" in world.model.prompts[0] and "hunter2" not in str(world.model.prompts)
    report = {"version": 1, "report": {"summary": "The password is hunter2"}}
    assert "hunter2" not in (await client.put(f"{url}/report", json=report)).text
    async with world.services.database.transaction(org) as db:
        assert (await (await db.execute("SELECT sources FROM incident_reviews")).fetchone())["sources"] == []


async def test_a_bad_draft_is_retried_and_waits_for_a_person(world: World) -> None:
    client, url = await ready(world)
    world.model.answers = [BAD, GOOD]
    incident = await draft(world, client, url)
    assert incident["draft"]["attempts"] == 2 and incident["draft"]["rejected"] == []
    assert "E99" in world.model.prompts[1] and "previous_draft" in world.model.prompts[1]
    assert incident["report"]["factors"] == [] and incident["draft_status"] == "waiting"
    approval = {"run": incident["draft_run"], "version": 1, "report": REPORT}
    answers = await asyncio.gather(*(client.post(f"{url}/draft/approve", json=approval) for _ in range(4)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409, 409]
    incident = await read(client, url)
    assert incident["report"]["summary"] == "Edited." and incident["draft"] is None


async def test_failed_checks_are_shown(world: World) -> None:
    client, url = await ready(world)
    world.model.answers = [BAD, BAD]
    shown = (await draft(world, client, url))["draft"]
    assert len(shown["factors"]) == 1 and len(shown["rejected"]) == 4 and "9000" in str(shown["warnings"])


async def test_feedback_failure_and_discard(world: World) -> None:
    client, url = await ready(world)
    assert (await client.post(f"{url}/draft", json={"run": 0, "feedback": "x"})).status_code == 409
    world.model.answers = [GOOD, GOOD, Unavailable("The AI service is busy.")]
    first = await draft(world, client, url)
    second = await draft(world, client, url, "Mention staging")
    assert "Mention staging" in world.model.prompts[-1] and second["draft"]["attempts"] == 1
    third = await draft(world, client, url, "Again")
    assert third["draft"] == second["draft"] and third["draft_error"] == "The AI service is busy."
    assert (await client.delete(f"{url}/draft?run={first['draft_run']}")).status_code == 409
    assert (await client.delete(f"{url}/draft?run={third['draft_run']}")).status_code == 204
    after = await read(client, url)
    assert after["draft_status"] == "none" and after["draft"] is None and after["report"]["summary"] == ""


async def test_without_ai_the_report_can_be_written_by_hand(world: World) -> None:
    client, url = await ready(world)
    incident = await draft(world, client, url)
    assert incident["draft_status"] == "none" and "not switched on" in incident["draft_error"]
    assert (await client.put(f"{url}/report", json={"version": 1, "report": REPORT})).status_code == 200


async def test_a_discarded_run_cannot_come_back(world: World) -> None:
    client, url = await ready(world)
    await client.post(f"{url}/draft", json={"run": 0})
    assert (await client.post(f"{url}/draft", json={"run": 1})).status_code == 409
    assert (await client.delete(f"{url}/draft?run=1")).status_code == 204
    world.model.answers = [GOOD]
    await world.work()
    assert (await read(client, url))["draft"] is None and world.model.prompts == []


async def test_two_people_cannot_overwrite_a_report(world: World) -> None:
    client, url = await ready(world)
    change = {"version": 1, "report": REPORT}
    answers = await asyncio.gather(*(client.put(f"{url}/report", json=change) for _ in range(4)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409, 409]


async def test_actions(world: World) -> None:
    client, url = await ready(world)
    actions = (await read(client, url))["actions"]
    assert actions[0]["title"] == "Add an alert on pool saturation" and len(actions) == 3
    assert (await read(client, f"{BASE}/actions/counts")) == {"open": 3, "overdue": 1}
    overdue = await read(client, f"{BASE}/actions?show=overdue")
    assert [a["owner"] for a in overdue] == ["ines"] and "Overdue" in overdue[0]["problems"][0]
    change = {"title": "x", "owner": "ops", "due": "2020-01-01", "status": "done", "version": 1}
    one = f"{BASE}/actions/{overdue[0]['id']}"
    answers = await asyncio.gather(*(client.put(one, json=change) for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    assert next(r for r in answers if r.status_code == 200).json()["problems"] == []
    assert (await client.post(f"{url}/actions", json={"title": "New"})).status_code == 201
    assert (await client.post(f"{url}/actions", json={"title": " "})).status_code == 422
    first = await read(client, f"{BASE}/actions?limit=2")
    rest = await read(client, f"{BASE}/actions?limit=2&before={first[-1]['id']}")
    assert len({a["id"] for a in first + rest}) == 4
    assert (await client.delete(one)).status_code == 204
    assert (await client.delete(url)).status_code == 204
    assert await read(client, f"{BASE}/actions") == []


async def test_a_text_without_times_fails_with_a_reason(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    body = {"title": "x", "sources": [{"name": "a", "text": "no times"}]}
    created = (await client.post(f"{BASE}/incidents", json=body)).json()
    await world.work()
    incident = await read(client, f"{BASE}/incidents/{created['id']}")
    assert incident["status"] == "failed" and "No timestamps" in incident["error"]
    assert incident["skipped"] == ["a: no times"]
    assert (await client.post(f"{BASE}/incidents/{created['id']}/draft", json={"run": 0})).status_code == 409


async def test_inputs_and_plan_limits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("products.incident_postmortem.application.incidents.EVENTS_PER_ITEM", 1)
    client, _ = await ready(world)
    big = {"name": "a", "text": "x" * 300_000}
    for wrong in ({"sources": []}, {"title": " "}, {"sources": [big, big]}, {"severity": "SEV9"}, {"title": "a\x00"}):
        assert (await client.post(f"{BASE}/incidents", json=BODY | wrong)).status_code == 422, wrong
    lines = "\n".join(f"[2026-03-04 14:00:{i % 60:02}] A: message {i}" for i in range(490))
    long = {"title": "L", "sources": [{"name": "a", "text": lines}]}
    created = (await client.post(f"{BASE}/incidents", json=long)).json()
    await world.work()
    incident = await read(client, f"{BASE}/incidents/{created['id']}")
    assert incident["status"] == "failed" and "490 events" in incident["error"]
    assert await read(client, f"{BASE}/incidents/{created['id']}/events") == []


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, url = await ready(world, "ann@example.com")
    bob, _ = await ready(world, "bob@example.com")
    action = f"{BASE}/actions/{(await read(ann, url))['actions'][0]['id']}"
    report = {"version": 1, "report": REPORT}
    attempts = [
        bob.get(url), bob.delete(url), bob.get(f"{url}/events"), bob.get(f"{url}/report.md"),
        bob.patch(f"{url}/events/1", json={"kind": "note", "was": "action"}), bob.put(f"{url}/report", json=report),
        bob.post(f"{url}/draft", json={"run": 0}), bob.post(f"{url}/draft/approve", json=report | {"run": 0}),
        bob.delete(f"{url}/draft?run=0"), bob.post(f"{url}/actions", json={"title": "x"}), bob.delete(action),
        bob.put(action, json={"title": "x", "status": "done", "version": 1}),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert len(await read(bob, f"{BASE}/incidents")) == 1 and len(await read(bob, f"{BASE}/actions")) == 3


async def test_the_database_itself_separates_customers(world: World) -> None:
    await ready(world)
    tables = ("incident_reviews", "incident_events", "incident_actions")
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
        for table in tables:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] == 0
    async with world.services.database.transaction(org) as db:
        for table in tables:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] > 0


async def test_a_job_that_keeps_failing_ends_the_draft(world: World) -> None:
    client, url = await ready(world)
    world.model.answers = [RuntimeError("bug")] * MAX_ATTEMPTS
    await client.post(f"{url}/draft", json={"run": 0})
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    incident = await read(client, url)
    assert incident["draft_status"] == "none" and "app failed" in incident["draft_error"]

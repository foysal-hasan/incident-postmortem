import json
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from products.incident_postmortem.application.building import build_timeline
from products.incident_postmortem.application.ports import Built
from products.incident_postmortem.domain.drafting import (
    MAX_PROMPT_TEXT,
    AiDraft,
    AiFactor,
    build_prompt,
    check_draft,
    choose_events,
)
from products.incident_postmortem.domain.render import to_markdown
from products.incident_postmortem.domain.review import ActionStatus, NewAction, Report, find_actions
from products.incident_postmortem.domain.timeline import Event, Kind, Source, clean_source, measure, parse, people_in
from products.incident_postmortem.module import load_signals, load_wording

CHAT = """[2026-03-04 14:09] Maya: customers are reporting failed checkouts, anyone else seeing this?
[2026-03-04 14:11] Tom: yes, seeing timeouts on payments-api. no alert fired for this
[2026-03-04 14:12] Maya: declaring an incident, SEV2. paging the database on-call
[2026-03-04 14:15] Tom: the 14:00 deploy changed the pool size. I think it might be that
[2026-03-04 14:19] Ines: joining. connection pool is exhausted, config limit was lowered from 50 to 5
[2026-03-04 14:24] Tom: rolling back the deploy
[2026-03-04 14:31] Ines: error rate is dropping
[2026-03-04 14:46] Maya: all clear, checkouts are back to normal
[2026-03-04 14:50] Ines: TODO: add an alert on pool saturation @ines by 2026-03-18
[2026-03-04 14:52] Tom: staging doesn't have realistic traffic, so it worked there. We should load test pool changes
[2026-03-04 14:53] Maya: action: be more careful with config changes"""
LOG = """2026-03-04T14:00:12Z INFO deployer deployed payments-api build 812
2026-03-04T14:02:41Z ERROR payments-api timeout waiting for connection after 3000 ms
2026-03-04T14:02:44Z ERROR payments-api timeout waiting for connection after 3001 ms
2026-03-04T14:03:10Z ERROR payments-api timeout waiting for connection after 3000 ms
2026-03-04T14:08:55Z ERROR payments-api timeout waiting for connection after 3000 ms
2026-03-04T14:29:40Z INFO deployer deployed payments-api build 811"""
SIGNALS, WORDING = load_signals(), load_wording()


def build(*texts: str, day: date | None = None) -> Built:
    return build_timeline([Source(f"s{i}", text, day) for i, text in enumerate(texts)], SIGNALS)


EVENTS = build(CHAT, LOG).events


def test_order_and_folding() -> None:
    assert [e.at for e in EVENTS] == sorted(e.at for e in EVENTS)
    fold = next(e for e in EVENTS if e.count > 1)
    assert fold.count == 4 and fold.kind is Kind.IMPACT and fold.who == "payments-api"
    assert [e.id for e in EVENTS[:2]] == ["E1", "E2"]


def test_response_times() -> None:
    times = measure(EVENTS)
    assert (times.time_to_detect, times.time_to_mitigate, times.time_to_resolve) == (6.3, 28.3, 43.3)
    unknown = measure(build("[2026-01-01 10:00] A: hello").events)
    assert unknown.time_to_detect is None and unknown.time_to_resolve is None


def test_time_zones_and_midnight() -> None:
    entries = parse(Source("c", "[23:50] A: down\n[00:10] A: resolved", date(2026, 1, 1), 2)).entries
    assert entries[0].at == datetime(2026, 1, 1, 21, 50, tzinfo=UTC)
    assert (entries[1].at - entries[0].at).total_seconds() == 1200
    assert parse(Source("c", "2026-01-01T10:00:00+02:00 x: y")).entries[0].at.hour == 8


def test_slack_text_and_json() -> None:
    text = "Maya Lee  2:05 PM\nit is down\nstill down\nTom  2:06 PM\nok"
    entries = parse(Source("c", text, date(2026, 1, 1))).entries
    assert [(e.who, e.at.hour) for e in entries] == [("Maya Lee", 14), ("Tom", 14)]
    assert entries[0].text == "it is down\nstill down"
    export = parse(Source("c", '[{"ts":"1767261600.0","user":"U1","text":"hi"},{"text":"no time"}]'))
    assert len(export.entries) == 1 and export.skipped_count == 1


def test_a_sentence_that_ends_with_a_time_is_not_a_person() -> None:
    text = "Lena Schmidt  9:11 AM\nnode ran out of disk at 08:51\nMarco  9:12 AM\nsee you at 3:00 PM\nfine until 14:05"
    entries = parse(Source("c", text, date(2026, 1, 1))).entries
    assert [e.who for e in entries] == ["Lena Schmidt", "Marco"]
    assert "disk at 08:51" in entries[0].text and entries[1].text.endswith("until 14:05")


def test_a_time_alone_continues_the_same_person() -> None:
    text = "Maya  9:05 PM\npaging\n9:07 PM\nstill down\nTom  9:08 PM\nok"
    entries = parse(Source("c", text, date(2026, 1, 1))).entries
    assert [(e.who, f"{e.at:%d %H:%M}", e.text) for e in entries] == [
        ("Maya", "01 21:05", "paging"), ("Maya", "01 21:07", "still down"), ("Tom", "01 21:08", "ok")]


@pytest.mark.parametrize("name", ["Åsa Öberg", "Élodie", "田中", "ফয়সাল", "O’Neil"])
def test_names_in_any_script(name: str) -> None:
    day = date(2026, 1, 1)
    for text in (f"{name}  9:05 AM\nit is down", f"[09:05] {name}: it is down"):
        assert [(e.who, e.text) for e in parse(Source("c", text, day)).entries] == [(name, "it is down")]


def test_a_slack_export_gives_real_names_and_plain_characters() -> None:
    row = {"ts": "1767261600.0", "user": "U1", "user_profile": {"real_name": "Ann Lee"}, "text": "a &amp; b &lt; c"}
    [entry] = parse(Source("c", clean_source(json.dumps([row]))[0])).entries
    assert (entry.who, entry.text) == ("Ann Lee", "a & b < c")


def test_lines_that_cannot_be_placed_are_reported() -> None:
    parsed = parse(Source("c", "[14:00] A: hi\nnonsense\n[2026-13-99 10:00] A: x"))
    assert not parsed.entries and parsed.skipped_count == 3


def test_a_log_message_without_a_service_keeps_its_words() -> None:
    entry = parse(Source("log", "2026-01-01T10:00:00Z ERROR Connection refused by host")).entries[0]
    assert (entry.who, entry.text) == ("log", "ERROR Connection refused by host")


@pytest.mark.parametrize(("text", "kind"), [
    ("not resolved yet", "note"), ("not fully resolved", "note"), ("is it resolved?", "note"),
    ("all clear", "resolved"), ("rolling back", "action"), ("maybe the cache", "hypothesis"),
    ("TODO: add an alert", "note"),
])
def test_kinds(text: str, kind: str) -> None:
    assert SIGNALS.classify(text).value == kind


def test_factor_leads() -> None:
    assert {"Capacity", "Configuration", "Monitoring gap"} <= {x.category for x in SIGNALS.leads(EVENTS)}


def rules(text: str, people: Sequence[str] = ("Tom",)) -> list[str]:
    return [f.rule for f in WORDING.check([("summary", text)], people)]


@pytest.mark.parametrize(("text", "rule"), [
    ("Tom broke the pool", "person-as-cause"), ("It was human error", "human-error"),
    ("They should have tested it", "counterfactual"), ("The engineer forgot to check", "forgot"),
])
def test_blaming_words(text: str, rule: str) -> None:
    assert rules(text) == [rule]


def test_neutral_words_and_services_are_not_blame() -> None:
    assert rules("The deploy lowered the pool limit and no alert covered saturation.") == []
    people = people_in(EVENTS)
    assert people == ["Ines", "Maya", "Tom"]
    assert rules("Tom failed over the database.") == []
    assert rules("payments-api failed after the deploy", people) == []


def problems(action: NewAction, status: ActionStatus) -> list[str]:
    return WORDING.action_problems(action.title, action.owner, action.due, status, date(2026, 3, 20))


def test_actions_in_the_timeline() -> None:
    found = find_actions(EVENTS)
    assert found[0] == NewAction("Add an alert on pool saturation", "ines", date(2026, 3, 18), "E12")
    assert problems(found[0], ActionStatus.OPEN) == ["Overdue by 2 days"]
    assert problems(found[0], ActionStatus.DONE) == []
    assert any("Hard to verify" in p for p in problems(found[-1], ActionStatus.OPEN))


@pytest.mark.parametrize("text", [
    "I don't think we should restart it yet", "we should not restart it", "do we need to page someone?",
    "not sure if we need to page", "I don’t think that we have to wait",
])
def test_doubts_and_questions_are_not_actions(text: str) -> None:
    assert build(f"[2026-01-01 10:00] A: {text}").actions == []


def test_statements_are_not_actions() -> None:
    text = "[2026-01-01 10:00] A: we have 500 errors\n[2026-01-01 10:01] A: we should have tested this"
    assert build(text).actions == []


def test_a_json_export_stays_readable_after_cleaning() -> None:
    export = [{"ts": "1767261600.0", "user": "U1", "text": "password: hunter2", "email": "a@b.c"},
              {"ts": "1767261660.0", "user": "U2", "text": "ok\x00 \ud800"}]
    clean, count = clean_source(json.dumps(export))
    assert count == 1 and "hunter2" not in clean and "a@b.c" not in clean
    assert [e.text for e in parse(Source("c", clean)).entries] == ["password: [removed: secret]", "ok ?"]


@pytest.mark.parametrize("text", [
    "[" * 200_000, "2026-01-01 10:00 A: x\n" + "a\n" * 200_000, "://a:" * 90_000, "token='" * 60_000,
    "-----BEGIN PRIVATE KEY-----" * 15_000, "0001-01-01 00:00+14:00 A: x", "9999-12-31 23:00-14:00 A: x",
    "a " * 200_000, "clearly " * 50_000,
])
def test_hostile_text_is_handled_quickly(text: str) -> None:
    started = time.process_time()
    build(clean_source(text)[0], day=date(2026, 1, 1))
    WORDING.check([("summary", text[:10_000])], ["Tom"] * 200)
    assert time.process_time() - started < 5


def factor(**changes: object) -> AiFactor:
    base = {"category": "Capacity", "statement": "The pool limit fell to 5.", "event_ids": ["E7"],
            "quote": "connection pool is exhausted"}
    return AiFactor.model_validate(base | changes)


DRAFT = AiDraft(
    summary="Tom broke checkout for 9000 users.", impact="Checkout calls timed out.", went_well=["Rollback was quick."],
    factors=[factor(), factor(event_ids=["E99"]), factor(quote="made up quote"), factor(statement="Limit was 777."),
             factor(quote="is")],
)


def test_the_draft_is_checked() -> None:
    draft = check_draft(EVENTS, DRAFT, WORDING, 1)
    assert len(draft.factors) == 1 and len(draft.rejected) == 4
    warnings = " ".join(draft.warnings)
    assert "9000" in warnings and "Tom broke" in warnings and "names Tom" in warnings


def test_measured_times_may_be_stated() -> None:
    raw = AiDraft(summary="It took 6.3 minutes to detect and 43 to resolve.", impact="", went_well=[], factors=[])
    assert check_draft(EVENTS, raw, WORDING, 1).warnings == []


def test_a_long_timeline_leaves_out_notes_first() -> None:
    notes = [replace(EVENTS[0], number=100 + i, kind=Kind.NOTE, text="x" * 5000) for i in range(200)]
    chosen = choose_events([*EVENTS, *notes])
    assert {e.number for e in EVENTS if e.kind is not Kind.NOTE} <= {e.number for e in chosen}
    assert len(chosen) < 100 and len(build_prompt(chosen, None, "")) < MAX_PROMPT_TEXT * 1.5


def test_markdown_cannot_be_broken_by_pasted_text() -> None:
    event = Event(1, EVENTS[0].at, Kind.NOTE, "A", "![x](http://evil) <script>\n# title", "s")
    actions = [("a | b", None, None, "open", ["No owner"])]
    text = to_markdown("T", "SEV2", measure([event]), Report(), [], [event], actions, [])
    assert "![x]" not in text and "<script>" not in text and "\n# title" not in text and "a \\| b" in text

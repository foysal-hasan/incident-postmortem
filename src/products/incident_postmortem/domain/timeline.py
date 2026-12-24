"""Chat exports and log files to one ordered timeline."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from foundation.domain.redaction import redact

MAX_TEXT = 4000
MAX_SKIPPED = 50
MAX_PEOPLE = 200
FOLD = timedelta(minutes=10)
NOBODY = {"unknown", "log"}


class Kind(StrEnum):
    IMPACT = "impact"
    DETECTED = "detected"
    ESCALATED = "escalated"
    HYPOTHESIS = "hypothesis"
    ACTION = "action"
    MITIGATED = "mitigated"
    RESOLVED = "resolved"
    NOTE = "note"


@dataclass(frozen=True)
class Source:
    name: str
    text: str
    day: date | None = None
    utc_offset: float = 0


@dataclass(frozen=True)
class Moment:
    number: int
    at: datetime
    kind: Kind

    @property
    def id(self) -> str:
        return f"E{self.number}"


@dataclass(frozen=True)
class Event(Moment):
    who: str
    text: str
    source: str
    count: int = 1
    last_at: datetime | None = None


@dataclass(frozen=True)
class Entry:
    """One message or log line, before ordering."""

    at: datetime
    who: str
    text: str
    source: str


@dataclass
class Parsed:
    entries: list[Entry] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    skipped_count: int = 0

    def skip(self, text: str) -> None:
        self.skipped_count += 1
        if len(self.skipped) < MAX_SKIPPED:
            self.skipped.append(text[:200])


class Lead(BaseModel):
    category: str
    event_ids: list[str]


class Milestones(BaseModel):
    impact: str | None
    detected: str | None
    mitigated: str | None
    resolved: str | None


class Metrics(BaseModel):
    """Minutes. None means the timeline does not show it."""

    time_to_detect: float | None
    time_to_mitigate: float | None
    time_to_resolve: float | None
    milestones: Milestones


LEVELS = r"(?:DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)"
FULL = re.compile(
    r"^\[?(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:[.,]\d+)?\s*(Z|UTC|[+-]\d\d:?\d\d)?\]?[\s,:-]*(.*)$"
)
# A name in any script. The ranges are vowel signs, which are not letters to Python.
NAME = r"[^\W\d_][\w\u0300-\u036f\u064b-\u0655\u0900-\u0dff\u0e31-\u0e4e .'’-]{0,40}?"
TIME = re.compile(r"^\[?(\d{1,2}:\d\d(?::\d\d)?)\s*([AaPp][Mm])?\]?(?:\s*[-:]?\s+(.*))?$")
SLACK = re.compile(rf"^({NAME})(\s{{1,3}}\[?)(\d{{1,2}}:\d\d)\s*([AaPp][Mm])?\]?$")
# “the disk filled up at 08:51” is a sentence and not a person.
BEFORE_A_TIME = re.compile(
    r"\b(?:at|by|until|till|around|about|from|since|before|after|to|on|and|or|for|is|was|between|approx)$", re.I
)
LEVEL = re.compile(rf"^\[?({LEVELS})\]?[\s:]+(.*)$")
# A bare word after the level can be the message itself, so a service needs brackets, a colon, or a name like api-1.
SERVICE = re.compile(r"(?:\[([\w.-]+)\]:?|([\w.-]+):|([A-Za-z][\w.-]*[-._\d][\w.-]*))\s+(.*)")
SPEAKER = re.compile(rf"<?@?({NAME})>?:\s+(.*)")
IS_LOG = re.compile(rf"{LEVELS}\b")
TODO = re.compile(r"\s*(?:TODO|action(?: item)?|follow[- ]?up)\s*[:-]", re.I)
NOT_OVER = re.compile(
    r"\b(?:not|isn't|aren't|no longer|never)\s+(?:(?:yet|fully|completely|quite|entirely)\s+)*"
    r"(?:resolved|mitigated|recovering|recovered|back to normal)"
    r"|\b(?:resolved|mitigated|back to normal)\s*(?:yet\s*)?\?",
    re.I,
)


class Signals:
    """Keyword patterns that guess the kind of an event and factors worth discussing."""

    def __init__(self, data: Mapping[str, Any]):
        self._kinds = [
            (Kind(kind), [re.compile(p, 0 if "ERROR" in p else re.I) for p in patterns])
            for kind, patterns in data["kinds"].items()
        ]
        self._factors = {name: [re.compile(p, re.I) for p in patterns] for name, patterns in data["factors"].items()}

    def classify(self, text: str) -> Kind:
        if TODO.match(text) or NOT_OVER.search(text.replace("’", "'")):
            return Kind.NOTE
        return next((kind for kind, patterns in self._kinds if any(p.search(text) for p in patterns)), Kind.NOTE)

    def leads(self, events: Sequence[Event]) -> list[Lead]:
        leads = []
        for name, patterns in self._factors.items():
            if ids := [e.id for e in events if any(p.search(e.text) for p in patterns)]:
                leads.append(Lead(category=name, event_ids=ids))
        return leads


def _messages(text: str) -> list[dict[str, Any]] | None:
    """The messages of a Slack JSON export, or None for any other text."""
    if not text.lstrip().startswith("["):
        return None
    try:
        rows = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return rows if isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows) else None


def clean_source(text: str) -> tuple[str, int]:
    """The source without secrets. Of a JSON export, only the time, author and text are kept."""
    rows = _messages(text)
    if rows is None:
        return redact(text)
    total, kept = 0, []
    for row in rows:
        profile = row.get("user_profile")
        real = profile.get("real_name") if isinstance(profile, dict) else None
        who = real or row.get("user_name") or row.get("user") or row.get("username") or "unknown"
        (who, a), (body, b) = redact(_plain(who)), redact(html.unescape(_plain(row.get("text", ""))))
        kept.append({"ts": _plain(row.get("ts", "")), "user": who, "text": body})
        total += a + b
    return json.dumps(kept, ensure_ascii=False), total


def _plain(value: object) -> str:
    """Postgres stores neither null characters nor halves of a surrogate pair."""
    return str(value).replace("\x00", "").encode("utf-8", "replace").decode()


def parse(source: Source) -> Parsed:
    rows = _messages(source.text)
    return _parse_messages(rows, source.name) if rows else _TextParser(source).run()


def _parse_messages(rows: Iterable[dict[str, Any]], name: str) -> Parsed:
    parsed = Parsed()
    for row in rows:
        try:
            at, text = datetime.fromtimestamp(float(row["ts"]), UTC), str(row["text"])
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            parsed.skip(json.dumps(row, ensure_ascii=False))
            continue
        if text.strip():
            parsed.entries.append(Entry(at, str(row.get("user") or "unknown")[:80], text[:MAX_TEXT], name))
    return parsed


class _TextParser:
    """Reads bracketed chat, copied Slack text and logs. Lines without a time continue the line before."""

    def __init__(self, source: Source):
        self._source = source
        self._zone = timezone(timedelta(hours=source.utc_offset))
        self._day = source.day
        self._last: datetime | None = None
        self._open: list[tuple[datetime, str, list[str]]] = []
        self._parsed = Parsed()

    def run(self) -> Parsed:
        for line in self._source.text.splitlines():
            if line.strip():
                self._read(line)
        for at, who, lines in self._open:
            if text := "\n".join(lines):
                cut = text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"
                self._parsed.entries.append(Entry(at, who, cut, self._source.name))
            else:
                self._parsed.skip(f"{who} {at:%H:%M} (no text)")
        return self._parsed

    def _read(self, line: str) -> None:
        try:
            timed = self._read_full(line) or self._read_clock(line)
        except (ValueError, OverflowError):
            self._parsed.skip(line.strip())
            return
        if timed:
            return
        if self._open:
            self._open[-1][2].append(line.strip())
        else:
            self._parsed.skip(line.strip())

    def _read_full(self, line: str) -> bool:
        m = FULL.match(line)
        if not m:
            return False
        at = datetime.fromisoformat(f"{m[1]}T{m[2]}").replace(tzinfo=_zone(m[3], self._zone))
        self._add(at, m[4].strip())
        return True

    def _read_clock(self, line: str) -> bool:
        who, rest = None, ""
        if (m := SLACK.match(line.strip())) and _is_author(m[1], marked=len(m[2]) > 1 or bool(m[4])):
            who, clock = m[1], _clock(m[3], m[4])
        elif m := TIME.match(line):
            clock, rest = _clock(m[1], m[2]), (m[3] or "").strip()
            if not rest and self._open:  # Slack shows only the time when the same person writes again.
                who = self._open[-1][1]
        else:
            return False
        if self._day is None:
            self._parsed.skip(line.strip())
            return True
        at = datetime.combine(self._day, datetime.min.time(), self._zone) + clock
        if self._last and at < self._last - timedelta(hours=6):  # The clock passed midnight.
            at += timedelta(days=1)
        self._add(at, rest, who)
        return True

    def _add(self, at: datetime, rest: str, who: str | None = None) -> None:
        if who is None:
            who, rest = _author(rest)
        self._open.append((at.astimezone(UTC), who, [rest] if rest else []))
        self._last, self._day = at, at.date()


def _is_author(name: str, marked: bool) -> bool:
    """Slack puts two spaces, a bracket or AM and PM around the time. Without them, a name needs capitals."""
    return not BEFORE_A_TIME.search(name) and (marked or not any(word[0].islower() for word in name.split()))


def _zone(text: str | None, default: timezone) -> timezone:
    if not text:
        return default
    if text in ("Z", "UTC"):
        return UTC
    sign = 1 if text[0] == "+" else -1
    return timezone(sign * timedelta(hours=int(text[1:3]), minutes=int(text[-2:])))


def _clock(text: str, half: str | None) -> timedelta:
    hour, minute, second = [*(int(x) for x in text.split(":")), 0][:3]
    if half:
        hour = hour % 12 + (12 if half.lower() == "pm" else 0)
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError("not a time")
    return timedelta(hours=hour, minutes=minute, seconds=second)


def _author(rest: str) -> tuple[str, str]:
    if level := LEVEL.match(rest):
        service = SERVICE.match(level[2])
        if service:
            return (service[1] or service[2] or service[3])[:80], f"{level[1]} {service[4]}"
        return "log", rest
    if speaker := SPEAKER.match(rest):
        return speaker[1], speaker[2]
    return "unknown", rest


def merge(entries: Iterable[Entry], signals: Signals) -> list[Event]:
    """Order the entries, fold repeated log lines together, classify and number them."""
    events: list[Event] = []
    seen: dict[tuple[str, str, str], int] = {}
    for entry in sorted(entries, key=lambda e: e.at):
        is_log = IS_LOG.match(entry.text)
        key = (entry.source, entry.who, re.sub(r"\d+", "#", entry.text))
        if is_log and key in seen:
            old = events[seen[key]]
            if entry.at - (old.last_at or old.at) <= FOLD:
                events[seen[key]] = replace(old, count=old.count + 1, last_at=entry.at)
                continue
        if is_log:
            seen[key] = len(events)
        kind = signals.classify(entry.text)
        events.append(Event(len(events) + 1, entry.at, kind, entry.who, entry.text, entry.source))
    return events


def people_in(events: Iterable[Event]) -> list[str]:
    """Authors of messages. Services in log lines are not people."""
    names = {e.who for e in events if e.who not in NOBODY and not IS_LOG.match(e.text)}
    return sorted(names)[:MAX_PEOPLE]


def measure(moments: Sequence[Moment]) -> Metrics:
    """Minutes between the first impact, detection and mitigation, and the last resolution."""

    def first(kind: Kind) -> Moment | None:
        return next((m for m in moments if m.kind is kind), None)

    impact, detected, mitigated = first(Kind.IMPACT), first(Kind.DETECTED), first(Kind.MITIGATED)
    resolved = next((m for m in reversed(moments) if m.kind is Kind.RESOLVED), None)
    if detected and (not impact or detected.at < impact.at):
        impact = None  # Detection before any recorded impact: the start is unknown.
    start = impact or detected
    return Metrics(
        time_to_detect=_minutes(impact, detected), time_to_mitigate=_minutes(start, mitigated),
        time_to_resolve=_minutes(start, resolved),
        milestones=Milestones(
            impact=impact.id if impact else None, detected=detected.id if detected else None,
            mitigated=mitigated.id if mitigated else None, resolved=resolved.id if resolved else None,
        ),
    )


def _minutes(start: Moment | None, end: Moment | None) -> float | None:
    if not start or not end or end.at < start.at:
        return None
    return round((end.at - start.at).total_seconds() / 60, 1)

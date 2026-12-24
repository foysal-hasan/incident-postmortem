"""The report, its wording, and the follow-up actions."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from .timeline import Event

MAX_FINDINGS = 100
MAX_ACTIONS_FOUND = 100


def _no_null_bytes(text: str) -> str:
    if "\x00" in text:
        raise ValueError("Text cannot contain null bytes")
    return text


type Text = Annotated[str, AfterValidator(_no_null_bytes)]
type EventId = Annotated[str, StringConstraints(pattern=r"^E[1-9]\d{0,5}$")]

PROMISE = re.compile(r"\s*(?:TODO|action(?: item)?|follow[- ]?up)\s*[:-]\s*(.+)", re.I)
INTENTION = re.compile(r"\bwe (?:need(?: to)?|have to|should(?!\s+(?:not\s+)?have\b))\s+(?!not\b|never\b)(.+)", re.I)
UNDECIDED = re.compile(
    r"\b(?:don't|do not|didn't|not sure|if|whether|unless)(?: (?:think|believe|know if))?(?: that)? we\b|\?\s*$", re.I
)
OWNER = re.compile(r"@([\w.-]+)")
DUE = re.compile(r"\b(?:by|due)\s+(\d{4}-\d\d-\d\d)")
DETAILS = re.compile(r"\s*(?:@[\w.-]+|\b(?:by|due)\s+\d{4}-\d\d-\d\d)")


class Severity(StrEnum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"
    SEV4 = "SEV4"


class ActionStatus(StrEnum):
    OPEN = "open"
    DOING = "doing"
    DONE = "done"


class Factor(BaseModel):
    category: Text = Field(min_length=1, max_length=100)
    statement: Text = Field(min_length=1, max_length=2000)
    event_ids: list[EventId] = Field(default=[], max_length=2000)


class Report(BaseModel):
    summary: Text = Field(default="", max_length=10_000)
    impact: Text = Field(default="", max_length=10_000)
    went_well: Text = Field(default="", max_length=10_000)
    factors: list[Factor] = Field(default=[], max_length=30)

    def texts(self) -> list[tuple[str, str]]:
        return [
            ("summary", self.summary), ("impact", self.impact), ("went well", self.went_well),
            *(("factor", f.statement) for f in self.factors),
        ]


class Finding(BaseModel):
    field: str
    rule: str
    text: str
    ask: str


@dataclass(frozen=True)
class NewAction:
    title: str
    owner: str | None = None
    due: date | None = None
    event_id: str | None = None


def names_of(people: Iterable[str]) -> list[str]:
    """Full names and first names, longest first."""
    names = {part for p in people if p.strip() for part in (p, p.split()[0]) if len(part) > 1}
    return sorted(names, key=lambda n: (-len(n), n))


class Wording:
    """Finds blaming phrases and actions nobody can check."""

    def __init__(self, data: Mapping[str, Any]):
        self._rules = [(r["id"], r["pattern"], r["ask"]) for r in data["rules"]]
        self._weak = re.compile(rf"\b(?:{'|'.join(data['weak_actions'])})\b", re.I)

    def check(self, texts: Iterable[tuple[str, str]], people: Sequence[str]) -> list[Finding]:
        names = "|".join(map(re.escape, names_of(people))) or r"(?!)"
        rules = [(rule, re.compile(p.replace("{name}", names), re.I), ask) for rule, p, ask in self._rules]
        found: list[Finding] = []
        for field, text in texts:
            taken: list[tuple[int, int]] = []
            for rule, pattern, ask in rules:
                for m in pattern.finditer(text.replace("’", "'")):
                    if len(found) == MAX_FINDINGS:
                        return found
                    if not any(start < m.end() and m.start() < end for start, end in taken):
                        taken.append(m.span())
                        found.append(Finding(field=field, rule=rule, text=text[m.start() : m.end()], ask=ask))
        return found

    def action_problems(
        self, title: str, owner: str | None, due: date | None, status: ActionStatus, today: date
    ) -> list[str]:
        problems = [] if owner else ["No owner"]
        if due is None:
            problems.append("No due date")
        elif status is not ActionStatus.DONE and due < today:
            problems.append(f"Overdue by {(today - due).days} days")
        if self._weak.search(title):
            problems.append("Hard to verify: say what will exist when this is done")
        return problems


def find_actions(events: Iterable[Event]) -> list[NewAction]:
    """Follow-ups that people wrote down or promised in the timeline."""
    found: list[NewAction] = []
    for event in events:
        for line in event.text.splitlines():
            m = PROMISE.match(line)
            if not m and not UNDECIDED.search(line.replace("’", "'")):
                m = INTENTION.search(line)
            if m and (action := _action(m[1], event.id)):
                found.append(action)
                if len(found) == MAX_ACTIONS_FOUND:
                    return found
    return found


def _action(text: str, event_id: str) -> NewAction | None:
    title = text.strip(" .")
    owner, due = OWNER.search(title), DUE.search(title)
    title = DETAILS.sub("", title).strip(" ,.-")
    if not title:
        return None
    return NewAction(
        title=(title[0].upper() + title[1:])[:500], owner=owner[1][:100] if owner else None,
        due=_date(due[1]) if due else None, event_id=event_id,
    )


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None

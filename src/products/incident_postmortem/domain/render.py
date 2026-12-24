"""The review as Markdown."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .review import Finding, Report
from .timeline import Event, Lead, Metrics

TO_WRITE = "_To write._"
SPECIAL = str.maketrans({"\\": "\\\\", "<": "&lt;", "[": "\\[", "]": "\\]", "|": "\\|", "`": "\\`", "*": "\\*"})


def _inline(text: str) -> str:
    """One line in which pasted text cannot add links, images, HTML or table cells."""
    return " ".join(text.split()).translate(SPECIAL)


def _minutes(value: float | None) -> str:
    return "not shown in the timeline" if value is None else f"{value:g} min"


def to_markdown(
    title: str, severity: str, metrics: Metrics, report: Report, leads: Sequence[Lead], events: Sequence[Event],
    actions: Sequence[tuple[str, str | None, date | None, str, list[str]]], wording: Sequence[Finding],
) -> str:
    lines = [
        f"# Incident review: {_inline(title)}", "", f"Severity: {severity}", "",
        f"- Time to detect: {_minutes(metrics.time_to_detect)}",
        f"- Time to mitigate: {_minutes(metrics.time_to_mitigate)}",
        f"- Time to resolve: {_minutes(metrics.time_to_resolve)}", "",
        "## Summary", "", report.summary or TO_WRITE, "", "## Impact", "", report.impact or TO_WRITE, "",
        "## Contributing factors", "", *_factors(report, leads), "",
        "## What went well", "", report.went_well or TO_WRITE, "", "## Actions", "",
        "| Action | Owner | Due | Status | Open points |", "|---|---|---|---|---|",
    ]
    for action, owner, due, status, problems in actions:
        cells = (action, owner or "-", str(due or "-"), status, "; ".join(problems) or "-")
        lines.append(f"| {' | '.join(map(_inline, cells))} |")
    lines += ["", "## Timeline (UTC)", "", *map(_event, events)]
    if wording:
        lines += ["", "## Wording to fix before sharing", ""]
        lines += [f"- {w.field}: “{_inline(w.text)}”. {w.ask}" for w in wording]
    return "\n".join(lines) + "\n"


def _factors(report: Report, leads: Sequence[Lead]) -> list[str]:
    if report.factors:
        return [
            f"- **{_inline(f.category)}:** {_inline(f.statement)} ({', '.join(f.event_ids)})" for f in report.factors
        ]
    return [
        f"- _Lead to discuss, not a conclusion:_ {x.category} ({', '.join(x.event_ids)})" for x in leads
    ] or [TO_WRITE]


def _event(event: Event) -> str:
    again = f" (repeated {event.count} times)" if event.count > 1 else ""
    when = f"{event.at:%Y-%m-%d %H:%M:%S}"
    return f"- {event.id} `{when}` **{event.kind.value}** {_inline(event.who)}: {_inline(event.text)}{again}"

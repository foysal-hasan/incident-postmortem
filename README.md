# Incident postmortem

Turn chat and logs into a timeline, a blameless review and follow-ups that get done.

![A review: response times with the events they come from, the merged timeline, and the report](docs/images/main.png)

## What it does

After an outage, somebody has to turn a chat channel and some logs into a report that others learn from. This tool does the
tedious part. It is for engineering teams that write blameless reviews.

- Paste the incident channel and the relevant logs. Get one timeline in order of time, with repeated log lines folded.
- See the time to detect, mitigate and resolve, with links to the events each one is based on.
- Write the report beside the timeline. Leads show where to look, such as a missing alert or a capacity limit.
- See wording that blames a person, and a question to ask instead.
- Get the follow-ups that people promised in the chat as a list with owner, due date and status.
- See open and overdue follow-ups of every incident on one page.
- Let the AI write a first draft, then edit, reject or approve it.
- Download the review as Markdown.

![Follow-ups found in the chat, with what is still missing](docs/images/actions.png)

## How it works

```
chat, Slack export, logs ─► likely secrets removed ─► saved ─► job: read times, merge, fold, guess kinds
                                                                          │
              report by hand  ◄── leads, follow-ups, response times ◄── timeline
                     ▲                                                    │
                     └────── you approve ◄── checked draft ◄── AI, only if you ask
```

Each event gets a kind from keywords: impact, detected, escalated, hypothesis, action, mitigated, resolved or note. The
kinds are guesses. You can correct them, and the response times follow. Times count from the first impact, or from
detection when no impact is recorded, to the first mitigation and the **last** event marked resolved. If somebody writes
“great that it's resolved” an hour later, set that event to “note”.

The patterns are in `data/signals.json` and `data/blame.json`, so a team can fit them to its own wording.

## Where AI is used, and how it is checked

Only the draft uses AI, and only when you ask. The model gets the timeline and returns a summary, the impact, what went
well and contributing factors. Code checks the result:

- Each factor must cite events that exist and quote one of them. Its numbers must be in the timeline. Others are removed,
  the model gets one more try, and the page lists what was removed.
- Numbers in the summary that are not in the timeline, names and blaming words are shown as warnings. They are not
  removed, so read them.

Numbers written as words are not checked. A quote shows that an event exists, not that it was a cause. That stays your
judgement. Nothing reaches the report until a person approves it.

Without AI, the timeline, times, leads, follow-ups and wording checks work the same. The checks are tested with prepared
answers. Output of the live model has not been tried.

## Try it with the API

Create a key on the account page. The outputs are shortened.

```sh
curl $URL/api/v1/incident-postmortem/incidents -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{
  "title": "Checkout timeouts", "severity": "SEV2", "sources": [{"name": "chat", "day": "2026-11-03", "text":
  "[14:02] api-1: checkout is failing\n[14:09] Maya: customers are reporting failed checkouts\n[14:24] Tom: rolling back the deploy\n[14:31] Tom: error rate is dropping\n[14:46] Maya: all clear\n[14:50] Tom: TODO: add an alert on pool saturation @tom by 2027-01-15"}]}'
# {"id":"01a2a696-d635-7446-b756-fe6560c2117a","status":"building", ...}

curl $URL/api/v1/incident-postmortem/incidents/$ID -H "Authorization: Bearer $KEY"
# {"status":"ready","events":6,
#  "metrics":{"time_to_detect":7.0,"time_to_mitigate":29.0,"time_to_resolve":44.0,
#             "milestones":{"impact":"E1","detected":"E2","mitigated":"E4","resolved":"E5"}},
#  "actions":[{"title":"Add an alert on pool saturation","owner":"tom","due":"2027-01-15","status":"open","event_id":"E6"}]}

curl $URL/api/v1/incident-postmortem/incidents/$ID/report.md -H "Authorization: Bearer $KEY"
# # Incident review: Checkout timeouts
# - Time to detect: 7 min
```

## Limits

- **Keywords are English.** Names and messages may be in any script, but kinds, leads, follow-ups and wording checks find
  only English words.
- Formats: lines such as `[14:05] Maya: text`, text copied from Slack, the JSON export of one Slack channel, and logs that
  start with an ISO date and time. Logs in JSON, in syslog format or with dates such as `2026/11/03` are not read. Mixed
  into another source, such a line is added to the event before it.
- Dates in words, such as “Yesterday at 3:10 PM”, are not understood. Set the date and copy one day at a time.
- One UTC offset per source, with no daylight saving time. The timeline is always in UTC.
- Follow-ups are found by “TODO”, “action:”, “follow-up:”, “we need to” and “we should”. Something the team did during the
  incident can be listed as well. Delete it.
- The wording check finds known phrases. It does not understand the text.
- Sizes: 20 sources, 500,000 characters together, 5,000 events, 200 follow-ups per review. In a very long timeline, notes
  are left out of the AI draft first, and the page says how many.

## Data and privacy

Likely passwords, keys and tokens are removed before anything is saved. That search cannot find every secret: a password
in plain prose looks like any other word. Check the text before you paste it, and change every secret that was posted.

Stored: the timeline with names and messages, the report, the draft, the follow-ups, and who changed them. The pasted
originals are deleted when the timeline is built. Everyone in your organization can see every review.

When you ask for a draft, the timeline with names is sent to Anthropic, and so is your feedback on a draft.

Reviews stay until somebody deletes them. Deleting one removes its timeline and follow-ups at once. Daily backups keep
them for up to 14 more days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/incident_postmortem/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.

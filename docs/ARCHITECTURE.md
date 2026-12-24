# Architecture

```
              internet
                 │ HTTPS
              Caddy ── certificates, size limit, retries during updates
                 │
   ┌─────────────┴─────────────┐        ┌──────────────────────────┐
   │ API (N processes)         │        │ Worker (N slots)         │
   │ accounts, product, pages  │        │ slow work, AI, email     │──► Claude, SMTP
   └──────┬─────────────┬──────┘        └────────────┬─────────────┘
          │             │                            │
        Redis        Postgres + pgvector ◄───────────┘
     rate limits     all data, job queue, AI budgets

   Prometheus ─► Alertmanager ─► email        Grafana ─► dashboard
```

## Layers

| Layer | Holds | May import |
|---|---|---|
| `domain` | Rules and calculations | Python, Pydantic |
| `application` | Use cases, and interfaces for what they need | `domain` |
| `infrastructure` | Postgres, Redis, Claude, SMTP | `application`, `domain` |
| `api` | HTTP routes and shapes | `application`, `domain` |

`src/products/incident_postmortem/module.py` and `src/foundation/services.py` connect the parts.
`tests/unit/test_architecture.py` fails when an import breaks these rules.

## Decisions

**Secrets are removed before saving, not before showing.** Incident channels are full of pasted credentials. What is never
stored cannot leak from a backup or reach the model.

**Response times name their events.** The kinds are guesses, so a bare “39.8 min” would look more certain than it is. The
two events behind each time are one click away and can be corrected.

**The AI writes into a draft, never into the report.** Two people can work on the report while a draft is written. Approval
is a separate step that fails if the report has changed since.

**Leads are not causes.** Keywords can show where a monitoring gap was mentioned. Whether it contributed is for the team to
discuss, so a lead enters the report only when somebody writes the sentence.

**Customers are separated twice.** Every query names the organization, and Postgres row-level security
enforces it again. The service connects as `app`, which cannot bypass the policies. A query that forgets
the organization returns no rows. Account tables are outside the policies, because sign-in has
to look a user up before the organization is known.

**The job queue is a Postgres table.** A change and the job that follows from it are saved in one transaction, so
a crash cannot lose one of them. Workers take jobs with `SKIP LOCKED` and hold them for ten minutes. A job can run
twice after a crash, so handlers must be safe to repeat: work carries a run number, and only the current run can
save a result.

**AI money is reserved before it is spent.** Each call reserves its highest possible cost against the
customer's plan and against a limit for the whole service, then settles at the real cost. Parallel calls
cannot pass a limit together. A call that was cut off counts at its reserved cost.

**Cookies for people, keys for programs.** Sessions are random tokens in an HttpOnly cookie, stored only
as hashes, and writes must come from our own pages. API keys act as members and cannot manage the account.

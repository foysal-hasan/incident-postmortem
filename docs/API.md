# API of Incident postmortem

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Incident postmortem

| Route | What it does |
|---|---|
| `GET /api/v1/incident-postmortem/incidents` | Your reviews, newest first, with their number of open actions. |
| `POST /api/v1/incident-postmortem/incidents` | Likely secrets are removed before saving. The timeline is built in the background: read the incident until its status is no longer `building`. |
| `GET /api/v1/incident-postmortem/incidents/{incident_id}` | The review: response times, leads, report, AI draft and actions. |
| `DELETE /api/v1/incident-postmortem/incidents/{incident_id}` | Deletes the review with its timeline and actions. |
| `GET /api/v1/incident-postmortem/incidents/{incident_id}/events` | The timeline in order of time. |
| `PATCH /api/v1/incident-postmortem/incidents/{incident_id}/events/{number}` | Correct what an event was. The response times follow. |
| `PUT /api/v1/incident-postmortem/incidents/{incident_id}/report` | Saves the report. The answer lists blaming words to change. |
| `GET /api/v1/incident-postmortem/incidents/{incident_id}/report.md` | The review as Markdown. |
| `POST /api/v1/incident-postmortem/incidents/{incident_id}/draft` | Runs in the background and never changes the report. With feedback, the waiting draft is rewritten. |
| `DELETE /api/v1/incident-postmortem/incidents/{incident_id}/draft` | Discards a waiting draft, or stops one that is being written. |
| `POST /api/v1/incident-postmortem/incidents/{incident_id}/draft/approve` | Save your edited version of the draft as the report. |
| `POST /api/v1/incident-postmortem/incidents/{incident_id}/actions` | Adds a follow-up. The answer says what is missing, such as an owner. |
| `GET /api/v1/incident-postmortem/actions` | Follow-ups of every review, newest first. |
| `GET /api/v1/incident-postmortem/actions/counts` | How many follow-ups are open and overdue. |
| `PUT /api/v1/incident-postmortem/actions/{action_id}` | Changes the text, owner, due date and status of a follow-up. |
| `DELETE /api/v1/incident-postmortem/actions/{action_id}` | Deletes one follow-up. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |

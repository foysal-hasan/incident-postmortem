import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/incident-postmortem" + path, ...rest);
const POLL_MS = 1200, PAGE = 50, EVENTS = 200;
const KINDS = ["impact", "detected", "escalated", "hypothesis", "action", "mitigated", "resolved", "note"];
let current = null, factors = [], dirty = false, timer = 0, last = 0;

const labelled = (node, label) => { node.setAttribute("aria-label", label); return node; };
const minutes = (v) => (v === null ? "unknown" : v >= 120 ? `${(v / 60).toFixed(1)} h` : `${v} min`);
const head = (...names) => el("thead", {}, el("tr", {}, ...names.map((textContent) => el("th", { scope: "col", textContent }))));
const day = (text) => new Date(text).toLocaleDateString();

// Tables that load page by page
async function pagedTable(box, path, header, row, empty) {
  const body = el("tbody");
  let before = "";
  const more = action("Show more", (e) => busy(e.target, "Loading…", load));
  async function load() {
    const page = await api(`${path}${path.includes("?") ? "&" : "?"}limit=${PAGE}${before}`);
    body.append(...page.map(row));
    before = `&before=${page.at(-1)?.id}`;
    more.hidden = page.length < PAGE;
  }
  await load();
  box.replaceChildren(...(body.childElementCount ? [el("div", { className: "scroll" }, el("table", { className: "actions" }, header, body)), el("div", { className: "row" }, more)] : [empty]));
}

const showIncidents = () => pagedTable($("incidents"), "/incidents", head("Severity", "Incident", "Added", "Open actions"), (i) => el("tr", {},
  el("td", {}, el("strong", { className: `severity ${i.severity}`, textContent: i.severity })), el("td", {}, el("a", { href: `#${i.id}`, textContent: i.title })),
  el("td", { textContent: `${day(i.created_at)}, ${i.created_by}` }), el("td", { textContent: { building: "Building…", failed: "Not built" }[i.status] ?? `${i.open_actions} of ${i.actions}` })),
  el("div", {}, el("p", { textContent: "No reviews yet. Paste the incident channel and the relevant logs: you get one ordered timeline, response times, and the follow-ups people promised." }), el("a", { href: "#new", textContent: "Start the first review" })));

// Actions
async function showActions() {
  const show = $("show").value;
  await showCounts();
  await pagedTable($("all-actions"), `/actions?show=${show}`, head("Action", "Incident", "Owner", "Due", "Status", "Open points", ""), (a) => actionRow(a, true, showCounts), el("p", { className: "soft", textContent: show === "all" ? "No actions yet." : `No ${show} actions.` }));
}
async function showCounts() {
  const c = await api("/actions/counts");
  $("counts").textContent = `${c.open} open, ${c.overdue} overdue`;
  $("counts").className = c.overdue ? "late" : "soft";
}
function actionRow(a, withIncident, changed = async () => {}) {
  const row = el("tr");
  const save = (e, change) => busy(e.target, "Saving…", async () => {
    try { a = await api(`/actions/${a.id}`, "PUT", { title: a.title, owner: a.owner, due: a.due, status: a.status, version: a.version, ...change }); } finally { draw(); }
    await changed();
    return "Saved.";
  });
  function draw() {
    const status = el("select", { onchange: (e) => save(e, { status: e.target.value }) }, ...["open", "doing", "done"].map((s) => el("option", { textContent: s, selected: s === a.status })));
    row.replaceChildren(...[el("td", { textContent: a.title }), withIncident && el("td", {}, el("a", { href: `#${a.incident_id}`, textContent: a.incident })),
      el("td", {}, labelled(el("input", { value: a.owner ?? "", maxLength: 100, onchange: (e) => save(e, { owner: e.target.value.trim() || null }) }), `Owner of ${a.title}`)),
      el("td", {}, labelled(el("input", { type: "date", value: a.due ?? "", onchange: (e) => save(e, { due: e.target.value || null }) }), `Due date of ${a.title}`)),
      el("td", {}, labelled(status, `Status of ${a.title}`)), el("td", { className: "late", textContent: a.problems.join("; ") }),
      el("td", {}, labelled(action("Delete", (e) => { if (confirm("Delete this action?")) busy(e.target, "Deleting…", async () => { await api(`/actions/${a.id}`, "DELETE"); row.remove(); await changed(); }); }), `Delete ${a.title}`))].filter(Boolean));
  }
  draw();
  return row;
}
function renderIncidentActions() {
  const rows = el("tbody", {}, ...current.actions.map((a) => actionRow(a, false)));
  $("incident-actions").replaceChildren(current.actions.length ? el("div", { className: "scroll" }, el("table", { className: "actions" }, head("Action", "Owner", "Due", "Status", "Open points", ""), rows)) : el("p", { className: "soft", textContent: "No actions yet." }));
}
$("action-form").onsubmit = (e) => {
  e.preventDefault();
  const form = e.target;
  busy(e.submitter, "Adding…", async () => {
    await api(`/incidents/${current.id}/actions`, "POST", { title: form.elements.title.value });
    form.reset();
    current.actions = (await api(`/incidents/${current.id}`)).actions;
    renderIncidentActions();
  });
};

// New review
function addSource(name) {
  const box = el("fieldset", {}, el("legend", { textContent: "Source" }), el("label", {}, "Name", el("input", { name: "name", required: true, maxLength: 60, value: name })),
    el("div", { className: "pair" }, el("label", {}, "Date, if lines show only a time", el("input", { type: "date", name: "day" })), el("label", {}, "Hours from UTC, if lines show no zone", el("input", { type: "number", name: "offset", value: 0, min: -14, max: 14, step: 0.25 }))),
    el("label", {}, "Chat or log text", el("textarea", { name: "text", rows: 9, required: true, maxLength: 500000 })));
  if ($("sources").childElementCount) box.append(action("Remove source", () => box.remove(), "link"));
  $("sources").append(box);
}
$("add-source").onclick = () => addSource("logs");
$("new-form").onsubmit = (e) => {
  e.preventDefault();
  const form = e.target, value = (box, name) => box.querySelector(`[name=${name}]`).value;
  const sources = [...$("sources").children].map((box) => ({ name: value(box, "name"), text: value(box, "text"), day: value(box, "day") || null, utc_offset: Number(value(box, "offset")) }));
  busy(e.submitter, "Saving…", async () => { location.hash = (await api("/incidents", "POST", { title: form.elements.title.value, severity: form.elements.severity.value, sources })).id; });
};
// The text stays in the form until its timeline is built, so a failed one can be corrected.
function resetNewForm() { $("new-form").reset(); $("sources").replaceChildren(); addSource("chat"); }

// One incident
async function openIncident(id) {
  current = await api(`/incidents/${id}`);
  dirty = false;
  await renderIncident();
}
async function renderIncident() {
  const i = current, ready = i.status === "ready";
  $("title").textContent = i.title;
  $("severity").textContent = i.severity;
  $("severity").className = `severity ${i.severity}`;
  $("export").href = `/api/v1/incident-postmortem/incidents/${i.id}/report.md`;
  $("export").hidden = $("ready").hidden = !ready;
  renderState();
  if (ready) {
    renderMeasures(); renderReport(); renderIncidentActions();
    last = 0; $("timeline").replaceChildren();
    await loadEvents();
  }
  follow();
}
function renderState() {
  const i = current, parts = [];
  if (i.status === "building") parts.push(el("p", { className: "note", textContent: "Building the timeline…" }));
  if (i.status === "failed") parts.push(el("div", { className: "note" }, el("p", { textContent: i.error }), el("a", { href: "#new", textContent: "Back to your text" })));
  if (i.redacted) parts.push(el("p", { className: "soft", textContent: `${i.redacted} likely secret(s) were removed before saving. Change any password or key that was posted during the incident.` }));
  if (i.skipped_count) parts.push(el("details", {}, el("summary", { textContent: `${i.skipped_count} line(s) had no usable time and were left out` }), el("ul", {}, ...i.skipped.map((textContent) => el("li", { textContent })))));
  $("state").replaceChildren(...parts);
}
// Timelines and drafts are made in the background, so look again until they are done.
function follow() {
  clearTimeout(timer);
  if (current?.status !== "building" && current?.draft_status !== "drafting") return;
  const { id, status } = current;
  timer = setTimeout(async () => {
    try {
      const fresh = await api(`/incidents/${id}`);
      if (current?.id !== id) return;
      if (fresh.status === "building" || fresh.draft_status === "drafting") return follow();
      current = { ...fresh, actions: status === "building" ? fresh.actions : current.actions };
      if (status === "building") { if (fresh.status === "ready") resetNewForm(); await renderIncident(); } else renderReport();
    } catch (e) { say(e.message, true); follow(); }
  }, POLL_MS);
}
function renderMeasures() {
  const m = current.metrics, at = m.milestones, start = at.impact ?? at.detected;
  $("measures").replaceChildren(...[["To detect", m.time_to_detect, at.impact, at.detected], ["To mitigate", m.time_to_mitigate, start, at.mitigated], ["To resolve", m.time_to_resolve, start, at.resolved]].map(([name, v, from, to]) => el("div", {},
    el("dt", { textContent: name }), el("dd", { textContent: minutes(v) }), v !== null && el("dd", { className: "between" }, refs([from]), "to ", refs([to])))));
}

// Timeline
async function loadEvents() {
  const page = await api(`/incidents/${current.id}/events?after=${last}&limit=${EVENTS}`);
  for (const e of page) {
    const date = e.at.slice(0, 10);
    if ($("timeline").dataset.day !== date || !last) $("timeline").append(el("li", { className: "day", textContent: date }));
    $("timeline").dataset.day = date;
    $("timeline").append(eventItem(e));
    last = e.number;
  }
  $("more-events").hidden = last >= current.events;
}
function eventItem(e) {
  const select = el("select", {}, ...KINDS.map((k) => el("option", { textContent: k, selected: k === e.kind })));
  const item = el("li", { id: e.id, className: `is-${e.kind}` }, el("time", { dateTime: e.at, textContent: e.at.slice(11, 19) }), el("div", {}, el("strong", { textContent: e.who }), ` ${e.id} `, labelled(select, `Kind of event ${e.id}`), e.count > 1 && ` repeated ${e.count} times`, el("p", { textContent: e.text })));
  select.onchange = () => busy(select, "Saving…", async () => {
    try {
      current.metrics = (await api(`/incidents/${current.id}/events/${e.number}`, "PATCH", { kind: select.value, was: e.kind })).metrics;
      e.kind = select.value; item.className = `is-${e.kind}`;
      renderMeasures();
    } catch (error) { select.value = e.kind; throw error; }
  });
  return item;
}
$("more-events").onclick = (e) => busy(e.target, "Loading…", loadEvents);
async function showEvent(id) {
  try { while (!$(id) && last < current.events) await loadEvents(); } catch (e) { return say(e.message, true); }
  document.querySelectorAll("#timeline .on").forEach((n) => n.classList.remove("on"));
  $(id)?.classList.add("on");
  $(id)?.scrollIntoView({ block: "center" });
}
const MAX_REFS = 12;
const refs = (ids) => el("span", {}, ...ids.slice(0, MAX_REFS).map((id) => action(id, () => showEvent(id), "ref")), ids.length > MAX_REFS && `and ${ids.length - MAX_REFS} more`);

// Report
const list = (title, items) => items.length > 0 && el("div", { className: "note" }, el("strong", { textContent: title }), el("ul", {}, ...items.map((textContent) => el("li", { textContent }))));
function renderReport() {
  const i = current, d = i.draft_status === "waiting" ? i.draft : null;
  dirty = false;
  if (i.draft_status === "drafting") {
    $("report").replaceChildren(el("p", { className: "note", textContent: "Drafting from the timeline. This can take a minute. Your saved report does not change." }), action("Stop", discard));
    return;
  }
  const shown = d ? { ...d, went_well: d.went_well.join("\n") } : i.report;
  factors = structuredClone(shown.factors);
  const area = (name, label, rows) => el("label", {}, label, el("textarea", { name, rows, maxLength: 10000, value: shown[name] }));
  const factorList = el("div", { id: "factors" });
  const form = el("form", { className: "stack", oninput: () => { dirty = true; } },
    i.draft_error && el("p", { className: "note", textContent: `No new AI draft: ${i.draft_error} You can write the report by hand.` }),
    d && el("p", { className: "note", textContent: `Draft by AI, waiting for your review. Edit and approve it, or ask for changes.${d.left_out ? ` The timeline was long, so ${d.left_out} events were not sent.` : ""}` }),
    d && list("Checks on this draft", [...d.rejected.map((r) => `Removed: ${r}`), ...d.warnings]),
    area("summary", "What happened", 5), area("impact", "Who was affected, and how", 3), area("went_well", "What went well", 3),
    el("h3", { textContent: "Contributing factors" }), i.leads.length > 0 && el("p", { className: "soft", textContent: "Leads found by keyword. Discuss them before you call one a factor." }),
    ...i.leads.map((l) => el("div", { className: "row" }, action(`Use: ${l.category}`, () => { factors.push({ category: l.category, statement: "", event_ids: l.event_ids }); dirty = true; drawFactors(factorList); factorList.lastChild.querySelector("textarea").focus(); }), refs(l.event_ids))),
    factorList, !d && list("Wording to change", i.wording.map((w) => `${w.field}: “${w.text}”. ${w.ask}`)),
    el("div", { className: "row" }, el("button", { className: "main", textContent: d ? "Approve and save" : "Save report" }), d ? action("Discard draft", discard) : action("Draft with AI", (e) => askForDraft(e.target))),
    i.report_by && el("small", { textContent: `Report last saved by ${i.report_by}.` }));
  form.onsubmit = (e) => { e.preventDefault(); save(e.submitter, form, d); };
  drawFactors(factorList);
  $("report").replaceChildren(form, d ? feedbackForm() : el("small", { textContent: "A draft sends this timeline, with names, to Anthropic. Nothing reaches the report until you approve it." }));
}
function drawFactors(box) {
  box.replaceChildren(...factors.map((f, n) => el("div", { className: "factor" }, el("label", {}, f.category, el("textarea", { rows: 2, required: true, maxLength: 2000, value: f.statement, oninput: (e) => { f.statement = e.target.value; } })), "Evidence: ", refs(f.event_ids), action("Remove", () => { factors.splice(n, 1); dirty = true; drawFactors(box); }, "link"))));
}
function save(button, form, isDraft) {
  const f = form.elements, version = current.report_version;
  const report = { summary: f.summary.value, impact: f.impact.value, went_well: f.went_well.value, factors: factors.map(({ category, statement, event_ids }) => ({ category, statement, event_ids })) };
  busy(button, "Saving…", async () => {
    const path = `/incidents/${current.id}`;
    current = isDraft ? await api(`${path}/draft/approve`, "POST", { run: current.draft_run, version, report }) : await api(`${path}/report`, "PUT", { version, report });
    renderReport();
    return "Saved.";
  });
}
function askForDraft(button, feedback = "") {
  if (dirty && !confirm("Your unsaved changes will be lost. Continue?")) return;
  busy(button, "Asking for a draft…", async () => {
    current = await api(`/incidents/${current.id}/draft`, "POST", { run: current.draft_run, feedback });
    renderReport(); follow();
  });
}
function feedbackForm() {
  const input = labelled(el("input", { required: true, maxLength: 5000, placeholder: "What should change?" }), "What should change");
  const form = el("form", { className: "row" }, input, el("button", { textContent: "Ask for a new draft" }));
  form.onsubmit = (e) => { e.preventDefault(); askForDraft(e.submitter, input.value); };
  return form;
}
const discard = (e) => busy(e.target, "Discarding…", async () => {
  await api(`/incidents/${current.id}/draft?run=${current.draft_run}`, "DELETE");
  current = await api(`/incidents/${current.id}`);
  renderReport(); follow();
});
$("delete").onclick = (e) => {
  if (!confirm("Delete this review and its actions?")) return;
  busy(e.target, "Deleting…", async () => { await api(`/incidents/${current.id}`, "DELETE"); dirty = false; location.hash = "incidents"; });
};

const VIEWS = { incidents: showIncidents, actions: showActions, new: () => {} };
async function route() {
  if (dirty && current && !confirm("Your unsaved changes will be lost. Continue?")) return history.replaceState(null, "", `#${current.id}`);
  const hash = location.hash.slice(1) || "incidents", view = Object.hasOwn(VIEWS, hash) ? hash : "incident";
  clearTimeout(timer); current = null; dirty = false;
  document.querySelectorAll("main").forEach((m) => { m.hidden = true; });
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${hash}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try {
    await (VIEWS[view] ? VIEWS[view]() : openIncident(encodeURIComponent(hash)));
    $(`${view}-view`).hidden = false;
    say("");
  } catch (e) { say(e.message, true); }
}
$("show").onchange = () => showActions().catch((e) => say(e.message, true));
addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });
addEventListener("hashchange", route);
resetNewForm();
showUser().then(route, (e) => say(e.message, true));

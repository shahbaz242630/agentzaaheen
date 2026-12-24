// Words and small sums. No DOM in here, so Node can test it.

export const PROBLEM = {
  "login.wrong": "That name or password is not right. Check both and try again.",
  "login.wait": "Too many wrong tries. Wait 10 minutes, then try again.",
  "login.needed": "You are signed out. Sign in again to carry on.",
  "login.full": "Every demo place is in use. Try again a little later.",
  "run.busy": "The agent is already working. Watch its steps, then try again when it stops.",
  "limit.desk":
    "This demo has used up its share of AI work. Everything already done still works: you can read, edit, approve and turn down. Starting again does not reset this limit.",
  "limit.day":
    "The demo has reached its spending limit for today. Everything already done still works. The agent can run again tomorrow.",
  "limit.total":
    "The demo has reached its spending limit for this month. Everything already done still works. The agent can run again next month.",
  "limit.unavailable":
    "Spending could not be checked, so the AI was not asked. Try again soon.",
  "proposal.changed": "This reply changed after you opened it, so nothing was sent. Read it again, then approve.",
  "proposal.used": "This reply was already sent or turned down. Nothing was sent twice.",
  "proposal.not_possible": "Things changed since this was written, so nothing was sent and nothing was changed. You can turn it down, or have it written again.",
  "proposal.unknown": "This reply is no longer here, so nothing was sent.",
  "email.not_preparable": "No reply is prepared for this one: the email itself may be a trap.",
  "proposal.fixed": "A website fix cannot be edited. Approve it or turn it down.",
  "file.too_large": "That file is over 100 KB.",
  "file.type": "Only .txt, .md and .csv files.",
  "file.not_text": "That file is not plain text. Save it as UTF-8 and try again.",
  "file.not_csv": "That .csv file has no columns the program can read.",
  "file.empty": "That file is empty.",
  "file.name": "That file name cannot be used.",
  "file.too_many": "Five files is the most. Remove one first.",
  "file.unknown": "That file is not here any more.",
  "setup.no_files": "Upload a file first, or use the sample business.",
  "setup.not_scouted": "Let the agent look at your business first.",
  "setup.no_team": "Approve your team first.",
  "setup.unfinished": "Finish the set-up, or skip to the workspace.",
  "area.off": "This area is off in your team.",
  "connection.off": "This connection is off. Switch it on first.",
  "connection.unknown": "This connection is not here any more.",
  "connection.not_here": "This one cannot be connected in the demo.",
  "connection.own_file": "Your own price list is in use. Remove the file to switch this off.",
  "chat.busy": "One question at a time. The answer is on its way.",
  "chat.too_long": "That is over 1,000 characters. Shorten it a little.",
  "chat.model": "That AI is not connected in this demo.",
  "email.unknown": "This email is no longer here.",
  "email.busy": "The agent is working on this email. Wait until it stops, then try again.",
  "email.too_long": "That text is too long. Shorten it and try again.",
  "lesson.unknown": "This lesson is no longer here.",
  "desk.unavailable": "Your demo cannot be opened right now. Nothing was sent. Wait a moment and try again.",
  "secret.missing": "The demo is not fully set up on our side, so this cannot work yet. Nothing was sent.",
  "server.error": "Something went wrong on our side. Wait a moment and try again.",
  "net.lost": "The connection dropped before this finished. Check the page once it is back, then try again if needed.",
};

const BY_STATUS = {
  403: "The server refused this request. Reload the page and try again.",
  404: "That item is no longer here. The page has been refreshed.",
  409: "Something changed first. Look again, then try once more.",
  413: "That text is too long. Shorten it and try again.",
  422: "That text was not accepted. Shorten it or change it, then try again.",
  429: "Too many requests in a short time. Wait a minute and try again.",
};

export function explain(problem) {
  if (PROBLEM[problem?.code]) return PROBLEM[problem.code];
  if (BY_STATUS[problem?.status]) return BY_STATUS[problem.status];
  if (problem?.code?.startsWith?.("request.")) return "The server did not accept this request. Reload the page and try again.";
  return "Something went wrong and this could not be done. Wait a moment and try again.";
}

// The engine's short codes (L0 to L4) in people's words. The code stays in the tooltip.
export const unCode = (text) => plain(text).replace(/\bL([0-4])\b/g, (code) => LEVEL[code]);
export function stepDetail(step) {
  const text = unCode(fact(step.detail));
  return step.kind === "sort" && /^[a-z_]+$/.test(text) ? `Kind: ${text.replaceAll("_", " ")}` : text;
}

export const isLimit = (code) => typeof code === "string" && code.startsWith("limit.");

// Where the AI runs. Anything but the two known answers says nothing: the page never guesses.
export function modelWords(model) {
  if (model?.where === "cloud")
    return "This demo runs on Claude, in the cloud, with made-up data. A business can run the same agent on its own server with a private AI model.";
  if (model?.where === "own_server") return "Running on our own server. Nothing is sent to an AI company.";
  return null;
}
export const typingNotice = (model) =>
  model?.where === "cloud"
    ? "Do not type real personal details; this text is processed by Anthropic's Claude."
    : "Do not type real personal details.";

export const LEVEL = { L0: "No reply", L1: "Routine", L2: "Normal", L3: "High", L4: "Severe" };

// state -> words, tone, icon. The tone is never the only sign.
export const STATE = {
  new: ["Not read yet", "plain", "dot"],
  working: ["Working on it", "brand", "sort"],
  no_reply: ["No reply needed", "plain", "minus"],
  needs_approval: ["Needs your yes", "brand", "wait"],
  needs_owner: ["Held for you", "alert", "stop"],
  done: ["Sent", "ok", "approve"],
  turned_down: ["Turned down", "plain", "minus"],
  failed: ["Not finished", "warn", "warn"],
};
export const stateOf = (email) => STATE[email.state] ?? [String(email.state ?? "Unknown"), "plain", "dot"];

export const BY = { agent: "Agent", code: "Fixed rule", you: "You" };

export function person(from) {
  if (from && typeof from === "object") {
    const address = from.address ?? from.email ?? "";
    return { name: from.name || address || "Unknown sender", address };
  }
  const text = String(from ?? "").trim();
  const match = /^(.*?)\s*<([^<>]*)>$/.exec(text);
  if (match) return { name: match[1].replace(/^"|"$/g, "") || match[2], address: match[2] };
  return { name: text || "Unknown sender", address: "" };
}

// A field the contract leaves open (a fact, `returns`, `shop`): show words, never "[object Object]".
export function plain(value) {
  if (value === null || value === undefined || value === false) return "";
  if (Array.isArray(value)) return value.map(plain).filter(Boolean).join(", ");
  if (typeof value === "object") return Object.values(value).map(plain).filter(Boolean).join(": ");
  return value === true ? "Yes" : String(value);
}

// "[policy:returns] Unused items..." is how the agent is shown a fact; people get "Policy on returns: ...".
export function fact(value) {
  const text = plain(value);
  const match = /^\[(\w+):([^\]]+)\]\s*(.*)$/s.exec(text);
  if (!match) return text;
  const [, kind, name, rest] = match;
  return `${kind === "policy" ? `Policy on ${name}` : `${kind[0].toUpperCase()}${kind.slice(1)} ${name}`}: ${rest}`;
}

// Beside a reply the customer's email is shortened, so the decision is on the screen without scrolling.
export const isLong = (body) => body.split("\n").reduce((lines, line) => lines + 1 + Math.floor(line.length / 80), 0) > 4;

export const shopName = (shop) => (shop && typeof shop === "object" ? plain(shop.name) : plain(shop)) || "Demo shop";

export function money(usd) {
  if (typeof usd !== "number" || !Number.isFinite(usd)) return "-";
  if (usd === 0) return "$0";
  if (usd < 0.001) return "<$0.001";
  return `$${usd.toFixed(usd < 0.1 ? 3 : 2)}`;
}

export function seconds(value) {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "-";
  if (value < 0.1) return "<0.1 s"; // settled by a fixed rule, no AI asked
  return value < 60 ? `${value.toFixed(1)} s` : `${Math.floor(value / 60)} min ${Math.round(value % 60)} s`;
}

export function when(iso, now = new Date()) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return "";
  const time = date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(date)) / 86_400_000);
  if (days === 0) return time;
  if (days === 1) return `Yesterday ${time}`;
  return `${date.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} ${time}`;
}

export function dayWords(value) {
  const match = /^(\d{4})-(\d\d)-(\d\d)$/.exec(String(value ?? ""));
  if (!match) return plain(value);
  return new Date(+match[1], +match[2] - 1, +match[3]).toLocaleDateString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

export const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export const isSevere = (email) => email.state === "needs_owner" && email.level === "L4";
export const finished = (email) => email.state !== "new" && email.state !== "working";
export const canTeach = (email) =>
  !email.not_important && ["no_reply", "turned_down"].includes(email.state) && !["L3", "L4"].includes(email.level);

// The sender the owner is most likely to teach about: the one with the most unneeded emails.
export function teachTarget(desk) {
  const groups = new Map();
  for (const email of desk.emails) {
    if (email.state !== "no_reply" && !email.not_important) continue;
    const key = person(email.from).address || person(email.from).name;
    const group = groups.get(key) ?? { sender: person(email.from).name, marked: 0, next: null, size: 0 };
    group.size += 1;
    if (email.not_important) group.marked += 1;
    else if (canTeach(email)) group.next ??= email.id;
    groups.set(key, group);
  }
  const best = [...groups.values()].sort((a, b) => b.marked - a.marked || b.size - a.size)[0];
  return best && best.size >= 2 ? best : null;
}

// The night's jobs, as the home page lists them. Only jobs the server knows are here.
export const JOB_STATE = {
  new: ["Ready to start", "plain", "dot"],
  working: ["Working on it", "brand", "sort"],
  needs_approval: ["Needs your yes", "brand", "wait"],
  needs_owner: ["Needs you", "warn", "person"],
  done: ["Done", "ok", "approve"],
  failed: ["Not finished", "warn", "warn"],
  off: ["Switched off", "plain", "minus"],
};

export function jobs(desk) {
  const t = tally(desk);
  const { website, content, report } = desk;
  const off = (area) => desk.setup?.team?.some((one) => one.area === area && one.on === false);
  const lastText = (job) => unCode(job.steps.at(-1)?.text ?? "");
  const sum = (key) => desk.emails.reduce((total, email) => total + (email[key] ?? 0), 0);
  const list = [
    {
      id: "customers",
      tab: "inbox",
      icon: "read",
      name: "Customers",
      what: "Reads the inbox, looks things up and writes replies",
      state: t.working ? "working" : t.approval ? "needs_approval" : t.owner ? "needs_owner" : t.fresh ? "new" : t.failed ? "failed" : "done",
      did: t.working
        ? `${person(t.working.from).name}: ${lastText(t.working) || "Opening the email"}`
        : t.handled
          ? [t.done && `${t.done} sent`, t.none && `${t.none} needed no reply`, t.owner && `${t.owner} held for you`, t.fresh && `${t.fresh} not read yet`].filter(Boolean).join(", ")
          : `${count(t.total, "email")} waiting`,
      waiting: t.approval && [t.approval, "reply", "replies"],
      seconds: t.handled ? sum("seconds") : null,
      cost: t.handled ? sum("cost_usd") : null,
    },
  ];
  if (website) {
    const waiting = website.findings.filter((one) => one.state === "waiting").length;
    const looked = website.pages.filter((page) => page.status !== null && page.status !== undefined).length;
    list.push({
      id: "website",
      tab: "website",
      icon: "globe",
      name: "Website and maintenance",
      what: "Reads every page, tries the links and compares prices",
      state: website.state,
      did: website.state === "working" ? lastText(website) : looked ? `${count(looked, "page")} read, ${website.findings.length ? count(website.findings.length, "problem") : "no problem"} found` : `${count(website.pages.length, "page")} to read`,
      waiting: waiting && [waiting, "fix", "fixes"],
      ...measured(website),
    });
  }
  if (content)
    list.push({
      id: "marketing",
      tab: "content",
      icon: "draft",
      name: "Marketing",
      what: "Writes a post from the business's own facts",
      state: content.state,
      did: content.state === "working" ? lastText(content) : content.proposal ? `Wrote "${plain(content.proposal.subject)}"` : content.posts.length ? `${count(content.posts.length, "post")} published` : content.steps.length ? lastText(content) : "One post to write",
      waiting: content.proposal && [1, "post", "posts"],
      ...measured(content),
    });
  if (report !== undefined)
    list.push({
      id: "analytics",
      tab: "report",
      icon: "chart",
      name: "Analytics",
      what: "Puts the night together in a morning report",
      state: desk.running_job === "report" ? "working" : report ? "done" : "new",
      did: report ? `Report written ${when(report.at)}` : "Written last, when the other jobs are finished",
      waiting: 0,
      seconds: null,
      cost: null,
    });
  const cut = (id) => desk.setup?.connections?.some((one) => one.id === { customers: "mailbox", website: "website" }[id] && one.on === false);
  const why = (id) => (off(id) ? "Not part of your team" : cut(id) ? "Its connection is off. Switch it on under Set-up." : null);
  // What already waits for a yes stays visible, also after an area is switched off.
  return list.map((job) => (why(job.id) && !job.waiting && job.state !== "working" ? { ...job, state: "off", did: why(job.id) } : job));
}
const measured = (job) => (job.last_run_at ? { seconds: job.seconds, cost: job.cost_usd } : { seconds: null, cost: null });

// Every proposal waiting for a yes, wherever it is.
export function proposals(desk) {
  return [
    ...desk.emails.filter((email) => email.state === "needs_approval" && email.proposal).map((email) => email.proposal),
    ...(desk.website?.findings ?? []).filter((one) => one.state === "waiting" && one.proposal).map((one) => one.proposal),
    ...(desk.content?.proposal ? [desk.content.proposal] : []),
  ];
}

// "Try this first". Every tick comes from the desk itself; only "you opened it" comes from this page.
export function tour(desk, seen) {
  const has = (test) => desk.emails.some(test);
  const teach = teachTarget(desk);
  const suggested = desk.lessons.some((lesson) => lesson.state === "proposed");
  const fixes = desk.website?.findings ?? [];
  const steps = [
    { id: "run", text: "Start tonight's work", done: !desk.running && has(finished), ready: has((e) => e.state === "new") },
    { id: "approve", text: "Approve a reply", done: desk.outbox.length > 0, ready: has((e) => e.state === "needs_approval") },
    { id: "held", text: "See what it held back", done: Boolean(seen.held), ready: has((e) => e.state === "needs_owner") },
    desk.website && { id: "website", text: "Approve a website fix", done: fixes.some((one) => one.state === "fixed"), ready: fixes.some((one) => one.state === "waiting") },
    desk.report !== undefined && { id: "report", text: "Read the morning report", done: Boolean(desk.report && seen.report), ready: Boolean(desk.report) },
    desk.files && { id: "files", text: "Give it a price list", done: desk.files.some((file) => file.prices > 0), ready: true },
    {
      id: "teach",
      text: "Teach it a lesson",
      note: suggested ? "Ready to accept" : teach?.marked ? `${Math.min(teach.marked, 3)} of 3 marked` : "",
      done: desk.lessons.some((lesson) => lesson.state === "active"),
      ready: suggested || Boolean(teach?.next),
    },
    { id: "write", text: "Write in as a customer", done: has((e) => e.source === "you"), ready: true },
  ];
  return steps.filter(Boolean);
}
export const nextStep = (desk, seen) => tour(desk, seen).find((step) => !step.done && step.ready);

export const kilobytes = (size) => (size < 1024 ? `${size} bytes` : `${(size / 1024).toFixed(1)} KB`);

export function tally(desk) {
  const n = (state) => desk.emails.filter((email) => email.state === state).length;
  return {
    total: desk.emails.length,
    fresh: n("new"),
    working: desk.emails.find((email) => email.state === "working") ?? null,
    approval: n("needs_approval"),
    owner: n("needs_owner"),
    none: n("no_reply"),
    done: n("done"),
    failed: n("failed"),
    down: n("turned_down"),
    handled: desk.emails.filter(finished).length,
  };
}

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

// "Try this first". Every tick comes from the desk itself; only "you opened it" comes from this page.
export function tour(desk, seen) {
  const has = (test) => desk.emails.some(test);
  const teach = teachTarget(desk);
  const proposed = desk.lessons.some((lesson) => lesson.state === "proposed");
  const sent = desk.outbox.length > 0;
  return [
    { id: "run", text: "Run the agent", done: !desk.running && has(finished), ready: has((e) => e.state === "new") },
    { id: "approve", text: "Approve a reply", done: sent, ready: has((e) => e.state === "needs_approval") },
    { id: "inbox", text: "See it reach the customer", done: sent && Boolean(seen.inbox), ready: sent },
    { id: "held", text: "See what it held back", done: Boolean(seen.held), ready: has((e) => e.state === "needs_owner") },
    {
      id: "teach",
      text: "Teach it a lesson",
      note: proposed ? "Ready to accept" : teach?.marked ? `${Math.min(teach.marked, 3)} of 3 marked` : "",
      done: desk.lessons.some((lesson) => lesson.state === "active"),
      ready: proposed || Boolean(teach?.next),
    },
    { id: "write", text: "Write in as a customer", done: has((e) => e.source === "you"), ready: true },
  ];
}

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

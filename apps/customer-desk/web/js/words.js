// Words and small sums. No DOM in here, so Node can test it.

export const PROBLEM = {
  "login.wrong": "That name or password is not right. Check both and try again.",
  "login.wait": "Too many wrong tries. Wait 10 minutes, then try again.",
  "login.many": "This network opened as many demos today as it may. Use the one you have, or come back tomorrow.",
  "login.needed": "You are signed out. Sign in again to carry on.",
  "login.full": "Every demo place is in use. Try again a little later.",
  "run.busy": "The agent is already working. Watch its steps, then try again when it stops.",
  "limit.desk":
    "This demo has used up its share of AI work. Everything already done still works: you can read, edit, approve and turn down. Starting again does not reset this limit.",
  "limit.visitor":
    "This network has used its share of AI work for today. Everything already done still works: you can read, change, approve and turn down, and I can still check the website and write the report. Tomorrow I can think again.",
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
  "file.too_many_lines": "That file has more than 2,000 lines. Send a shorter one.",
  "file.too_many": "Five files is the most. Remove one first.",
  "file.too_often": "That is as many files as one network may send in an hour. Try again later.",
  "file.busy": "Other files are being read right now. Try again in a moment.",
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
  "repository.address": "That is not the address of a GitHub repository. Type it as owner/name.",
  "repository.unknown": "There is no public repository with that name.",
  "repository.too_large": "That repository is too large for this demo. Try a smaller one, or use the sample business.",
  "repository.unavailable": "GitHub did not answer. Try again in a moment, or use the sample business.",
  "request.invalid": "That was not accepted. Check what you typed, shorten it if it is long, and try again.",
  "request.too_large": "That is too long. Shorten it and try again.",
  "request.busy": "The server is busy right now. Wait a moment and try again.",
  "request.slow": "That took too long to arrive. Check your connection and try again.",
  "request.too_many": "That was asked too often. Wait a while and try again.",
  "chat.busy": "One question at a time. The answer is on its way.",
  "chat.too_long": "That is over 1,000 characters. Shorten it a little.",
  "chat.model": "That AI is not connected in this demo.",
  "email.not_waiting": "This one is not waiting for you.",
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

export const STATE = {
  new: "New",
  working: "Being read",
  no_reply: "No answer needed",
  needs_approval: "Reply ready",
  needs_owner: "Left to you",
  done: "Sent",
  turned_down: "Turned down",
  failed: "Not finished",
  handled: "Handled by you",
};
export const stateOf = (email) => STATE[email.state] ?? plain(email.state);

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

// The first words that say something: without the greeting and the line breaks of an email.
export function gist(body) {
  const parts = body.split(/\n\s*\n/).map((one) => one.replace(/\s+/g, " ").trim()).filter(Boolean);
  if (parts.length > 1 && parts[0].length < 30) parts.shift();
  const text = parts.join(" ");
  if (text.length <= 130) return text;
  const cut = text.slice(0, 130);
  const end = cut.lastIndexOf(" ");
  return `${(end > 60 ? cut.slice(0, end) : cut).replace(/[\s,.;:،]+$/, "")}…`;
}

// The greeting fits the clock of whoever looks.
export function greeting(now = new Date()) {
  const hour = now.getHours();
  return hour >= 5 && hour < 12 ? "Good morning" : hour >= 12 && hour < 18 ? "Good afternoon" : "Good evening";
}

// Why an email was left to the owner. A bare rule name ("Rule: words about money.") tells them nothing.
export const reasonsOf = (email) => email.why.map(unCode).filter((why) => why && !/^rule:/i.test(why));

const NUMBERS = ["nothing", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"];
export const spelled = (n) => NUMBERS[n] ?? String(n);
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// The one sentence that counts what waits. It always adds up to the number in the menu.
export function howMany(items) {
  const yes = items.filter((item) => item.yes).length;
  const left = items.length - yes;
  if (!yes) return left ? `Nothing needs your yes, and ${spelled(left)} I left to you.` : "Nothing waits for you.";
  return `${capital(spelled(yes))} ${yes === 1 ? "thing waits" : "things wait"} for your yes${left ? `, and ${spelled(left)} I left to you` : ""}.`;
}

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

// The night's jobs, in the order they run. Only jobs the server knows are here.
export function jobs(desk) {
  const t = tally(desk);
  const { website, content, report } = desk;
  const inbox = desk.setup?.connections?.find((one) => one.id === "mailbox")?.on !== false;
  const site = desk.setup?.connections?.find((one) => one.id === "website")?.on !== false;
  const lastText = (job) => unCode(job.steps.at(-1)?.text ?? "") || "Starting";
  const list = [
    {
      id: "customers",
      page: "emails",
      name: "Customers",
      connected: inbox,
      working: Boolean(t.working),
      did: t.working
        ? `${person(t.working.from).name}: ${lastText(t.working)}`
        : t.handled
          ? [`${count(t.handled, "email")} read`, t.none && `${t.none} needed no answer`, t.done && `${t.done} sent`, t.own && `${t.own} handled by you`, t.fresh && `${t.fresh} new`].filter(Boolean).join(", ")
          : `${count(t.total, "email")} waiting`,
      waiting: t.approval ? count(t.approval, "reply", "replies") : "",
    },
  ];
  if (website) {
    const waiting = website.findings.filter((one) => one.state === "waiting").length;
    const looked = website.pages.filter((page) => typeof page.status === "number").length;
    list.push({
      id: "website",
      page: "website",
      name: "Website",
      connected: site,
      working: website.state === "working",
      did: website.state === "working" ? lastText(website) : looked ? `${count(looked, "page")} read, ${website.findings.length ? count(website.findings.length, "problem") : "no problem"} found` : `${count(website.pages.length, "page")} to read`,
      waiting: waiting ? count(waiting, "fix", "fixes") : "",
    });
  }
  if (content)
    list.push({
      id: "marketing",
      page: "posts",
      name: "Marketing",
      connected: true,
      working: content.state === "working",
      did: content.state === "working" ? lastText(content) : content.proposal ? `"${plain(content.proposal.subject)}"` : content.posts.length ? `${count(content.posts.length, "post")} published` : "One post to write",
      waiting: content.proposal ? "1 post" : "",
    });
  if (report !== undefined)
    list.push({ id: "analytics", page: "report", name: "Morning report", connected: true, working: desk.running_job === "report", did: report ? "Written and ready to read" : "Written last, when the rest is finished", waiting: report ? "Read" : "" });
  const inTeam = (job) => desk.setup?.team?.find((one) => one.area === job.id)?.on !== false;
  // What already waits stays visible, also after an area is switched off.
  return list.map((job) => (job.waiting || job.working || (inTeam(job) && job.connected) ? job : { ...job, off: true, did: inTeam(job) ? "Its connection is off" : "Not in your team tonight" }));
}

// Everything that waits for the owner, in the order to take it: what needs a yes, then what was left to them.
export function waitingItems(desk) {
  const mail = (state) => desk.emails.filter((email) => email.state === state);
  const letter = (email, kind) => ({ type: "email", id: email.id, title: plain(email.subject) || "(no subject)", who: person(email.from).name, kind });
  return [
    ...mail("needs_approval").map((email) => ({ ...letter(email, "Reply"), yes: true })),
    ...(desk.website?.findings ?? []).filter((one) => one.state === "waiting").map((one) => ({ type: "finding", id: one.id, title: unCode(one.text), who: "Website", kind: "Website fix", yes: true })),
    ...(desk.content?.proposal ? [{ type: "post", id: desk.content.proposal.id, title: plain(desk.content.proposal.subject), who: "Marketing", kind: "Post", yes: true }] : []),
    ...desk.lessons.filter((one) => one.state === "proposed").map((one) => ({ type: "lesson", id: one.id, title: unCode(one.text), who: "Something to learn", kind: "Lesson", yes: true })),
    ...mail("needs_owner").map((email) => letter(email, "Left to you")),
    ...mail("failed").map((email) => letter(email, "Not finished")),
    ...(desk.website?.findings ?? []).filter((one) => one.state === "owner").map((one) => ({ type: "finding", id: one.id, title: unCode(one.text), who: "Website", kind: "Left to you" })),
  ];
}

// Every proposal waiting for a yes, wherever it is.
export function proposals(desk) {
  return [
    ...desk.emails.filter((email) => email.state === "needs_approval" && email.proposal).map((email) => email.proposal),
    ...(desk.website?.findings ?? []).filter((one) => one.state === "waiting" && one.proposal).map((one) => one.proposal),
    ...(desk.content?.proposal ? [desk.content.proposal] : []),
  ];
}

// For a business the demo has no working area for: what holds me back, then what I can do now.
export function notYet(suggested) {
  const why = suggested.length === 0
    ? "The parts that work in this demo are for customers, a website, posts and reports, so I cannot start on this yet."
    : suggested.every((one) => one.label === "being_built")
      ? "We are building these parts now, so I cannot start on them yet."
      : "These parts are in progress or coming next, so I cannot start on them yet.";
  return `${why} What already works, I can show you with our sample business, Desert Rose Trading.`;
}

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
    own: n("handled"),
    handled: desk.emails.filter(finished).length,
  };
}

// Whether a demo's time is up: `session` as it was read at `readAt`. A minute early counts, because the
// browser and the server end it on their own clocks. Not known means no.
export const isOver = (session, readAt, now) => typeof session?.seconds_left === "number" && now - readAt >= (session.seconds_left - 60) * 1000;

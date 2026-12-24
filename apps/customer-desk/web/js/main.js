// The page's state, what each button does, and the refresh loop.
import { Problem, call, follow, part, post, upload } from "./api.js";
import { morph } from "./dom.js";
import { inJourney, screenOf } from "./journey.js";
import { EXAMPLES, TYPED_MAX, askFor } from "./talk.js";
import { bootView, deskView, signInView } from "./views.js";
import { explain, isLimit, isOver, person, proposals, stateOf, waitingItems } from "./words.js";

const app = document.getElementById("app");
const say = document.getElementById("say");

const fresh = () => ({
  desk: null,
  readAt: 0, // when the desk was last read, by this device's clock
  page: "today",
  menu: false, // phones fold the pages into a menu
  opened: [], // what the owner opened in the conversation, in order: {key, type, id, words, title, after}
  settled: {}, // proposal id -> "yes" or "no", as answered on this page
  open: {}, // what is unfolded
  preview: null,
  previewFrom: null, // the step of the way in a preview was opened from
  previewItem: 0,
  ask: { topic: "", repository: "" },
  keptFile: null, // the chosen file, when the server was too busy to read it
  fileText: {}, // file id -> its text, while it is open
  way: null, // how far the visitor is inside a stage of the way in
  chat: { text: "", model: null },
  team: {}, // area -> on or off, before the team is approved
  compose: { from_name: "", subject: "", body: "" },
  edits: {}, // proposal id -> the text being typed
  turning: {}, // proposal id -> the reason being typed
  confirmReset: false,
  busy: {},
  problems: {}, // where -> words
  problemCodes: {},
});

const s = {
  phase: "boot",
  bootProblem: null,
  ended: null,
  fakeModel: false,
  platform: null, // the whole platform and its labels; the same for everyone
  theme: document.documentElement.dataset.theme,
  lost: false,
  login: { username: "", password: "" },
  ...fresh(),
};

// ---------------------------------------------------------------- drawing

let focusNext = null;
const focusOn = (selector) => {
  focusNext = selector;
};

function render() {
  const view = s.phase === "desk" ? deskView(s) : s.phase === "signin" ? signInView(s) : bootView(s);
  const shell = document.createElement("div");
  shell.id = "app";
  shell.append(view);
  const focused = document.activeElement;
  morph(app, shell);
  noteCards();
  // An email that moved up the list keeps the keyboard's place.
  if (focused && focused !== document.activeElement && focused.isConnected) focused.focus({ preventScroll: true });
  if (focusNext) {
    const target = document.querySelector(focusNext);
    focusNext = null;
    target?.focus({ preventScroll: Boolean(bringNext) });
  }
  if (bringNext) {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const block = bringNext === NEXT ? "nearest" : "start";
    document.querySelector(bringNext)?.scrollIntoView({ block, behavior: calm ? "auto" : "smooth" });
    bringNext = null;
  }
}

const device = window.matchMedia("(prefers-color-scheme: dark)");
function wear(theme) {
  s.theme = theme;
  document.documentElement.dataset.theme = theme;
}
device.addEventListener("change", () => {
  let chosen = s.themeChosen;
  try {
    chosen ||= localStorage.getItem("desk-theme");
  } catch {
    // Storage blocked: only a choice made on this page counts.
  }
  if (chosen) return;
  wear(device.matches ? "dark" : "light");
  render();
});

// The text on a card may change just before a click (another tab, "Write it again"). So the page notes
// when each card last changed under the reader; a yes in the second after that is not taken.
const SETTLE_MS = 1000;
const cards = new Map(); // the card's turn -> the digest last drawn there, and when it replaced another
function noteCards() {
  for (const button of document.querySelectorAll("button[data-digest]")) {
    const turn = button.closest(".turn")?.id;
    const { digest } = button.dataset;
    const before = cards.get(turn);
    if (before?.digest !== digest) cards.set(turn, { digest, changed: before ? performance.now() : -Infinity });
  }
}
const justChanged = (button) => performance.now() - (cards.get(button.closest(".turn")?.id)?.changed ?? -Infinity) < SETTLE_MS;

// Scrolls to something once it is on the page, clear of the box at the bottom.
const NEXT = ".turn.last > :last-child"; // what comes after a thing is settled
let bringNext = null;
const bring = (selector) => {
  bringNext = selector;
};

function announce(words) {
  if (words && say.textContent !== words) say.textContent = words;
}

// ---------------------------------------------------------------- reading the desk

let stopFollowing = null;
let current = null;
let queued = null;
let retry = null;

const list = (value) => (Array.isArray(value) ? value : []);
function tidy(desk) {
  return {
    ...desk,
    emails: list(desk.emails).map((email) => ({ ...email, steps: list(email.steps), why: list(email.why) })),
    orders: list(desk.orders),
    policy: list(desk.policy),
    lessons: list(desk.lessons),
    outbox: list(desk.outbox),
    history: list(desk.history),
    usage: desk.usage ?? {},
    running: Boolean(desk.running),
    ...(desk.files && { files: list(desk.files) }),
    ...(desk.website && { website: { ...desk.website, steps: list(desk.website.steps), pages: list(desk.website.pages), findings: list(desk.website.findings) } }),
    ...(desk.content && { content: { ...desk.content, steps: list(desk.content.steps), posts: list(desk.content.posts) } }),
    ...(desk.setup && { setup: { ...desk.setup, scout: { state: "new", ...desk.setup.scout, steps: list(desk.setup.scout?.steps) }, team: list(desk.setup.team), connections: list(desk.setup.connections) } }),
    ...(desk.chat && { chat: { ...desk.chat, messages: list(desk.chat.messages) } }),
  };
}

// One reading at a time. Asked while one is under way, it promises the next one, so whoever waits
// for it always sees a desk read after they asked.
function refresh() {
  if (!current) {
    current = readDesk().finally(() => {
      current = null;
    });
    return current;
  }
  queued ??= current.then(() => {
    queued = null;
    return refresh();
  });
  return queued;
}

async function readDesk() {
  clearTimeout(retry);
  try {
    const desk = tidy(await call("desk"));
    if (s.phase === "signin") return;
    s.lost = false;
    s.bootProblem = null;
    s.phase = "desk";
    took(s.desk, desk);
    if (!s.platform) readPlatform();
    stopFollowing ??= follow(refresh, () => Boolean(s.desk?.running || s.desk?.chat?.busy));
  } catch (problem) {
    if (s.phase === "signin") return;
    if (problem.status === 401) closed();
    else if (s.phase === "boot") s.bootProblem = explain(problem);
    else {
      // A busy or broken server is a lost connection to the person looking at the page.
      s.lost = true;
      retry = setTimeout(refresh, problem.status === 429 ? 10_000 : 3_000);
    }
  } finally {
    render();
  }
}

// Which parts work, are being built or come next: one table on the server. Without it the page's own words stand.
let asked = false;
async function readPlatform() {
  if (asked) return;
  asked = true;
  try {
    const platform = await call("platform");
    s.platform = { areas: list(platform.areas), connections: list(platform.connections), repository: platform.repository === true };
    render();
  } catch {
    asked = s.phase !== "signin";
  }
}

// Moves from one reading of the desk to the next: what to select, and what to say aloud.
function took(before, desk) {
  if (before && before.session?.ends_at !== desk.session?.ends_at) {
    // Somebody signed in again in another tab: this is another demo, and nothing of the old one stays.
    Object.assign(s, fresh());
    before = null;
  }
  s.desk = desk;
  s.readAt = Date.now();
  const last = desk.chat?.messages.at(-1);
  const old = before?.chat?.messages.at(-1);
  // A new question or answer is brought into view; anything else leaves the page where it is.
  if (last && before && s.page === "today" && (last.id !== old?.id || last.state !== old?.state)) bring(`[data-key="${CSS.escape(`chat-${last.id}`)}"]`);
  if (before?.running && !desk.running) announce(`I have stopped. ${proposals(desk).length} waiting for your yes.`);
  else if (before)
    for (const email of desk.emails) {
      const was = before.emails.find((one) => one.id === email.id);
      if (was?.state === "working" && email.state !== "working") announce(`${person(email.from).name}: ${stateOf(email)}`);
    }
  // Text typed for a reply that is no longer waiting has nowhere to go.
  const waiting = new Set(proposals(desk).map((proposal) => proposal.id));
  for (const id of Object.keys(s.edits)) if (!waiting.has(id)) delete s.edits[id];
  for (const id of Object.keys(s.turning)) if (!waiting.has(id)) delete s.turning[id];
}

// `keep`: the demo ran out while somebody was writing, so what they wrote is still there when they are
// back. Whoever signs out leaves nothing behind for the next person at this computer.
function end(words, { keep = false } = {}) {
  stopFollowing?.();
  stopFollowing = null;
  clearTimeout(retry);
  const { compose } = s;
  Object.assign(s, fresh(), { phase: "signin", ended: words, lost: false, ...(keep ? { compose } : { login: { username: "", password: "" } }) });
  announce(words);
  focusOn("#user");
}

// The server no longer knows this page's session. Only when the demo's time was really over does typed
// text stay for its owner; otherwise somebody signed out elsewhere, or the server closed it.
function closed() {
  if (isOver(s.desk?.session, s.readAt, Date.now())) end("Your demo has closed. It stays open for 24 hours. Sign in for a fresh one.", { keep: true });
  else end("Your demo has closed, or you signed out in another tab. Sign in for a fresh one.");
}

// Signing out in one tab empties all of them at once. The message says only that; nothing is stored.
const tabs = "BroadcastChannel" in window ? new BroadcastChannel("desk") : null;
tabs?.addEventListener("message", (event) => {
  if (event.data !== "signed-out" || s.phase === "boot") return;
  end("You are signed out.");
  render();
});

async function boot() {
  s.phase = "boot";
  s.bootProblem = null;
  render();
  try {
    const session = await call("session");
    s.fakeModel = session.fake_model === true;
    if (session.signed_in) return refresh();
    s.phase = "signin";
    focusOn("#user");
  } catch (problem) {
    if (problem.status === 401) s.phase = "signin";
    else s.bootProblem = explain(problem);
  }
  render();
}

// ---------------------------------------------------------------- doing things

// Runs one change: greys its button, shows its own error next to it, then reads the desk again.
async function change(where, work, busyKey = where) {
  if (s.busy[busyKey]) return false;
  s.busy[busyKey] = true;
  delete s.problems[where];
  delete s.problemCodes[where];
  render();
  let ok = false;
  try {
    await work();
    ok = true;
  } catch (problem) {
    if (!(problem instanceof Problem)) throw problem;
    if (problem.status === 401 && s.phase === "desk") closed();
    else {
      s.problems[where] = explain(problem);
      s.problemCodes[where] = problem.code;
    }
  } finally {
    delete s.busy[busyKey];
  }
  if (s.phase === "desk") await refresh();
  render();
  return ok;
}

const on = (act, id) => `[data-act="${act}"][data-id="${CSS.escape(id)}"]`;
const proposalOf = (id) => proposals(s.desk).find((proposal) => proposal.id === id);
const emailOf = (id) => s.desk.emails.find((email) => email.id === id);

// Everything opens in the conversation: as a card, under the words that asked for it.
let turns = 0;
function openItem(type, id, words) {
  const known = waitingItems(s.desk).find((one) => one.type === type && one.id === id);
  const email = type === "email" && emailOf(id);
  const item = known ?? { type, id, title: email ? email.subject : "", who: email ? person(email.from).name : "", kind: "" };
  turns += 1;
  // The same thing opened again moves to the end; it is never on the page twice.
  s.opened = s.opened.filter((one) => one.type !== type || one.id !== id);
  s.opened.push({ key: turns, type, id, title: item.title, words: words ?? askFor(item), after: s.desk.chat?.messages.at(-1)?.id ?? null });
  goPage("today", { top: false });
  bring(`#turn-${turns}`);
  focusOn(type === "write" ? "#from" : `#turn-${turns} [tabindex="-1"]`);
}

// What to run: {} is the whole night, or one job, or one email. A server without the other jobs knows
// no "job" at all; there the plain run is the inbox.
function run(what) {
  const body = what.job && !s.desk.website ? {} : what;
  return change("run", () => post("run", body));
}

function goPage(page, { top = true } = {}) {
  s.page = page;
  s.menu = false;
  s.confirmReset = false;
  if (top) window.scrollTo(0, 0);
}

// One step of the way in. When the screen changes, reading starts at its title.
async function setUp(work) {
  const before = s.desk.setup.stage;
  if (!(await change("setup", work)) || !s.desk?.setup) return;
  s.way = null;
  s.previewFrom = null;
  s.team = {};
  s.open = {};
  if (s.desk.setup.stage === before) return render();
  window.scrollTo(0, 0);
  focusOn(screenOf(s) ? "#step-title" : "main h1");
  render();
}

async function ask(words) {
  const text = words.trim();
  if (!text) return focusOn("#ask");
  const { model } = s.chat;
  if (s.page !== "today") goPage("today", { top: false });
  if (await change("chat", () => post("chat", { message: text, ...(model && { model }) }))) {
    s.chat.text = "";
    focusOn("#ask");
  }
  return render();
}

const FILE_MAX = 100 * 1024;
async function addFile(file) {
  if (!file) return;
  const ok = await change("files", () => {
    if (file.size > FILE_MAX) throw new Problem(413, "file.too_large"); // the server would not read it either
    return upload(`files?name=${part(file.name)}`, file);
  });
  if (s.phase !== "desk") return;
  s.keptFile = !ok && ["file.busy", "request.busy"].includes(s.problemCodes.files) ? file : null;
  if (s.keptFile) focusOn('[data-act="file-again"]');
  render();
}

const ACTIONS = {
  boot,
  theme() {
    wear(s.theme === "dark" ? "light" : "dark");
    s.themeChosen = true;
    try {
      localStorage.setItem("desk-theme", s.theme);
    } catch {
      // Storage blocked: the choice lasts until the page is closed.
    }
  },
  page(id) {
    goPage(id);
    focusOn("main h1");
  },
  menu() {
    s.menu = !s.menu;
  },
  fold(id) {
    s.open[id] = !s.open[id];
  },
  item(what) {
    const at = what.indexOf(":");
    openItem(what.slice(0, at), what.slice(at + 1));
  },
  write: () => openItem("write", "write", "Let me write in as a customer"),
  "close-write"() {
    s.opened = s.opened.filter((one) => one.type !== "write");
    focusOn("#ask");
  },
  // The whole night, watched from the conversation.
  shift() {
    goPage("today");
    s.opened = [];
    focusOn("main h1");
    return run({});
  },
  job: (id) => run({ job: id }),
  "run-one": (id) => run({ email_id: id }),
  preview(id) {
    // On the way in a preview is a look aside: Back returns to the step it was opened from.
    if (inJourney(s.desk)) {
      s.previewFrom = { way: s.way, id };
      s.way = "preview";
      window.scrollTo(0, 0);
    } else goPage("preview");
    s.preview = id;
    s.previewItem = 0;
    focusOn("#preview-title");
  },
  "preview-back"() {
    const { way, id } = s.previewFrom;
    s.way = way;
    bring(`[data-key="${CSS.escape(`suggested-${id}`)}"]`);
    focusOn(`[data-act="preview"][data-id="${CSS.escape(id)}"]`);
  },
  "preview-item"(i) {
    s.previewItem = Number(i);
  },
  model(id) {
    s.chat.model = id;
    s.open.models = false;
  },
  starter: (words) => ask(words),
  offer(what) {
    const { job, topic } = JSON.parse(what);
    return run({ ...(job && { job: { customers: "inbox", marketing: "content", analytics: "report" }[job] ?? job }), ...(topic && { topic }) });
  },
  async "chat-clear"() {
    if (await change("chat", () => post("chat/clear"))) {
      s.opened = [];
      s.open = {};
    }
    focusOn("#ask");
    render();
  },
  "sample-file"() {
    s.keptFile = null;
    return change("files", () => post("files/sample"));
  },
  "file-again": () => addFile(s.keptFile),
  "file-remove": (id) => change(id, () => post(`files/${part(id)}/remove`)),
  async "file-open"(id) {
    if (s.fileText[id] !== undefined) {
      delete s.fileText[id];
      return;
    }
    await change(id, async () => {
      s.fileText[id] = String((await call(`files/${part(id)}`)).text ?? "");
    });
  },
  way(where) {
    s.way = where;
    s.open = {};
    window.scrollTo(0, 0);
    focusOn("#step-title");
  },
  "setup-start": (source) => setUp(() => post("setup/start", { source })),
  scout: () => setUp(() => post("setup/scout")),
  "setup-team": () => setUp(() => post("setup/team", { areas: s.desk.setup.team.filter((one) => s.team[one.area] ?? one.on).map((one) => one.area) })),
  "setup-finish": () => setUp(() => post("setup/finish")),
  "setup-skip": () => setUp(() => post("setup/skip")),
  // On the way in the choice waits for the yes to the whole team; later each switch counts at once.
  "team-flip"(area) {
    const { team } = s.desk.setup;
    const on = !(s.team[area] ?? team.find((row) => row.area === area).on);
    s.team[area] = on;
    if (inJourney(s.desk)) return undefined;
    const areas = team.filter((one) => s.team[one.area] ?? one.on).map((one) => one.area);
    return change("setup", () => post("setup/team", { areas })).then(() => {
      s.team = {};
      render();
    });
  },
  async "connect-all"() {
    const off = s.desk.setup.connections.filter((one) => !one.on);
    const ok = await change("setup", async () => {
      for (const one of off) await post(`connections/${part(one.id)}`, { on: true });
    });
    if (!ok) return;
    ACTIONS.way("board");
    render();
  },
  "connection-flip"(id) {
    const one = s.desk.setup.connections.find((row) => row.id === id);
    return change(`link-${id}`, () => post(`connections/${part(id)}`, { on: !one.on }));
  },
  async prepare(id) {
    if (!(await change(id, () => post(`emails/${part(id)}/prepare`)))) return;
    if (s.page !== "today" || !s.opened.some((one) => one.id === id)) openItem("email", id);
    announce("I am writing a reply.");
    render();
  },
  example(id) {
    const { name, subject, body } = EXAMPLES[id];
    s.compose = { from_name: name, subject, body };
    focusOn("#text");
  },
  // A yes is to the exact text on the card: its digest comes from the button that was pressed.
  async approve(id, button, event) {
    if (event.detail > 1) return; // the second half of a double click is not a yes
    if (justChanged(button)) {
      s.problems[id] = "The text has just changed. Read it once more, then press again.";
      return;
    }
    const { digest } = button.dataset;
    const { kind } = proposalOf(id);
    if (!(await change(id, () => post(`proposals/${part(id)}/approve`, { digest })))) return;
    s.settled[id] = "yes";
    announce(kind === "site_change" ? "Approved. The page is changed." : kind === "post" ? "Published." : "Sent.");
    focusOn(`#turn-${s.opened.at(-1)?.key} .done`);
    bring(NEXT);
    render();
  },
  edit(id) {
    s.edits[id] = proposalOf(id).body;
    focusOn(`#${CSS.escape(`edit-${id}`)}`);
  },
  async "edit-save"(id) {
    const body = s.edits[id];
    const ok = body === proposalOf(id).body || (await change(id, () => post(`proposals/${part(id)}/edit`, { body })));
    if (ok) {
      delete s.edits[id];
      announce("Your changes are saved. Read it, then approve it.");
      focusOn(on("approve", id));
    }
    render();
  },
  "edit-cancel"(id) {
    delete s.edits[id];
    focusOn(on("edit", id));
  },
  "turn-down"(id) {
    s.turning[id] = "";
    focusOn(`#${CSS.escape(`reason-${id}`)}`);
  },
  "turn-down-no"(id) {
    delete s.turning[id];
    focusOn(on("turn-down", id));
  },
  async "turn-down-yes"(id) {
    const reason = (s.turning[id] ?? "").trim();
    if (!(await change(id, () => post(`proposals/${part(id)}/turn-down`, reason ? { reason } : {})))) return;
    s.settled[id] = "no";
    announce("Turned down. Nothing was sent or changed.");
    focusOn(`#turn-${s.opened.at(-1)?.key} .done`);
    bring(NEXT);
    render();
  },
  // The owner dealt with it outside; nothing is sent, and the next one is offered.
  async handled(id) {
    if (!(await change(id, () => post(`emails/${part(id)}/handled`)))) return;
    announce("Handled by you. Nothing was sent.");
    focusOn(`#turn-${s.opened.at(-1)?.key} .done`);
    bring(NEXT);
    render();
  },
  async "not-important"(id) {
    if (!(await change(id, () => post(`emails/${part(id)}/not-important`)))) return;
    announce(s.desk?.lessons.some((one) => one.state === "proposed") ? "Marked. I suggest something to learn." : "Marked as not important.");
    bring(NEXT);
    render();
  },
  "lesson-on": (id) => change(id, () => post(`lessons/${part(id)}`, { state: "active" })),
  "lesson-off": (id) => change(id, () => post(`lessons/${part(id)}`, { state: "off" })),
  reset() {
    s.confirmReset = true;
    s.menu = false;
    window.scrollTo(0, 0);
    delete s.problems.reset;
    focusOn('[data-act="reset-no"]');
  },
  "reset-no"() {
    s.confirmReset = false;
    focusOn('[data-act="reset"]');
  },
  async "reset-yes"() {
    if (!(await change("reset", () => post("desk/reset")))) return;
    const { desk } = s;
    Object.assign(s, fresh(), { desk });
      announce("Everything is fresh again.");
    focusOn(inJourney(desk) ? "#step-title" : "main h1");
    render();
  },
  async signout() {
    try {
      await post("session/end");
    } catch (problem) {
      if (problem.status !== 401) {
        s.problems.run = `You are still signed in. ${explain(problem)}`;
        return;
      }
    }
    end("You are signed out.");
    tabs?.postMessage("signed-out");
  },
};

const FORMS = {
  ask: () => ask(s.chat.text),
  "write-post"() {
    const topic = s.ask.topic.trim();
    return run(topic ? { job: "content", topic } : { job: "content" });
  },
  "bring-repository"() {
    const repository = s.ask.repository.trim();
    if (!repository) return focusOn("#repository");
    return setUp(() => post("setup/start", { source: "repository", repository }));
  },
  async login() {
    const { username, password } = s.login;
    if (!username.trim() || !password) {
      s.problems.login = "Type both the user name and the password.";
      focusOn(username.trim() ? "#pass" : "#user");
      return;
    }
    if (await change("login", () => post("session", { username: username.trim(), password }))) {
      s.login = { username: "", password: "" };
      s.ended = null;
      s.phase = "boot";
          await refresh();
    } else {
      focusOn("#pass");
      render();
    }
  },
  async "send-mail"() {
    const mail = { from_name: s.compose.from_name.trim(), subject: s.compose.subject.trim(), body: s.compose.body.trim() };
    const missing = !mail.from_name ? "#from" : !mail.subject ? "#subj" : !mail.body ? "#text" : null;
    if (missing) {
      s.problems.compose = "Fill in the name, the subject and the email first.";
      focusOn(missing);
      return;
    }
    if ([...mail.body].length > TYPED_MAX) {
      s.problems.compose = `Shorten the email to ${TYPED_MAX} characters, then send it.`;
      focusOn("#text");
      return;
    }
    let made = null;
    const ok = await change("compose", async () => {
      made = await post("emails", mail);
    });
    if (!ok || s.phase !== "desk") return;
    s.compose = { from_name: "", subject: "", body: "" };
    s.opened = s.opened.filter((one) => one.type !== "write");
    if (!made?.id) return;
    openItem("email", made.id, `Here is my email, as ${mail.from_name}`);
    render();
    // The desk may have started on it by itself; then there is nothing to ask for.
    if (emailOf(made.id)?.state !== "new") return;
    await run({ email_id: made.id });
    if (s.problemCodes.run === "run.busy" || isLimit(s.problemCodes.run)) {
      s.problems[made.id] = s.problems.run;
      if (s.problemCodes.run === "run.busy") delete s.problems.run;
      render();
    }
  },
};

function did(result) {
  render();
  if (result instanceof Promise) result.then(render, (error) => console.error(error));
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("button[data-act]");
  if (!target || target.getAttribute("aria-disabled") === "true") return;
  const action = ACTIONS[target.dataset.act];
  if (action) did(action(target.dataset.id, target, event));
});

document.addEventListener("submit", (event) => {
  event.preventDefault();
  if (event.target.querySelector('[type="submit"][aria-disabled="true"]')) return;
  const form = FORMS[event.target.dataset.act];
  if (form) did(form());
});

document.addEventListener("input", (event) => {
  if (event.target.dataset.act !== "typed") return;
  const [group, ...rest] = event.target.dataset.id.split(".");
  s[group][rest.join(".")] = event.target.value;
  // Drawing in the middle of an input-method composition would break it (Arabic keyboards, phones).
  if (!event.isComposing) render();
});

document.addEventListener("change", (event) => {
  if (event.target.dataset.act !== "upload") return;
  const [file] = event.target.files;
  did(addFile(file));
});

// A file dropped anywhere is taken only where files are asked for; elsewhere the browser must not open it.
document.addEventListener("dragover", (event) => event.preventDefault());
document.addEventListener("drop", (event) => {
  event.preventDefault();
  if (document.querySelector("#upload:not([disabled])")) did(addFile(event.dataTransfer?.files[0]));
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (s.confirmReset) did(ACTIONS["reset-no"]());
  else if (s.menu || s.open.models) {
    s.menu = false;
    s.open.models = false;
    render();
  }
});

boot();

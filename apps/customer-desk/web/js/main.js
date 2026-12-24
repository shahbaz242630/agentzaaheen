// The page's state, what each button does, and the refresh loop.
import { Problem, call, follow, part, post, upload } from "./api.js";
import { morph } from "./dom.js";
import { EXAMPLES, TYPED_MAX } from "./inbox.js";
import { inJourney, screenOf } from "./journey.js";
import { bootView, deskView, signInView } from "./views.js";
import { explain, isLimit, person, proposals, stateOf, tally, teachTarget } from "./words.js";

const app = document.getElementById("app");
const say = document.getElementById("say");
const narrow = window.matchMedia("(max-width: 47.99rem)");

const fresh = () => ({
  desk: null,
  tab: "home",
  menu: false, // phones fold the pages into a menu
  preview: null,
  previewItem: 0,
  pane: "list", // phones show the list or one email, not both
  selected: null,
  follow: true, // the page moves with the agent until the visitor picks an email
  composing: false,
  ask: { topic: "" },
  fileText: {}, // file id -> its text, while it is open
  way: null, // how far the visitor is inside a stage of the way in
  details: false, // "See how it worked" is open
  chat: { text: "", model: null, models: false },
  team: {}, // area -> on or off, before the team is approved
  compose: { from_name: "", subject: "", body: "" },
  edits: {}, // proposal id -> the text being typed
  turning: {}, // proposal id -> the reason being typed
  whole: {}, // email id -> its full text is open beside the reply
  justSent: null,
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
  seen: readSeen(),
  ...fresh(),
};

function readSeen() {
  try {
    return JSON.parse(sessionStorage.getItem("desk-seen")) ?? {};
  } catch {
    return {};
  }
}
function see(what) {
  if (s.seen[what]) return;
  s.seen = { ...s.seen, [what]: true };
  try {
    sessionStorage.setItem("desk-seen", JSON.stringify(s.seen));
  } catch {
    // Storage switched off: the tick just does not survive a reload.
  }
}
function forgetSeen() {
  s.seen = {};
  try {
    sessionStorage.removeItem("desk-seen");
  } catch {
    // Same as above.
  }
}

// ---------------------------------------------------------------- drawing

let focusNext = null;
const focusOn = (selector) => {
  focusNext = selector;
};

function render() {
  const email = s.desk?.emails.find((one) => one.id === s.selected);
  const reading = s.phase === "desk" && s.tab === "inbox" && !s.composing && (!narrow.matches || s.pane === "detail");
  // Only an email the visitor opened counts as seen, not one the page moved to by itself.
  if (reading && !s.follow && email?.state === "needs_owner") see("held");
  if (s.phase === "desk" && s.tab === "report" && s.desk.report) see("report");

  const view = s.phase === "desk" ? deskView(s) : s.phase === "signin" ? signInView(s) : bootView(s);
  const shell = document.createElement("div");
  shell.id = "app";
  shell.append(view);
  const focused = document.activeElement;
  morph(app, shell);
  // An email that moved up the list keeps the keyboard's place.
  if (focused && focused !== document.activeElement && focused.isConnected) focused.focus({ preventScroll: true });
  if (focusNext) {
    const target = document.querySelector(focusNext);
    focusNext = null;
    target?.focus();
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
    if (problem.status === 401) end("Your demo has closed. It stays open for 24 hours. Sign in for a fresh one.");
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
    s.platform = { areas: list(platform.areas), connections: list(platform.connections) };
    render();
  } catch {
    asked = s.phase !== "signin";
  }
}

// Moves from one reading of the desk to the next: what to select, and what to say aloud.
function took(before, desk) {
  s.desk = desk;
  const t = tally(desk);
  const last = desk.chat?.messages.at(-1);
  const old = before?.chat?.messages.at(-1);
  if (last && (last.id !== old?.id || last.state !== old?.state)) requestAnimationFrame(() => document.getElementById("talk")?.scrollTo(0, 1e6));
  if (!desk.emails.some((email) => email.id === s.selected)) s.selected = desk.emails[0]?.id ?? null;
  // Several emails can be in work at once: stay with one until it is finished, then go to the next.
  const current = desk.emails.find((email) => email.id === s.selected);
  if (s.follow && desk.running && t.working && current?.state !== "working") s.selected = t.working.id;
  if (before?.running && !desk.running) {
    if (s.follow) {
      const waiting = desk.emails.find((email) => email.state === "needs_approval");
      if (waiting) s.selected = waiting.id;
    }
    announce(`The agent has stopped. ${proposals(desk).length} waiting for your yes, ${t.owner} emails held for you.`);
  } else if (before) {
    for (const email of desk.emails) {
      const was = before.emails.find((one) => one.id === email.id);
      if (was?.state === "working" && email.state !== "working") announce(`${person(email.from).name}: ${stateOf(email)[0]}`);
    }
  }
  // Text typed for a reply that is no longer waiting has nowhere to go.
  const waiting = new Set(proposals(desk).map((proposal) => proposal.id));
  for (const id of Object.keys(s.edits)) if (!waiting.has(id)) delete s.edits[id];
  for (const id of Object.keys(s.turning)) if (!waiting.has(id)) delete s.turning[id];
}

function end(words) {
  stopFollowing?.();
  stopFollowing = null;
  clearTimeout(retry);
  const { compose } = s;
  Object.assign(s, fresh(), { phase: "signin", ended: words, lost: false, compose });
  forgetSeen();
  announce(words);
  focusOn("#user");
}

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
    if (problem.status === 401 && s.phase === "desk") end("Your demo has closed. It stays open for 24 hours. Sign in for a fresh one.");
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
const emailOf = (id) => s.desk.emails.find((email) => email.id === id);

function show(id, { focus = true } = {}) {
  s.menu = false;
  s.details = false;
  s.tab = "inbox";
  s.composing = false;
  s.selected = id;
  if (narrow.matches && s.pane !== "detail") {
    s.pane = "detail";
    history.pushState({ detail: true }, "");
    window.scrollTo(0, 0);
  }
  if (focus) focusOn("#subject");
}

const proposalOf = (id) => proposals(s.desk).find((proposal) => proposal.id === id);

// What to run: {} is the whole night, or one job, or one email. A server without the other jobs knows
// no "job" at all; there the plain run is the inbox.
function run(what) {
  const body = what.job && !s.desk.website ? {} : what;
  return change("run", () => post("run", body));
}

// Goes to the next thing that waits for a yes, in the order the night's jobs run.
function nextApproval() {
  const emails = s.desk.emails.filter((email) => email.state === "needs_approval");
  s.follow = false;
  const email = emails.find((one) => one.id !== s.selected) ?? emails[0];
  if (email) show(email.id);
  else if (s.desk.website?.findings.some((one) => one.state === "waiting")) goTab("website");
  else if (s.desk.content?.proposal) goTab("content");
  else goTab("inbox");
}

function goTab(tab) {
  if (s.tab !== tab) window.scrollTo(0, 0);
  s.tab = tab;
  s.pane = "list";
  s.menu = false;
  if (tab !== "sent") s.justSent = null;
}

function openComposer() {
  s.menu = false;
  s.tab = "inbox";
  s.follow = false;
  s.composing = true;
  if (narrow.matches && s.pane !== "detail") {
    s.pane = "detail";
    history.pushState({ detail: true }, "");
    window.scrollTo(0, 0);
  }
  focusOn("#compose-title");
}

function closeDetail() {
  s.composing = false;
  s.pane = "list";
  focusOn(`.email[data-id="${CSS.escape(s.selected ?? "")}"]`);
}

// One step of the way in. When the screen changes, reading starts at its title.
async function setUp(work) {
  const before = s.desk.setup.stage;
  if (!(await change("setup", work)) || !s.desk?.setup) return;
  s.way = null;
  s.team = {};
  if (s.desk.setup.stage === before) return render();
  window.scrollTo(0, 0);
  focusOn(screenOf(s) ? "#step-title" : "main h1");
  render();
}

async function ask(words) {
  const text = words.trim();
  if (!text) return focusOn("#ask");
  const { model } = s.chat;
  if (await change("chat", () => post("chat", { message: text, ...(model && { model }) }))) {
    s.chat.text = "";
    focusOn("#ask");
  }
  return render();
}

async function addFile(file) {
  if (!file) return;
  await change("files", () => upload(`files?name=${part(file.name)}`, file));
}

const TOUR = {
  run: () => (tally(s.desk).fresh > 0 ? ACTIONS.shift() : goTab("home")),
  approve: nextApproval,
  website: () => goTab("website"),
  report: () => goTab("report"),
  files: () => goTab("business"),
  held() {
    const held = s.desk.emails.filter((email) => email.state === "needs_owner");
    s.follow = false;
    if (held.length) show((held.find((email) => email.level === "L4") ?? held[0]).id);
  },
  teach() {
    const next = teachTarget(s.desk)?.next;
    s.follow = false;
    if (s.desk.lessons.length > 0 || !next) goTab("lessons");
    else show(next);
  },
  write: openComposer,
};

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
  tab: (id) => goTab(id),
  menu() {
    s.menu = !s.menu;
  },
  tour: (id) => TOUR[id]?.(),
  // The whole night, watched from the home page.
  shift() {
    goTab("home");
    s.follow = true;
    return run({});
  },
  job: (id) => run({ job: id }),
  run() {
    goTab("inbox");
    s.composing = false;
    s.follow = true;
    return run({ job: "inbox" });
  },
  "run-one": (id) => run({ email_id: id }),
  preview(id) {
    goTab("preview");
    s.preview = id;
    s.previewItem = 0;
    window.scrollTo(0, 0);
    focusOn("#preview-title");
  },
  "preview-item"(i) {
    s.previewItem = Number(i);
  },
  "follow-link"(link) {
    const at = link.indexOf(":");
    const [kind, id] = [link.slice(0, at), link.slice(at + 1)];
    s.follow = false;
    if (kind === "email" && emailOf(id)) show(id);
    else goTab({ email: "inbox", website: "website", content: "content", files: "business", orders: "business", rules: "business", report: "report", history: "history" }[kind] ?? "home");
  },
  // Where the chat points to. It opens the place; the yes is pressed there.
  go(to) {
    const at = to.indexOf(":");
    const [screen, id] = [to.slice(0, at), to.slice(at + 1)];
    s.follow = false;
    const email = s.desk.emails.find((one) => one.id === id || one.proposal?.id === id);
    if (screen === "customers" && email) return show(email.id);
    goTab({ customers: "inbox", orders: "business", files: "business", marketing: "content", team: "setup", connections: "setup", board: "setup" }[screen] ?? screen);
    if (["connections", "board"].includes(screen)) focusOn(`#${screen}`);
    return undefined;
  },
  "go-chat"() {
    goTab("home");
    focusOn("#ask");
  },
  details() {
    s.details = !s.details;
  },
  models() {
    s.chat.models = !s.chat.models;
  },
  model(id) {
    s.chat.model = id;
    s.chat.models = false;
  },
  starter: (words) => ask(words),
  offer(what) {
    const { job, topic } = JSON.parse(what);
    return run({ ...(job && { job: { customers: "inbox", marketing: "content", analytics: "report" }[job] ?? job }), ...(topic && { topic }) });
  },
  async "chat-clear"() {
    await change("chat", () => post("chat/clear"));
    focusOn("#ask");
    render();
  },
  "sample-file": () => change("files", () => post("files/sample")),
  "file-remove": (id) => change(`file-${id}`, () => post(`files/${part(id)}/remove`)),
  async "file-open"(id) {
    if (s.fileText[id] !== undefined) {
      delete s.fileText[id];
      return;
    }
    await change(`file-${id}`, async () => {
      s.fileText[id] = String((await call(`files/${part(id)}`)).text ?? "");
    });
  },
  way(where) {
    s.way = where;
    s.details = false;
    window.scrollTo(0, 0);
    focusOn("#step-title");
  },
  "setup-start": (source) => setUp(() => post("setup/start", { source })),
  scout: () => setUp(() => post("setup/scout")),
  "setup-team": () => setUp(() => post("setup/team", { areas: s.desk.setup.team.filter((one) => s.team[one.area] ?? one.on).map((one) => one.area) })),
  "setup-finish": () => setUp(() => post("setup/finish")),
  "setup-skip": () => setUp(() => post("setup/skip")),
  "team-flip"(area) {
    const one = s.desk.setup.team.find((row) => row.area === area);
    s.team[area] = !(s.team[area] ?? one.on);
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
    // Stay on this email and watch it being written.
    s.follow = false;
    announce("The agent is writing a reply.");
    focusOn("#subject");
    render();
  },
  watch() {
    const working = tally(s.desk).working;
    if (working) show(working.id);
    s.follow = true;
  },
  open(id) {
    s.follow = false;
    show(id);
  },
  back() {
    if (s.pane === "detail" && history.state?.detail) history.back();
    else closeDetail();
  },
  write: openComposer,
  example(id) {
    const { name, subject, body } = EXAMPLES[id];
    s.compose = { from_name: name, subject, body };
    focusOn("#text");
  },
  whole(id) {
    s.whole[id] = !s.whole[id];
  },
  "next-approval": nextApproval,
  async approve(id) {
    const { digest, kind } = proposalOf(id);
    const email = s.desk.emails.find((one) => one.proposal?.id === id);
    s.follow = false;
    if (!(await change(id, () => post(`proposals/${part(id)}/approve`, { digest })))) return;
    s.justSent = email?.id ?? null;
    announce(kind === "site_change" ? "Approved. The page is changed." : kind === "post" ? "Published on the made-up website." : "Sent. The reply is in the customer's inbox.");
    focusOn(email ? '[data-act="see-sent"]' : "main h1");
    render();
  },
  "see-sent"(id) {
    goTab("sent");
    s.justSent = id;
  },
  edit(id) {
    s.follow = false;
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
    s.follow = false;
    s.turning[id] = "";
    focusOn(`#${CSS.escape(`reason-${id}`)}`);
  },
  "turn-down-no"(id) {
    delete s.turning[id];
    focusOn(on("turn-down", id));
  },
  async "turn-down-yes"(id) {
    const reason = (s.turning[id] ?? "").trim();
    const email = s.desk.emails.some((one) => one.proposal?.id === id);
    if (!(await change(id, () => post(`proposals/${part(id)}/turn-down`, reason ? { reason } : {})))) return;
    announce("Turned down. Nothing was sent or changed.");
    focusOn(email ? "#subject" : "main h1");
    render();
  },
  async "not-important"(id) {
    s.follow = false;
    const lessons = s.desk.lessons.length;
    if (!(await change(id, () => post(`emails/${part(id)}/not-important`)))) return;
    announce(s.desk?.lessons.length > lessons ? "The agent suggests a lesson. It is on the Lessons page." : "Marked not important.");
    focusOn("#subject");
    render();
  },
  "lesson-on": (id) => change(`lesson-${id}`, () => post(`lessons/${part(id)}`, { state: "active" })),
  "lesson-off": (id) => change(`lesson-${id}`, () => post(`lessons/${part(id)}`, { state: "off" })),
  reset() {
    s.confirmReset = true;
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
    Object.assign(s, fresh(), { desk, selected: desk?.emails[0]?.id ?? null });
    forgetSeen();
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
  },
};

const FORMS = {
  ask: () => ask(s.chat.text),
  "write-post"() {
    const topic = s.ask.topic.trim();
    return run(topic ? { job: "content", topic } : { job: "content" });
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
      forgetSeen();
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
    s.composing = false;
    if (!made?.id) return;
    show(made.id);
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
  if (action) did(action(target.dataset.id));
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
  else if (s.menu) did(ACTIONS.menu());
});

window.addEventListener("popstate", () => {
  if (s.pane !== "detail") return;
  closeDetail();
  render();
});
narrow.addEventListener("change", () => s.phase === "desk" && render());

boot();

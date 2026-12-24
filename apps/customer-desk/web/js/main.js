// The page's state, what each button does, and the refresh loop.
import { Problem, call, follow, part, post } from "./api.js";
import { morph } from "./dom.js";
import { EXAMPLES, TYPED_MAX, bootView, deskView, signInView } from "./views.js";
import { explain, isLimit, person, stateOf, tally, teachTarget } from "./words.js";

const app = document.getElementById("app");
const say = document.getElementById("say");
const narrow = window.matchMedia("(max-width: 47.99rem)");

const fresh = () => ({
  desk: null,
  tab: "inbox",
  pane: "list", // phones show the list or one email, not both
  selected: null,
  follow: true, // the page moves with the agent until the visitor picks an email
  composing: false,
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
  theme: document.documentElement.dataset.theme,
  lost: false,
  guideOpen: false,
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
  if (s.phase === "desk" && s.tab === "sent" && s.desk.outbox.length > 0) see("inbox");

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
    stopFollowing ??= follow(refresh, () => Boolean(s.desk?.running));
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

// Moves from one reading of the desk to the next: what to select, and what to say aloud.
function took(before, desk) {
  s.desk = desk;
  const t = tally(desk);
  if (!desk.emails.some((email) => email.id === s.selected)) s.selected = desk.emails[0]?.id ?? null;
  // Several emails can be in work at once: stay with one until it is finished, then go to the next.
  const current = desk.emails.find((email) => email.id === s.selected);
  if (s.follow && desk.running && t.working && current?.state !== "working") s.selected = t.working.id;
  if (before?.running && !desk.running) {
    if (s.follow) {
      const waiting = desk.emails.find((email) => email.state === "needs_approval");
      if (waiting) s.selected = waiting.id;
    }
    announce(`The agent has stopped. ${t.approval} waiting for your yes, ${t.owner} held for you, ${t.none} needed no reply.`);
  } else if (before) {
    for (const email of desk.emails) {
      const was = before.emails.find((one) => one.id === email.id);
      if (was?.state === "working" && email.state !== "working") announce(`${person(email.from).name}: ${stateOf(email)[0]}`);
    }
  }
  // Text typed for a reply that is no longer waiting has nowhere to go.
  const waiting = new Set(desk.emails.filter((email) => email.state === "needs_approval").map((email) => email.proposal?.id));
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

const emailOf = (id) => s.desk.emails.find((email) => email.id === id);

function show(id, { focus = true } = {}) {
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

function run(emailId) {
  return change("run", async () => {
    if (emailId) return post("run", { email_id: emailId });
    try {
      return await post("run", { job: "inbox" });
    } catch (problem) {
      // A server from before jobs existed refuses the word "job"; there a plain run is the inbox.
      if (problem.status !== 422) throw problem;
      return post("run");
    }
  });
}

function nextApproval() {
  const waiting = s.desk.emails.find((email) => email.state === "needs_approval" && email.id !== s.selected) ?? s.desk.emails.find((email) => email.state === "needs_approval");
  s.follow = false;
  if (waiting) show(waiting.id);
  else goTab("inbox");
}

function goTab(tab) {
  s.tab = tab;
  s.pane = "list";
  if (tab !== "sent") s.justSent = null;
}

function openComposer() {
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

const TOUR = {
  run: () => (tally(s.desk).fresh > 0 ? ACTIONS.run() : goTab("inbox")),
  approve: nextApproval,
  inbox: () => goTab("sent"),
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
  guide() {
    s.guideOpen = !s.guideOpen;
  },
  tour(id) {
    s.guideOpen = false;
    return TOUR[id]?.();
  },
  run() {
    goTab("inbox");
    s.composing = false;
    s.follow = true;
    return run();
  },
  "run-one": (id) => run(id),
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
    const { proposal } = emailOf(id);
    s.follow = false;
    const ok = await change(id, () => post(`proposals/${part(proposal.id)}/approve`, { digest: proposal.digest }));
    if (ok) {
      s.justSent = id;
      announce("Sent. The reply is in the customer's inbox.");
      focusOn('[data-act="see-sent"]');
      render();
    }
  },
  "see-sent"(id) {
    goTab("sent");
    s.justSent = id;
  },
  edit(id) {
    const { proposal } = emailOf(id);
    s.follow = false;
    s.edits[proposal.id] = proposal.body;
    focusOn("#edit");
  },
  async "edit-save"(id) {
    const { proposal } = emailOf(id);
    const body = s.edits[proposal.id];
    const ok = body === proposal.body || (await change(id, () => post(`proposals/${part(proposal.id)}/edit`, { body })));
    if (ok) {
      delete s.edits[proposal.id];
      announce("Your changes are saved. Read the reply, then approve it.");
      focusOn('[data-act="approve"]');
    }
    render();
  },
  "edit-cancel"(id) {
    delete s.edits[id];
    focusOn('[data-act="edit"]');
  },
  "turn-down"(id) {
    s.follow = false;
    s.turning[id] = "";
    focusOn("#reason");
  },
  "turn-down-no"(id) {
    delete s.turning[id];
    focusOn('[data-act="turn-down"]');
  },
  async "turn-down-yes"(id) {
    const { proposal } = emailOf(id);
    const reason = (s.turning[proposal.id] ?? "").trim();
    const ok = await change(id, () => post(`proposals/${part(proposal.id)}/turn-down`, reason ? { reason } : {}));
    if (ok) {
      announce("Turned down. Nothing was sent.");
      focusOn("#subject");
      render();
    }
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
    focusOn('[data-act="run"]');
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
    await run(made.id);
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

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (s.confirmReset) did(ACTIONS["reset-no"]());
});

window.addEventListener("popstate", () => {
  if (s.pane !== "detail") return;
  closeDetail();
  render();
});
narrow.addEventListener("change", () => s.phase === "desk" && render());

boot();

// The page's frame: which screen is on, the header, and the bar above the inbox.
import { businessPage, contentPage, historyPage, homePage, reportPage, websitePage } from "./areas.js";
import { brandMark, h, icon } from "./dom.js";
import { inboxPage, lessonsPage, sentPage } from "./inbox.js";
import { inJourney, journeyView, setupPage } from "./journey.js";
import { button, cssState, meter, modelLine, note, problem, themeButton } from "./parts.js";
import { previewPage } from "./previews.js";
import { PROBLEM, count, isLimit, isSevere, money, nextStep, person, seconds, shopName, tally, unCode } from "./words.js";

const HONEST = "Made-up business and customers. Replies go to a simulated inbox.";

// ---------------------------------------------------------------- before the desk

export function bootView(s) {
  if (!s.bootProblem) return h("div", { key: "boot" }, h("p.boot", null, "Opening Agent Zaaheen…"));
  return h(
    "div",
    { key: "boot" },
    h("main.boot", null, h("h1", null, "Agent Zaaheen is not answering"), h("p", null, s.bootProblem), button("primary", "boot", "Try again", {}, "again")),
  );
}

export function signInView(s) {
  const busy = s.busy.login;
  return h(
    "div.signin",
    { key: "signin" },
    themeButton(s),
    h(
      "main.signin-box",
      null,
      h(
        "section.signin-words",
        null,
        h("div.logo", null, brandMark(), h("span", null, "Agent Zaaheen")),
        h("h1", null, "Looks after your business while you sleep."),
        h("p.lead", null, "For anyone who runs a business: one person, a team or a whole company. You wake up to the work done and waiting for your yes."),
        h("p.sample", null, "In this demo it looks after a made-up business, Desert Rose Trading. Everything here is sample data."),
      ),
      h(
        "form.panel.signin-form",
        { act: "login", novalidate: true, "aria-labelledby": "signin-title" },
        h("h2", { domId: "signin-title" }, "Open your demo"),
        s.ended && note("warn", s.ended),
        h("p.muted", null, "You get your own copy. Nobody else sees it."),
        h("label", { for: "user" }, "User name"),
        h("input", { domId: "user", name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: "false", value: s.login.username, act: "typed", id: "login.username" }),
        h("label", { for: "pass" }, "Password"),
        h("input", { domId: "pass", name: "password", type: "password", autocomplete: "current-password", value: s.login.password, act: "typed", id: "login.password" }),
        problem(s, "login"),
        h("button.btn.primary.big", { type: "submit", off: busy }, busy ? "Opening…" : "Open the demo"),
      ),
    ),
  );
}

// ---------------------------------------------------------------- the workspace's frame

const PAGES = { home: homePage, inbox: inboxPage, sent: sentPage, lessons: lessonsPage, website: websitePage, content: contentPage, report: reportPage, business: businessPage, history: historyPage, setup: setupPage, preview: previewPage };
const CUSTOMERS = ["inbox", "sent", "lessons"];

// The pages this server can fill: a job it does not know has no tab.
function tabs(desk) {
  const n = (count) => count || null;
  return [
    ["home", "Home"],
    ["inbox", "Customers", n(tally(desk).approval)],
    desk.website && ["website", "Website", n(desk.website.findings.filter((one) => one.state === "waiting").length)],
    desk.content && ["content", "Marketing", n(desk.content.proposal ? 1 : 0)],
    desk.report !== undefined && ["report", "Report"],
    ["business", "Business"],
    ["history", "History"],
    desk.setup && ["setup", "Set-up"],
  ].filter(Boolean);
}

export function deskView(s) {
  const { desk } = s;
  if (inJourney(desk)) return journeyView(s);
  const customers = CUSTOMERS.includes(s.tab);
  return h(
    "div.desk",
    { key: "desk", "data-tab": s.tab, "data-pane": s.pane, "data-group": customers ? "customers" : "other" },
    topBar(s),
    (desk.fake_model || s.fakeModel) &&
      h("div.banner.warn", { key: "fake", role: "note" }, icon("warn"), h("p", null, h("strong", null, "Practice mode: no AI model is connected."), " A stand-in with fixed answers is replying, so what you see here is not real AI work.")),
    s.lost && h("div.banner.alert", { key: "lost", role: "alert" }, icon("warn"), h("p", null, h("strong", null, "Connection lost."), " Trying again by itself. What you typed is still here.")),
    s.confirmReset &&
      h(
        "div.banner.ask",
        { key: "reset", role: "group", "aria-label": "Start again" },
        h("p", null, h("strong", null, "Start again with a fresh business?"), " Your replies, files, lessons and history are cleared. The AI limit is not reset."),
        h("div.row", null, button("primary", "reset-yes", s.busy.reset ? "Starting…" : "Yes, start again", { off: s.busy.reset }), button("", "reset-no", "Keep what I have")),
        problem(s, "reset"),
      ),
    customers && h("div.above", { key: "above" }, customersNav(s), runBar(s)),
    h("main.page", { key: `page-${s.tab}`, domId: "page" }, (PAGES[s.tab] ?? homePage)(s)),
  );
}

function topBar(s) {
  const list = tabs(s.desk);
  const here = CUSTOMERS.includes(s.tab) ? "inbox" : s.tab === "preview" ? "home" : s.tab;
  return h(
    "header.top",
    { key: "top", "data-menu": s.menu ? "open" : "shut" },
    h("div.logo", null, brandMark(), h("span", null, "Agent Zaaheen")),
    h("button.btn.menu", { type: "button", act: "menu", "aria-expanded": String(s.menu), "aria-controls": "tabs" }, icon("menu"), list.find(([id]) => id === here)?.[1] ?? "Menu"),
    h(
      "nav.tabs",
      { domId: "tabs", "aria-label": "Pages" },
      list.map(([id, name, badge]) => h("button", { type: "button", key: `tab-${id}`, act: "tab", id, "aria-current": id === here ? "page" : null }, name, badge && h("span.badge", null, badge))),
    ),
    h("p.sample", null, HONEST),
    themeButton(s),
    h("div.top-actions", null, s.desk.chat && button("ghost", "go-chat", "Ask"), button("ghost", "reset", "Start again"), button("ghost", "signout", "Sign out")),
  );
}

function customersNav(s) {
  const { desk } = s;
  const parts = [
    ["inbox", "Inbox", tally(desk).approval],
    ["sent", "Customer's inbox", desk.outbox.length],
    ["lessons", "Lessons", desk.lessons.filter((lesson) => lesson.state === "proposed").length],
  ];
  const next = nextStep(desk, s.seen);
  return h(
    "div.subnav",
    { key: "subnav" },
    h("nav", { "aria-label": "Customers" }, parts.map(([id, name, n]) => h("button", { type: "button", act: "tab", id, "aria-current": s.tab === id ? "page" : null }, name, n > 0 && h("span.badge", null, n)))),
    next && !desk.running && button("ghost.try", "tour", ["Try next: ", next.text], { id: next.id }, "next"),
  );
}

function paneHasMain(s) {
  if (s.tab === "lessons") return s.desk.lessons.some((lesson) => lesson.state !== "active");
  if (s.tab === "sent") return false;
  const email = s.desk.emails.find((one) => one.id === s.selected);
  return s.composing || ["needs_approval", "done", "failed"].includes(email?.state);
}

function lastStep(email) {
  const step = email?.steps?.at(-1);
  return step ? unCode(step.text) : "Opening the email";
}

function runBar(s) {
  const { desk } = s;
  const t = tally(desk);
  const { usage } = desk;
  const usedUp = usage.calls_max > 0 && usage.calls >= usage.calls_max;
  const stopped = s.problems.run ?? (usedUp ? PROBLEM["limit.desk"] : null);
  const position = Math.min(t.handled + 1, t.total);
  let title;
  let line;
  let action = null;
  // One main button at a time: when the open email has its own, this one steps back (not on phones,
  // where the open email is another screen).
  const quiet = paneHasMain(s) ? "quiet" : "";
  // The night has other jobs too; this bar speaks only of the inbox.
  const busy = desk.running && (desk.running_job ?? "inbox") === "inbox";
  if (busy) {
    title = `Working on email ${position} of ${t.total}`;
    line = t.working ? `${person(t.working.from).name}: ${lastStep(t.working)}` : "Picking up the next email";
    action = button("primary", "watch", "Watch the steps", { class: s.follow ? "only-narrow" : "" }, "next");
  } else if (t.fresh > 0) {
    const first = t.handled === 0;
    title = first ? `${count(t.total, "email")} waiting` : `${count(t.fresh, "new email")} to read`;
    line = first
      ? `The inbox of ${shopName(desk.shop)}. The agent reads each one and sends nothing without your yes.`
      : t.approval > 0
        ? `${count(t.approval, "reply", "replies")} ${t.approval === 1 ? "waits" : "wait"} for your yes. Nothing is sent without it.`
        : "The agent sends nothing without your yes.";
    action = button("primary.big", "run", s.busy.run ? "Starting…" : "Run the agent", { class: quiet, off: s.busy.run || usedUp || desk.running }, "play");
  } else if (t.total === 0) {
    title = "The inbox is empty";
    line = "Write in as a customer, or start again for a fresh set of emails.";
    action = button("primary", "write", "Write in as a customer", {}, "draft");
  } else {
    title = t.approval > 0 ? `${count(t.approval, "reply", "replies")} ${t.approval === 1 ? "waits" : "wait"} for your yes` : "The inbox is clear";
    line = [
      t.done && `${t.done} sent`,
      t.none && `${t.none} needed no reply`,
      t.owner && `${t.owner} held for you`,
      t.down && `${t.down} turned down`,
      t.failed && `${t.failed} not finished`,
    ]
      .filter(Boolean)
      .join(", ");
    if (line) line += ".";
    if (t.failed > 0) action = button("primary", "run", s.busy.run ? "Starting…" : "Finish the rest", { class: quiet, off: s.busy.run || usedUp || desk.running }, "again");
    if (t.approval > 0) action = button("primary", "next-approval", "Read the next reply", { class: quiet }, "next");
  }
  const average = t.handled && typeof usage.cost_usd === "number" ? usage.cost_usd / t.handled : null;
  return h(
    "section.run",
    { "aria-label": "The agent's work" },
    h(
      "div.run-main",
      null,
      h("div.run-words", null, h("h1", null, busy && h("span.pip", { "aria-hidden": "true" }), title), h("p", null, line)),
      action,
    ),
    h(
      "div.cells",
      { "aria-hidden": "true" },
      desk.emails.map((email) => h(`span.cell.${isSevere(email) ? "severe" : cssState(email.state)}`, { key: `cell-${email.id}` })),
    ),
    h(
      "div.usage",
      null,
      (t.handled > 0 || busy) &&
        h("dl.meters", null, meter("Time per email", seconds(usage.avg_seconds)), meter("Cost per email", money(average)), meter("Cost so far", money(usage.cost_usd)), meter("AI calls used", `${usage.calls ?? 0} of ${usage.calls_max ?? "-"}`)),
      modelLine(s),
    ),
    stopped && note(isLimit(s.problemCodes.run ?? "limit.desk") ? "warn" : "alert", stopped),
  );
}

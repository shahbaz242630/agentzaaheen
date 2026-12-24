// The page's frame: sign-in, the side menu, the page in the middle and the chat box under it.
import { brandMark, h, icon } from "./dom.js";
import { inJourney, journeyView } from "./journey.js";
import { businessPage, emailsPage, filesPage, historyPage, ordersPage, postsPage, reportPage, rulesPage, sentPage, waitingPage, websitePage } from "./pages.js";
import { button, problem, themeButton } from "./parts.js";
import { previewPage } from "./previews.js";
import { boardPage, connectionsPage, lessonsPage, teamPage } from "./team.js";
import { dock, todayPage } from "./talk.js";
import { waitingItems } from "./words.js";

export function bootView(s) {
  return h(
    "div.door",
    { key: "boot" },
    h("header", null, h("div.name", null, brandMark(), "Agent Zaaheen")),
    s.bootProblem
      ? h("main", null, h("h1", null, "I am not answering right now."), h("p", null, s.bootProblem), h("div.act", null, button("btn", "boot", "Try again")))
      : h("main", null, h("p.soft", null, "One moment…")),
  );
}

export function signInView(s) {
  const busy = s.busy.login;
  const field = (name, words, more) => h("label", null, words, h("input", { domId: name === "username" ? "user" : "pass", name, value: s.login[name], act: "typed", id: `login.${name}`, ...more }));
  return h(
    "div.door",
    { key: "signin" },
    h("header", null, h("div.name", null, brandMark(), "Agent Zaaheen")),
    h(
      "main",
      null,
      h("h1", null, "Looks after your business while you sleep."),
      h("p", null, "For anyone who runs a business: one person, a team or a whole company. You wake up to the work done and waiting for your yes."),
      s.ended && h("p.trouble", null, s.ended),
      h(
        "form",
        { act: "login", novalidate: true },
        h("div.fields", null, field("username", "User name", { autocomplete: "username", autocapitalize: "none", spellcheck: "false" }), field("password", "Password", { type: "password", autocomplete: "current-password" })),
        problem(s, "login"),
        h("button.btn", { type: "submit", off: busy }, busy ? "Opening…" : "Open the demo"),
      ),
    ),
    h("footer.foot", null, h("span", null, "In this demo it looks after a made-up business, Desert Rose Trading. Everything here is sample data."), themeButton(s)),
  );
}

const PAGES = {
  today: todayPage, waiting: waitingPage, business: businessPage, emails: emailsPage, sent: sentPage, website: websitePage, posts: postsPage, files: filesPage, orders: ordersPage,
  rules: rulesPage, team: teamPage, connections: connectionsPage, board: boardPage, lessons: lessonsPage, preview: previewPage, history: historyPage, report: reportPage,
};
const MENU = [
  ["today", "Today", ["today"]],
  ["waiting", "Waiting for you", ["waiting"]],
  ["business", "Your business", ["business", "emails", "sent", "website", "posts", "files", "orders", "rules"]],
  ["team", "Your team", ["team", "connections", "board", "lessons", "preview"]],
  ["history", "History", ["history", "report"]],
];

function side(s) {
  const waiting = waitingItems(s.desk).length;
  return h(
    "aside.side",
    { key: "side", "data-menu": s.menu ? "open" : "shut" },
    h("div.name", null, brandMark(), "Agent Zaaheen"),
    h("button.menu", { type: "button", act: "menu", "aria-expanded": String(s.menu), "aria-controls": "menu", "aria-label": "Menu" }, icon("menu")),
    h(
      "nav",
      { domId: "menu", "aria-label": "Pages" },
      h("ul", null, MENU.map(([id, words, inside]) => h("li", { key: `menu-${id}` }, h("button", { type: "button", act: "page", id, "aria-current": inside.includes(s.page) ? "page" : null }, words, id === "waiting" && waiting > 0 && h("b", null, waiting))))),
    ),
    h("div.foot", null, h("p", null, "Sample data. Desert Rose Trading is made up, and replies go to a simulated inbox."), themeButton(s), button("mode", "reset", "Start again"), button("mode", "signout", "Sign out")),
  );
}

export function deskView(s) {
  const { desk } = s;
  if (inJourney(desk)) return journeyView(s);
  return h(
    "div.app",
    { key: "desk", "data-page": s.page },
    side(s),
    h(
      "div.talk",
      { key: "talk" },
      h(
        "main.thread",
        { key: `page-${s.page}`, domId: "page" },
        (desk.fake_model || s.fakeModel) && h("p.practice", { role: "note", key: "practice" }, "Practice mode. No AI is connected; these are fixed answers."),
        s.lost && h("p.trouble", { role: "alert", key: "lost" }, "The connection is lost. I am trying again by myself, and what you typed is still here."),
        s.confirmReset &&
          h(
            "section.card.letter",
            { key: "reset", role: "group", "aria-label": "Start again" },
            h("header", null, h("h2", null, "Start again from the beginning?")),
            h("div.text", null, "Your answers, files and what I learned are cleared. The limit on AI work is not."),
            problem(s, "reset"),
            h("div.act", null, button("btn", "reset-yes", s.busy.reset ? "One moment…" : "Yes, start again", { off: s.busy.reset }), button("quiet", "reset-no", "Keep everything")),
          ),
        (PAGES[s.page] ?? todayPage)(s),
      ),
      dock(s),
    ),
  );
}

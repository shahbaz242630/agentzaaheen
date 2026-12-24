// The way in: welcome, bring your business, scout, team, connections, Board, then the workspace.
// The server keeps the stage; two screens (bring, board) and "found" are this page's own.
import { filesPart } from "./areas.js";
import { brandMark, h, icon } from "./dom.js";
import { button, note, problem, tag, themeButton, trail, worked } from "./parts.js";
import { modelWords, money, plain, unCode } from "./words.js";

const AREAS = {
  customers: ["read", "Customers", "Reads the inbox and writes replies"],
  website: ["globe", "Website and maintenance", "Reads the pages, tries links, compares prices"],
  marketing: ["draft", "Marketing", "Writes posts from your own facts"],
  analytics: ["chart", "Analytics", "Writes the morning report"],
};
const LINKS = { mailbox: ["Mailbox", "Sample inbox"], website: ["Website", "The made-up website"], orders: ["Orders", "The sample order book"], price_list: ["Price list", "The sample list, or your own file"] };
const SCOUT_STEPS = [
  ["read", "Read what you brought"],
  ["decide", "Say what the business is and what needs doing"],
  ["check", "Check every statement against its document"],
];

// Which screen to show: the server's stage, and how far this page has gone inside it.
export function screenOf(s) {
  const stage = s.desk.setup?.stage;
  if (stage === "welcome") return s.way === "bring" ? "bring" : "welcome";
  if (stage === "team") return s.way === "team" || s.way === "bring" ? s.way : "found";
  if (stage === "connections") return s.way === "board" ? "board" : "connections";
  return stage === "scout" ? "scout" : null;
}
export const inJourney = (desk) => Boolean(desk.setup) && desk.setup.stage !== "workspace";

const main = (s, act, words, id) => button("primary.big", act, s.busy.setup ? "One moment…" : words, { id, off: s.busy.setup }, "next");
const flip = (act, id, on, name, off) => h("button.switch", { type: "button", act, id, role: "switch", "aria-checked": String(Boolean(on)), "aria-label": name, off }, h("span", { "aria-hidden": "true" }), on ? "On" : "Off");
const evidence = (one) => [one.reason && h("p", { dir: "auto" }, unCode(one.reason)), one.quote && h("small.muted", { dir: "auto" }, `"${plain(one.quote)}"`, one.file && ` (${plain(one.file)})`)];

export const teamPart = (s) =>
  h(
    "ul.panel.switches",
    { key: "team" },
    s.desk.setup.team.map((one) => {
      const [, name, what] = AREAS[one.area] ?? ["dot", plain(one.area), ""];
      return h("li", { key: `area-${one.area}` }, h("div", null, h("strong", null, name), h("small.muted", null, what), evidence(one)), flip("team-flip", one.area, s.team[one.area] ?? one.on, name));
    }),
  );

export const connectionsPart = (s) => [
  h(
    "ul.panel.switches",
    { key: "connections" },
    s.desk.setup.connections.map((one) => {
      const [name, what] = LINKS[one.id] ?? [plain(one.id), ""];
      return h("li", { key: `link-${one.id}` }, h("div", null, h("strong", null, name), h("small.muted", null, what), evidence(one), problem(s, `link-${one.id}`)), flip("connection-flip", one.id, one.on, name, s.busy[`link-${one.id}`]));
    }),
  ),
  s.platform &&
    h(
      "ul.panel.rows",
      { key: "platform" },
      s.platform.connections.filter((one) => one.label !== "works_now").map((one) => h("li", null, h("span", null, plain(one.name), one.note && h("small.muted", null, plain(one.note))), tag(one.label))),
    ),
];

const listed = (title, rows) => rows?.length > 0 && h("section", null, h("h2", null, title), h("ul.reasons", null, rows.map((row) => h("li", { dir: "auto" }, plain(row)))));
export function boardPart(s) {
  const { board } = s.desk.setup;
  return (
    board &&
    h(
      "div.board",
      { key: "board" },
      listed("The Board leads", board.leads),
      listed("You decide", board.owner),
      listed("Never without you", board.never),
      board.limits && h("p.muted", null, `Today the agent may still spend ${money(board.limits.desk_usd_left)} of ${money(board.limits.desk_usd)} on AI in this demo.`),
    )
  );
}

const statements = (title, rows) => rows?.length > 0 && h("section", null, h("h2", null, title), h("ul.found", null, rows.map((row) => h("li", null, h("span", { dir: "auto" }, plain(row.text)), h("small.muted", { dir: "auto" }, `"${plain(row.quote)}" (${plain(row.file)})`)))));

const bringBody = (s) => [
  s.desk.files && filesPart(s, "Or your own files"),
  s.desk.files?.length > 0 && h("p.muted", null, "With your own files the scout speaks about your files. The workspace keeps the made-up inbox, orders and website of Desert Rose Trading."),
  s.desk.files?.length > 0 && button("big", "setup-start", s.busy.setup ? "One moment…" : "Scout my files", { id: "files", off: s.busy.setup }, "file"),
];

const SCREENS = {
  welcome: (s) => ({
    title: "Welcome",
    line: "Agent Zaaheen looks at your business, proposes a team for it and starts work when you say yes. It takes about a minute.",
    main: main(s, "way", "Start", "bring"),
  }),
  bring: (s) => ({
    title: "Bring your business",
    line: "The scout reads only what you bring here.",
    main: main(s, "setup-start", "Use the sample business", "sample"),
    body: bringBody(s),
    back: s.desk.setup.stage === "welcome" ? "welcome" : null,
  }),
  scout: (s) => {
    const { scout } = s.desk.setup;
    const failed = scout.state === "failed";
    return {
      title: failed ? "The scout could not finish" : "The scout is reading",
      line: unCode(scout.steps.at(-1)?.text ?? "Opening what you brought"),
      main: failed && main(s, "scout", "Try again"),
      working: !failed,
      body: [trail(scout, SCOUT_STEPS), h("p.muted", null, modelWords(s.desk.model))],
    };
  },
  found: (s) => {
    const { scout } = s.desk.setup;
    const { result } = scout;
    if (!result?.clear)
      return {
        title: "The scout could not tell",
        line: "It did not find enough to say what the business is.",
        main: main(s, "setup-start", "Use the sample business", "sample"),
        body: [result?.missing?.length > 0 && note("warn", "What would help:", h("ul.reasons", null, result.missing.map((one) => h("li", { dir: "auto" }, plain(one))))), bringBody(s), worked(s, trail(scout, SCOUT_STEPS))],
      };
    return {
      title: "What the scout found",
      line: plain(result.business?.text),
      main: main(s, "way", "See your team", "team"),
      body: [
        statements("What needs doing", result.needs),
        statements("What it runs on", result.runs_on),
        result.missing?.length > 0 && note("warn", "It could not find:", h("ul.reasons", null, result.missing.map((one) => h("li", { dir: "auto" }, plain(one))))),
        worked(s, trail(scout, SCOUT_STEPS), result.dropped > 0 && h("p.muted", null, `${result.dropped} left out, because the words could not be found in the documents.`)),
      ],
    };
  },
  team: (s) => ({
    title: "Your team",
    line: "Each area is here for a reason the scout found. This is your first yes.",
    main: button("primary.big", "setup-team", s.busy.setup ? "One moment…" : "Approve this team", { off: s.busy.setup || !s.desk.setup.team.some((one) => s.team[one.area] ?? one.on) }, "approve"),
    body: teamPart(s),
    back: "found",
  }),
  connections: (s) => {
    const off = s.desk.setup.connections.some((one) => !one.on);
    return {
      title: "Connections",
      line: "What your business runs on. In this demo these are samples, and nobody asks for a key or a password.",
      main: off ? main(s, "connect-all", "Connect all and continue") : main(s, "way", "Continue", "board"),
      body: [connectionsPart(s), off && button("", "way", "Continue with only these", { id: "board" })],
    };
  },
  board: (s) => ({ title: "Your Board", line: "Who decides what, before anyone starts.", main: main(s, "setup-finish", "Go to the workspace"), body: boardPart(s), back: "connections" }),
};

export function journeyView(s) {
  const screen = screenOf(s) ?? "welcome";
  const { title, line, main: next, body, back, working } = SCREENS[screen](s);
  return h(
    "div.journey",
    { key: "journey" },
    h("header.top", { key: "top" }, h("div.logo", null, brandMark(), h("span", null, "Agent Zaaheen")), themeButton(s), h("div.top-actions", null, button("ghost", "signout", "Sign out"))),
    s.lost && h("div.banner.alert", { key: "lost", role: "alert" }, icon("warn"), h("p", null, h("strong", null, "Connection lost."), " Trying again by itself.")),
    (s.desk.fake_model || s.fakeModel) && h("div.banner.warn", { key: "fake", role: "note" }, icon("warn"), h("p", null, h("strong", null, "Practice mode: no AI model is connected."), " A stand-in with fixed answers is replying.")),
    h(
      "main.plain-page",
      { key: `screen-${screen}` },
      h("section.goal", null, h("h1", { domId: "step-title", tabindex: "-1" }, working && h("span.pip", { "aria-hidden": "true" }), title), h("p", { dir: "auto" }, line), next),
      problem(s, "setup"),
      body,
      h("footer.row", null, back && button("ghost", "way", "Back", { id: back }, "back"), button("ghost", "setup-skip", "Skip to the workspace", { off: s.busy.setup })),
    ),
  );
}

// The same three choices, later on, in the workspace.
export function setupPage(s) {
  const changed = s.desk.setup.team.some((one) => s.team[one.area] !== undefined && s.team[one.area] !== one.on);
  return h(
    "div.plain-page",
    { key: "setup" },
    h("section", null, h("h1", { domId: "team" }, "Your team"), h("p.muted", null, "An area that is off does no work tonight."), teamPart(s), changed && button("primary", "setup-team", s.busy.setup ? "One moment…" : "Approve this team", { off: s.busy.setup }, "approve"), problem(s, "setup")),
    h("section", null, h("h2", { domId: "connections" }, "Connections"), connectionsPart(s)),
    h("section", { domId: "board" }, h("h2", null, "Your Board"), boardPart(s)),
  );
}

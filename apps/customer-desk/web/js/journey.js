// The way in: welcome, bring your business, scout, team, connections, Board, then Today.
// The server keeps the stage; "bring", "found" and "board" are steps of this page inside a stage.
import { brandMark, h } from "./dom.js";
import { filesPart } from "./pages.js";
import { button, fold, problem, say, steps, tag, themeButton } from "./parts.js";
import { previewPage } from "./previews.js";
import { boardPart, connectionsPart, suggestedRows, teamSwitches } from "./team.js";
import { modelWords, notYet, plain, unCode } from "./words.js";

export function screenOf(s) {
  const stage = s.desk.setup?.stage;
  if (stage === "welcome") return s.way === "bring" ? "bring" : "welcome";
  if (stage === "team") return ["team", "bring", "preview"].includes(s.way) ? s.way : "found";
  if (stage === "connections") return s.way === "board" ? "board" : "connections";
  return stage === "scout" ? "scout" : null;
}
export const inJourney = (desk) => Boolean(desk.setup) && desk.setup.stage !== "workspace";

const main = (s, act, words, id) => button("btn", act, s.busy.setup ? "One moment…" : words, { id, off: s.busy.setup });
const list = (title, rows) => rows?.length > 0 && h("section", null, h("h2", null, title), h("ul", null, rows.map((one) => h("li", null, h("p", { dir: "auto" }, plain(one.text)), h("small", { dir: "auto" }, `"${plain(one.quote)}", ${plain(one.file)}`)))));
const missing = (rows) => rows?.length > 0 && h("ul", null, rows.map((one) => h("li", { dir: "auto" }, plain(one))));
const how = (s, scout) => fold(s, "scout", "How I found this", steps(scout), scout.result?.dropped > 0 && h("p.small", null, `${scout.result.dropped} left out, because I could not find the words in what you brought.`), !s.desk.fake_model && h("p.small", null, modelWords(s.desk.model)));

function ways(s) {
  const files = s.desk.files ?? [];
  return [
    s.desk.files &&
      h(
        "section.card.way",
        { key: "own" },
        h("h2", null, "Your own files"),
        h("p", null, "A price list, notes, a page about your business. I speak about what you bring; the inbox, orders and website stay the made-up ones."),
        filesPart(s, { sample: false }),
        files.length > 0 && h("div.act", null, button("quiet.strong", "setup-start", "Look at my files", { id: "files", off: s.busy.setup })),
      ),
    s.platform?.repository
      ? h(
          "form.card.way",
          { key: "repository", act: "bring-repository", novalidate: true },
          h("h2", null, "A public GitHub project"),
          h("p", null, "I read a few of its files, once. No sign-in, and private projects cannot be read."),
          h("label", null, "Owner and name", h("input.line", { domId: "repository", autocomplete: "off", spellcheck: "false", autocapitalize: "none", placeholder: "owner/name", maxlength: "200", value: s.ask.repository, act: "typed", id: "ask.repository" })),
          h("div.act", null, h("button.quiet.strong", { type: "submit", off: s.busy.setup }, s.busy.setup ? "One moment…" : "Look at this project")),
        )
      : h("section.card.way.later", { key: "repository" }, h("h2", null, "A public GitHub project"), tag("being_built")),
  ];
}

const SCREENS = {
  welcome: (s) => ({
    title: "Hello. I am Agent Zaaheen.",
    line: "I look after your business while you sleep: one person, a team or a whole company. First I look at what you do, then I suggest a team, and I start when you say yes. It takes about a minute.",
    main: main(s, "way", "Start", "bring"),
  }),
  bring: (s) => ({
    title: "Which business shall I look after?",
    line: "The quickest way is our sample business, Desert Rose Trading. It has an inbox, an order book and a website.",
    main: main(s, "setup-start", "Use the sample business", "sample"),
    body: fold(s, "ways", "Bring your own instead", ways(s)),
    back: s.desk.setup.stage === "welcome" ? "welcome" : "found",
  }),
  scout: (s) => {
    const { scout } = s.desk.setup;
    const failed = scout.state === "failed";
    return {
      title: failed ? "I could not finish looking." : "I am looking at your business.",
      line: failed ? unCode(scout.steps.at(-1)?.text ?? "Please try again.") : "I read what you brought, and I say only what I can find in it.",
      main: failed && main(s, "scout", "Try again"),
      body: !failed && h("div.card.letter", { key: "looking" }, h("div.text", null, h("p", { "aria-live": "polite" }, h("span.pip", { "aria-hidden": "true" }), unCode(scout.steps.at(-1)?.text ?? "Opening it")))),
    };
  },
  found: (s) => {
    const { scout } = s.desk.setup;
    const { result } = scout;
    if (!result?.clear)
      return {
        title: "I cannot tell what this business does.",
        line: "I would rather say so than guess.",
        main: main(s, "setup-start", "Use the sample business", "sample"),
        body: [result?.missing?.length > 0 && h("article.card.found", { key: "missing" }, h("section", null, h("h2", null, "This would help me"), missing(result.missing))), fold(s, "ways", "Bring something else", ways(s)), how(s, scout)],
      };
    const seen = h("article.card.found", { key: "found" }, list("What needs doing", result.needs), list("What it runs on", result.runs_on), result.missing?.length > 0 && h("section", null, h("h2", null, "What I could not find"), missing(result.missing)));
    // A business the demo has no working area for: first what I understood and would do, then the way on.
    if (result.no_working_area) {
      const would = suggestedRows(s);
      return {
        title: "This is what I see.",
        line: plain(result.business?.text),
        main: main(s, "setup-skip", "Go on with the sample business"),
        second: button("quiet", "way", "Choose a team anyway", { id: "team" }),
        body: [
          would.length > 0 ? [h("h2.lead-in", { key: "would-title" }, "What I would do for it"), h("ul.card.suggested", { key: "would" }, would)] : seen,
          say("no-area", h("p", null, notYet(s.desk.setup.suggested ?? []))),
          would.length > 0 && fold(s, "seen", "What else I found", seen),
          how(s, scout),
        ],
      };
    }
    return { title: "This is what I see.", line: plain(result.business?.text), main: main(s, "way", "Show me the team", "team"), body: [seen, how(s, scout)] };
  },
  team: (s) => ({
    title: s.desk.setup.scout.result?.no_working_area ? "Choose your team." : "This is the team I suggest.",
    line: s.desk.setup.scout.result?.no_working_area
      ? "These areas work in this demo. Switch on what you would like to see. This is your first yes."
      : "Each area is here for a reason. Switch off what you do not want. This is your first yes.",
    main: button("btn", "setup-team", s.busy.setup ? "One moment…" : "Yes, this is my team", { off: s.busy.setup || !s.desk.setup.team.some((one) => s.team[one.area] ?? one.on) }),
    body: [
      h("ul.card.switches", { key: "team" }, teamSwitches(s, { reasons: true })),
      s.desk.setup.suggested?.length > 0 && [h("h2.lead-in", { key: "also-title" }, "I would also suggest"), h("ul.card.suggested", { key: "also" }, suggestedRows(s))],
    ],
    back: "found",
  }),
  preview: () => ({}),
  connections: (s) => {
    const off = s.desk.setup.connections.some((one) => !one.on);
    return {
      title: "What may I work with?",
      line: "In this demo these are samples, and I never ask for a key or a password.",
      main: off ? main(s, "connect-all", "Connect all four") : main(s, "way", "Go on", "board"),
      second: off && s.desk.setup.connections.some((one) => one.on) && button("quiet", "way", "Only the ones that are on", { id: "board" }),
      body: connectionsPart(s),
    };
  },
  board: (s) => ({ title: "You have the last word.", line: "This is who decides what. After this I am ready to start.", main: main(s, "setup-finish", "Open my workspace"), body: s.desk.setup.board && boardPart(s), back: "connections" }),
};

export function journeyView(s) {
  const screen = screenOf(s) ?? "welcome";
  const { title, line, main: next, second, body, back } = SCREENS[screen](s);
  return h(
    "div.door.wide",
    { key: "journey" },
    h("header", null, h("div.name", null, brandMark(), "Agent Zaaheen"), button("quiet", "setup-skip", "Skip", { off: s.busy.setup, "aria-label": "Skip to the workspace" })),
    screen === "welcome"
      ? h("main", { key: "screen-welcome" }, h("h1", { domId: "step-title", tabindex: "-1" }, title), h("p", null, line), problem(s, "setup"), h("div.act", null, next))
      : h(
      "main.thread",
      { key: `screen-${screen}` },
      s.lost && h("p.trouble", { role: "alert" }, "The connection is lost. I am trying again by myself."),
      screen === "preview" ? previewPage(s) : [
      say("title", h("h1", { domId: "step-title", tabindex: "-1" }, title), h("p", { dir: "auto" }, line)),
      body,
      problem(s, "setup"),
      h("div.act", { key: "act" }, next, second, back && button("quiet", "way", "Back", { id: back })),
      ],
    ),
    h("footer.foot", null, h("span", null, "Sample data. Desert Rose Trading is made up."), h("span", null, button("mode", "signout", "Sign out"), themeButton(s))),
  );
}

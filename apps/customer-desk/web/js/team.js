// Your team: Agent Zaaheen and the areas it leads, the whole platform with an honest tag on each part.
// Connections, the Board, what was learned and the previews open from here.
import { brandMark, h } from "./dom.js";
import { button, flip, fold, problem, row, say, tag } from "./parts.js";
import { PREVIEWS } from "./previews.js";
import { lessonCard } from "./talk.js";
import { money, plain, unCode } from "./words.js";

const WORKS = [
  { id: "customers", name: "Customers", what: "Reads every email, looks facts up and writes replies." },
  { id: "website", name: "Website", what: "Reads your website, tries its links and compares its prices." },
  { id: "marketing", name: "Marketing", what: "Writes a short post from your own facts." },
  { id: "analytics", name: "Analytics", what: "Writes the morning report." },
].map((one) => ({ ...one, label: "works_now" }));
const LINKS = { mailbox: ["Mailbox", "The sample inbox"], website: ["Website", "The made-up website"], orders: ["Orders", "The sample order book"], price_list: ["Price list", "The sample list, or your own file"] };

// The server's table says what works, what is in progress and what comes next; without it our own words stand.
export const areas = (s) => s.platform?.areas ?? [...WORKS, ...PREVIEWS.map((one) => ({ id: one.id, name: one.name, what: one.line, label: one.status }))];
const back = () => button("more", "page", "Back to your team", { id: "team" });
const evidence = (one) => [one.reason && h("p", { dir: "auto" }, unCode(one.reason)), one.quote && h("small", { dir: "auto" }, `"${plain(one.quote)}"`, one.file && `, ${plain(one.file)}`)];

// The areas that work here, each with its switch. On the way in the scout's reasons stand beside them.
export const teamSwitches = (s, { reasons = false } = {}) =>
  s.desk.setup.team.map((one) => {
    const area = areas(s).find((known) => known.id === one.area) ?? { name: plain(one.area) };
    return h("li", { key: `area-${one.area}` }, h("div", null, h("strong", null, plain(area.name)), h("p", null, plain(area.what)), reasons && evidence(one)), !reasons && tag("works_now"), flip("team-flip", one.area, s.team[one.area] ?? one.on, plain(area.name), s.busy.setup));
  });

// Areas the scout would also give work to, though they do not run in this demo yet. No switch: a row
// opens the area's preview, and its tag says how far it is.
export const suggestedRows = (s) =>
  (s.desk.setup.suggested ?? []).map((one) => {
    const area = areas(s).find((known) => known.id === one.area) ?? { name: plain(one.area).replaceAll("_", " ") };
    const inside = [h("div", null, h("strong", null, plain(area.name)), evidence(one)), tag(one.label)];
    return h("li", { key: `suggested-${one.area}` }, PREVIEWS.some((known) => known.id === one.area) ? h("button", { type: "button", act: "preview", id: one.area }, inside, h("em", null, "Preview")) : h("div.still", null, inside));
  });

export function teamPage(s) {
  const rest = areas(s).filter((one) => one.label !== "works_now");
  return [
    say("title", h("h1", { tabindex: "-1" }, "Your team"), h("p", null, "I lead every area, check its work and bring it to you. You decide which areas work for you.")),
    h(
      "section.card.crew",
      { key: "crew" },
      h("div.lead", null, brandMark(), h("div", null, h("strong", null, "Agent Zaaheen"), h("p", null, "Leads the team"))),
      h(
        "ul",
        null,
        s.desk.setup ? teamSwitches(s) : WORKS.map((one) => h("li", null, h("div", null, h("strong", null, one.name), h("p", null, one.what)), tag(one.label))),
        rest.map((one) => h("li", { key: `area-${one.id}` }, h("div", null, h("strong", null, plain(one.name)), h("p", null, plain(one.what))), tag(one.label), PREVIEWS.some((known) => known.id === one.id) && button("quiet", "preview", "Preview", { id: one.id, "aria-label": `Preview: ${plain(one.name)}` }))),
      ),
    ),
    problem(s, "setup"),
    h(
      "ul.card.rows",
      { key: "more" },
      s.desk.setup && row("page", "connections", "Connections", "What your business runs on", ""),
      s.desk.setup?.board && row("page", "board", "Your Board", "Who decides what", ""),
      row("page", "lessons", "What I learned", "Only what you said yes to", s.desk.lessons.length ? String(s.desk.lessons.length) : ""),
    ),
  ];
}

export function connectionsPart(s) {
  const others = s.platform?.connections.filter((one) => one.label !== "works_now") ?? [];
  return [
    h(
      "ul.card.switches",
      { key: "connections" },
      s.desk.setup.connections.map((one) => {
        const [name, what] = LINKS[one.id] ?? [plain(one.id), ""];
        return h("li", { key: `link-${one.id}` }, h("div", null, h("strong", null, name), h("p", null, what), problem(s, `link-${one.id}`)), tag("works_now"), flip("connection-flip", one.id, one.on, name, s.busy[`link-${one.id}`]));
      }),
    ),
    others.length > 0 && fold(s, "others", "What else the platform connects to", h("ul.tagged", null, others.map((one) => h("li", null, h("span", null, plain(one.name)), tag(one.label)))), h("p.small", null, "These are not connected in this demo.")),
  ];
}
export const connectionsPage = (s) => [say("title", h("h1", { tabindex: "-1" }, "Connections"), h("p", null, "What your business runs on. In this demo these are samples, and I never ask for a key or a password.")), connectionsPart(s), back()];

const listed = (title, lines) => lines?.length > 0 && h("section", null, h("h2", null, title), h("ul", null, lines.map((line) => h("li", null, plain(line)))));
export function boardPart(s) {
  const { board } = s.desk.setup;
  return [
    h("article.card.board", { key: "board" }, listed("You decide", board.owner), listed("The Board checks", board.leads), listed("Never without you", board.never)),
    board.limits && fold(s, "limits", "What I may spend", h("p", null, `${money(board.limits.desk_usd)} on AI in this demo, ${money(board.limits.desk_usd_left)} of it is left. At the limit I stop and tell you.`)),
  ];
}
export const boardPage = (s) => [say("title", h("h1", { tabindex: "-1" }, "Your Board"), h("p", null, "Who decides what. You always have the last word.")), boardPart(s), back()];

export function lessonsPage(s) {
  const order = { proposed: 0, active: 1, off: 2 };
  const { lessons } = s.desk;
  return [
    say("title", h("h1", { tabindex: "-1" }, "What I learned"), h("p", null, lessons.length ? "I learn only what you accept, and you can switch each one off." : "Nothing yet. Mark three emails from the same sender as not important, and I will suggest something to learn.")),
    [...lessons].sort((a, b) => (order[a.state] ?? 3) - (order[b.state] ?? 3)).map((lesson) => lessonCard(s, lesson)),
    lessons.length === 0 && h("div.act", { key: "act" }, button("quiet", "page", "Go to the emails", { id: "emails" })),
    back(),
  ];
}

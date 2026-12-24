// The pieces every screen is made of. The look is "Conversation first": the agent speaks, and work
// arrives as cards inside what it says.
import { h, icon } from "./dom.js";
import { BY, dayWords, fact, money, person, plain, seconds, stepDetail, unCode, when } from "./words.js";

const PASSKEY = "In a customer's own install, this step needs a passkey.";

export const button = (kind, act, words, extra = {}) => h(`button.${kind || "quiet"}`, { type: "button", act, ...extra }, words);
export const say = (key, ...inside) => h("div.say", { key }, inside);
export const problem = (s, where) => s.problems[where] && h("p.trouble", { role: "alert", key: `trouble-${where}` }, s.problems[where]);

// The three tags, the same everywhere: a word and a shape, never colour alone.
const TAG = { works_now: ["Already working", "full"], being_built: ["In progress", "half"], planned: ["Coming next", "ring"] };
export const tag = (status) => TAG[status] && h(`span.tag.${status}`, null, icon(TAG[status][1]), TAG[status][0]);

// Everything somebody may want to know but does not need: closed until they ask.
export const fold = (s, id, words, ...inside) =>
  h(
    "div.fold",
    { key: `fold-${id}` },
    h("button.more", { type: "button", act: "fold", id, "aria-expanded": String(Boolean(s.open[id])) }, words),
    s.open[id] && h("div.inside", null, inside),
  );

// A row that leads somewhere: a name, one soft line, and a word at the end.
export const row = (act, id, name, line, end, extra = {}) =>
  h("li", { key: `row-${act}-${id}`, class: extra.class ?? "" }, h("button.row", { type: "button", act, id, "aria-current": extra.current ? "true" : null }, h("strong", null, h("bdi", null, name)), h("span", { dir: "auto" }, line), end && (typeof end === "string" ? h("em", null, end) : end)));

export const flip = (act, id, on, name, off) =>
  h("button.switch", { type: "button", act, id, role: "switch", "aria-checked": String(Boolean(on)), "aria-label": name, off }, h("span", { "aria-hidden": "true" }), on ? "On" : "Off");

export const themeButton = (s) => button("mode", "theme", s.theme === "dark" ? "Light mode" : "Dark mode");
export const outside = (href, words) => /^\/(?!\/)/.test(plain(href)) && h("a.quiet", { href, target: "_blank", rel: "noopener" }, words, h("span.sr", null, " (opens in a new tab)"));

// What was done, step by step, with who did it; time and cost come last and small.
export const steps = (job) => [
  h("ol.steps", null, (job.steps ?? []).map((step, i) => h("li", { key: `step-${i}` }, h("span", null, unCode(step.text)), step.detail && h("small", { dir: "auto" }, stepDetail(step)), h("small.by", { title: when(step.at) }, BY[step.by] ?? plain(step.by))))),
  typeof job.seconds === "number" && job.state !== "working" && h("p.small", null, `${seconds(job.seconds)}, ${money(job.cost_usd)}`),
];

export const beforeAfter = (before, after) =>
  h("dl.swap", null, h("div", null, h("dt", null, "Now"), h("dd", { dir: "auto" }, plain(before) || "Nothing")), h("div", null, h("dt", null, "After your yes"), h("dd", { dir: "auto" }, plain(after) || "Removed")));

const actionWords = (action) => plain(action.label) || `${plain(action.kind).replaceAll("_", " ")}: order ${plain(action.order)}, ${dayWords(action.value)}`;

// What a yes does, in one sentence. Nothing else happens.
export function effect(proposal) {
  if (proposal.kind === "site_change") return "Your yes makes this one change on the website. Then I read the page again to be sure.";
  if (proposal.kind === "post") return "Your yes puts it on the news page of the website.";
  return proposal.action ? `Your yes also changes the order: ${actionWords(proposal.action)}.` : null;
}

export const EDIT_MAX = 1500;

const words = {
  reply: { yes: ["Approve and send", "Sending…"] },
  site_change: { yes: ["Approve this fix", "Changing the page…"] },
  post: { yes: ["Approve and publish", "Publishing…"] },
};

// The card a yes is given on: the exact text, what a yes does, and one main button.
export function approval(s, proposal, { title, to, how, again }) {
  const { id } = proposal;
  const kind = words[proposal.kind] ? proposal.kind : "reply";
  const [editing, turning, busy] = [s.edits[id], s.turning[id], s.busy[id]];
  const over = [...(editing ?? "")].length - EDIT_MAX;
  const does = effect(proposal);
  let choices;
  if (turning !== undefined)
    choices = h(
      "div.ask-why",
      { key: "turning" },
      h("label", { for: `reason-${id}` }, "Why not? You may leave this empty."),
      h("input.line", { domId: `reason-${id}`, dir: "auto", maxlength: "300", value: turning, act: "typed", id: `turning.${id}` }),
      h("div.act", null, button("btn", "turn-down-yes", busy ? "One moment…" : "Turn it down", { id, off: busy }), button("quiet", "turn-down-no", "Go back", { id })),
    );
  else if (editing !== undefined) choices = h("div.act", { key: "saving" }, button("btn", "edit-save", busy ? "Saving…" : "Save my words", { id, off: busy || !editing.trim() || over > 0 }), button("quiet", "edit-cancel", "Go back", { id }));
  else
    choices = h(
      "div.act",
      { key: "buttons" },
      button("btn", "approve", busy ? words[kind].yes[1] : words[kind].yes[0], { id, off: busy, "data-digest": proposal.digest }),
      (proposal.can_edit ?? kind !== "site_change") && button("quiet", "edit", "Change it", { id, off: busy }),
      button("quiet", "turn-down", "Turn it down", { id, off: busy }),
    );
  return h(
    "article.card.letter",
    { key: `card-${id}`, "aria-labelledby": `title-${id}` },
    h("header", null, h("h2", { domId: `title-${id}`, tabindex: "-1", dir: "auto" }, title), to && h("p", null, to)),
    kind === "site_change"
      ? beforeAfter(proposal.change?.before, proposal.change?.after)
      : editing === undefined
        ? h("div.text", { key: "text", dir: "auto" }, proposal.body)
        : h("div.editing", { key: "editing" }, h("label.sr", { for: `edit-${id}` }, "Your words"), h("textarea", { domId: `edit-${id}`, dir: "auto", rows: "9", "aria-invalid": over > 0 ? "true" : null, "aria-describedby": `length-${id}`, value: editing, act: "typed", id: `edits.${id}` }), h("p.small", { domId: `length-${id}`, class: over > 0 ? "trouble" : "" }, over > 0 ? `${over} characters too long. The most is 1,500.` : over > -200 ? `${-over} characters left.` : "")),
    h(
      "div.why",
      { key: "why" },
      does && h("p", null, does),
      fold(s, `how-${id}`, "How I wrote this", proposal.facts?.length > 0 && [h("p", null, "I used these facts:"), h("ul", null, proposal.facts.map((one) => h("li", { dir: "auto" }, fact(one))))], how, again),
    ),
    problem(s, id),
    h("div.choices", { key: "choices" }, choices, h("p.passkey", null, PASSKEY)),
  );
}

// Who a letter goes to: the name they wrote under, and always the real address. A name can say anything.
export const recipient = (name, address) => {
  const real = person(address).address || plain(address);
  return ["To ", h("bdi", null, name || real), name && name !== real && [", ", h("bdi.address", null, real)]];
};

export const nameOf = (value) => person(value).name;

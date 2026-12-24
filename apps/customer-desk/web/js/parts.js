// The pieces every screen is made of: buttons, state marks, notes, the agent's steps and the approval card.
import { h, icon } from "./dom.js";
import { BY, count, dayWords, fact, modelWords, money, person, plain, seconds, stepDetail, unCode, when } from "./words.js";

const PASSKEY = "In a customer's own install this step needs a passkey.";

export const button = (kind, act, words, extra = {}, iconName) =>
  h(`button.btn${kind ? `.${kind}` : ""}`, { type: "button", act, ...extra }, iconName && icon(iconName), words);
export const chip = (tone, iconName, words) => h(`span.chip.${tone}`, null, icon(iconName), words);
export const note = (tone, words, ...more) =>
  h(`div.note.${tone}`, { role: tone === "alert" ? "alert" : null }, icon(tone === "plain" ? "check" : "warn"), h("div", null, h("p", null, words), more));
export const problem = (s, where) => (s.problems[where] ? note("alert", s.problems[where]) : null);
export const pageHead = (title, words, ...more) => h("header.page-head", null, h("h2", null, title), h("p", null, words), more);
export const cssState = (state) => String(state).replace(/[^a-z_]/g, "-");
const byClass = (by) => (by === "you" ? "you" : by === "code" ? "code" : "agent");
export const whoDid = (by, at) => h(`small.by.${byClass(by)}`, { title: at ? when(at) : null }, BY[by] ?? plain(by));

// The three tags, the same everywhere: a word and a shape, never colour alone.
const TAG = { works_now: ["Already working", "full"], being_built: ["In progress", "half"], planned: ["Coming next", "ring"] };
export const tag = (status) => h(`span.status.${cssState(status)}`, null, icon(TAG[status][1]), TAG[status][0]);

// Not in practice mode: the banner has just said that no AI is answering.
export function modelLine(s) {
  const words = modelWords(s.desk.model);
  if (!words || s.desk.fake_model || s.fakeModel) return null;
  const name = plain(s.desk.model.label);
  return h("p.model", { key: "model" }, name && [h("bdi", null, name), ". "], words);
}

export const meter = (name, value) => h("div", null, h("dt", null, name), h("dd", null, value));

// What the agent did, step by step. `job` is an email or one of the night's jobs: both have steps, time and cost.
export function trail(job, expected) {
  const steps = job.steps ?? [];
  const working = job.state === "working";
  return h(
    "section.trail",
    { key: "trail", "aria-label": "What the agent did" },
    h(
      "div.panel-head",
      null,
      h("h3", null, working ? "What the agent is doing" : steps.length ? "What the agent did" : "What the agent will do"),
      !working && steps.length > 0 && h("p.cost", null, h("span", null, seconds(job.seconds)), h("span", null, money(job.cost_usd))),
    ),
    steps.length === 0
      ? h("ol.steps.expected", { key: "expected" }, expected.map(([kind, words]) => h("li", null, h("span.node", null, icon(kind)), h("p", null, words))))
      : h(
          "ol.steps",
          { key: "steps", class: working ? "live" : "" },
          steps.map((step, i) =>
            h(
              "li",
              { key: `step-${i}`, "data-kind": step.kind, class: working && i === steps.length - 1 ? "now" : "" },
              h("span.node", null, icon(step.kind)),
              h("div", null, h("p.did", null, h("span", { title: step.text }, unCode(step.text)), whoDid(step.by, step.at)), step.detail && h("p.more", null, stepDetail(step))),
            ),
          ),
        ),
    working && h("p.thinking", { key: "thinking" }, h("span.pip", { "aria-hidden": "true" }), "Working"),
  );
}

const actionWords = (action) => plain(action.label) || `${plain(action.kind).replaceAll("_", " ")}: order ${plain(action.order)}, ${dayWords(action.value)}`;

// What each kind of approval is called, and what a yes does. Nothing else happens.
function terms(proposal) {
  if (proposal.kind === "site_change")
    return {
      title: plain(proposal.change?.what) || "A fix for the website",
      envelope: [["Page", plain(proposal.change?.page_title) || plain(proposal.change?.page)]],
      yes: ["Approve this fix", "Changing the page…", "approve"],
      effects: [
        ["act", "This one change is made on the made-up website"],
        ["check", "The page is read again, to be sure it is right"],
      ],
    };
  if (proposal.kind === "post")
    return {
      title: "Post ready for your yes",
      envelope: [["Title", proposal.subject]],
      yes: ["Approve and publish", "Publishing…", "send"],
      effects: [["send", "The post appears on the made-up website, under News"]],
    };
  const to = person(proposal.to);
  return {
    title: "Reply ready for your yes",
    envelope: [
      ["To", to.address || to.name],
      ["Subject", proposal.subject],
    ],
    yes: ["Approve and send", "Sending…", "send"],
    effects: [["send", `This reply goes to ${to.address || to.name}`], proposal.action && ["act", actionWords(proposal.action)]].filter(Boolean),
  };
}

export const beforeAfter = (before, after) =>
  h(
    "dl.swap",
    null,
    h("div.before", null, h("dt", null, "Now"), h("dd", { dir: "auto" }, plain(before) || "Nothing")),
    h("div.after", null, h("dt", null, "After"), h("dd", { dir: "auto" }, plain(after) || "Removed")),
  );

export const facts = (proposal) =>
  proposal.facts?.length > 0 &&
  h("div.facts", { key: "facts" }, h("h4", null, "Facts it used"), h("ul", null, proposal.facts.map((one) => h("li", null, icon("approve"), h("span", null, fact(one))))));

// The one moment that matters: exactly what will happen, the facts behind it, and a yes.
export function approval(s, proposal, { again = null, main = true, showFacts = true } = {}) {
  const { id } = proposal;
  const editing = s.edits[id];
  const turning = s.turning[id];
  const busy = s.busy[id];
  const { title, envelope, yes, effects } = terms(proposal);
  const words =
    editing === undefined
      ? h("div.letter", { key: "text", dir: "auto" }, proposal.body)
      : h(
          "div.editing",
          { key: "editing" },
          h("label", { for: `edit-${id}` }, "Change the text"),
          h("textarea", { domId: `edit-${id}`, dir: "auto", rows: "9", value: editing, act: "typed", id: `edits.${id}` }),
        );
  let choices;
  if (turning !== undefined)
    choices = h(
      "div.turning",
      { key: "turning" },
      h("label", { for: `reason-${id}` }, "Why turn it down? (optional)"),
      h("input", { domId: `reason-${id}`, dir: "auto", maxlength: "300", value: turning, act: "typed", id: `turning.${id}` }),
      h("div.row", null, button("danger", "turn-down-yes", busy ? "Turning down…" : "Turn it down", { id, off: busy }), button("", "turn-down-no", "Go back", { id })),
    );
  else if (editing !== undefined)
    choices = h("div.row", { key: "saving" }, button("primary", "edit-save", busy ? "Saving…" : "Save my changes", { id, off: busy || !editing.trim() }), button("", "edit-cancel", "Cancel", { id }));
  else
    choices = h(
      "div.row",
      { key: "choices" },
      button(main ? "primary.big" : "big", "approve", busy ? yes[1] : yes[0], { id, off: busy }, yes[2]),
      (proposal.can_edit ?? proposal.kind !== "site_change") && button("", "edit", "Edit", { id, off: busy }, "draft"),
      button("", "turn-down", "Turn down", { id, off: busy }),
      again,
    );
  return h(
    "section.panel.reply",
    { key: `card-${id}`, "aria-labelledby": `title-${id}` },
    h(
      "header",
      null,
      h("h3", { domId: `title-${id}` }, title),
      h("dl.envelope", null, envelope.map(([name, value]) => h("div", null, h("dt", null, name), h("dd", null, h("bdi", null, value))))),
    ),
    h("div.evidence", { key: "evidence" }, proposal.kind === "site_change" ? beforeAfter(proposal.change?.before, proposal.change?.after) : words, showFacts && facts(proposal)),
    h(
      "footer.decide",
      { key: "decide" },
      problem(s, id),
      h("div.effect", { key: "effect" }, h("h4", null, "When you approve"), h("ul", null, effects.map(([kind, does]) => h("li", null, icon(kind), h("span", null, does))))),
      choices,
      h("p.passkey", null, PASSKEY),
    ),
  );
}

// Steps, time, cost and facts: one link, closed until somebody asks.
export const worked = (s, ...inside) => [
  button("link", "details", s.details ? "Hide how it worked" : "See how it worked", { "aria-expanded": String(s.details), "aria-controls": "worked" }),
  s.details && h("div.worked", { domId: "worked", key: "worked" }, inside),
];

export const waits = (n, one, many) => `${count(n, one, many)} ${n === 1 ? "waits" : "wait"} for your yes`;

export const themeButton = (s) => button("ghost.theme", "theme", s.theme === "dark" ? "Light mode" : "Dark mode", {}, s.theme === "dark" ? "sun" : "moon");

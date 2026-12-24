// "Ask Agent Zaaheen". The chat answers and can start work; it can never say yes for the owner, so an
// answer only ever links to the place where the owner presses the button.
import { h, icon } from "./dom.js";
import { button, problem, tag } from "./parts.js";
import { count, explain, jobs, money, plain, seconds } from "./words.js";

const JOB = { inbox: "the inbox", website: "the website", content: "a post", report: "the report", customers: "the inbox", marketing: "a post", analytics: "the report" };
const PLACE = {
  home: "Tonight's work", customers: "the inbox", sent: "the customer's inbox", orders: "the orders", website: "the website", marketing: "marketing", report: "the report",
  files: "your files", lessons: "the lessons", team: "your team", connections: "the connections", board: "your Board", history: "the history",
};

function actionPart(s, { action }) {
  if (!action) return null;
  if (action.kind === "started") {
    const working = jobs(s.desk).find((job) => job.state === "working");
    return h("p.muted", null, s.desk.running ? `At work${working ? `: ${working.name}` : ""}.` : `Started ${(action.jobs ?? []).map((job) => JOB[job] ?? plain(job)).join(", ")}. It has finished.`);
  }
  if (action.kind === "preparing") return button("small", "follow-link", "Open the email", { id: `email:${action.email_id}` }, "next");
  if (action.kind === "open") return button("small", "go", `Open ${PLACE[action.screen] ?? "it"}`, { id: `${action.screen}:${action.id ?? ""}` }, "next");
  if (action.kind === "offer")
    return action.email_id
      ? button("small", "prepare", "Prepare the reply", { id: action.email_id, off: s.desk.running || s.busy[action.email_id] }, "draft")
      : button("small", "offer", `Start ${JOB[action.job] ?? "it"}`, { id: JSON.stringify({ job: action.job, topic: action.topic }), off: s.desk.running || s.busy.run }, "play");
  if (action.kind === "refused") return h("p.said", null, explain({ code: action.code }));
  return null;
}

const message = (s, one) =>
  h(
    "li",
    { key: `chat-${one.id}`, class: one.by === "you" ? "mine" : "theirs" },
    h("strong.sr", null, one.by === "you" ? "You: " : "Agent Zaaheen: "),
    one.state === "thinking" ? h("p.muted", null, h("span.pip", { "aria-hidden": "true" }), "Thinking") : h("p.words", { dir: "auto" }, plain(one.text) || (one.state === "failed" ? "No answer came. Ask again." : "")),
    one.state !== "thinking" && actionPart(s, one),
    one.sources?.length > 0 && h("p.sources", null, "From: ", one.sources.map((source, i) => [i > 0 && ", ", source.link ? button("link", "follow-link", plain(source.text), { id: `${source.link.kind}:${source.link.id ?? ""}` }) : plain(source.text)])),
    one.by === "agent" && one.model && one.state !== "thinking" && h("p.sources", null, [s.desk.fake_model ? "Scripted answer, not a real AI" : plain(one.model), typeof one.seconds === "number" && seconds(one.seconds), typeof one.cost_usd === "number" && money(one.cost_usd)].filter(Boolean).join(", ")),
  );

function modelChoice(s) {
  const { models = [] } = s.desk.chat;
  const chosen = models.find((one) => one.id === s.chat.model) ?? models.find((one) => one.chosen);
  if (models.length === 0) return null;
  return [
    button("link", "models", `Answered by ${plain(chosen?.name) || "the AI"}`, { "aria-expanded": String(s.chat.models) }),
    s.chat.models &&
      h(
        "ul.panel.rows.models",
        { key: "models" },
        models.map((one) =>
          h("li", null, h("span", null, h("strong", null, plain(one.name)), one.note && h("small.muted", null, plain(one.note))), tag(one.label), one.selectable && one !== chosen && button("small", "model", "Use this one", { id: one.id }), one === chosen && h("small", null, "In use")),
        ),
      ),
  ];
}

export function chatBox(s) {
  const { chat } = s.desk;
  const max = chat.max_chars ?? 1000;
  const length = [...s.chat.text].length;
  const waiting = chat.busy || s.busy.chat;
  return h(
    "section.chat",
    { key: "chat", "aria-labelledby": "chat-title" },
    h("header.with-tag", null, h("h2", { domId: "chat-title" }, "Ask Agent Zaaheen"), chat.messages.length > 0 && button("link", "chat-clear", "Clear", { off: s.busy.chat })),
    chat.messages.length > 0 && h("ol.talk", { domId: "talk", tabindex: "0", "aria-label": "Conversation", "aria-live": "polite" }, chat.messages.map((one) => message(s, one))),
    chat.messages.length === 0 && h("div.row", null, (chat.starters ?? []).map((words) => button("small", "starter", plain(words), { id: plain(words), off: waiting }))),
    h(
      "form.ask-row",
      { act: "ask", novalidate: true },
      h("label.sr", { for: "ask" }, "Your question"),
      h("input", { domId: "ask", dir: "auto", autocomplete: "off", placeholder: "Ask a question, or say what to do", value: s.chat.text, act: "typed", id: "chat.text", "aria-invalid": length > max ? "true" : null }),
      h("button.btn.primary", { type: "submit", off: waiting || length > max }, icon("send"), waiting ? "Answering…" : "Ask"),
    ),
    length > max && h("p.length.over", null, `${count(length - max, "character")} too long.`),
    problem(s, "chat"),
    h("div", null, modelChoice(s)),
  );
}

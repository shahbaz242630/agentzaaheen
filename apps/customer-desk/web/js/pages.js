// Waiting for you, Your business and everything inside it, History and the report. Each page is one
// sentence, one card, and at most one main button; opening a thing always leads into the conversation.
import { h } from "./dom.js";
import { button, fold, outside, problem, row, say, steps } from "./parts.js";
import { emailRow, linkButton } from "./talk.js";
import { BY, count, dayWords, howMany, kilobytes, money, person, plain, seconds, shopName, unCode, waitingItems, when } from "./words.js";

const page = (title, line, ...more) => [say("title", h("h1", { tabindex: "-1" }, title), line && h("p", { dir: "auto" }, line)), more];
const rows = (...inside) => h("ul.card.rows", { key: "rows" }, inside);
const back = (id, words) => button("more", "page", words, { id });
const run = (s, job, words, kind = "btn") => [problem(s, "run"), h("div.act", { key: "act" }, button(kind, "job", s.busy.run ? "One moment…" : words, { id: job, off: s.busy.run || s.desk.running }))];

export function waitingPage(s) {
  const items = waitingItems(s.desk);
  return page(
    "Waiting for you",
    items.length ? `${howMany(items)} Open one, and we settle it together.` : howMany(items),
    items.length > 0 && rows(items.map((item) => row("item", `${item.type}:${item.id}`, item.who, item.title, item.kind))),
    items.length === 0 && s.desk.emails.some((email) => email.state === "new") && h("div.act", null, button("btn", "shift", "Start tonight's work", { off: s.desk.running || s.busy.run })),
  );
}

export function businessPage(s) {
  const { desk } = s;
  return page(
    shopName(desk.shop).replace(/\s*\(demo\)$/, ""),
    "What I look after, and the facts I may use.",
    rows(
      row("page", "emails", "Emails", "What customers wrote", String(desk.emails.length)),
      row("page", "sent", "Customer's inbox", "What customers received from you", String(desk.outbox.length)),
      desk.website && row("page", "website", "Website", "Pages, links and prices", String(desk.website.pages.length)),
      desk.content && row("page", "posts", "Posts", "News for the website", String(desk.content.posts.length)),
      desk.files && row("page", "files", "Files", "Your price list and notes", String(desk.files.length)),
      row("page", "orders", "Orders", "The order book", String(desk.orders.length)),
      row("page", "rules", "Rules", "Delivery, returns, opening hours", String(desk.policy.length)),
    ),
  );
}

export const emailsPage = (s) =>
  page(
    "Emails",
    "Everything customers wrote. Open one to see what I did with it.",
    h("div.act", { key: "act" }, button("btn", "write", "Write in as a customer")),
    s.desk.emails.length > 0 ? rows(s.desk.emails.map(emailRow)) : h("p.soft", null, "No emails yet."),
    back("business", "Back to your business"),
  );

export const sentPage = (s) =>
  page(
    "Customer's inbox",
    "This is what your customers see. The inbox is simulated; no real email is sent.",
    s.desk.outbox.length === 0 && h("p.soft", null, "Nothing has arrived yet. A reply arrives here after your yes."),
    [...s.desk.outbox]
      .sort((a, b) => String(b.sent_at).localeCompare(String(a.sent_at)))
      .map((letter) => h("article.card.letter.over", { key: `sent-${letter.id}` }, h("header", null, h("h2", { dir: "auto" }, plain(letter.subject)), h("p", null, "To ", h("bdi", null, person(letter.to).address || person(letter.to).name), `, ${when(letter.sent_at)}`)), h("div.text", { dir: "auto" }, letter.body))),
    back("business", "Back to your business"),
  );

export function websitePage(s) {
  const site = s.desk.website;
  const looked = site.pages.some((one) => typeof one.status === "number");
  const working = site.state === "working";
  const status = (one) => (typeof one.status !== "number" ? "" : one.status < 400 ? "Answers" : one.status === 404 ? "Not found" : `Error ${one.status}`);
  return page(
    "Website",
    working ? unCode(site.steps.at(-1)?.text ?? "Opening the website") : looked ? (site.price_list ? "I read every page, tried the links and compared the prices with your list." : "I read every page and tried the links. There is no price list, so I did not check prices.") : "I read every page, try the links and compare the prices with your price list.",
    run(s, "website", working ? "Checking…" : looked ? "Check it again" : "Check the website"),
    site.findings.length > 0 &&
      h(
        "section",
        { key: "found" },
        h("h2", null, "What I found"),
        h("ul.card.rows", null, site.findings.map((one) => row("item", `finding:${one.id}`, plain(one.page_title) || plain(one.page), unCode(one.text), { waiting: "Needs your yes", fixed: "Fixed", turned_down: "Turned down", owner: "Left to you" }[one.state] ?? ""))),
      ),
    h("section", { key: "pages" }, h("h2", null, "Pages"), h("ul.card.plain-rows", null, site.pages.map((one) => h("li", { key: `page-${one.path}` }, h("strong", null, plain(one.title)), h("em", null, status(one)))))),
    h("div.act", { key: "links" }, outside(site.url, "Open the website"), looked && !site.price_list && button("quiet", "page", "Add a price list", { id: "files" })),
    site.steps.length > 0 && fold(s, "website", "How I checked", steps(site)),
    back("business", "Back to your business"),
  );
}

export function postsPage(s) {
  const { content, website } = s.desk;
  const working = content.state === "working";
  const { proposal } = content;
  return page(
    "Posts",
    working ? unCode(content.steps.at(-1)?.text ?? "Looking at your facts") : proposal ? "One post waits for your yes." : "I write from your own facts only, and publish nothing without your yes.",
    proposal
      ? h("div.act", { key: "act" }, button("btn", "item", "Show me the post", { id: `post:${proposal.id}` }))
      : h(
          "form.topic",
          { key: "topic", act: "write-post", novalidate: true },
          h("label", null, "What should it be about? You may leave this empty.", h("input.line", { domId: "topic", dir: "auto", maxlength: "200", autocomplete: "off", value: s.ask.topic, act: "typed", id: "ask.topic" })),
          problem(s, "run"),
          h("div.act", null, h("button.btn", { type: "submit", off: s.busy.run || s.desk.running }, working ? "Writing…" : "Write a post")),
        ),
    content.posts.map((post) => h("article.card.letter.over", { key: `post-${post.id}` }, h("header", null, h("h2", { dir: "auto" }, plain(post.title)), h("p", null, `Published ${when(post.published_at)}`)), h("div.text", { dir: "auto" }, post.body))),
    content.posts.length > 0 && website && h("div.act", { key: "links" }, outside(`${website.url}news`, "See it on the website")),
    content.steps.length > 0 && fold(s, "posts", "How I wrote it", steps(content)),
    back("business", "Back to your business"),
  );
}

// Used on the way in too, so it brings no title of its own.
export function filesPart(s, { sample = true } = {}) {
  const { desk } = s;
  const full = desk.files.length >= (desk.files_max ?? 5);
  const label = plain(desk.model?.label);
  return [
    h(
      "div.act",
      { key: "add" },
      sample && desk.sample_file && !desk.sample_file.added && button("btn", "sample-file", s.busy.files ? "One moment…" : "Use the ready price list", { off: s.busy.files || full }),
      h("label.quiet.strong.upload", { for: "upload", "aria-disabled": full ? "true" : null }, s.busy.files ? "One moment…" : "Choose a file"),
      h("input.sr", { domId: "upload", type: "file", accept: ".txt,.md,.csv", disabled: full, act: "upload", value: "" }),
    ),
    problem(s, "files"),
    // The server was busy, not the file wrong: it is still here, and one press sends it again.
    s.keptFile && h("div.act", { key: "again" }, button("quiet.strong", "file-again", s.busy.files ? "One moment…" : `Try again with ${s.keptFile.name}`, { off: s.busy.files })),
    desk.files.length > 0 &&
      h(
        "ul.card.files",
        { key: "files" },
        desk.files.map((file) => {
          const text = s.fileText[file.id];
          return h(
            "li",
            { key: `file-${file.id}` },
            h("strong", null, h("bdi", null, plain(file.name))),
            h("span", null, file.prices > 0 ? `${count(file.prices, "price")}, ${kilobytes(file.size)}` : `${count(file.lines, "line")}, ${kilobytes(file.size)}`),
            h("div.act", null, button("quiet", "file-open", text === undefined ? "Read" : "Close", { id: file.id, "aria-expanded": String(text !== undefined) }), button("quiet", "file-remove", s.busy[file.id] ? "One moment…" : "Remove", { id: file.id, off: s.busy[file.id] })),
            file.warning && h("p.small", null, plain(file.warning)),
            problem(s, file.id),
            text !== undefined && h("pre", { dir: "auto", tabindex: "0", "aria-label": `Text of ${file.name}` }, text),
          );
        }),
      ),
    h("p.small", { key: "limits" }, `Up to ${desk.files_max ?? 5} text files (.txt, .md, .csv) of 100 KB. Made-up data only.${label && !desk.fake_model ? ` What I look up in them is processed by ${label}.` : ""}`),
  ];
}

export function filesPage(s) {
  const { desk } = s;
  const again = desk.files.some((file) => file.prices > 0) && desk.emails.find((email) => email.can_prepare && email.state === "needs_approval" && /quot|price|offer/i.test(email.subject));
  return page(
    "Files",
    "A price list or your own notes. I may look facts up in them, and nothing else.",
    filesPart(s),
    again && say("again", h("p", { dir: "auto" }, `Replies I already wrote do not change by themselves. I can write "${plain(again.subject)}" again with your prices.`), h("div.act", null, button("quiet.strong", "prepare", "Write it again", { id: again.id, off: desk.running }))),
    back("business", "Back to your business"),
  );
}

export function ordersPage(s) {
  const fields = (order) => [
    ["Item", [plain(order.item), plain(order.size)].filter(Boolean).join(", ")],
    ["Delivery", dayWords(order.delivery_day)],
    ["Now", plain(order.status)],
    ["Return", plain(order.returns)],
  ];
  return page(
    "Orders",
    "I look an order up only when the email comes from the customer who placed it.",
    s.desk.orders.length === 0
      ? h("p.soft", null, "No orders yet.")
      : h(
          "ul.card.orders",
          { key: "orders" },
          s.desk.orders.map((order) => h("li", { key: `order-${order.number}` }, h("strong", null, h("bdi", null, person(order.customer).name), h("small", null, plain(order.number))), h("dl", null, fields(order).map(([name, value]) => value && value !== "none" && h("div", null, h("dt", null, name), h("dd", null, value)))))),
        ),
    back("business", "Back to your business"),
  );
}

export const rulesPage = (s) =>
  page("Rules", "The rules of the business. I answer from these and never make one up.", h("dl.card.rules", { key: "rules" }, s.desk.policy.map((one) => h("div", null, h("dt", null, plain(one.topic).replaceAll("_", " ")), h("dd", { dir: "auto" }, plain(one.text))))), back("business", "Back to your business"));

export function historyPage(s) {
  const { desk } = s;
  const { usage } = desk;
  const all = desk.history.map((line, i) => ({ ...line, i })).sort((a, b) => String(b.at).localeCompare(String(a.at)) || b.i - a.i);
  const shown = s.open.everything ? all : all.slice(0, 12);
  return page(
    "History",
    all.length === 0 ? "Nothing has happened yet." : "Everything that happened, newest first, and who did it.",
    desk.report && h("div.act", { key: "act" }, button("btn", "page", "Read the morning report", { id: "report" })),
    all.length > 0 && h("ol.card.history", { key: "history" }, shown.map((line) => h("li", { key: `line-${line.i}` }, h("time", null, when(line.at)), h("p", { title: plain(line.text) }, unCode(line.text)), h("small", null, BY[line.by] ?? plain(line.by))))),
    all.length > 12 && h("button.more", { type: "button", act: "fold", id: "everything", "aria-expanded": String(Boolean(s.open.everything)) }, s.open.everything ? "Show less" : `Show all ${all.length}`),
    fold(s, "usage", "What it cost so far", h("p", null, `${money(usage.cost_usd)} in all, ${seconds(usage.avg_seconds)} for an email on average. ${usage.calls ?? 0} of ${usage.calls_max ?? "-"} questions to the AI are used.`)),
  );
}

const part = (s, title, lines, empty) =>
  h("section", { key: title }, h("h2", null, title), lines.length === 0 ? h("p.soft", null, empty) : h("ul.lines", null, lines.map((line) => h("li", null, h("span", { dir: "auto" }, unCode(line.text)), line.link && linkButton(s.desk, line.link, "Open")))));

export function reportPage(s) {
  const { report } = s.desk;
  if (!report)
    return page(
      "Morning report",
      s.desk.running_job === "report" ? "I am writing it now." : "I write it last, when the rest of the night's work is finished.",
      problem(s, "run"),
      !s.desk.running && h("div.act", { key: "act" }, button("btn", "shift", "Start tonight's work", { off: s.busy.run })),
      back("history", "Back to history"),
    );
  const n = report.numbers ?? {};
  return page(
    "Morning report",
    `This is how things stood at ${when(report.at)}. It is put together from the history, not written by AI.`,
    h("article.card.report", { key: "report" }, part(s, "Waiting for you", report.waiting ?? [], "Nothing waits for you."), part(s, "Done", report.done ?? [], "Nothing was finished."), part(s, "Found", report.found ?? [], "Nothing unusual.")),
    fold(s, "report", "Time and cost", h("p", null, `${seconds(n.seconds)} of work, ${money(n.cost_usd)}.`)),
    run(s, "report", "Write it again, as things stand now", "quiet"),
    back("history", "Back to history"),
  );
}

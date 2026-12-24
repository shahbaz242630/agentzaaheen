// The home page and the jobs beside the inbox: website, marketing, report, business and history.
import { h, icon } from "./dom.js";
import { approval, beforeAfter, button, chip, facts, modelLine, meter, note, pageHead, problem, tag, trail, waits, whoDid, worked } from "./parts.js";
import { chatBox } from "./chat.js";
import { previewList } from "./previews.js";
import { JOB_STATE, count, dayWords, isLimit, jobs, kilobytes, money, nextStep, person, plain, seconds, shopName, tally, unCode, when } from "./words.js";

const stateChip = (state) => {
  const [words, tone, iconName] = JOB_STATE[state] ?? [plain(state), "plain", "dot"];
  return chip(tone, iconName, words);
};
const runProblem = (s) => s.problems.run && note(isLimit(s.problemCodes.run) ? "warn" : "alert", s.problems.run);

// ---------------------------------------------------------------- home: the goal, the chat, tonight's work

const jobRow = (job) =>
  h(
    "li",
    { key: `job-${job.id}`, "data-state": job.state },
    h("button.job", { type: "button", act: "tab", id: job.tab }, h("span.node", null, icon(job.icon)), h("span.job-name", null, h("strong", null, job.name), h("small", { dir: "auto" }, job.did || job.what)), stateChip(job.state), icon("next")),
  );

function goalLine(s, list) {
  const { desk } = s;
  const total = list.reduce((sum, job) => sum + (job.waiting ? job.waiting[0] : 0), 0);
  const working = list.find((job) => job.state === "working");
  if (desk.running) return working ? `Now: ${working.name}. ${working.did}` : "Starting tonight's work";
  if (total) return `${count(total, "thing")} ${total === 1 ? "waits" : "wait"} for your yes. Nothing is sent or changed without it.`;
  return tally(desk).handled ? "Nothing waits for you right now." : "Nothing is sent or changed without your yes.";
}

function goalButton(s, list) {
  const { desk } = s;
  if (desk.running) return null;
  if (tally(desk).fresh > 0) return button("primary.big", "shift", s.busy.run ? "Starting…" : "Start tonight's work", { off: s.busy.run }, "play");
  if (list.some((job) => job.waiting)) return button("primary.big", "next-approval", "See what waits for you", {}, "next");
  return button("", "shift", s.busy.run ? "Starting…" : "Run the night again", { off: s.busy.run }, "again");
}

export function homePage(s) {
  const { desk } = s;
  const list = jobs(desk);
  const next = nextStep(desk, s.seen);
  return h(
    "div.plain-page",
    { key: "home" },
    h("section.goal", { key: "goal" }, h("h1", null, desk.running && h("span.pip", { "aria-hidden": "true" }), "Look after my business while I sleep"), h("p", { dir: "auto" }, goalLine(s, list)), goalButton(s, list), runProblem(s)),
    desk.chat && chatBox(s),
    h("section", { key: "jobs", "aria-labelledby": "jobs-title" }, h("header.with-tag", null, h("h2", { domId: "jobs-title" }, "Tonight's work"), tag("works_now")), h("ul.panel.jobs", null, list.map(jobRow)), next && !desk.running && next.id !== "run" && h("p.muted", null, "Try next: ", button("link", "tour", next.text, { id: next.id }))),
    h("section", { key: "rest", "aria-labelledby": "rest-title" }, h("h2", { domId: "rest-title" }, "The rest of the platform"), h("p.muted", null, "What we are working on. Each one opens a preview."), previewList(s)),
    modelLine(s),
  );
}

// ---------------------------------------------------------------- one job's page

function areaHead(s, { title, line, action, quiet, running }) {
  return h(
    "section.lead-row",
    { key: "lead" },
    h("div", null, h("h1", null, running && h("span.pip", { "aria-hidden": "true" }), title), h("p", null, line)),
    action && button(quiet ? "" : "primary", action.act, s.busy.run ? "Starting…" : action.words, { id: action.id, off: s.busy.run || s.desk.running }, action.icon),
    runProblem(s),
  );
}
// Only our own pages: an address from anywhere else gets no link.
const outside = (href, words) => /^\/(?!\/)/.test(plain(href)) && h("a.btn", { href, target: "_blank", rel: "noopener" }, icon("globe"), words, h("span.sr", null, " (opens in a new tab)"));

const WEBSITE_STEPS = [
  ["read", "Read every page of the made-up website"],
  ["lookup", "Try every link"],
  ["compare", "Compare each price with the price list"],
  ["draft", "Prepare a fix for what is wrong"],
  ["wait", "Wait for your yes"],
];

export function websitePage(s) {
  const site = s.desk.website;
  const order = { waiting: 0, owner: 1, fixed: 2, turned_down: 3 };
  const found = [...site.findings].sort((a, b) => (order[a.state] ?? 4) - (order[b.state] ?? 4));
  const waiting = found.filter((one) => one.state === "waiting").length;
  const looked = site.pages.some((page) => typeof page.status === "number");
  const working = site.state === "working";
  let first = true;
  return h(
    "div.plain-page",
    { key: "website" },
    areaHead(s, {
      title: working ? "Checking the website" : waiting ? waits(waiting, "fix", "fixes") : looked ? "The website is checked" : "Website and maintenance",
      line: working
        ? unCode(site.steps.at(-1)?.text ?? "Opening the website")
        : looked
          ? `${count(site.pages.length, "page")} read, ${found.length ? count(found.length, "problem") : "no problem"} found. ${site.price_list ? `Prices were compared with ${site.price_list}.` : "No price list, so prices were not checked."}`
          : "The agent reads the made-up website, tries the links and compares the prices with your price list.",
      action: { act: "job", id: "website", words: looked ? "Check again" : "Check the website", icon: looked ? "again" : "play" },
      quiet: looked,
      running: working,
    }),
    h(
      "div.area-main",
      { key: "main" },
      looked && !site.price_list && s.desk.files && h("div.panel.hint", null, h("p", null, "Give the agent a price list and it checks the prices on the website too."), button("", "tab", "Add a price list", { id: "business" }, "file")),
      found.map((one) => {
        if (one.state === "waiting" && one.proposal) {
          const card = approval(s, one.proposal, { main: first, showFacts: false });
          first = false;
          return card;
        }
        return h(
          "section.panel.result",
          { key: `found-${one.id}`, class: one.state === "fixed" ? "arrived" : one.state === "owner" ? "left" : "" },
          h("h3", null, icon(one.state === "fixed" ? "approve" : one.state === "owner" ? "person" : "minus"), one.state === "fixed" ? "Fixed, and read again" : one.state === "owner" ? "Found, and left to you" : "You turned this fix down"),
          h("p", null, unCode(one.text)),
          h("p.muted", null, "Page: ", h("bdi", null, plain(one.page_title) || plain(one.page))),
          one.state === "fixed" && beforeAfter(one.before, one.after),
        );
      }),
      h(
        "section.pages",
        { key: "pages", "aria-label": "Pages" },
        h("header", null, h("h2", null, "Pages"), outside(site.url, "Open the made-up website")),
        h(
          "ul.panel.rows",
          null,
          site.pages.map((page) =>
            h(
              "li",
              { key: `page-${page.path}` },
              h("span", null, h("strong", null, page.title), h("small.muted", null, page.path)),
              typeof page.status !== "number" ? chip("plain", "dot", "Not checked yet") : page.status < 400 ? chip("ok", "approve", "Answers") : chip("alert", "stop", page.status === 404 ? "Page not found" : `Error ${page.status}`),
            ),
          ),
        ),
      ),
    ),
    worked(s, trail(site, WEBSITE_STEPS), found.map((one) => one.proposal && facts(one.proposal))),
  );
}

const CONTENT_STEPS = [
  ["lookup", "Look up your items, rules and files"],
  ["draft", "Write one short post"],
  ["check", "Check every number and price in it"],
  ["wait", "Wait for your yes"],
];

export function contentPage(s) {
  const { content, website } = s.desk;
  const working = content.state === "working";
  const { proposal } = content;
  return h(
    "div.plain-page",
    { key: "content" },
    areaHead(s, {
      title: working ? "Writing a post" : proposal ? waits(1, "post", "posts") : "Marketing",
      line: working ? unCode(content.steps.at(-1)?.text ?? "Looking at your facts") : "The agent writes from your own facts only, and publishes nothing without your yes.",
      running: working,
    }),
    h(
      "div.area-main",
      { key: "main" },
      proposal && approval(s, proposal, { showFacts: false }),
      !proposal &&
        !working &&
        h(
          "form.panel.ask",
          { key: "ask", act: "write-post", novalidate: true },
          h("label", { for: "topic" }, "What should the post be about? (optional)"),
          h("input", { domId: "topic", dir: "auto", maxlength: "200", autocomplete: "off", value: s.ask.topic, act: "typed", id: "ask.topic" }),
          h("div.row", null, h("button.btn.primary", { type: "submit", off: s.busy.run || s.desk.running }, icon("draft"), s.busy.run ? "Starting…" : "Write a post")),
        ),
      h(
        "section.pages",
        { key: "posts", "aria-label": "Published posts" },
        h("header", null, h("h2", null, "Published"), content.posts.length > 0 && website && outside(`${website.url}news`, "See it on the made-up website")),
        content.posts.length === 0 && h("p.muted", null, "Nothing yet. An approved post appears on the made-up website, under News."),
        content.posts.map((post) => h("article.panel.arrived-mail", { key: `post-${post.id}` }, h("header", null, h("h3", { dir: "auto" }, post.title), h("p.muted", null, h("time", null, when(post.published_at)))), h("div.letter", { dir: "auto" }, post.body))),
      ),
    ),
    worked(s, trail(content, CONTENT_STEPS), proposal && facts(proposal)),
  );
}

// ---------------------------------------------------------------- the morning report

const KIND = { email: "Open the email", website: "Open the website job", content: "Open the post", files: "Open your files" };
const lines = (title, list, empty, iconName) =>
  h(
    "section",
    null,
    h("h3", null, icon(iconName), title),
    list.length === 0
      ? h("p.muted", null, empty)
      : h("ul", null, list.map((line) => h("li", null, h("span", { dir: "auto" }, unCode(line.text)), line.link && h("button.btn.link", { type: "button", act: "follow-link", id: `${line.link.kind}:${line.link.id ?? ""}` }, KIND[line.link.kind] ?? "Open")))),
  );

export function reportPage(s) {
  const { report } = s.desk;
  const working = s.desk.running_job === "report";
  if (!report)
    return h(
      "div.plain-page",
      { key: "report" },
      areaHead(s, { title: "Morning report", line: "What was done, what waits for you and what was found. It is written last, when the other jobs are finished.", running: working }),
      h("div.panel.empty", null, h("p", null, working ? "Writing it now." : "There is no report yet."), !working && button("primary", "shift", "Start tonight's work", { off: s.busy.run || s.desk.running }, "play")),
    );
  const n = report.numbers ?? {};
  return h(
    "div.plain-page",
    { key: "report" },
    h("article.panel.report", null,
      h("header", null, h("h1", null, plain(report.title) || "Morning report"), h("p.muted", null, "Written by the program from the history, not by AI. It shows how things stood at ", h("time", null, when(report.at)), ".")),
      lines("Waiting for you", report.waiting ?? [], "Nothing waits for you.", "wait"),
      lines("Done", report.done ?? [], "Nothing was finished.", "approve"),
      lines("Found", report.found ?? [], "Nothing unusual was found.", "lookup"),
    ),
    worked(s, h( "dl.meters", null, meter("Emails read", n.emails ?? 0), meter("Wait for your yes", n.replies_waiting ?? 0), meter("Left to you", n.for_you ?? 0), meter("Website problems", n.website_findings ?? 0), meter("Working time", seconds(n.seconds)), meter("Cost", money(n.cost_usd)), )),
    h("div.row", null, button("", "job", s.busy.run ? "Writing…" : "Write it again, as things stand now", { id: "report", off: s.busy.run || s.desk.running }, "again")),
    runProblem(s),
  );
}

// ---------------------------------------------------------------- the business: files, orders, rules

export function filesPart(s, title = "Your files") {
  const { desk } = s;
  const label = plain(desk.model?.label);
  const full = desk.files.length >= (desk.files_max ?? 5);
  const again = desk.emails.find((email) => email.can_prepare && /quot|price|offer/i.test(email.subject));
  const listed = desk.files.some((file) => file.prices > 0);
  return h(
    "section.files",
    { key: "files", "aria-labelledby": "files-title" },
    h("header", null, h("h2", { domId: "files-title" }, title), h("p", null, `A price list or notes the agent may look facts up in. Up to ${desk.files_max ?? 5} files of 100 KB: .txt, .md or .csv.`)),
    note("warn", `Made-up data only.${label ? ` What the agent looks up in your files is processed by ${label}.` : ""}`),
    h(
      "div.row",
      null,
      desk.sample_file && !desk.sample_file.added && button("primary", "sample-file", s.busy.files ? "Adding…" : "Add the ready price list", { off: s.busy.files || full }, "file"),
      h("label.btn.upload", { for: "upload", "aria-disabled": full ? "true" : null }, icon("file"), s.busy.files ? "Adding…" : "Choose a file"),
      h("input.sr", { domId: "upload", type: "file", accept: ".txt,.md,.csv", disabled: full, act: "upload", value: "" }),
    ),
    problem(s, "files"),
    desk.files.length > 0 &&
      h(
        "ul.panel.rows",
        null,
        desk.files.map((file) => {
          const open = s.fileText[file.id];
          return h(
            "li",
            { key: `file-${file.id}` },
            h("span", null, h("strong", null, h("bdi", null, file.name)), h("small.muted", null, [`${kilobytes(file.size)}, ${count(file.lines, "line")}`, file.prices > 0 && `${count(file.prices, "price")} the program can read`, file.source === "sample" && "sample"].filter(Boolean).join(", "))),
            h("span.row", null, button("small", "file-open", open === undefined ? "Read" : "Close", { id: file.id, "aria-expanded": String(open !== undefined) }), button("small", "file-remove", s.busy[`file-${file.id}`] ? "Removing…" : "Remove", { id: file.id, off: s.busy[`file-${file.id}`] })),
            file.warning && note("warn", file.warning),
            problem(s, `file-${file.id}`),
            open !== undefined && h("pre", { dir: "auto", tabindex: "0", "aria-label": `Text of ${file.name}` }, open),
          );
        }),
      ),
    listed && again && !desk.running && h("div.panel.hint", null, h("p", null, "Replies already written do not change by themselves. Open this one and choose ", h("strong", null, "Write it again"), " to use the price list."), button("", "open", `Open "${plain(again.subject)}"`, { id: again.id }, "next")),
  );
}

export function businessPage(s) {
  const { orders, policy } = s.desk;
  const cols = ["Order", "Customer", "Item", "Size", "Delivery day", "Status", "Returns"];
  return h(
    "div.plain-page",
    { key: "business" },
    pageHead(shopName(s.desk.shop), "The only facts the agent may use. It sees an order only when the email comes from the customer who placed it."),
    s.desk.files && filesPart(s),
    h(
      "section",
      { key: "orders", "aria-label": "Orders" },
      h("h2", null, "Orders"),
      h("div.panel", null,
        orders.length === 0
          ? h("p.empty", null, "No orders yet.")
          : h(
              "table",
              null,
              h("thead", null, h("tr", null, cols.map((col) => h("th", { scope: "col" }, col)))),
              h(
                "tbody",
                null,
                orders.map((order) => {
                  const cells = [order.number, person(order.customer).name, order.item, order.size, dayWords(order.delivery_day), order.status, order.returns];
                  return h("tr", { key: `order-${order.number}` }, cells.map((cell, i) => h(i === 0 ? "th" : "td", { "data-label": cols[i], scope: i === 0 ? "row" : null }, h("bdi", null, plain(cell) || "None"))));
                }),
              ),
            ),
      ),
    ),
    h("section.policy", { key: "policy" }, h("h2", null, "Rules"), h("dl.panel", null, policy.map((entry) => h("div", null, h("dt", { dir: "auto" }, plain(entry.topic).replaceAll("_", " ")), h("dd", { dir: "auto" }, plain(entry.text)))))),
  );
}

export function historyPage(s) {
  const all = s.desk.history.map((line, i) => ({ ...line, i })).sort((a, b) => String(b.at).localeCompare(String(a.at)) || b.i - a.i);
  return h(
    "div.narrow",
    { key: "history" },
    pageHead("History", "Every step, newest first, and who did it."),
    all.length === 0
      ? h("div.panel.empty", null, h("p", null, "Nothing has happened yet. Start tonight's work and every step is written here."))
      : h("ol.panel.history", null, all.map((line) => h("li", { key: `line-${line.i}` }, h("time", null, when(line.at)), whoDid(line.by), h("p", { title: plain(line.text) }, unCode(line.text))))),
  );
}

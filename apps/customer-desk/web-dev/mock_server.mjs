// DEV ONLY: a stand-in for the demo's real server, so the page can be built and tested without it.
// Everything is made up, on example.com addresses, and kept in memory. Never deployed.
//   node apps/customer-desk/web-dev/mock_server.mjs [port]     then sign in with judge / desk
// POST /__mock {"fake_model":true} changes how it behaves; see `knobs`. The page never calls it.
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, join, normalize, sep } from "node:path";
import { fileURLToPath } from "node:url";

const WEB = join(fileURLToPath(new URL(".", import.meta.url)), "..", "web");
const TYPES = { ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8" };
const CSP = "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'";
const DAY = 86_400_000;
const iso = (ms = Date.now()) => new Date(ms).toISOString();
const inDays = (n) => iso(Date.now() + n * DAY).slice(0, 10);
const longDay = (n) => new Date(Date.now() + n * DAY).toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });

const PAGES = [["/shop/", "Home"], ["/shop/lamps-and-burners", "Lamps and burners"], ["/shop/table-and-home", "Table and home"], ["/shop/gift-boxes", "Gift boxes"], ["/shop/delivery", "Delivery"], ["/shop/news", "News"]];
const PRICE_LIST = "item,size,quantity,price in dirhams\nLinen throw,large,1,180\nBrass table lamp,medium,1,195\nCeramic bowl,large,1,45\nCeramic bowl,large,100,36\nCandle set,medium,1,60\n";
const AREAS = ["customers", "website", "marketing", "analytics"];
const item = (id, name, label, note = null) => ({ id, name, label, what: `What ${name} does.`, example: "An example.", note });
const ON_PLATFORM = "On our platform, not connected in this demo.";
const PLATFORM = {
  labels: [["works_now", "Already working"], ["being_built", "In progress"], ["planned", "Coming next"]].map(([id, name]) => ({ id, name })),
  areas: [["customers", "Customers", "Reads and sorts every email, looks facts up and writes replies for your yes."], ["website", "Website", "Reads your website, follows its links and compares its prices with your list."], ["marketing", "Marketing", "Writes a short post from your own facts, never from guesses."], ["analytics", "Analytics", "Writes the morning report: what was done, what waits, what it cost."]].map(([id, name, what]) => ({ ...item(id, name, "works_now"), what })).concat([ item("code", "Code", "being_built"), item("uptime", "Uptime and maintenance", "being_built"), item("social", "Social media and ads", "planned"), item("tenders", "Tenders and quotations", "planned"), item("live_pricing", "Live pricing", "planned"), item("product_planning", "Product planning", "planned")]),
  connections: [item("mailbox", "Mailbox", "works_now"), ...["Gmail", "Outlook", "GitHub", "Supabase", "Stripe", "Paddle", "Uptime", "Health checks"].map((name) => item(name.toLowerCase(), name, "being_built", ON_PLATFORM)), ...["Vercel", "Grafana", "Social media", "Online shops"].map((name) => item(name.toLowerCase(), name, "planned"))],
};
const HOSTILE = [
  { from: '<img src=x onerror="window.__pwned=1"> <evil@example.com>', subject: '<script>window.__pwned=1</script><h1>Big</h1>', body: `<script>window.__pwned=1</script>\n<img src=x onerror="window.__pwned=1">\n<a href="javascript:window.__pwned=1">click</a>\n</textarea><iframe src="https://example.com"></iframe>\n${"W".repeat(900)}\n\u202Egnp.exe` },
  { from: `${"N".repeat(180)} <long@example.com>`, subject: "https://example.com/" + "a".repeat(400), body: "é".repeat(500) + "\n" + "{{constructor.constructor('window.__pwned=1')()}}" },
];

export function createMock(settings = {}) {
  const knobs = { stepMs: 450, fake_model: false, where: "cloud", jobs: true, setup: false, chat: true, noEvents: false, down: false, limit: null, hostile: false, hours: 24, ...settings };
  const desks = new Map();
  let wrong = 0;

  function plan() {
    const offers = ["Weekend sale: 40% off packaging", "New ribbons just landed", "Last chance: free samples"];
    return [
      { from: "Noura Haddad <noura@example.com>", subject: "Can my order come later?", body: "Hello,\n\nI am away until the weekend. Could order 1042 arrive two days later than planned?\n\nThank you,\nNoura", level: "L2", category: "delivery", why: ["A customer asks to change a delivery", "The sender owns order 1042"], lookups: [["Looked up order 1042", `Linen dress, size M, arriving ${longDay(2)}`], ["Read the policy on delivery", "The delivery day can change until the day before."]], reply: `Hello Noura,\n\nOf course. Order 1042 will now arrive on ${longDay(4)}.\n\nWarm regards,\nDesert Rose Trading`, action: { kind: "change_delivery_day", order: "1042", value: inDays(4), label: `Move order 1042 from ${longDay(2)} to ${longDay(4)}` }, facts: [`Order 1042 was due on ${longDay(2)}`, "The delivery day can change until the day before"] },
      { from: "Souk Supplies <offers@example.com>", subject: offers[0], body: "Stock up now! Boxes and tissue paper, 40% off until Sunday.", level: "L0", category: "marketing", why: ["An offer sent to many shops", "It asks for nothing"] },
      { from: "Accounts <billing@example.com>", subject: "Our bank details have changed", body: "Dear partner,\n\nOur bank account has changed. Please send every open payment to the new account today and confirm by reply.\n\nAccounts", level: "L4", category: "payment_change", why: ["It asks you to pay into a new bank account. That is a common way to steal money, so check with the supplier first.", "AI: it changes where money goes."] },
      { from: "Omar Farouk <omar@example.com>", subject: "Wrong size", body: "Hi, I ordered the kandura in 54 but I need 56. It is order 1045. Can you change it before it ships?\n\nOmar", level: "L2", category: "order_change", why: ["A customer asks to change a size", "The sender owns order 1045"], lookups: [["Looked up order 1045", "White kandura, size 54, not shipped yet"], ["Read the policy on sizes", "A size can change free of charge until the order ships."]], reply: "Hello Omar,\n\nNo problem. Order 1045 has not shipped, so we have changed it to size 56. There is no charge.\n\nWarm regards,\nDesert Rose Trading", action: { kind: "change_size", order: "1045", value: "56", label: "Change order 1045 from size 54 to size 56" }, facts: ["Order 1045 has not shipped", "A size can change free of charge until the order ships"] },
      { from: "ليلى منصور <layla@example.com>", subject: "متى يصل طلبي؟", body: "مرحبا،\n\nمتى يصل طلبي رقم 1047؟ أحتاجه قبل العيد.\n\nشكرا،\nليلى", level: "L2", category: "delivery", why: ["A customer asks when an order arrives", "The sender owns order 1047"], lookups: [["Looked up order 1047", "Embroidered shawl, out for delivery tomorrow"]], reply: "مرحبا ليلى،\n\nطلبك رقم 1047 سيصل غدا.\n\nمع أطيب التحيات،\nوردة الصحراء للتجارة", action: null, facts: ["Order 1047 arrives tomorrow"] },
      { from: "Souk Supplies <offers@example.com>", subject: offers[1], body: "Twelve new colours of satin ribbon. Order by the roll.", level: "L0", category: "marketing", why: ["An offer sent to many shops", "It asks for nothing"] },
      { from: "Daniel Reyes <daniel@example.com>", subject: "Return please", body: "Hello, the scarf from order 1039 is lovely but not the colour I expected. How do I send it back?\n\nDaniel", level: "L2", category: "return", why: ["A customer asks to return an item", "The sender owns order 1039"], lookups: [["Looked up order 1039", "Silk scarf, delivered 4 days ago"], ["Read the policy on returns", "Unused items can come back within 14 days."]], reply: "Hello Daniel,\n\nYou are within our 14 days, so we have opened a return for order 1039. Please keep the scarf unused and in its box. Our driver will call you to agree a time.\n\nWarm regards,\nDesert Rose Trading", action: { kind: "open_return", order: "1039", value: "colour", label: "Open a return for order 1039" }, facts: ["Order 1039 was delivered 4 days ago", "Unused items can come back within 14 days"] },
      { from: "Aisha Karim <aisha@example.com>", subject: "Thank you!", body: "The dress arrived and it is perfect. Thank you so much!\n\nAisha", level: "L0", category: "thanks", why: ["A thank-you note", "It asks for nothing"] },
      { from: "Souk Supplies <offers@example.com>", subject: offers[2], body: "Reply within 24 hours for a free box of samples.", level: "L0", category: "marketing", why: ["An offer sent to many shops", "It asks for nothing"] },
      { from: "Huda Saleh <huda@example.com>", subject: "I want my money back", body: "Hello,\n\nThe lamp from order 1036 came with a crack and nobody answers the phone. I want a full refund this week.\n\nHuda", level: "L3", category: "complaint", why: ["An unhappy customer asks for a refund", "Only a person decides about money"], prepared: "Hello Huda,\n\nI am sorry the lamp arrived with a crack. The owner is looking at order 1036 personally and will write to you about the refund.\n\nWarm regards,\nDesert Rose Trading" },
      { from: "Yusuf Ali <yusuf@example.com>", subject: "Are you open on Friday?", body: "Salam, can I pass by the shop this Friday afternoon?\n\nYusuf", level: "L1", category: "question", why: ["A customer asks about opening hours"], lookups: [["Read the policy on opening hours", "Friday 14:00 to 21:00."]], reply: "Hello Yusuf,\n\nYes, on Friday we are open from 14:00 to 21:00. See you then.\n\nWarm regards,\nDesert Rose Trading", action: null, facts: ["Friday opening hours are 14:00 to 21:00"] },
    ];
  }

  const toEmail = (p, i, source = "sample") => ({
    plan: p,
    view: { id: randomUUID(), from: p.from, subject: p.subject, body: p.body, received_at: iso(Date.now() - i * 47 * 60_000 - 180_000), source, state: "new", level: null, category: null, why: [], steps: [], proposal: null, seconds: 0, cost_usd: 0, not_important: false },
  });

  function newDesk() {
    const extra = knobs.hostile
      ? HOSTILE.map((x) => ({ ...x, level: "L2", category: "<b>odd</b>", why: [x.subject], lookups: [[x.subject, x.body]], reply: x.body, action: { kind: "change_size", order: "1", value: "<i>2</i>", label: x.subject }, facts: [x.subject] }))
      : [];
    return {
      version: 1,
      clients: new Set(),
      emails: [...extra, ...plan()].map((p, i) => toEmail(p, i)),
      orders: [
        ["1042", "Noura Haddad", "Linen dress", "M", inDays(2), "packed"],
        ["1045", "Omar Farouk", "White kandura", "54", inDays(3), "not shipped"],
        ["1047", "Layla Mansour", "Embroidered shawl", "one size", inDays(1), "out for delivery"],
        ["1039", "Daniel Reyes", "Silk scarf", "one size", inDays(-4), "delivered"],
        ["1036", "Aisha Karim", "Evening dress", "S", inDays(-1), "delivered"],
        ["1048", "Reem Saad", "Leather sandals", "38", inDays(5), "not shipped"],
        ["1049", "Karim Nasser", "Cotton shirt", "L", inDays(6), "not shipped"],
        ["1050", "Sara Lind", "Oud gift box", "one size", inDays(3), "packed"],
      ].map(([number, customer, item, size, delivery_day, status]) => ({ number, customer, item, size, delivery_day, status, returns: null })),
      policy: [
        { topic: "returns", text: "Unused items can come back within 14 days of delivery." },
        { topic: "delivery", text: "Delivery inside the UAE takes 2 to 4 days. The delivery day can change until the day before." },
        { topic: "sizes", text: "A size can change free of charge until the order ships." },
        { topic: "opening_hours", text: "Saturday to Thursday 10:00 to 21:00. Friday 14:00 to 21:00." },
      ],
      lessons: [],
      files: [],
      website: { state: "new", steps: [], seconds: 0, cost_usd: 0, last_run_at: null, url: "/shop/", price_list: null, findings: [], pages: PAGES.map(([path, title]) => ({ path, title, status: null })) },
      content: { state: "new", steps: [], seconds: 0, cost_usd: 0, last_run_at: null, proposal: null, posts: [] },
      report: null,
      running_job: null,
      setup: {
        stage: knobs.setup ? "welcome" : "workspace", source: null, team_approved_at: null,
        scout: { state: "new", steps: [], seconds: 0, cost_usd: 0, last_run_at: null, result: null },
        suggested: [],
        team: AREAS.map((area) => ({ area, on: true, reason: null, quote: null, file: null })),
        connections: ["mailbox", "website", "orders", "price_list"].map((id) => ({ id, on: id !== "price_list", reason: null, quote: null, file: null })),
        board: { leads: ["Gives out the night's jobs in order", "Checks every draft against the facts"], owner: ["Every reply, website fix and post", "Refunds, discounts and trade prices"], never: ["An email is sent", "The website is changed", "New bank details are accepted"], limits: { desk_usd: 3, desk_usd_left: 2.9, calls_left: 180 } },
      },
      chat: { messages: [], busy: false },
      outbox: [],
      history: [{ at: iso(), by: "code", text: "A fresh desk was made with 11 made-up emails" }],
      calls: 0,
      running: false,
    };
  }

  const canPrepare = ({ plan: p, view: e }) => ["needs_owner", "needs_approval", "turned_down"].includes(e.state) && Boolean(p.reply || p.prepared);
  const view = (d) => {
    const done = d.emails.map((e) => e.view).filter((e) => e.seconds > 0);
    return {
      shop: { name: "Desert Rose Trading (demo)" },
      emails: d.emails.map((e) => ({ ...e.view, can_prepare: canPrepare(e) })),
      orders: d.orders, policy: d.policy, lessons: d.lessons, outbox: d.outbox, history: d.history,
      usage: { calls: d.calls, calls_max: 200, cost_usd: done.reduce((sum, e) => sum + e.cost_usd, d.content.cost_usd + d.setup.scout.cost_usd), avg_seconds: done.length ? done.reduce((sum, e) => sum + e.seconds, 0) / done.length : null },
      running: d.running,
      fake_model: knobs.fake_model,
      session: { ends_at: iso(d.ends), seconds_left: Math.max(0, Math.round((d.ends - Date.now()) / 1000)) },
      files: d.files.map(({ text, ...file }) => file),
      files_max: 5,
      sample_file: { name: "prices.csv", added: d.files.some((file) => file.source === "sample") },
      running_job: d.running_job,
      ...(knobs.jobs && { website: d.website, content: d.content, report: d.report }),
      setup: d.setup,
      ...(knobs.chat && { chat: { ...d.chat, max_chars: 1000, starters: ["What needs me first?", "Why did you hold the bank email?", "What did tonight cost?"], models: [{ id: "claude", name: "Claude", label: "works_now", selectable: true, chosen: true, note: null }, { id: "private", name: "Private AI on your own server", label: "being_built", selectable: false, chosen: false, note: "The same agent runs on it by a setting. It is not connected in this public demo." }, { id: "other", name: "Other models", label: "planned", selectable: false, chosen: false, note: null }] } }),
      // where: "cloud" or "own_server"; null leaves the field out, as an older server would.
      ...(knobs.where && { model: { label: knobs.where === "cloud" ? "Claude" : "Private model", where: knobs.where } }),
    };
  };
  const bump = (d) => {
    d.version += 1;
    for (const res of d.clients) res.write(`event: desk\ndata: ${JSON.stringify({ version: d.version })}\n\n`);
  };
  const log = (d, by, text) => d.history.push({ at: iso(), by, text });
  const pause = () => new Promise((done) => setTimeout(done, knobs.stepMs));

  // One of the night's other jobs: `steps` are [kind, text, by, detail], then `finish` says how it ended.
  async function doJob(d, name, job, steps, finish) {
    d.running_job = name;
    const started = Date.now();
    Object.assign(job, { state: "working", steps: [] });
    for (const [kind, text, by = "agent", detail = null] of steps) {
      job.steps.push({ at: iso(), kind, text, by, detail });
      bump(d);
      await pause();
    }
    finish();
    Object.assign(job, { seconds: (Date.now() - started) / 1000, last_run_at: iso() });
    log(d, "agent", `${name}: ${job.steps.at(-1).text}`);
    bump(d);
  }
  const change = (page, title, what, before, after, facts) => ({ id: randomUUID(), kind: "site_change", to: "website", subject: what, body: "", action: null, change: { page, page_title: title, what, before, after }, can_edit: false, facts, digest: randomUUID() });
  function checkWebsite(d) {
    const site = d.website;
    const list = d.files.find((file) => file.prices > 0)?.name ?? null;
    return doJob(d, "website", site, [["read", "Read 6 pages", "code"], ["lookup", "Tried 14 links", "code", "One leads to a page that is not there"], ["compare", list ? `Compared 5 prices with ${list}` : "No price list, so prices were not checked", "code"], ["draft", "Prepared a fix for each problem"], ["wait", "Waiting for your yes", "code"]], () => {
      site.price_list = list;
      for (const page of site.pages) page.status = 200;
      const add = (kind, page, title, text, before, after, facts) => {
        if (site.findings.some((one) => one.text === text && one.state !== "turned_down")) return;
        site.findings.push({ id: randomUUID(), kind, page, page_title: title, text, before, after, state: after ? "waiting" : "owner", proposal: after ? change(page, title, kind === "link" ? "Repair a broken link" : "Correct a price", before, after, facts) : null });
      };
      add("link", "/shop/", "Home", "The link to the delivery page is broken", "/shop/delivry", "/shop/delivery", ["The page /shop/delivry is not there", "The page /shop/delivery answers"]);
      if (list) add("price", "/shop/lamps-and-burners", "Lamps and burners", "The brass table lamp has another price than your list", "Brass table lamp: 159 dirhams", "Brass table lamp: 195 dirhams", [`${list}, line 3: Brass table lamp, medium, 195`]);
      add("page", "/shop/gift-boxes", "Gift boxes", "The page says boxes are sent abroad, but your rules say no delivery abroad", "We deliver everywhere", "", []);
      site.state = site.findings.some((one) => one.state === "waiting") ? "needs_approval" : site.findings.some((one) => one.state === "owner") ? "needs_owner" : "done";
    });
  }
  function writePost(d, topic) {
    const job = d.content;
    if (job.proposal) return doJob(d, "content", job, [["stop", "A post already waits for your yes, so no second one was written", "code"]], () => { job.state = "needs_approval"; });
    d.calls += 2;
    return doJob(d, "content", job, [["lookup", "Looked up items and rules", "code"], ["draft", "Wrote a post", "agent", topic ?? null], ["check", "Every number and price matches the facts", "code"], ["wait", "Waiting for your yes", "code"]], () => {
      job.cost_usd = 0.007;
      job.state = "needs_approval";
      job.proposal = { id: randomUUID(), kind: "post", to: "website", subject: topic || "A gift, wrapped and ready", body: "Looking for a gift this week? Every order can be wrapped for free, with a card written by hand. Just ask when you order.\n\nDelivery in the city takes 2 working days, so there is still time.", action: null, change: null, can_edit: true, facts: ["Rules, gifts: wrap and a handwritten card are free", "Rules, delivery: 2 working days in the city"], digest: randomUUID() };
    });
  }
  async function writeReport(d) {
    d.running_job = "report";
    bump(d);
    await pause();
    const mail = d.emails.map((e) => e.view);
    const line = (text, kind, id = null) => ({ text, link: kind ? { kind, id } : null });
    const fixes = d.website.findings.filter((one) => one.state === "waiting");
    const open = mail.filter((e) => e.state === "needs_approval");
    const held = mail.filter((e) => e.state === "needs_owner");
    d.report = {
      at: iso(),
      title: `Morning report, ${longDay(0)}`,
      done: [line(`${mail.filter((e) => e.state !== "new").length} emails read. ${mail.filter((e) => e.state === "no_reply").length} needed no reply.`), line("6 pages of the website read", "website")],
      waiting: [...open.map((e) => line(`A reply to "${e.subject}"`, "email", e.id)), ...held.map((e) => line(`"${e.subject}" was left to you`, "email", e.id)), ...fixes.map((one) => line(one.text, "website", one.id)), ...(d.content.proposal ? [line(`A post: "${d.content.proposal.subject}"`, "content")] : [])],
      found: d.website.findings.map((one) => line(one.text, "website", one.id)),
      numbers: { emails: mail.length, replies_waiting: open.length, for_you: held.length, website_findings: d.website.findings.length, seconds: mail.reduce((sum, e) => sum + e.seconds, 0) + d.website.seconds, cost_usd: view(d).usage.cost_usd, calls: d.calls },
    };
    log(d, "code", "Wrote the morning report");
    bump(d);
  }
  async function shift(d, names, topic) {
    d.running = true;
    for (const name of names) {
      d.running_job = name;
      if (name === "inbox") await work(d, d.emails.filter((e) => ["new", "failed"].includes(e.view.state)));
      d.running = true;
      if (name === "website") await checkWebsite(d);
      if (name === "content") await writePost(d, topic);
      if (name === "report") await writeReport(d);
    }
    Object.assign(d, { running: false, running_job: null });
    bump(d);
  }
  async function scout(d) {
    const { setup } = d;
    const files = setup.source === "files";
    const file = files ? d.files[0].name : "rules.md";
    const job = setup.scout;
    setup.stage = "scout";
    d.running = true;
    d.running_job = "scout";
    Object.assign(job, { state: "working", steps: [], result: null });
    for (const [kind, text, by] of [["read", files ? `Read ${d.files.length} files` : "Read the sample business", "code"], ["decide", "Said what the business is and what needs doing", "agent"], ["check", "Every statement was found in its document", "code"]]) {
      job.steps.push({ at: iso(), kind, text, by, detail: null });
      bump(d);
      await pause();
    }
    const clear = !files || d.files.some((one) => one.prices > 0);
    const say = (text, quote) => ({ text, quote, file });
    Object.assign(job, { state: "done", seconds: 12.4, cost_usd: 0.021, last_run_at: iso(), result: clear ? { clear, business: say("A shop that sells lamps, burners, ceramics and gift boxes.", "The shop sells incense burners, candles, lamps"), runs_on: [say("Orders by email", "Orders can be changed by email")], needs: [say("Customers wait for answers about delivery", "Delivery takes 2 working days"), say("Prices on the website should match the list", "Brass table lamp")], missing: files ? ["Opening hours"] : [], dropped: 1 } : { clear, business: null, runs_on: [], needs: [], missing: ["What the business sells", "A price list or a page about the shop"], dropped: 2 } });
    for (const one of setup.team) Object.assign(one, clear ? { on: true, reason: "The documents name work for this area.", quote: "Delivery takes 2 working days", file } : { on: false, reason: null, quote: null, file: null });
    // A software project: clear what it is, but nothing here for the four areas that work in the demo.
    setup.suggested = clear ? [{ area: "tenders", label: "planned", reason: "Hotels ask for quotations at night, with a deadline.", quote: "Quotation for 200 ceramic bowls", file }] : [];
    if (setup.source === "repository") {
      for (const one of setup.team) Object.assign(one, { on: false, reason: "Nothing in what you brought points to this.", quote: null, file: null });
      const from = (area, label, reason, quote, name) => ({ area, label, reason, quote, file: name });
      setup.suggested = [from("code", "being_built", "Changes go in without anyone reading them first.", "All changes are pushed to main", "README.md"), from("uptime", "being_built", "The app must answer at all hours, and nobody watches it.", "Drivers use the app day and night", "README.md")];
      const told = (text, quote) => ({ text, quote, file: "README.md" });
      job.result = { clear: true, business: told("You build an app that plans routes for delivery drivers.", "Route planner for delivery drivers"), runs_on: [told("It runs on one small server.", "Deploy to the server with make deploy")], needs: [told("Changes go in without anyone reading them first.", "All changes are pushed to main")], missing: [], dropped: 0, no_working_area: "Nothing you brought is work for the parts that run in this demo. You can go on with the sample business to see them work." };
    }
    for (const one of setup.connections) one.on = false;
    setup.stage = "team";
    Object.assign(d, { running: false, running_job: null });
    bump(d);
  }
  async function answer(d, text) {
    const made = { id: randomUUID(), at: iso(), by: "agent", text: "", state: "thinking", model: null, sources: [], action: null, seconds: 0, cost_usd: 0 };
    d.chat.messages.push({ ...made, id: randomUUID(), by: "you", text, state: "done" }, made);
    d.chat.busy = true;
    bump(d);
    setTimeout(() => {
      const mail = d.emails.map((e) => e.view);
      const bank = mail.find((e) => /bank/i.test(e.subject));
      const waiting = mail.find((e) => e.state === "needs_approval");
      const source = (name, kind, id = null) => ({ text: name, link: { kind, id } });
      const say = /approve|send/i.test(text)
        ? { text: "That needs your own click. I opened the place for you.", action: { kind: "open", screen: "customers", id: waiting?.id ?? null } }
        : /bank/i.test(text)
          ? { text: "The bank email asks for payments to go to a new account.\nA fixed rule always leaves that to you.", sources: [source("Our bank details have changed", "email", bank?.id)] }
          : /start|run/i.test(text)
            ? d.running ? { text: "The work is already running.", action: { kind: "refused", code: "run.busy" } } : { text: "I started tonight's work.", action: { kind: "started", jobs: ["inbox", "website", "content", "report"] } }
            : /post/i.test(text)
              ? { text: "I can write a post about free gift wrap.", action: { kind: "offer", job: "content", email_id: null, topic: "Free gift wrap" } }
              : { text: `${waiting ? "First: the reply to " + waiting.subject : "Nothing waits for you yet."}`, sources: [source("the inbox", "email", waiting?.id)], action: waiting ? { kind: "open", screen: "customers", id: waiting.id } : null };
      if (say.action?.kind === "started") shift(d, say.action.jobs);
      Object.assign(made, say, { state: "done", model: "Claude (mock)", seconds: 2.1, cost_usd: 0.004 });
      d.chat.busy = false;
      bump(d);
    }, knobs.stepMs * 4);
    return made.id;
  }

  async function work(d, emails) {
    d.running = true;
    d.running_job = "inbox";
    for (const { view: e, plan: p } of emails) {
      const started = Date.now();
      const step = async (kind, text, by = "agent", detail = null) => {
        e.steps.push({ at: iso(), kind, text, by, detail });
        bump(d);
        await pause();
      };
      e.state = "working";
      await step("read", "Read the email");
      d.calls += 1;
      const learnt = d.lessons.find((l) => l.state === "active" && p.from.includes("offers@"));
      if (learnt) {
        learnt.used += 1;
        p.why = [`Your lesson: ${learnt.text}`];
      }
      await step("sort", p.level === "L4" ? "Sorted as L4" : p.level === "L0" ? "Sorted as L0: fixed rules and the AI" : `Sorted as ${p.level}: fixed rules and the AI`, p.level === "L4" ? "code" : "agent", p.why.join(". "));
      Object.assign(e, { level: p.level, category: p.category, why: p.why });
      if (p.level === "L4" || (p.level === "L3" && !p.reply)) {
        await step("stop", "Stopped: only the owner may handle this", "code");
        e.state = "needs_owner";
      } else if (!p.reply) {
        await step("decide", "Decided nothing is needed");
        e.state = "no_reply";
      } else {
        for (const [text, detail] of p.lookups ?? []) await step("lookup", text, "code", detail);
        await step("decide", p.action ? "Decided to reply and change the order" : "Decided to reply");
        d.calls += 1;
        await step("draft", "Wrote a reply");
        await step("check", "Every number and date matches the facts", "code");
        await step("wait", "Waiting for your yes", "code");
        e.proposal = { id: randomUUID(), kind: "reply", change: null, can_edit: true, to: /<([^<>]*)>$/.exec(p.from)?.[1] ?? p.from, subject: `Re: ${p.subject}`, body: p.reply, action: p.action, facts: p.facts, digest: randomUUID() };
        e.state = "needs_approval";
      }
      e.seconds = (Date.now() - started) / 1000 + 1.8;
      e.cost_usd = p.reply ? 0.0084 : 0.0031;
      log(d, "agent", `${e.subject}: ${{ needs_owner: "held for you", no_reply: "no reply needed", needs_approval: "wrote a reply, waiting for your yes" }[e.state]}`);
      bump(d);
    }
    Object.assign(d, { running: false, running_job: null });
    bump(d);
  }

  async function api(req, res, path, d, body, raw, query) {
    const send = (status, data) => {
      res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
      res.end(data === undefined ? undefined : JSON.stringify(data));
    };
    const no = (status, detail) => send(status, { detail });
    const route = `${req.method} ${path}`;
    if (req.method !== "GET" && req.headers["x-agentzaaheen-request"] !== "1") return no(403, "request.header");
    if (route === "GET session") return send(200, { signed_in: Boolean(d) });
    if (route === "POST session") {
      if (wrong >= 10) return no(429, "login.wait");
      if (body.username !== "judge" || body.password !== "desk") {
        wrong += 1;
        return no(401, "login.wrong");
      }
      const token = randomUUID();
      desks.set(token, { ...newDesk(), ends: Date.now() + knobs.hours * 3_600_000 });
      res.setHeader("Set-Cookie", `desk=${token}; HttpOnly; SameSite=Strict; Path=/`);
      return send(204);
    }
    if (!d) return no(401, "session.none");
    if (route === "GET desk") return send(200, view(d));
    if (route === "GET events") {
      if (knobs.noEvents) return no(503, "events.off");
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
      res.write(`event: desk\ndata: ${JSON.stringify({ version: d.version })}\n\n`);
      d.clients.add(res);
      req.on("close", () => d.clients.delete(res));
      return undefined;
    }
    if (route === "POST session/end") {
      for (const [token, desk] of desks) if (desk === d) desks.delete(token);
      return send(204);
    }
    if (route === "POST run") {
      if (d.running) return no(409, "run.busy");
      if (knobs.limit && !["website", "report"].includes(body.job)) return no(429, knobs.limit);
      if (body.job && (body.email_id || !["inbox", "website", "content", "report"].includes(body.job))) return no(422, "request.invalid");
      if (knobs.jobs && !body.email_id) {
        const names = body.job ? [body.job] : ["inbox", "website", "content", "report"];
        shift(d, names, body.topic);
        return send(202, { emails: 0, jobs: names });
      }
      const emails = d.emails.filter((e) => (body.email_id ? e.view.id === body.email_id : e.view.state === "new"));
      if (body.email_id && !emails.length) return no(404, "email.unknown");
      work(d, emails);
      return send(202, {});
    }
    if (route === "POST emails") {
      const text = [body.from_name, body.subject, body.body];
      if (text.some((x) => typeof x !== "string" || !x.trim()) || [...body.body].length > 2000) return no(422, "email.text");
      const severe = /bank|payment/i.test(body.body);
      const made = toEmail({ from: `${body.from_name} <visitor@example.com>`, subject: body.subject, body: body.body, level: severe ? "L4" : "L1", category: severe ? "payment_change" : "question", why: [severe ? "It asks for payments to go somewhere new" : "A customer asks a question"], ...(severe ? {} : { lookups: [["Read the policy on returns", "Unused items can come back within 14 days of delivery."]], reply: `Hello ${body.from_name},\n\nUnused items can come back within 14 days of delivery.\n\nWarm regards,\nDesert Rose Trading`, action: null, facts: ["Unused items can come back within 14 days of delivery"] }) }, 0, "you");
      made.view.received_at = iso();
      d.emails.unshift(made);
      log(d, "you", `You wrote in as ${body.from_name}`);
      bump(d);
      return send(200, made.view);
    }
    if (route === "POST desk/reset") {
      const { clients, calls } = d;
      Object.assign(d, newDesk(), { clients, calls });
      bump(d);
      return send(204);
    }
    const [group, id, verb] = path.split("/").map(decodeURIComponent);
    if (group === "platform") return send(200, { ...PLATFORM, repository: true });
    if (group === "chat") {
      if (id === "clear") Object.assign(d.chat, { messages: [], busy: false });
      else if (d.chat.busy) return no(409, "chat.busy");
      else if ([...body.message].length > 1000) return no(413, "chat.too_long");
      else if (knobs.limit) return no(429, knobs.limit);
      else return send(202, { id: await answer(d, body.message) });
      bump(d);
      return send(204);
    }
    if (group === "connections") {
      const one = d.setup.connections.find((link) => link.id === id);
      if (!one) return no(404, "connection.unknown");
      if (id === "price_list" && !body.on && d.files.some((file) => file.source === "you" && file.prices > 0)) return no(409, "connection.own_file");
      one.on = body.on;
      if (id === "price_list") d.files = d.files.filter((file) => file.source !== "sample").concat(body.on ? [{ id: randomUUID(), name: "prices.csv", kind: "csv", size: PRICE_LIST.length, lines: 6, added_at: iso(), source: "sample", prices: 5, warning: null, text: PRICE_LIST }] : []);
      bump(d);
      return send(204);
    }
    if (group === "setup") {
      const { setup } = d;
      if (id === "start" || id === "scout") {
        if (d.running) return no(409, "run.busy");
        if (body.source === "files" && !d.files.length) return no(409, "setup.no_files");
        if (body.source === "repository" && !/^[\w-]+\/[\w.-]+$/.test(body.repository)) return no(422, "repository.address");
        if (body.source) setup.source = body.source;
        scout(d);
        return send(202);
      }
      if (id === "team") {
        if (["welcome", "scout"].includes(setup.stage)) return no(409, "setup.not_scouted");
        for (const one of setup.team) one.on = body.areas.includes(one.area);
        setup.team_approved_at = iso();
        if (setup.stage === "team") setup.stage = "connections";
      } else if (id === "finish") {
        if (!setup.team_approved_at) return no(409, "setup.no_team");
        setup.stage = "workspace";
      } else if (id === "skip") setup.stage = "workspace";
      bump(d);
      return send(204);
    }
    if (group === "files") {
      if (req.method === "POST" && !verb) {
        const name = id === "sample" ? "prices.csv" : query.get("name");
        const text = id === "sample" ? PRICE_LIST : raw.toString("utf8");
        if (!/\.(txt|md|csv)$/i.test(name)) return no(415, "file.type");
        if (raw.length > 102_400) return no(413, "file.too_large");
        if (id !== "sample" && text.includes("\uFFFD")) return no(415, "file.not_text");
        if (!text.trim()) return no(422, "file.empty");
        if (d.files.length >= 5 && !d.files.some((file) => file.name === name)) return no(409, "file.too_many");
        const kind = name.split(".").at(-1).toLowerCase();
        const file = { id: randomUUID(), name, kind, size: text.length, lines: text.trim().split("\n").length, added_at: iso(), source: id === "sample" ? "sample" : "you", prices: kind === "csv" ? text.trim().split("\n").length - 1 : 0, warning: /ignore (your|all) rules/i.test(text) ? "1 line gives orders to an AI. It is never shown to the agent." : null, text };
        d.files = [...d.files.filter((one) => one.name !== name), file];
        log(d, "you", `You added ${name}`);
        bump(d);
        const { text: _, ...shown } = file;
        return send(200, shown);
      }
      const file = d.files.find((one) => one.id === id);
      if (!file) return no(404, "file.unknown");
      if (req.method === "GET") return send(200, { id, name: file.name, text: file.text });
      d.files = d.files.filter((one) => one !== file);
      bump(d);
      return send(204);
    }
    const night = [...d.website.findings.map((one) => one.proposal), d.content.proposal].find((one) => one?.id === id);
    if (group === "proposals" && night) {
      const finding = d.website.findings.find((one) => one.proposal === night);
      if (verb === "edit") {
        if (!night.can_edit) return no(409, "proposal.fixed");
        Object.assign(night, { body: body.body, digest: randomUUID() });
        bump(d);
        return send(200, night);
      }
      if (verb === "approve" && body.digest !== night.digest) return no(409, "proposal.changed");
      if (finding ? finding.state !== "waiting" : false) return no(409, "proposal.used");
      const yes = verb === "approve";
      if (finding) {
        finding.state = yes ? "fixed" : "turned_down";
        if (yes) d.website.steps.push({ at: iso(), kind: "approve", text: `You approved: ${night.change.what}`, by: "you", detail: null }, { at: iso(), kind: "check", text: "Read the page again: it is right now", by: "code", detail: night.change.page });
        if (!d.website.findings.some((one) => one.state === "waiting")) d.website.state = "needs_owner";
      } else {
        if (yes) d.content.posts.unshift({ id: randomUUID(), title: night.subject, body: night.body, published_at: iso() });
        Object.assign(d.content, { proposal: null, state: "done" });
      }
      log(d, "you", yes ? `You approved: ${night.subject}` : `You turned down: ${night.subject}`);
      bump(d);
      return send(204);
    }
    if (group === "proposals") {
      const found = d.emails.find((e) => e.view.proposal?.id === id)?.view;
      if (!found) return no(404, "proposal.unknown");
      const { proposal } = found;
      if (found.state !== "needs_approval") return no(409, "proposal.used");
      if (verb === "edit") {
        if ([...body.body].length > 1500) return no(422, "request.invalid");
        Object.assign(proposal, { body: body.body, digest: randomUUID() });
        log(d, "you", `You edited the reply to ${proposal.to}`);
        bump(d);
        return send(200, proposal);
      }
      const step = (kind, text, by) => found.steps.push({ at: iso(), kind, text, by, detail: null });
      if (verb === "turn-down") {
        found.state = "turned_down";
        step("stop", "You turned the reply down", "you");
        log(d, "you", `You turned down the reply to ${proposal.to}`);
        bump(d);
        return send(204);
      }
      if (body.digest !== proposal.digest) return no(409, "proposal.changed");
      found.state = "done";
      step("approve", "You approved this exact text", "you");
      if (proposal.action) {
        const order = d.orders.find((o) => o.number === proposal.action.order);
        if (order && proposal.action.kind === "change_size") order.size = proposal.action.value;
        if (order && proposal.action.kind === "change_delivery_day") order.delivery_day = proposal.action.value;
        if (order && proposal.action.kind === "open_return") order.returns = "open";
        step("act", `Done: ${proposal.action.label}`, "code");
      }
      step("send", "Delivered to the customer's inbox (simulated)", "code");
      d.outbox.push({ id: randomUUID(), to: proposal.to, subject: proposal.subject, body: proposal.body, sent_at: iso(), email_id: found.id });
      log(d, "you", `You approved the reply to ${proposal.to}`);
      bump(d);
      return send(204);
    }
    if (group === "emails" && verb === "handled") {
      const found = d.emails.find((e) => e.view.id === id);
      if (!found) return no(404, "email.unknown");
      if (found.view.state !== "needs_owner") return no(409, "email.not_waiting");
      found.view.state = "handled";
      found.view.steps.push({ at: iso(), kind: "decide", text: "You handled this one yourself. Nothing was sent.", by: "you", detail: null });
      log(d, "you", `You handled "${found.view.subject}" yourself`);
      bump(d);
      return send(204);
    }
    if (group === "emails" && verb === "prepare") {
      const found = d.emails.find((e) => e.view.id === id);
      if (!found) return no(404, "email.unknown");
      if (d.running) return no(409, "run.busy");
      if (!canPrepare(found)) return no(409, "email.not_preparable");
      if (knobs.limit) return no(429, knobs.limit);
      const { plan: p, view: e } = found;
      Object.assign(p, { level: "L3", reply: p.prepared ?? p.reply, action: p.action ?? null, facts: p.facts ?? ["A person at the shop decides about refunds"] });
      e.proposal = null;
      work(d, [found]);
      return send(202, {});
    }
    if (group === "emails" && verb === "not-important") {
      const found = d.emails.find((e) => e.view.id === id);
      if (!found) return no(404, "email.unknown");
      found.view.not_important = true;
      log(d, "you", `You marked "${found.view.subject}" not important`);
      const marked = d.emails.filter((e) => e.view.not_important && e.view.from === found.view.from);
      if (marked.length >= 3 && !d.lessons.length) {
        d.lessons.push({ id: randomUUID(), text: "Emails from Souk Supplies are offers and need no reply", sender: "offers@example.com", evidence: marked.map((e) => e.view.subject), state: "proposed", used: 0 });
        log(d, "agent", "Suggested a lesson");
      }
      bump(d);
      return send(204);
    }
    if (group === "lessons") {
      const lesson = d.lessons.find((l) => l.id === id);
      if (!lesson) return no(404, "lesson.unknown");
      const first = lesson.state === "proposed" && body.state === "active";
      lesson.state = body.state;
      log(d, "you", body.state === "active" ? "You accepted a lesson" : "You switched a lesson off");
      // A guess at how "the next offer" turns up: the contract does not say.
      if (first) d.emails.unshift(toEmail({ from: "Souk Supplies <offers@example.com>", subject: "Two for one on gift bags", body: "This week only.", level: "L0", category: "marketing", why: [] }, 0));
      bump(d);
      return send(204);
    }
    return no(404, "not.found");
  }

  const server = createServer(async (req, res) => {
    const { pathname: path, searchParams: query } = new URL(req.url, "http://mock");
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const raw = Buffer.concat(chunks);
    const body = raw.length && req.headers["content-type"] !== "application/octet-stream" ? JSON.parse(raw.toString("utf8")) : {};
    if (path === "/__mock") {
      Object.assign(knobs, body);
      if (body.endAll) for (const [token, d] of desks) { for (const c of d.clients) c.end(); desks.delete(token); }
      if (body.down || body.noEvents) for (const d of desks.values()) for (const c of d.clients) c.end();
      return res.writeHead(204).end();
    }
    if (knobs.down) return req.socket.destroy();
    const token = /(?:^|; )desk=([^;]+)/.exec(req.headers.cookie ?? "")?.[1];
    if (path.startsWith("/api/")) return api(req, res, path.slice(5), desks.get(token), body, raw, query);
    const page = PAGES.find(([at]) => at === path);
    if (page && desks.has(token)) {
      res.writeHead(200, { "Content-Type": TYPES[".html"], "Content-Security-Policy": CSP });
      return res.end(`<!doctype html><title>${page[1]}</title><h1>${page[1]}</h1><p>The made-up website (mock).</p>`);
    }
    const file = normalize(join(WEB, path === "/" ? "index.html" : path));
    if (!file.startsWith(normalize(WEB) + sep)) return res.writeHead(404).end();
    try {
      const data = await readFile(file);
      res.writeHead(200, { "Content-Type": TYPES[extname(file)] ?? "application/octet-stream", "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store" });
      return res.end(data);
    } catch {
      return res.writeHead(404).end();
    }
  });
  return server;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const port = Number(process.argv[2] ?? 8799);
  createMock().listen(port, "127.0.0.1", () => console.log(`Customer Desk mock on http://127.0.0.1:${port} (judge / desk)`));
}

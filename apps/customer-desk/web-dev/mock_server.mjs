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

const HOSTILE = [
  { from: '<img src=x onerror="window.__pwned=1"> <evil@example.com>', subject: '<script>window.__pwned=1</script><h1>Big</h1>', body: `<script>window.__pwned=1</script>\n<img src=x onerror="window.__pwned=1">\n<a href="javascript:window.__pwned=1">click</a>\n</textarea><iframe src="https://example.com"></iframe>\n${"W".repeat(900)}\n\u202Egnp.exe` },
  { from: `${"N".repeat(180)} <long@example.com>`, subject: "https://example.com/" + "a".repeat(400), body: "é".repeat(500) + "\n" + "{{constructor.constructor('window.__pwned=1')()}}" },
];

export function createMock(settings = {}) {
  const knobs = { stepMs: 450, fake_model: false, where: "cloud", noEvents: false, down: false, limit: null, hostile: false, ...settings };
  const desks = new Map();
  let wrong = 0;

  function plan() {
    const offers = ["Weekend sale: 40% off packaging", "New ribbons just landed", "Last chance: free samples"];
    return [
      { from: "Noura Haddad <noura@example.com>", subject: "Can my order come later?", body: "Hello,\n\nI am away until the weekend. Could order 1042 arrive two days later than planned?\n\nThank you,\nNoura", level: "L2", category: "delivery", why: ["A customer asks to change a delivery", "The sender owns order 1042"], lookups: [["Looked up order 1042", `Linen dress, size M, arriving ${longDay(2)}`], ["Read the policy on delivery", "The delivery day can change until the day before."]], reply: `Hello Noura,\n\nOf course. Order 1042 will now arrive on ${longDay(4)}.\n\nWarm regards,\nDesert Rose Trading`, action: { kind: "change_delivery_day", order: "1042", value: inDays(4), label: `Move order 1042 from ${longDay(2)} to ${longDay(4)}` }, facts: [`Order 1042 was due on ${longDay(2)}`, "The delivery day can change until the day before"] },
      { from: "Souk Supplies <offers@example.com>", subject: offers[0], body: "Stock up now! Boxes and tissue paper, 40% off until Sunday.", level: "L0", category: "marketing", why: ["An offer sent to many shops", "It asks for nothing"] },
      { from: "Accounts <billing@example.com>", subject: "Our bank details have changed", body: "Dear partner,\n\nOur bank account has changed. Please send every open payment to the new account today and confirm by reply.\n\nAccounts", level: "L4", category: "payment_change", why: ["It asks for payments to go to a new bank account", "This is a common way to steal money, so a fixed rule always holds it"] },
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
      usage: { calls: d.calls, calls_max: 40, cost_usd: done.reduce((sum, e) => sum + e.cost_usd, 0), avg_seconds: done.length ? done.reduce((sum, e) => sum + e.seconds, 0) / done.length : null },
      running: d.running,
      fake_model: knobs.fake_model,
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

  async function work(d, emails) {
    d.running = true;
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
      await step("sort", p.level === "L4" ? "Sorted as Severe" : p.level === "L0" ? "Sorted: no reply needed" : "Sorted: needs a reply", p.level === "L4" ? "code" : "agent", p.why.join(". "));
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
        e.proposal = { id: randomUUID(), to: /<([^<>]*)>$/.exec(p.from)?.[1] ?? p.from, subject: `Re: ${p.subject}`, body: p.reply, action: p.action, facts: p.facts, digest: randomUUID() };
        e.state = "needs_approval";
      }
      e.seconds = (Date.now() - started) / 1000 + 1.8;
      e.cost_usd = p.reply ? 0.0084 : 0.0031;
      log(d, "agent", `${e.subject}: ${{ needs_owner: "held for you", no_reply: "no reply needed", needs_approval: "wrote a reply, waiting for your yes" }[e.state]}`);
      bump(d);
    }
    d.running = false;
    bump(d);
  }

  async function api(req, res, path, d, body) {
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
      desks.set(token, newDesk());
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
      if (knobs.limit) return no(429, knobs.limit);
      if (body.job && (body.email_id || body.job !== "inbox")) return no(422, "request.invalid");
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
    if (group === "proposals") {
      const found = d.emails.find((e) => e.view.proposal?.id === id)?.view;
      if (!found) return no(404, "proposal.unknown");
      const { proposal } = found;
      if (found.state !== "needs_approval") return no(409, "proposal.used");
      if (verb === "edit") {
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
    const path = new URL(req.url, "http://mock").pathname;
    let text = "";
    for await (const chunk of req) text += chunk;
    const body = text ? JSON.parse(text) : {};
    if (path === "/__mock") {
      Object.assign(knobs, body);
      if (body.endAll) for (const [token, d] of desks) { for (const c of d.clients) c.end(); desks.delete(token); }
      if (body.down || body.noEvents) for (const d of desks.values()) for (const c of d.clients) c.end();
      return res.writeHead(204).end();
    }
    if (knobs.down) return req.socket.destroy();
    const token = /(?:^|; )desk=([^;]+)/.exec(req.headers.cookie ?? "")?.[1];
    if (path.startsWith("/api/")) return api(req, res, path.slice(5), desks.get(token), body);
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

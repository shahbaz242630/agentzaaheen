// Run: node --test "apps/customer-desk/web-dev/*.test.mjs"   (Node 22+, nothing to install)
import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { after, before, test } from "node:test";

import { PREVIEWS } from "../web/js/previews.js";
import { PROBLEM, canTeach, explain, fact, gist, greeting, howMany, isLong, isOver, jobs, modelWords, money, notYet, person, plain, reasonsOf, seconds, stepDetail, typingNotice, unCode, waitingItems, when } from "../web/js/words.js";
import { createMock } from "./mock_server.mjs";

const WEB = new URL("../web/", import.meta.url);

test("the page never turns text into HTML, and asks for nothing from outside", async () => {
  const scripts = (await readdir(new URL("js/", WEB))).map((name) => `js/${name}`);
  for (const name of ["index.html", "app.css", ...scripts]) {
    const text = await readFile(new URL(name, WEB), "utf8");
    assert.doesNotMatch(text, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|DOMParser|createContextualFragment/, name);
    const outside = [...text.matchAll(/(?:https?:)?\/\/[\w.-]+\.[a-z]{2,}[^\s"'`)]*/g)].map((m) => m[0]).filter((url) => !url.startsWith("http://www.w3.org/2000/svg"));
    assert.deepEqual(outside, [], name);
    assert.doesNotMatch(text, /@import/, name);
    for (const [, url] of text.matchAll(/url\(["']?([^"')]+)/g)) assert.match(url, /^fonts\/[\w-]+\.woff2$/, name);
  }
  const html = await readFile(new URL("index.html", WEB), "utf8");
  assert.doesNotMatch(html, /<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)/i);
});

test("every error code of the contract has its own words", () => {
  for (const code of ["login.wrong", "login.wait", "run.busy", "limit.desk", "limit.day", "limit.total", "limit.unavailable", "login.needed", "login.full", "proposal.changed", "proposal.used", "proposal.not_possible", "proposal.unknown", "email.not_preparable", "proposal.fixed", "file.too_large", "file.type", "file.not_text", "file.not_csv", "file.empty", "file.name", "file.too_many", "file.unknown", "email.unknown", "email.busy", "email.too_long", "lesson.unknown", "desk.unavailable", "setup.no_files", "setup.not_scouted", "setup.no_team", "setup.unfinished", "area.off", "connection.off", "connection.not_here", "connection.own_file", "chat.busy", "chat.too_long", "chat.model", "secret.missing", "login.many", "limit.visitor", "email.not_waiting", "file.too_many_lines", "file.too_often", "file.busy", "request.invalid", "request.busy", "request.slow", "repository.address", "repository.unknown", "repository.too_large", "repository.unavailable", "request.too_many", "server.error"])
    assert.equal(explain({ status: 400, code }), PROBLEM[code]);
  assert.match(explain({ status: 422, code: "something.new" }), /was not accepted/);
  assert.match(explain({ status: 400, code: "request.header" }), /Reload the page/);
  assert.match(explain({ status: 418, code: "brand.new" }), /Wait a moment/);
  assert.match(explain({ status: 500, code: null }), /try again/);
});

test("where the AI runs is said only when known, and the typing notice agrees", () => {
  assert.match(modelWords({ where: "cloud" }), /runs on Claude, in the cloud/);
  assert.match(modelWords({ where: "own_server" }), /Nothing is sent to an AI company/);
  assert.match(typingNotice({ where: "cloud" }), /Anthropic's Claude/);
  for (const model of [undefined, null, {}, { where: "elsewhere" }]) assert.equal(modelWords(model), null);
  for (const model of [undefined, { where: "own_server" }, { where: "elsewhere" }]) assert.equal(typingNotice(model), "Do not type real personal details.");
  assert.match(PROBLEM["limit.total"], /this month/);
});

test("a preview is a fixed example: it calls nothing, runs nothing and measures nothing", async () => {
  const source = await readFile(new URL("js/previews.js", WEB), "utf8");
  assert.doesNotMatch(source, /fetch|api\.js|setTimeout|setInterval|EventSource|s\.desk/);
  assert.match(source, /Preview\. This part is not built yet; the content is an example\./);
  assert.equal(PREVIEWS.length, 6);
  for (const one of PREVIEWS) {
    assert.ok(["being_built", "planned"].includes(one.status), one.id);
    for (const item of one.items) {
      assert.match(item.meta, /^Example: /, item.title);
      assert.doesNotMatch(JSON.stringify(item), /%|\bseconds?\b|\bms\b|\$\d|\b(was|were) (sent|fixed|published|checked|restored)\b/i, item.title);
    }
  }
});

test("codes become words, and an older server shows only the jobs it has", () => {
  assert.equal(unCode("Sorted as L3: fixed rules and the AI."), "Sorted as High: fixed rules and the AI.");
  assert.equal(unCode("Lamp L20, model XL4"), "Lamp L20, model XL4");
  assert.equal(stepDetail({ kind: "sort", detail: "how_to" }), "Kind: how to");
  const usage = {};
  assert.deepEqual(jobs({ ...desk([mail("1", "new")]), usage }).map((job) => job.id), ["customers"]);
});

test("senders, sums and open-ended fields read well", () => {
  assert.deepEqual(person("Noura <n@example.com>"), { name: "Noura", address: "n@example.com" });
  assert.deepEqual(person("n@example.com"), { name: "n@example.com", address: "" });
  assert.equal(person('<img src=x onerror="1"> <e@example.com>').address, "e@example.com");
  assert.equal(person(null).name, "Unknown sender");
  assert.equal(money(0.0084), "$0.008");
  assert.equal(money(0.0002), "<$0.001");
  assert.equal(money(undefined), "-");
  assert.equal(seconds(4.21), "4.2 s");
  assert.equal(seconds(null), "-");
  assert.equal(plain({ name: "Order", value: 3 }), "Order: 3");
  assert.equal(plain(null), "");
  assert.equal(seconds(0), "<0.1 s");
  assert.equal(fact("[policy:returns] 14 days."), "Policy on returns: 14 days.");
  assert.equal(fact("[order:DR-1042] Sent."), "Order DR-1042: Sent.");
  assert.equal(fact("prices.csv, line 4: 45"), "prices.csv, line 4: 45");
  assert.equal(isLong("Hello"), false);
  assert.equal(gist("Hello,\n\nWe buy\nbowls.\n\nAnna"), "We buy bowls. Anna");
  assert.equal(gist("Hi"), "Hi");
  assert.match(gist(`${"bowls and lamps, ".repeat(20)}`), /(bowls|and|lamps)…$/);
  assert.equal(gist("x".repeat(400)).length, 131);
  assert.deepEqual([4, 8, 13, 20].map((hour) => greeting(new Date(2026, 11, 24, hour))), ["Good evening", "Good morning", "Good afternoon", "Good evening"]);
  assert.deepEqual(reasonsOf({ why: ["Rule: words about money.", "It asks you to pay into a new account."] }), ["It asks you to pay into a new account."]);
  assert.equal(howMany([{ yes: true }, { yes: true }, {}]), "Two things wait for your yes, and one I left to you.");
  assert.match(notYet([{ label: "being_built" }]), /^We are building these parts now.*sample business/);
  assert.match(notYet([{ label: "being_built" }, { label: "planned" }]), /^These parts are in progress or coming next/);
  assert.match(notYet([]), /^The parts that work in this demo/);
  assert.equal(howMany([{}]), "Nothing needs your yes, and one I left to you.");
  assert.equal(isLong("x".repeat(900)), true);
  assert.equal(when("not a date"), "");
});

test("a demo is over only when its time is, not when its session is simply gone", () => {
  const hour = 3_600_000;
  assert.equal(isOver({ seconds_left: 7200 }, 0, hour), false);
  assert.equal(isOver({ seconds_left: 7200 }, 0, 2 * hour), true);
  assert.equal(isOver({ seconds_left: 7200 }, 0, 2 * hour - 59_000), true);
  for (const unknown of [undefined, null, {}]) assert.equal(isOver(unknown, 0, 99 * hour), false);
});

test("nothing a visitor types is ever kept in the browser's storage", async () => {
  for (const name of await readdir(new URL("js/", WEB))) {
    const text = await readFile(new URL(`js/${name}`, WEB), "utf8");
    assert.doesNotMatch(text, /sessionStorage|indexedDB|document\.cookie/, name);
    for (const [, key] of text.matchAll(/localStorage\.\w+\(("[^"]*"|[^,)]*)/g)) assert.equal(key, '"desk-theme"', name);
    for (const [, sent] of text.matchAll(/\.postMessage\(([^)]*)\)/g)) assert.equal(sent, '"signed-out"', name);
  }
});

const mail = (id, state, more = {}) => ({ id, state, level: "L0", from: "Offers <o@example.com>", source: "sample", not_important: false, ...more });
const desk = (emails, more = {}) => ({ emails, lessons: [], outbox: [], running: false, ...more });

test("what waits is in one order: what needs a yes first, then what was left to the owner", () => {
  const d = desk([mail("1", "needs_owner", { level: "L4", subject: "Bank" }), mail("2", "needs_approval", { subject: "Bowls" }), mail("3", "no_reply")], {
    website: { findings: [{ id: "f", state: "waiting", text: "Price" }, { id: "g", state: "owner", text: "Text" }, { id: "h", state: "fixed", text: "Link" }], pages: [], steps: [] },
    content: { proposal: { id: "p", subject: "Post" }, posts: [], steps: [] },
    lessons: [{ id: "l", state: "proposed", text: "Offers" }, { id: "m", state: "active", text: "Old" }],
  });
  assert.deepEqual(waitingItems(d).map((item) => `${item.type}:${item.id}${item.yes ? "!" : ""}`), ["email:2!", "finding:f!", "post:p!", "lesson:l!", "email:1", "finding:g"]);
});

test("every screen's script can be loaded, so no name is missing", async () => {
  for (const name of ["views.js", "talk.js", "pages.js", "team.js", "journey.js"]) assert.ok(Object.keys(await import(`../web/js/${name}`)).length > 0, name);
});

test("important and severe emails are never offered for teaching", () => {
  assert.equal(canTeach(mail("1", "no_reply")), true);
  assert.equal(canTeach(mail("1", "no_reply", { level: "L3" })), false);
  assert.equal(canTeach(mail("1", "needs_owner", { level: "L4" })), false);
});

let server;
let base;
before(async () => {
  server = createMock({ stepMs: 1 });
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  base = `http://127.0.0.1:${server.address().port}`;
});
after(() => {
  server.closeAllConnections();
  server.close();
});

test("the mock keeps the contract the page is built on", async () => {
  let cookie = "";
  const ask = async (method, path, body, headers = { "X-AgentZaaheen-Request": "1" }) => {
    const res = await fetch(`${base}/api/${path}`, { method, headers: { ...headers, cookie }, body: body && JSON.stringify(body) });
    cookie = res.headers.get("set-cookie")?.split(";")[0] ?? cookie;
    const text = await res.text();
    return { status: res.status, data: text ? JSON.parse(text) : null };
  };
  assert.equal((await ask("GET", "desk")).status, 401);
  assert.equal((await ask("POST", "session", { username: "judge", password: "no" })).data.detail, "login.wrong");
  assert.equal((await ask("POST", "session", { username: "judge", password: "desk" }, {})).status, 403);
  assert.equal((await ask("POST", "session", { username: "judge", password: "desk" })).status, 204);
  assert.equal((await ask("POST", "run", {})).status, 202);
  assert.equal((await ask("POST", "run", {})).data.detail, "run.busy");
  let d;
  do d = (await ask("GET", "desk")).data;
  while (d.running);
  const severe = d.emails.find((email) => email.level === "L4");
  assert.equal(severe.state, "needs_owner");
  assert.equal(severe.proposal, null);
  const { proposal } = d.emails.find((email) => email.state === "needs_approval");
  const edited = (await ask("POST", `proposals/${proposal.id}/edit`, { body: "New words" })).data;
  assert.equal((await ask("POST", `proposals/${proposal.id}/approve`, { digest: proposal.digest })).data.detail, "proposal.changed");
  assert.equal((await ask("POST", `proposals/${proposal.id}/approve`, { digest: edited.digest })).status, 204);
  assert.equal((await ask("POST", `proposals/${proposal.id}/approve`, { digest: edited.digest })).data.detail, "proposal.used");
  assert.equal((await ask("GET", "desk")).data.outbox[0].body, "New words");
  for (const email of d.emails) assert.match(email.from, /@example\.com>$/);
});

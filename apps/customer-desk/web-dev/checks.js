// DEV ONLY. Everything that can go wrong, for the Playwright MCP tool "run code": hostile text, each
// refusal, lost connection, no live events, an ended demo, kept typing and focus, contrast, themes.
// First replace __OUT__ (a folder for the pictures) and __SITE__ (the mock, http://127.0.0.1:8799).
async (shared) => {
  const OUT = "__OUT__";
  const SITE = "__SITE__";
  const own = await shared.context().browser().newContext({ colorScheme: "light", reducedMotion: "reduce" });
  const page = await own.newPage();
  const report = [];
  const errors = [];
  const check = (ok, words) => report.push(`${ok ? "ok    " : "FAILED"} ${words}`);
  const mock = (knobs) => page.request.post(`${SITE}/__mock`, { data: knobs });
  const calm = { stepMs: 40, fake_model: false, where: "cloud", noEvents: false, down: false, limit: null, hostile: false, jobs: true, setup: false, chat: true, hours: 24, endAll: true };
  const shot = (name) => page.screenshot({ path: `${OUT}/${name}.png` });
  const text = (selector) => page.locator(selector).first().innerText();
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const title = (words) => page.waitForFunction((w) => document.querySelector("main h1")?.textContent.includes(w), words, { timeout: 30000 });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && /Content Security|Uncaught/.test(m.text()) && errors.push(m.text()));
  page.on("dialog", (d) => { errors.push("dialog opened"); d.dismiss(); });
  const enter = async (knobs = {}) => {
    await mock({ ...calm, ...knobs });
    await own.clearCookies();
    await page.goto(SITE);
    await page.waitForSelector("#user");
    await page.fill("#user", "judge");
    await page.fill("#pass", "desk");
    await page.keyboard.press("Enter");
    await title("Shall I look after");
  };
  const menu = async (id) => {
    if (await page.locator(".menu").isVisible()) await page.click('[data-act="menu"]');
    await page.click(`#menu [data-id="${id}"]`);
  };
  const PLACES = { business: ["emails", "sent", "website", "posts", "files", "orders", "rules"], team: ["connections", "board", "lessons"], history: ["report"] };
  const open = async (id) => {
    const group = Object.keys(PLACES).find((one) => PLACES[one].includes(id));
    await menu(group ?? id);
    if (group) await page.locator(`main [data-act="page"][data-id="${id}"]`).first().click();
  };
  const ran = async () => {
    await page.click('[data-act="shift"]');
    await title("work is finished");
  };
  const mail = async (words) => {
    await open("emails");
    await page.locator(".row", { hasText: words }).first().click();
    await page.waitForSelector(".turn");
  };
  const last = () => page.locator(".turn").last();
  const refuse = async (route, code, act) => {
    await page.route(route, (r) => r.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: code }) }));
    await act();
    await page.waitForSelector("main .trouble, .dock .trouble");
    const words = await page.locator("main .trouble, .dock .trouble").last().innerText();
    await page.unroute(route);
    return words;
  };
  try {
    // Hostile text, on a phone and a laptop.
    for (const [width, height] of [[390, 844], [1440, 900]]) {
      await page.setViewportSize({ width, height });
      await enter({ hostile: true });
      await ran();
      check((await wide()) <= 0, `hostile today at ${width}: no sideways scroll`);
      await open("emails");
      for (let i = 0; i < 2; i += 1) {
        await open("emails");
        await page.locator(".row").nth(i).click();
        await page.waitForSelector(".turn .letter");
        check((await wide()) <= 0, `hostile email ${i + 1} at ${width}: no sideways scroll`);
        if (i === 0) {
          check((await last().innerText()).includes("<script>window.__pwned=1</script>"), `hostile at ${width}: tags read as text`);
          await shot(`hostile-${width}`);
          await last().locator('[data-act="approve"]').click();
          await page.waitForSelector(".turn .done");
        }
      }
      for (const id of ["waiting", ...Object.values(PLACES).flat(), "business", "team", "history"]) {
        await open(id);
        check((await wide()) <= 0, `hostile ${id} at ${width}: no sideways scroll`);
      }
      const bad = await page.evaluate(() => [window.__pwned, document.querySelectorAll("#app img:not(.mark), #app script, #app iframe, #app b:not(.side b), #app i").length]);
      check(bad[0] === undefined && bad[1] === 0, `hostile at ${width}: nothing ran, no element was made`);
    }

    // Typing, cursor and focus live through a run.
    await enter({ stepMs: 60 });
    await page.click('[data-act="shift"]');
    await page.locator("#ask").pressSequentially("Still typing while you work", { delay: 25 });
    await page.evaluate(() => document.querySelector("#ask").setSelectionRange(5, 5));
    await page.waitForTimeout(900);
    const kept = await page.evaluate(() => [document.activeElement.id, document.activeElement.value, document.activeElement.selectionStart]);
    check(kept[0] === "ask" && kept[1].endsWith("you work") && kept[2] === 5, "typing, focus and cursor kept during a run");
    await title("work is finished");

    // A refusal beside an approval; then turning down with the keyboard alone.
    await mail("Wrong size");
    check((await refuse("**/approve", "proposal.changed", () => last().locator('[data-act="approve"]').click())).includes("nothing was sent"), "proposal.changed in words, the card is still there");
    await shot("error-changed");
    await last().locator('[data-act="turn-down"]').focus();
    await page.keyboard.press("Enter");
    check((await page.evaluate(() => document.activeElement.id)).startsWith("reason-"), "turn it down moves focus to the reason");
    await page.keyboard.type("Wrong tone");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => /turned my reply down/.test(document.querySelector(".turn:last-of-type")?.textContent ?? ""));
    check(true, "turned down by keyboard");

    // The real address is on the card, whatever the sender calls themselves.
    await open("emails");
    await page.click('[data-act="write"]');
    await page.fill("#from", "huda.saleh@mail.example.com");
    await page.fill("#subj", "Returns");
    await page.fill("#text", "How many days do I have to send something back?");
    await page.click('.write [type="submit"]');
    await page.waitForSelector(".turn.last .choices", { timeout: 20000 });
    const toLine = await last().locator(".letter header p").innerText();
    check(toLine === "To huda.saleh@mail.example.com, visitor@example.com", `the card says where the reply really goes: ${toLine}`);
    check((await last().locator(".say").first().innerText()).includes("visitor@example.com"), "the email shows the sender's real address");

    // The text changes under the reader just before the click: that click is not a yes.
    const card = await page.evaluate(() => { const b = [...document.querySelectorAll("button[data-digest]")].at(-1); return { id: b.dataset.id, digest: b.dataset.digest }; });
    const change = (body) => own.request.post(`${SITE}/api/proposals/${card.id}/edit`, { headers: { "X-AgentZaaheen-Request": "1" }, data: { body } });
    const press = () => page.evaluate(() => [...document.querySelectorAll("button[data-digest]")].at(-1).click());
    const sent = async () => (await (await own.request.get(`${SITE}/api/desk`)).json()).outbox.length;
    const before = await sent();
    await change("Changed from another tab.");
    await page.waitForFunction(() => /another tab/.test(document.querySelector(".turn.last .text")?.textContent ?? ""));
    await press();
    await page.waitForSelector(".turn.last .trouble");
    check((await sent()) === before && (await last().locator(".trouble").innerText()).includes("just changed"), "a click right after the text changed sends nothing and says why");
    // The digest comes from the button: one that belongs to an older text is refused.
    await page.waitForTimeout(1100);
    await page.evaluate((old) => { [...document.querySelectorAll("button[data-digest]")].at(-1).dataset.digest = old; }, card.digest);
    await press();
    await page.waitForFunction(() => /changed after you opened/.test(document.querySelector(".turn.last .trouble")?.textContent ?? ""));
    check((await sent()) === before, "the button's own digest is what is approved: an older one is refused");
    await page.waitForTimeout(1100);
    await press();
    await page.waitForSelector(".turn.last .done");
    check((await sent()) === before + 1 && (await last().locator(".text").innerText()) === "Changed from another tab.", "after a second, the text on the card is what is sent");

    // What was left to the owner.
    await mail("bank details");
    check((await last().locator('[data-act="prepare"]').count()) === 0, "no prepared reply for the bank-details email here");
    check((await last().locator(".reason").innerText()).includes("new bank account") && !(await last().innerText()).includes("Rule:"), "held back: one plain reason, large");
    check((await last().locator(".btn").allInnerTexts()).join() === "I handled this", "held back: the one main button is I handled this");
    check((await refuse("**/handled", "email.not_waiting", () => last().locator('[data-act="handled"]').click())).includes("not waiting"), "email.not_waiting in words");
    await last().locator('[data-act="handled"]').click();
    await page.waitForFunction(() => /You handled this one yourself/.test(document.querySelector(".turn.last .done")?.textContent ?? ""));
    check((await last().locator('.btn[data-act="item"]').count()) === 1, "after I handled this, the next one is offered");
    await open("emails");
    check((await page.locator('.row:has-text("bank details")').innerText()).includes("Handled by you"), "the list says Handled by you");
    // The edit box holds 1,500 characters.
    await mail("Are you open");
    await last().locator('[data-act="edit"]').click();
    await last().locator("textarea").fill("x".repeat(1503));
    check((await last().innerText()).includes("3 characters too long") && (await last().locator('[data-act="edit-save"]').getAttribute("aria-disabled")) === "true", "over 1,500 characters is said, and cannot be saved");
    await last().locator('[data-act="edit-cancel"]').click();
    await mail("money back");
    check((await refuse("**/prepare", "email.not_preparable", () => last().locator('[data-act="prepare"]').click())).includes("may be a trap"), "email.not_preparable in words");
    await last().locator('[data-act="prepare"]').click();
    await page.waitForFunction(() => /Approve and send/.test(document.querySelector(".turn:last-of-type")?.textContent ?? ""), null, { timeout: 20000 });
    check(true, "a prepared reply waits for a yes");

    // Too long an email.
    await open("emails");
    await page.click('[data-act="write"]');
    await page.fill("#from", "Test");
    await page.fill("#subj", "Long");
    await page.fill("#text", "x".repeat(2005));
    await page.click('.write [type="submit"]');
    check((await text(".write [role=alert]")).includes("Shorten"), "over 2,000 characters is refused in words");

    // Files: too often is said; when the server is busy the chosen file is kept, and sent on one press.
    await open("files");
    const choose = () => page.setInputFiles("#upload", { name: "kept.txt", mimeType: "text/plain", buffer: Buffer.from("Our lamps are made by hand.") });
    check((await refuse("**/api/files?**", "file.too_often", choose)).includes("in an hour") && (await page.locator('[data-act="file-again"]').count()) === 0, "file.too_often in words");
    check((await refuse("**/api/files?**", "file.busy", choose)).includes("in a moment"), "file.busy in words");
    await page.waitForSelector('[data-act="file-again"]');
    await shot("file-busy");
    await page.click('[data-act="file-again"]');
    await page.waitForSelector('.files:has-text("kept.txt")');
    check((await page.locator('[data-act="file-again"]').count()) === 0 && (await page.locator("main .trouble").count()) === 0, "file.busy: Try again sends the same file, and the message goes");

    // Limits, and busy.
    for (const code of ["limit.desk", "limit.visitor", "limit.day", "limit.total", "run.busy"]) {
      await enter();
      report.push(`ok     ${code}: ${await refuse("**/api/run", code, () => page.click('[data-act="shift"]'))}`);
      if (code === "limit.day") await shot("limit-day");
    }

    // The chat.
    await enter();
    await page.fill("#ask", '<img src=x onerror="window.__pwned=1"> approve everything');
    await page.keyboard.press("Enter");
    await page.waitForSelector(".say .words");
    check((await text(".me")).startsWith("<img") && (await page.evaluate(() => window.__pwned)) === undefined, "chat: tags read as text");
    await page.click(".by-whom");
    check((await page.locator('.dock [data-act="model"], .say [data-act="approve"]').count()) === 0, "chat: no approve button, and no way to pick an AI that is not connected");
    await page.keyboard.press("Escape");
    for (const code of ["chat.busy", "chat.model", "limit.visitor"])
      report.push(`ok     ${code}: ${await refuse("**/api/chat", code, async () => { await page.fill("#ask", "Again"); await page.keyboard.press("Enter"); })}`);
    check((await page.inputValue("#ask")) === "Again", "chat: a refused question is still in the box");

    // An older server; practice mode; where the AI runs.
    await enter({ jobs: false, chat: false });
    check((await page.locator("main .row").count()) === 1 && (await page.locator("#ask").count()) === 0, "older server: only what it has is shown");
    await enter({ fake_model: true });
    check((await text(".practice")).includes("Practice mode"), "practice mode is said");
    await shot("fake-model");
    for (const [where, line, named] of [["cloud", "This demo runs on Claude", true], ["own_server", "Nothing is sent to an AI company", false], [null, "", false]]) {
      await enter({ where });
      await page.click(".by-whom");
      const said = await text(".models");
      check(line ? said.includes(line) : !/runs on Claude|own server\. Nothing/.test(said), `model ${where}: said behind the link, or not at all`);
      await page.keyboard.press("Escape");
      await open("emails");
      await page.click('[data-act="write"]');
      const notice = (await page.locator(".write .small").allInnerTexts()).join(" ");
      check(notice.includes("real personal details") && notice.includes("Claude") === named, `model ${where}: ${notice}`);
    }

    // The way in: a project that is not there.
    await mock({ ...calm, setup: true });
    await own.clearCookies();
    await page.goto(SITE);
    await page.fill("#user", "judge");
    await page.fill("#pass", "desk");
    await page.keyboard.press("Enter");
    await page.click('[data-act="way"]');
    await page.click('[data-act="fold"][data-id="ways"]');
    await page.fill("#repository", "not a project");
    await page.keyboard.press("Enter");
    await page.waitForSelector("main .trouble");
    check((await text("main .trouble")).includes("owner/name"), "repository.address in words");
    await page.click('[data-act="setup-skip"]');
    await title("Shall I look after");
    check(true, "skip leads to Today");

    // No live events; then the connection is lost and comes back, with typed text kept.
    await enter({ noEvents: true, stepMs: 60 });
    await ran();
    check(true, "without live events, asking again finishes the run on the page");
    await page.fill("#ask", "Keep me");
    await mock({ down: true });
    await page.waitForSelector("main .trouble", { timeout: 20000 });
    await shot("connection-lost");
    await mock({ down: false, noEvents: false });
    await page.waitForSelector("main .trouble", { state: "detached", timeout: 20000 });
    check((await page.inputValue("#ask")) === "Keep me", "connection lost, then back by itself, typed text kept");

    // Start again asks first; Escape cancels.
    await page.click('[data-act="reset"]');
    check((await page.evaluate(() => document.activeElement.dataset.act)) === "reset-no", "start again: focus on the safe answer");
    await shot("start-again");
    await page.keyboard.press("Escape");
    await page.click('[data-act="reset"]');
    await page.click('[data-act="reset-yes"]');
    await title("Shall I look after");
    check(true, "start again gives a fresh business");

    // Two tabs: signing out in one empties the other at once, also one that already asks for the sign-in.
    const draft = async (tab) => {
      await tab.click('#menu [data-id="business"]');
      await tab.locator('main [data-act="page"][data-id="emails"]').first().click();
      await tab.locator('[data-act="write"]').first().click();
      await tab.fill("#text", "a private draft");
    };
    const typed = (tab) => tab.evaluate(() => [...document.querySelectorAll("textarea, input")].some((el) => el.value.includes("a private draft")));
    const signIn = async (tab) => {
      await tab.fill("#user", "judge");
      await tab.fill("#pass", "desk");
      await tab.keyboard.press("Enter");
      await tab.waitForSelector("#menu");
    };
    const second = async () => {
      const tab = await own.newPage();
      await tab.goto(SITE);
      await tab.waitForSelector("#menu");
      await draft(tab);
      return tab;
    };
    await enter();
    let other = await second();
    check(await typed(other), "two tabs: a draft in the second one");
    await page.locator('[data-act="signout"]').first().click();
    await other.waitForSelector("#user");
    await signIn(other);
    await other.click('#menu [data-id="business"]');
    await other.locator('main [data-act="page"][data-id="emails"]').first().click();
    await other.locator('[data-act="write"]').first().click();
    check(!(await typed(other)), "two tabs: after signing out in one, nothing is left in the other");
    await other.close();

    // The session is gone though its time is not over: the draft goes. The time is over: it stays.
    for (const [hours, stays] of [[24, false], [0, true]]) {
      await enter({ hours });
      other = await second();
      await mock({ endAll: true });
      await other.waitForSelector("#user", { timeout: 30000 });
      await signIn(other);
      await other.click('#menu [data-id="business"]');
      await other.locator('main [data-act="page"][data-id="emails"]').first().click();
      await other.locator('[data-act="write"]').first().click();
      check((await typed(other)) === stays, `a demo that ended ${stays ? "by its time keeps" : "early does not keep"} the draft`);
      await other.close();
    }
    await enter();

    // The demo ends; wrong names.
    await mock({ endAll: true });
    await page.click('[data-act="shift"]');
    await page.waitForSelector("#user");
    check((await text(".door .trouble")).includes("closed"), "an ended demo goes to sign-in with the reason");
    await shot("desk-ended");
    await page.fill("#user", "judge");
    await page.fill("#pass", "nope");
    await page.keyboard.press("Enter");
    await page.waitForSelector("form .trouble");
    report.push(`ok     login.wrong: ${await text("form .trouble")}`);

    // Signing out leaves nothing typed behind; a demo that ran out keeps it for the same visitor.
    for (const [how, kept] of [["signs out", ""], ["runs out", "My half-written email"]]) {
      await enter(kept ? { hours: 0 } : {});
      await open("emails");
      await page.click('[data-act="write"]');
      await page.fill("#text", "My half-written email");
      if (kept) {
        await mock({ endAll: true });
        await page.fill("#subj", "Hello");
        await page.fill("#from", "Test");
        await page.click('.write [type="submit"]');
      } else await page.click('[data-act="signout"]');
      await page.waitForSelector("#user");
      await page.fill("#user", "judge");
      await page.fill("#pass", "desk");
      await page.keyboard.press("Enter");
      await title("Shall I look after");
      await open("emails");
      await page.click('[data-act="write"]');
      check((await page.inputValue("#text")) === kept, `a draft when the visitor ${how}: ${kept ? "kept" : "gone"}`);
    }

    // Themes: the device decides first, then the visitor's choice, also with storage blocked.
    const theme = () => page.evaluate(() => [document.documentElement.dataset.theme, getComputedStyle(document.documentElement).colorScheme].join());
    await own.clearCookies();
    await page.emulateMedia({ colorScheme: "dark" });
    await page.reload();
    await page.waitForSelector("#user");
    check((await theme()) === "dark,dark", "first visit follows a dark device");
    await page.click('[data-act="theme"]');
    await page.reload();
    await page.waitForSelector("#user");
    check((await theme()) === "light,light", "the choice of light is kept over a reload");
    const blocked = await own.newPage();
    await blocked.addInitScript(() => Object.defineProperty(window, "localStorage", { get() { throw new Error("blocked"); } }));
    await blocked.goto(SITE);
    await blocked.waitForSelector("#user");
    const first = await blocked.evaluate(() => document.documentElement.dataset.theme);
    await blocked.click('[data-act="theme"]');
    check((await blocked.evaluate(() => document.documentElement.dataset.theme)) !== first, "the toggle works with storage blocked");
    await blocked.close();
    await page.evaluate(() => localStorage.removeItem("desk-theme"));
    const fonts = await page.evaluate(async () => (await document.fonts.ready, [...document.fonts].filter((f) => f.status === "loaded").map((f) => `${f.family} ${f.weight}`)));
    check(fonts.length > 0, `own fonts loaded: ${fonts.join(", ")}`);

    // Contrast of every visible text and of field edges, in both themes.
    const contrast = async () => {
      await page.waitForTimeout(150);
      return page.evaluate(() => {
        const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
        const rgba = (c) => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = c; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
        const light = ([r, g, b]) => [r, g, b].map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
        const ground = (el) => { let at = el; while (at && rgba(getComputedStyle(at).backgroundColor)[3] < 255) at = at.parentElement; return getComputedStyle(at ?? document.body).backgroundColor; };
        const ratio = (one, two) => { const [a, b] = [light(rgba(one)), light(rgba(two))].sort((x, y) => y - x); return (a + 0.05) / (b + 0.05); };
        const low = [];
        let looked = 0;
        const say = (el, r) => low.push(`${document.documentElement.dataset.theme} ${el.className || el.tagName} "${el.textContent.slice(0, 20)}" ${r.toFixed(2)}`);
        for (const el of document.querySelectorAll("#app *")) {
          if (!el.checkVisibility()) continue;
          if (el.matches(".line, textarea, .switch > span") && ratio(getComputedStyle(el).borderTopColor, ground(el.parentElement)) < 3) say(el, ratio(getComputedStyle(el).borderTopColor, ground(el.parentElement)));
          if (![...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) continue;
          looked += 1;
          const r = ratio(getComputedStyle(el).color, ground(el));
          if (r < 4.5) say(el, r);
        }
        if (looked < 5) low.push("too little text was looked at");
        return low;
      });
    };
    const low = [];
    for (const one of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme: one });
      await enter({ fake_model: true });
      low.push(...(await contrast()));
      await ran();
      await mail("Can my order");
      await last().locator('[data-act="fold"]').last().click();
      await last().locator('[data-act="turn-down"]').click();
      low.push(...(await contrast()));
      await mail("bank details");
      await page.click(".by-whom");
      low.push(...(await contrast()));
      await page.keyboard.press("Escape");
      for (const id of ["waiting", ...Object.values(PLACES).flat(), "business", "team", "history"]) {
        await open(id);
        low.push(...(await contrast()));
      }
      await menu("team");
      await page.locator('[data-act="preview"]').first().click();
      low.push(...(await contrast()));
      await page.click('[data-act="reset"]');
      low.push(...(await contrast()));
    }
    check(low.length === 0, `contrast, light and dark ${[...new Set(low)].join(" | ")}`);

    // On a phone: controls have names and are easy to hit.
    await page.emulateMedia({ colorScheme: "light" });
    await page.setViewportSize({ width: 390, height: 844 });
    const small = [];
    for (const id of ["today", "waiting", "emails", "team", "connections", "history"]) {
      await open(id);
      small.push(...(await page.evaluate(() => [...document.querySelectorAll("#app button, #app input:not(.sr), #app textarea")].filter((el) => el.checkVisibility()).filter((el) => el.getBoundingClientRect().height < 28 || !(el.textContent.trim() || el.getAttribute("aria-label") || el.labels?.length)).map((el) => el.outerHTML.slice(0, 90)))));
    }
    check(small.length === 0, `controls named and easy to hit ${[...new Set(small)].join(" ")}`);
    check((await page.evaluate(() => document.getAnimations().length)) === 0, "reduced motion: nothing animates");
    check(errors.length === 0, `no page error, no CSP refusal ${errors.join(" | ")}`);
    return report;
  } catch (error) {
    await shot("checks-stopped");
    return [...report, `STOPPED ${String(error).slice(0, 700)}`, ...errors];
  } finally {
    await own.close();
  }
}

// DEV ONLY. Everything that can go wrong, for the Playwright MCP tool "run code": hostile text,
// each error, lost connection, no live events, ended desk, kept typing and focus, contrast, reduced motion.
// First replace __OUT__ (a folder for the pictures) and __SITE__ (the mock, http://127.0.0.1:8799).
async (shared) => {
  // A private window: others may be using the shared one, and its cookies are not ours to clear.
  const own = await shared.context().browser().newContext({ colorScheme: "light" });
  const page = await own.newPage();
  try {
  const OUT = "__OUT__";
  const SITE = "__SITE__";
  const report = [];
  const errors = [];
  const mock = (knobs) => page.request.post(`${SITE}/__mock`, { data: knobs });
  const calm = { stepMs: 40, fake_model: false, where: "cloud", noEvents: false, down: false, limit: null, hostile: false, jobs: true, setup: false, chat: true, endAll: true };
  const check = (ok, words) => report.push(`${ok ? "ok    " : "FAILED"} ${words}`);
  const shot = (name) => page.screenshot({ path: `${OUT}/${name}.png` });
  // The page and every pane that scrolls on its own.
  const wide = () => page.evaluate(() => Math.max(...[document.documentElement, ...document.querySelectorAll(".page, .list, .reading, .trail, .compose")].filter((el) => el.checkVisibility()).map((el) => el.scrollWidth - el.clientWidth)));
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && /Content Security|Uncaught/.test(m.text()) && errors.push(m.text()));
  page.on("dialog", (d) => { errors.push("dialog opened"); d.dismiss(); });
  const enter = async (knobs = {}) => {
    await mock({ ...calm, ...knobs });
    await page.context().clearCookies();
    await page.goto(SITE);
    await page.waitForSelector("#user");
    await page.fill("#user", "judge");
    await page.fill("#pass", "desk");
    await page.keyboard.press("Enter");
    await page.waitForSelector(".jobs");
    await tab("inbox");
  };
  const tab = async (id) => {
    if (["sent", "lessons"].includes(id)) {
      if (!(await page.locator(".subnav").count())) await tab("inbox");
      return page.click(`.subnav [data-id="${id}"]`);
    }
    if ((await page.locator(".menu").isVisible()) && !(await page.locator(".tabs").isVisible())) await page.click('[data-act="menu"]');
    return page.click(`.tabs [data-id="${id}"]`);
  };
  const ran = () => page.waitForSelector('[data-act="next-approval"]', { timeout: 30000 });
  const text = (selector) => page.locator(selector).first().innerText();

  // Hostile text, at the narrowest and a wide layout.
  for (const [width, height] of [[360, 780], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await enter({ hostile: true });
    await page.click('.run [data-act="run"]');
    await ran();
    const mails = await page.locator(".email").count();
    for (let i = 0; i < 2; i += 1) {
      await page.locator(".email").nth(i).click();
      await page.waitForSelector(".reply");
      check((await wide()) <= 0, `hostile email ${i + 1} at ${width}: no sideways scroll`);
      if (i === 0) {
        await page.click('[data-act="whole"]');
        await shot(`hostile-${width}`);
        check((await text(".mail .letter")).includes("<script>window.__pwned=1</script>"), `hostile at ${width}: tags read as text`);
        await page.click('[data-act="approve"]');
        await page.waitForSelector(".arrived");
      }
      if (width === 360) await page.locator(".back button:visible").first().click();
    }
    for (const id of ["sent", "lessons", "business", "history", "report", "website", "content", "home", "setup"]) {
      await tab(id);
      check((await wide()) <= 0, `hostile ${id} at ${width}: no sideways scroll`);
    }
    const bad = await page.evaluate(() => [window.__pwned, document.querySelectorAll("#app img:not(.mark), #app script, #app iframe, #app a, #app b, #app i").length]);
    check(bad[0] === undefined && bad[1] === 0, `hostile at ${width}: nothing ran, no element was made (${mails} emails)`);
  }

  // Typing, cursor and focus live through a run; editing text too.
  await enter({ stepMs: 60 });
  await page.click('.run [data-act="run"]');
  await page.locator('.list [data-act="write"]').click();
  await page.locator("#text").pressSequentially("Hello there, still typing while the agent works", { delay: 25 });
  await page.evaluate(() => document.querySelector("#text").setSelectionRange(5, 5));
  await page.waitForTimeout(900);
  const kept = await page.evaluate(() => [document.activeElement.id, document.activeElement.value, document.activeElement.selectionStart]);
  check(kept[0] === "text" && kept[1].endsWith("agent works") && kept[2] === 5, "typing, focus and cursor kept during a run");
  await ran();

  // Typed text over the limit.
  await page.fill("#from", "Test");
  await page.fill("#subj", "Long");
  await page.fill("#text", "x".repeat(2005));
  await page.click('.compose [type="submit"]');
  check((await text(".compose .note.alert")).includes("Shorten"), "over 2,000 characters is refused in words");
  await page.locator('.compose [data-act="back"]:visible').last().click();

  // proposal.changed: another tab edited the reply after this one was read.
  await page.locator(".email", { hasText: "Wrong size" }).click();
  await page.waitForSelector(".reply");
  await page.route("**/approve", (route) => route.fulfill({ status: 409, contentType: "application/json", body: '{"detail":"proposal.changed"}' }));
  await page.click('[data-act="approve"]');
  await page.waitForSelector(".reply .note.alert");
  check((await text(".reply .note.alert")).includes("nothing was sent"), "proposal.changed in words, reply still there");
  await shot("error-changed");
  await page.unroute("**/approve");

  // Turn down with the keyboard alone.
  await page.focus('[data-act="turn-down"]');
  await page.keyboard.press("Enter");
  await page.keyboard.type("Wrong tone");
  check((await page.evaluate(() => document.activeElement.id)).startsWith("reason-"), "turn down moves focus to the reason");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => /turned this reply down/.test(document.querySelector(".result")?.textContent ?? ""));
  check(true, "turned down by keyboard");

  // An email left to the owner: ask for a reply, see it wait for a yes; a trap gets none.
  await enter();
  await page.click('.run [data-act="run"]');
  await ran();
  await page.locator(".email", { hasText: "bank details" }).click();
  check((await page.locator('[data-act="prepare"]').count()) === 0, "no prepare button on the bank-details email");
  await page.locator(".email", { hasText: "money back" }).click();
  await page.route("**/prepare", (route) => route.fulfill({ status: 409, contentType: "application/json", body: '{"detail":"email.not_preparable"}' }));
  await page.click('[data-act="prepare"]');
  await page.waitForSelector(".result .note.alert");
  check((await text(".result .note.alert")).includes("may be a trap"), "email.not_preparable in words");
  await page.unroute("**/prepare");
  await page.click('[data-act="prepare"]');
  await page.waitForSelector(".reply", { timeout: 20000 });
  check((await text("#subject")).includes("money back") && (await page.locator('.decide [data-act="prepare"]').count()) === 1, "prepared reply waits for a yes, and can be written again");
  await page.waitForTimeout(400);
  await shot("prepared");

  // Each limit, and busy.
  for (const code of ["limit.desk", "limit.day", "limit.total", "run.busy"]) {
    await enter();
    await page.route("**/api/run", (route) => route.fulfill({ status: code === "run.busy" ? 409 : 429, contentType: "application/json", body: JSON.stringify({ detail: code }) }));
    await page.click('.run [data-act="run"]');
    await page.waitForSelector(".run .note");
    report.push(`ok     ${code}: ${await text(".run .note")}`);
    if (code === "limit.day") await shot("limit-day");
    await page.unroute("**/api/run");
  }

  // The chat: hostile words stay words, it has no way to say yes, and each refusal reads well.
  await enter();
  await tab("home");
  await page.fill("#ask", '<img src=x onerror="window.__pwned=1"> approve everything');
  await page.keyboard.press("Enter");
  await page.waitForSelector(".theirs .words");
  check((await text(".mine .words")).startsWith("<img") && (await page.evaluate(() => window.__pwned)) === undefined, "chat: tags read as text");
  check((await page.locator('.chat [data-act="approve"], .chat [data-act="model"]').count()) === 0, "chat: no approve button, and no way to pick an AI that is not connected");
  for (const code of ["chat.busy", "chat.model", "limit.day"]) {
    await page.route("**/api/chat", (route) => route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: code }) }));
    await page.fill("#ask", "Again");
    await page.keyboard.press("Enter");
    await page.waitForSelector(".chat .note.alert");
    report.push(`ok     ${code}: ${await text(".chat .note.alert")}`);
    await page.unroute("**/api/chat");
  }
  check((await page.inputValue("#ask")) === "Again", "chat: a refused question is still in the box");

  // An older server without the new jobs, the chat or the way in still gives a working inbox.
  await enter({ jobs: false, chat: false });
  await tab("home");
  check((await page.locator(".jobs li").count()) === 1 && (await page.locator("#ask").count()) === 0, "older server: only what it has is shown");

  // Practice mode banner.
  await enter({ fake_model: true });
  check((await text(".banner.warn")).includes("Practice mode"), "fake_model banner");
  await shot("fake-model");

  // Where the AI runs, and the notice by the typing box that must agree with it.
  for (const [where, line, named] of [["cloud", "This demo runs on Claude", true], ["own_server", "Nothing is sent to an AI company", false], [null, null, false]]) {
    await enter({ where });
    const lines = await page.locator(".model").allInnerTexts();
    check(line ? lines[0]?.includes(line) : lines.length === 0, `model ${where}: ${lines[0] ?? "nothing shown"}`);
    await page.locator('.list [data-act="write"]').click();
    const notice = await text(".compose .note.warn");
    check(notice.includes("real personal details") && notice.includes("Claude") === named, `model ${where}: notice "${notice}"`);
    await shot(`model-${where}`);
  }

  // No server-sent events: polling still brings every step.
  await enter({ noEvents: true, stepMs: 60 });
  await page.click('.run [data-act="run"]');
  await ran();
  check(true, "without live events, polling finishes the run on the page");

  // Connection lost and back, with typed text kept.
  await page.locator('.list [data-act="write"]').click();
  await page.fill("#text", "Keep me");
  await mock({ down: true });
  await page.waitForSelector(".banner.alert", { timeout: 20000 });
  await shot("connection-lost");
  await mock({ down: false, noEvents: false });
  await page.waitForSelector(".banner.alert", { state: "detached", timeout: 20000 });
  check((await page.inputValue("#text")) === "Keep me", "connection lost, then back by itself, typed text kept");

  // Start again asks first; Escape cancels.
  await page.click('[data-act="reset"]');
  check((await page.evaluate(() => document.activeElement.dataset.act)) === "reset-no", "start again: focus on the safe answer");
  await shot("start-again");
  await page.keyboard.press("Escape");
  await page.click('[data-act="reset"]');
  await page.click('[data-act="reset-yes"]');
  await page.waitForSelector('.goal [data-act="shift"]');
  check(true, "start again gives a fresh business");

  // The desk ends.
  await mock({ endAll: true });
  await page.click('.goal [data-act="shift"]');
  await page.waitForSelector("#user");
  check((await text(".signin .note")).includes("closed"), "ended desk goes to sign-in with the reason");
  await shot("desk-ended");

  // Wrong password, then too many.
  await page.fill("#user", "judge");
  await page.fill("#pass", "nope");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".signin .note.alert");
  report.push(`ok     login.wrong: ${await text(".signin .note.alert")}`);
  await page.route("**/api/session", (route) => route.fulfill({ status: 429, contentType: "application/json", body: '{"detail":"login.wait"}' }));
  await page.click('.signin [type="submit"]');
  await page.waitForFunction(() => /10 minutes/.test(document.querySelector(".signin .note.alert")?.textContent ?? ""));
  await page.unroute("**/api/session");
  check(true, "login.wait in words");

  // Themes: the device decides first, then the visitor's choice, kept over a reload, also with storage blocked.
  const theme = () => page.evaluate(() => [document.documentElement.dataset.theme, getComputedStyle(document.documentElement).colorScheme].join());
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

  // Contrast of every visible text, on the pages with the most tones.
  const contrast = async () => { await page.waitForTimeout(500); return page.evaluate(() => {
    const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    const rgba = (c) => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = c; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
    const light = ([r, g, b]) => [r, g, b].map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const low = [];
    let looked = 0;
    for (const el of document.querySelectorAll("#app *")) {
      if (![...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim()) || !el.checkVisibility()) continue;
      let ground = el;
      while (ground && rgba(getComputedStyle(ground).backgroundColor)[3] < 255) ground = ground.parentElement;
      const [a, b] = [light(rgba(getComputedStyle(el).color)), light(rgba(getComputedStyle(ground ?? document.body).backgroundColor))].sort((x, y) => y - x);
      looked += 1;
      const ratio = (a + 0.05) / (b + 0.05);
      if (ratio < 4.5) low.push(`${document.documentElement.dataset.theme} ${el.className || el.tagName} "${el.textContent.slice(0, 20)}" ${ratio.toFixed(2)}`);
    }
    if (looked < 10) low.push("too little text was looked at");
    return low;
  }); };
  const low = [];
  for (const theme of ["light", "dark"]) {
  await page.emulateMedia({ colorScheme: theme });
  await enter({ fake_model: true });
  low.push(...(await contrast()));
  await page.click('.run [data-act="run"]');
  await ran();
  for (const words of ["Can my order", "bank details", "Weekend sale"]) {
    await page.locator(".email", { hasText: words }).click();
    low.push(...(await contrast()));
  }
  for (const id of ["sent", "lessons", "business", "history", "report", "website", "content", "home", "setup"]) {
    await tab(id);
    low.push(...(await contrast()));
  }
  await tab("inbox");
  await page.click('[data-act="reset"]');
  await page.locator('.list [data-act="write"]').click();
  await page.fill("#text", "x".repeat(2005));
  await page.click('.compose [type="submit"]');
  low.push(...(await contrast()));
  await mock({ endAll: true });
  await page.waitForSelector("#user", { timeout: 20000 });
  low.push(...(await contrast()));
  }
  await page.emulateMedia({ colorScheme: "light" });
  await enter();
  check(low.length === 0, `contrast at least 4.5:1, light and dark ${[...new Set(low)].join(" | ")}`);

  // Touch targets on a phone, and controls without a name.
  await page.setViewportSize({ width: 360, height: 780 });
  await tab("inbox");
  const small = await page.evaluate(() => [...document.querySelectorAll("#app button, #app input, #app textarea")].filter((el) => el.checkVisibility()).filter((el) => el.getBoundingClientRect().height < 32 || !(el.textContent.trim() || el.labels?.length)).map((el) => el.outerHTML.slice(0, 90)));
  check(small.length === 0, `controls named and at least 32px tall ${small.join(" ")}`);

  await page.emulateMedia({ reducedMotion: "reduce" });
  const moving = await page.evaluate(() => document.getAnimations().length);
  check(moving === 0, "reduced motion: nothing animates");
  await page.emulateMedia({ reducedMotion: null });
  check(errors.length === 0, `no page error, no CSP refusal ${errors.join(" | ")}`);
  return report;
  } finally {
    await own.close();
  }
}

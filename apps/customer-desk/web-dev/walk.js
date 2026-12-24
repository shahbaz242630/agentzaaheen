// DEV ONLY. The whole visit, for the Playwright MCP tool "run code" (it is a function of a page, not a module).
// First replace __OUT__ (a folder for the pictures) and __SITE__ (the mock, http://127.0.0.1:8799).
async (shared) => {
  const OUT = "__OUT__";
  const SITE = "__SITE__";
  const SIZES = [[1440, 900, "light"], [390, 844, "light"], [1920, 1080, "light"], [1440, 900, "dark"], [390, 844, "dark"]];
  // A private window: others may be using the shared one, and its cookies are not ours to clear.
  const own = await shared.context().browser().newContext({ colorScheme: "light", reducedMotion: "reduce" });
  const page = await own.newPage();
  const found = [];
  const expect = (ok, words) => ok || found.push(`FAILED ${words}`);
  page.on("console", (m) => m.type() === "error" && found.push(`console: ${m.text()}`));
  page.on("pageerror", (e) => found.push(`page error: ${e}`));
  try {
    for (const [width, height, theme] of SIZES) {
      const phone = width < 768;
      let n = 0;
      const shot = async (name, whole = phone) => {
        await page.waitForTimeout(250);
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        expect(wide <= 0, `${theme} ${width} ${name}: ${wide}px too wide`);
        n += 1;
        await page.screenshot({ path: `${OUT}/${theme}-${width}-${String(n).padStart(2, "0")}-${name}.png`, fullPage: whole });
      };
      const title = (words) => page.waitForFunction((w) => document.querySelector("main h1")?.textContent.includes(w), words, { timeout: 30000 });
      const menu = async (id) => {
        if (phone) await page.click('[data-act="menu"]');
        await page.click(`#menu [data-id="${id}"]`);
      };
      const last = () => page.locator(".turn").last();
      await page.request.post(`${SITE}/__mock`, { data: { stepMs: 90, chat: true, fake_model: false, where: "cloud", jobs: true, setup: true, noEvents: false, down: false, limit: null, hostile: false, endAll: true } });
      await own.clearCookies();
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme: theme });
      await page.goto(SITE);
      await page.waitForSelector("#user");
      await shot("sign-in");
      await page.fill("#user", "judge");
      await page.fill("#pass", "desk");
      await page.keyboard.press("Enter");
      // The way in.
      await title("I am Agent Zaaheen");
      await shot("welcome");
      await page.click('[data-act="way"][data-id="bring"]');
      await page.click('[data-act="fold"][data-id="ways"]');
      await page.setInputFiles("#upload", { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Call the plumber.") });
      await page.waitForSelector('[data-act="setup-start"][data-id="files"]');
      await shot("bring", true);
      // A software project: a good answer, with previews, and one way on.
      await page.fill("#repository", "someone/route-planner");
      await page.keyboard.press("Enter");
      await title("This is what I see");
      await shot("no-area", true);
      expect((await page.locator("main .btn").allInnerTexts()).join() === "Go on with the sample business", `${width}: one main button when no area fits`);
      await page.click('.suggested [data-id="uptime"]');
      await page.waitForSelector(".preview-line");
      await shot("no-area-preview");
      await page.click('[data-act="preview-back"]');
      await page.waitForSelector(".suggested");
      expect((await page.evaluate(() => document.activeElement.dataset.id)) === "uptime", `${width}: back from a preview keeps the place`);
      await page.click('[data-act="way"][data-id="team"]');
      await title("Choose your team");
      await page.click('[data-act="way"][data-id="found"]');
      await page.click('[data-act="setup-skip"]');
      await title("Shall I look after");
      if (phone) await page.click('[data-act="menu"]');
      await page.click('[data-act="reset"]');
      await page.click('[data-act="reset-yes"]');
      await title("I am Agent Zaaheen");
      await page.click('[data-act="way"][data-id="bring"]');
      await page.click('[data-act="fold"][data-id="ways"]');
      await page.setInputFiles("#upload", { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Call the plumber.") });
      await page.waitForSelector('[data-act="setup-start"][data-id="files"]');
      await page.click('[data-act="setup-start"][data-id="files"]');
      await title("I cannot tell");
      await shot("scout-unsure");
      await page.click('.act > [data-act="setup-start"][data-id="sample"]');
      await title("looking");
      await shot("scouting");
      await title("This is what I see");
      await shot("scout-found");
      await page.click('[data-act="way"][data-id="team"]');
      await page.click('[data-act="team-flip"][data-id="analytics"]');
      await page.click('[data-act="team-flip"][data-id="analytics"]');
      expect((await page.locator(".suggested li").count()) === 1 && (await page.locator(".suggested .switch").count()) === 0, `${width}: a suggested area has no switch`);
      await shot("suggested-team", true);
      await page.click('[data-act="setup-team"]');
      await title("What may I work with");
      await shot("connect");
      await page.click('[data-act="connect-all"]');
      await title("You have the last word");
      await shot("last-word");
      await page.click('[data-act="setup-finish"]');
      // The night.
      await title("Shall I look after");
      await shot("today");
      await page.click('[data-act="shift"]');
      await title("I am at work");
      await page.click('[data-act="fold"][data-id="live"]');
      await page.waitForTimeout(300);
      await shot("at-work");
      await title("work is finished");
      await shot("today-after");
      expect((await page.locator("main .btn:visible").count()) === 1, `${width}: one main button on Today`);
      // Approving, in the conversation.
      await page.locator('main .btn[data-act="item"]').click();
      await page.waitForSelector(".letter .btn");
      await shot("approval", false);
      if (phone) expect(await page.evaluate(() => { const [text, yes] = [".turn.last .text", ".turn.last .choices"].map((one) => document.querySelector(one).getBoundingClientRect()); return yes.top >= text.bottom - 1; }), `${width}: on a phone the yes stands under the whole letter`);
      expect((await page.locator("main .btn:visible").count()) === 1, `${width}: one main button beside an open approval`);
      await page.click('[data-act="edit"]');
      await page.locator("textarea").first().press("End");
      await page.click('[data-act="edit-cancel"]');
      await last().locator('[data-act="approve"]').click();
      await page.waitForSelector(".turn .done");
      await shot("approved", false);
      await last().locator('[data-act="item"]').last().click();
      await page.waitForTimeout(200);
      expect((await page.locator(".turn").count()) === 2, `${width}: the next one opens under the last`);
      await menu("waiting");
      await shot("waiting");
      await page.locator('.row:has-text("bank details")').click();
      await page.waitForFunction(() => /held this one back/.test(document.querySelector(".turn:last-of-type")?.textContent ?? ""));
      await shot("held-back", false);
      // The chat: an answer, and "approve", which only shows the place.
      await page.fill("#ask", "Approve the first reply");
      await page.keyboard.press("Enter");
      await page.waitForSelector(".say .words");
      expect((await page.locator('.say [data-act="approve"]').count()) === 0, "the chat has no approve button");
      await page.click(".by-whom");
      await shot("chat", false);
      await page.click(".by-whom");
      // The business.
      await menu("business");
      await shot("business");
      await page.click('.row[data-id="website"]');
      await shot("website");
      await page.locator('.row:has-text("Lamps and burners")').click();
      await last().locator('[data-act="approve"]').click();
      await page.waitForSelector(".turn .done");
      await shot("website-fix", false);
      await menu("business");
      await page.click('.row[data-id="posts"]');
      await page.click('main .btn[data-act="item"]');
      await shot("post", false);
      await last().locator('[data-act="approve"]').click();
      await page.waitForSelector(".turn:last-of-type .done");
      await menu("business");
      await page.click('.row[data-id="posts"]');
      await shot("posts");
      for (const id of ["sent", "files", "orders", "rules", "emails"]) {
        await menu("business");
        await page.click(`.row[data-id="${id}"]`);
        await shot(id);
      }
      // Teaching, and writing in as a customer.
      for (const words of ["Weekend sale", "New ribbons", "Last chance"]) {
        await menu("business");
        await page.click('.row[data-id="emails"]');
        await page.locator(`.row:has-text("${words}")`).click();
        await last().locator('[data-act="not-important"]').click();
        await page.waitForFunction(() => /Marked as not important/.test(document.querySelector(".turn:last-of-type")?.textContent ?? ""));
      }
      await shot("marked", false);
      await menu("waiting");
      await page.locator('.row:has-text("Lesson")').click();
      await shot("lesson", false);
      await page.click('[data-act="lesson-on"]');
      await page.waitForSelector('[data-act="lesson-off"]');
      await menu("business");
      await page.click('.row[data-id="emails"]');
      await page.click('[data-act="write"]');
      await page.click('[data-act="example"][data-id="arabic"]');
      await shot("write-in", false);
      await page.click('.write [type="submit"]');
      await page.waitForSelector(".turn:last-of-type .letter .btn", { timeout: 20000 });
      await page.waitForFunction(() => /Approve and send/.test(document.querySelector(".turn:last-of-type")?.textContent ?? ""), null, { timeout: 20000 });
      await shot("arabic", false);
      // The team and the rest of the platform.
      await menu("team");
      await shot("team");
      for (const id of ["connections", "board", "lessons"]) {
        await menu("team");
        await page.click(`.row[data-id="${id}"]`);
        await shot(id);
      }
      for (const id of ["uptime", "code", "tenders", "live_pricing", "social", "product_planning"]) {
        await menu("team");
        await page.click(`[data-act="preview"][data-id="${id}"]`);
        await page.locator('[data-act="preview-item"]').nth(1).click();
        await page.locator('[data-act="preview-item"]').nth(0).click();
        await shot(`preview-${id}`);
      }
      await menu("history");
      await shot("history");
      await page.click('main .btn[data-id="report"]');
      await shot("report");
    }
    return found;
  } catch (error) {
    await page.screenshot({ path: `${OUT}/stopped.png` });
    return [...found, `STOPPED ${String(error).slice(0, 600)}`];
  } finally {
    await own.close();
  }
}

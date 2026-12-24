// DEV ONLY. The whole visit, for the Playwright MCP tool "run code" (it is a function of a page, not a module).
// First replace __OUT__ (a folder for the pictures) and __SITE__ (the mock, http://127.0.0.1:8799).
async (shared) => {
  const OUT = "__OUT__";
  const SITE = "__SITE__";
  const SIZES = [[1440, 900, "light"], [360, 780, "light"]];
  // A private window: others may be using the shared one, and its cookies are not ours to clear.
  const own = await shared.context().browser().newContext({ colorScheme: "light" });
  const page = await own.newPage();
  const found = [];
  const expect = (ok, words) => ok || found.push(`FAILED ${words}`);
  page.on("console", (m) => m.type() === "error" && found.push(`console: ${m.text()}`));
  page.on("pageerror", (e) => found.push(`page error: ${e}`));
  try {
    for (const [width, height, theme] of SIZES) {
      const phone = width < 768;
      let n = 0;
      const shot = async (name) => {
        await page.waitForTimeout(450);
        const wide = await page.evaluate(() => Math.max(...[document.documentElement, ...document.querySelectorAll(".page, .list, .reading, .trail, .compose")].filter((el) => el.checkVisibility()).map((el) => el.scrollWidth - el.clientWidth)));
        expect(wide <= 0, `${theme} ${width} ${name}: ${wide}px too wide`);
        n += 1;
        await page.screenshot({ path: `${OUT}/${theme}-${width}-${String(n).padStart(2, "0")}-${name}.png`, fullPage: width < 1200 });
      };
      const tab = async (id) => {
        if (phone && !(await page.locator(".tabs").isVisible())) await page.click('[data-act="menu"]');
        await page.click(`.tabs [data-id="${id}"]`);
      };
      const mail = (words) => page.locator(".email", { hasText: words }).first().click();
      const all = async () => {
        if (phone && (await page.locator(".back button:visible").count())) await page.locator(".back button:visible").first().click();
      };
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
      await page.waitForSelector(".journey");
      await shot("welcome");
      await page.click('[data-act="way"][data-id="bring"]');
      await shot("bring");
      // Files that say nothing useful first: the scout says so. Then the sample.
      await page.setInputFiles("#upload", { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Call the plumber.") });
      await page.click('[data-act="setup-start"][data-id="files"]');
      await page.waitForFunction(() => /could not tell/.test(document.querySelector("#step-title")?.textContent ?? ""), null, { timeout: 20000 });
      await shot("scout-unsure");
      await page.click('.goal [data-act="setup-start"][data-id="sample"]');
      await page.waitForFunction(() => /What the scout found/.test(document.querySelector("#step-title")?.textContent ?? ""), null, { timeout: 20000 });
      await page.click('[data-act="details"]');
      await shot("scout-found");
      await page.click('[data-act="way"][data-id="team"]');
      await page.click('[data-act="team-flip"][data-id="analytics"]');
      await page.click('[data-act="team-flip"][data-id="analytics"]');
      await shot("team");
      await page.click('[data-act="setup-team"]');
      await page.waitForSelector('[data-act="connection-flip"]');
      await page.click('[data-act="connection-flip"][data-id="orders"]');
      await page.waitForSelector('[data-id="orders"][aria-checked="true"]');
      await shot("connections");
      await page.click('[data-act="connect-all"]');
      await page.waitForSelector(".board");
      await shot("board");
      await page.click('[data-act="setup-finish"]');
      // The night.
      await page.waitForSelector(".jobs");
      await shot("home");
      await tab("business");
      await page.waitForSelector('[data-act="file-open"]');
      await shot("business");
      await tab("home");
      await page.click('.goal [data-act="shift"]');
      await page.waitForTimeout(500);
      await shot("home-running");
      await page.waitForSelector('.goal [data-act="next-approval"]', { timeout: 90000 });
      await shot("home-after");
      // The chat: a question, work it starts nothing for, and "approve" which only opens the place.
      const replies = () => page.locator(".theirs .words").count();
      await page.click('[data-act="starter"]');
      await page.waitForFunction(() => document.querySelectorAll(".theirs .words").length === 1);
      await page.fill("#ask", "Approve the first reply");
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => document.querySelectorAll(".theirs .words").length === 2);
      expect((await replies()) === 2 && (await page.locator('.chat [data-act="approve"]').count()) === 0, "the chat has no approve button");
      await page.click('[data-act="models"]');
      await shot("chat");
      await page.locator('.chat [data-act="go"]').last().click();
      await page.waitForSelector(".reply");
      await tab("home");
      await page.click('[data-act="next-approval"]');
      await page.waitForSelector(".reply");
      await shot("review");
      await page.click('[data-act="approve"]');
      await page.waitForSelector(".arrived");
      await shot("sent");
      await page.click('[data-act="see-sent"]');
      await shot("customer-inbox");
      await tab("inbox");
      await mail("bank details");
      await shot("held");
      await all();
      await tab("website");
      await page.waitForSelector(".reply");
      await shot("website");
      await page.locator('[data-act="approve"]').first().click();
      await page.waitForSelector(".result.arrived");
      await shot("website-fixed");
      await tab("content");
      await page.waitForSelector(".reply");
      await shot("marketing");
      await page.click('[data-act="approve"]');
      await page.waitForSelector(".arrived-mail");
      await shot("marketing-published");
      await tab("report");
      await page.waitForSelector(".report");
      await shot("report");
      await tab("inbox");
      for (const words of ["Weekend sale", "New ribbons", "Last chance"]) {
        await mail(words);
        await page.click('[data-act="not-important"]');
        await page.waitForSelector(".taught");
        await all();
      }
      await page.click('.subnav [data-id="lessons"]');
      await shot("lesson");
      await page.click('[data-act="lesson-on"]');
      await page.waitForSelector('.lesson[data-state="active"]');
      await page.click('.subnav [data-id="inbox"]');
      await page.locator('.list [data-act="write"]').click();
      await page.click('[data-act="example"][data-id="arabic"]');
      await shot("write-in");
      await page.click('.compose [type="submit"]');
      await page.waitForSelector(".reply", { timeout: 20000 });
      await shot("own-email");
      await all();
      await tab("history");
      await shot("history");
      await tab("home");
      expect((await page.locator('.plain-page [data-act="tour"]').count()) === 0, `${width}: nothing left to try`);
      await tab("setup");
      await shot("set-up");
      await tab("home");
      for (const id of ["uptime", "code", "tenders", "live_pricing", "social", "product_planning"]) {
        await page.click(`.plain-page [data-act="preview"][data-id="${id}"]`);
        await page.waitForSelector(".preview-line");
        await page.locator('[data-act="preview-item"]').nth(1).click();
        await page.locator('[data-act="preview-item"]').nth(0).click();
        await shot(`preview-${id}`);
        await tab("home");
      }
    }
    return found;
  } catch (error) {
    await page.screenshot({ path: `${OUT}/stopped.png` });
    return [...found, `STOPPED ${error}`];
  } finally {
    await own.close();
  }
}

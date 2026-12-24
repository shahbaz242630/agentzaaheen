// DEV ONLY. The whole visit at one width, for the Playwright MCP tool "run code" (it is a function of
// `page`, not a module). First replace __OUT__ (a folder for the pictures) and __SITE__ (the mock, http://127.0.0.1:8799).
async (shared) => {
  // A private window: others may be using the shared one, and its cookies are not ours to clear.
  const own = await shared.context().browser().newContext({ colorScheme: "light" });
  const page = await own.newPage();
  try {
  const OUT = "__OUT__";
  const SITE = "__SITE__";
  const SIZES = [[360, 780, "light"], [768, 1024, "light"], [1440, 900, "light"], [1920, 1080, "light"], [360, 780, "dark"], [1440, 900, "dark"], [1920, 1080, "dark"]];
  const found = [];
  const mock = (knobs) => page.request.post(`${SITE}/__mock`, { data: knobs });
  const expect = (ok, words) => ok || found.push(`FAILED ${words}`);
  page.on("console", (m) => m.type() === "error" && found.push(`console: ${m.text()}`));
  page.on("pageerror", (e) => found.push(`page error: ${e}`));
  for (const [width, height, theme] of SIZES) {
    const phone = width < 768;
    let n = 0;
    const shot = async (name) => {
      await page.waitForTimeout(500);
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(wide <= 0, `${width} ${name}: page is ${wide}px too wide`);
      n += 1;
      await page.screenshot({ path: `${OUT}/${theme}-${width}-${n}-${name}.png`, fullPage: width < 1200 });
    };
    const openMail = (words) => page.locator(".email", { hasText: words }).first().click();
    const home = async () => {
      if (phone && (await page.locator(".back button:visible").count())) await page.locator(".back button:visible").first().click();
    };
    await mock({ stepMs: 160, fake_model: false, where: "cloud", noEvents: false, down: false, limit: null, hostile: false, endAll: true });
    await page.context().clearCookies();
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: theme });
    await page.goto(SITE);
    await page.waitForSelector("#user");
    await shot("sign-in");
    await page.fill("#user", "judge");
    await page.fill("#pass", "desk");
    await page.keyboard.press("Enter");
    await page.waitForSelector(".emails");
    await shot("start");
    await page.click('.run [data-act="run"]');
    await page.waitForTimeout(700);
    if (phone) await page.click('[data-act="watch"]');
    await shot("running");
    await home();
    await page.waitForSelector('[data-act="next-approval"]', { timeout: 60000 });
    await shot("after-run");
    await openMail("Can my order come later");
    await shot("review");
    await page.click('.decide [data-act="edit"]');
    await page.locator("#edit").pressSequentially(" See you soon!");
    await page.click('[data-act="edit-save"]');
    await page.waitForSelector('[data-act="approve"]');
    expect((await page.locator(".reply .letter").innerText()).includes("See you soon!"), `${width} edit kept`);
    await page.click('[data-act="approve"]');
    await page.waitForSelector(".arrived");
    await shot("sent");
    await page.click('[data-act="see-sent"]');
    await shot("customer-inbox");
    await page.click('.tabs [data-id="inbox"]');
    await openMail("bank details");
    await shot("held");
    await home();
    for (const words of ["Weekend sale", "New ribbons", "Last chance"]) {
      await openMail(words);
      await page.click('[data-act="not-important"]');
      await page.waitForSelector(".taught");
      await home();
    }
    await shot("lesson-ready");
    await page.click('.tabs [data-id="lessons"]');
    await shot("lesson");
    await page.click('[data-act="lesson-on"]');
    await page.waitForSelector('.lesson[data-state="active"]');
    await page.click('.tabs [data-id="inbox"]');
    await page.locator('.list [data-act="write"]').click();
    await page.click('[data-act="example"][data-id="arabic"]');
    await shot("write-in");
    await page.click('.compose [type="submit"]');
    await page.waitForSelector(".reply", { timeout: 20000 });
    await shot("own-email");
    await page.click('.tabs [data-id="shop"]');
    await shot("shop");
    await page.click('.tabs [data-id="history"]');
    await shot("history");
    if (width < 1200) {
      await page.click('[data-act="guide"]');
      await shot("guide-open");
    }
    const ticks = await page.locator(".ticked").count();
    expect(ticks === 6, `${width}: ${ticks} of 6 ticked`);
  }
  return found;
  } finally {
    await own.close();
  }
}

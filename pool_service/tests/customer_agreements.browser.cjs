const assert = require("node:assert/strict");
const { chromium } = require("playwright");

(async () => {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const f = JSON.parse(input);
  assert.match(f.base, /^http:\/\/(localhost|127\.0\.0\.1):\d+$/);
  const browser = await chromium.launch({headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE || undefined});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 900}, serviceWorkers: "block"});
    await context.route("**/*", route => new URL(route.request().url()).origin === f.base ? route.continue() : route.abort());
    await context.addCookies([{name:f.cookieName, value:f.cookie, url:f.base}]);
    const page = await context.newPage();
    await page.goto(f.base + f.path);
    await page.getByLabel("Контрагент", {exact:true}).fill("бассейн");
    await page.getByRole("button", {name:"Тестовый бассейн"}).click();
    await page.getByLabel("Год обслуживания").fill("2027");
    await page.getByLabel("В месяц, ₽").fill("14300");
    await page.getByLabel("Адрес бассейна").fill("Проверочный адрес");
    await page.getByRole("button", {name:"Все 12 месяцев"}).click();
    for (const month of ["Май","Июнь","Июль","Август","Сентябрь"]) await page.getByRole("checkbox",{name:month,exact:true}).uncheck();
    await page.getByRole("button", {name:"Предпросмотр",exact:true}).click();
    const paper = page.locator("#agreement-preview .agreement-paper");
    await paper.nth(1).waitFor();
    assert.equal(await paper.count(),2);
    assert.deepEqual(await paper.locator("tbody tr td:first-child").allTextContents(), ["Январь","Февраль","Март","Апрель","Октябрь","Ноябрь","Декабрь"]);
    const align = async () => page.evaluate(() => {
      const layout = document.querySelector(".agreement-layout");
      return {display:getComputedStyle(layout).display, columns:getComputedStyle(layout).gridTemplateColumns.split(" ").length, pageWidth:document.documentElement.scrollWidth, viewport:innerWidth};
    });
    let dim = await align();
    assert.equal(dim.display,"grid");
    assert.equal(dim.columns,2);
    const [pop] = await Promise.all([page.waitForEvent("popup"), page.getByRole("button",{name:"Печать",exact:true}).click()]);
    await pop.getByText("Печать / Сохранить как PDF",{exact:true}).waitFor();
    await pop.evaluate(() => { window.print = () => { document.body.dataset.testPrint = "called"; }; });
    await pop.getByRole("button",{name:"Печать / Сохранить как PDF",exact:true}).click();
    assert.equal(await pop.locator("body").getAttribute("data-test-print"), "called");
    assert.equal(await pop.locator(".agreement-paper").count(),2);
    await pop.close();
    assert.equal(await page.locator("#agreement-list a").count(),0);
    await page.getByRole("button",{name:"Сохранить черновики"}).click();
    await page.locator("#agreement-list a").first().waitFor();
    assert.equal(await page.locator("#agreement-list a").count(),2);
    assert.equal(await paper.count(),1);
    await page.locator("#agreement-list a").first().click();
    await page.getByRole("link",{name:"Скачать Word"}).waitFor();
    await page.setViewportSize({width:390,height:850});
    dim = await align();
    assert.equal(dim.columns,1);
    assert.ok(dim.pageWidth <= dim.viewport + 1);
    console.log("Contract browser flow passed: autocomplete, preview, print, save, reopen, mobile.");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });

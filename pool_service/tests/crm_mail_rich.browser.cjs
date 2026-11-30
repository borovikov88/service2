const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {createHash, createPublicKey} = require("node:crypto");
const {readFileSync} = require("node:fs");
const https = require("node:https");
const {chromium} = require("playwright");
const {checkSignatureLinks} = require("./crm_mail_editor_links.cjs");

(async () => {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const {base, inbox, path, name, session} = JSON.parse(input);
  assert.match(base, /^http:\/\/(localhost|127\.0\.0\.1):\d+$/);
  // Credentialless subframes can load outside Playwright routing. Serve the
  // synthetic sender over real loopback TLS and trust only its disposable key.
  const identity = execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes",
    "-keyout", "-", "-out", "-", "-days", "1", "-subj", "/CN=receipt-images.test"], {stdio: ["ignore", "pipe", "pipe"]});
  const pin = createHash("sha256").update(createPublicKey(identity).export({type: "spki", format: "der"})).digest("base64");
  const png = readFileSync(require.resolve("../static/assets/images/mail/taxcom.png"));
  const imageRequests = [];
  const imageServer = https.createServer({key: identity, cert: identity}, (request, response) => {
    imageRequests.push({path: request.url, cookie: request.headers.cookie, referer: request.headers.referer});
    response.writeHead(200, {"Content-Type": "image/png", "Cache-Control": "no-store"});
    response.end(png);
  });
  await new Promise((resolve, reject) => {
    imageServer.once("error", reject);
    imageServer.listen(0, "127.0.0.1", resolve);
  });
  let browser;
  try {
    browser = await chromium.launch({headless: true, args: [
      "--host-resolver-rules=MAP receipt-images.test 127.0.0.1:" + imageServer.address().port,
      "--ignore-certificate-errors-spki-list=" + pin,
    ]});
    const context = await browser.newContext({serviceWorkers: "block"});
    await context.addCookies([{name, value: session, url: base}]);
    await context.addCookies([{name: "sample", value: "external", url: "https://receipt-images.test", sameSite: "None", secure: true}]);
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin === base || url.origin === "https://receipt-images.test") return route.continue();
      const assets = {
        "/npm/bootstrap@5.2.3/dist/css/bootstrap.min.css": "bootstrap/dist/css/bootstrap.min.css",
        "/npm/bootstrap@5.2.3/dist/js/bootstrap.bundle.min.js": "bootstrap/dist/js/bootstrap.bundle.min.js"
      };
      const file = url.origin === "https://cdn.jsdelivr.net" && assets[url.pathname];
      if (file) return route.fulfill({body: readFileSync(require.resolve(file)), contentType: file.endsWith("css") ? "text/css" : "text/javascript"});
      return route.abort();
    });
    const page = await context.newPage();
    page.on("pageerror", error => console.error(error.message));
    await page.goto(base + inbox);
    assert.equal(imageRequests.length, 0);
    await page.goto(base + path);
    const reader = page.frameLocator(".mail-html-reader");
    assert.equal(await reader.locator("body").evaluate(() => window.origin), "null");
    await page.waitForFunction(() => parseInt(document.querySelector(".mail-html-reader").style.height, 10) > 0);
    assert.equal(await reader.locator("td").count(), 2);
    assert.equal(await reader.getByRole("link", {name: "Открыть чек"}).getAttribute("href"), "https://example.org/receipt");
    assert.ok(await reader.locator("img").evaluate(img => img.complete && img.naturalWidth > 0));
    const expected = {path: "/banner.png", cookie: undefined, referer: undefined};
    assert.deepEqual(imageRequests, [expected]);
    assert.ok(await page.locator(".mail-header-sender img").evaluate(img => img.complete && img.naturalWidth > 0));
    await page.getByText("Скрыть внешние изображения").click();
    assert.equal(await reader.locator("img").getAttribute("src"), null);
    assert.deepEqual(imageRequests, [expected]);
    await page.getByText("Показать внешние изображения").click();
    await reader.locator('img[src^="https://"]').waitFor({state: "attached"});
    await page.waitForLoadState("load");
    assert.deepEqual(imageRequests, [expected, expected]);
    assert.ok(await reader.locator("img").evaluate(img => img.complete && img.naturalWidth > 0));
    const reply = page.getByRole("link", {name: "Ответить", exact: true});
    await reply.evaluate(link => link.scrollIntoView({block: "start", behavior: "instant"}));
    const previousScroll = await page.evaluate(() => window.scrollY);
    assert.ok(previousScroll > 0);
    await reply.click();
    const compose = page.locator("[data-compose-dialog]");
    const body = compose.locator(".ck-editor__editable");
    await body.waitFor();
    await body.press("Control+Home");
    await page.keyboard.insertText("Добрый день");
    await compose.getByRole("link", {name: "Моя подпись"}).click();
    const signature = page.locator("[data-signature-dialog]");
    const editor = signature.locator(".ck-editor__editable");
    await checkSignatureLinks(page, signature, editor);
    await editor.press("Control+End");
    await editor.press("Shift+Home");
    await editor.press("Control+b");
    await signature.locator(".ck-font-family-dropdown > button").click();
    await signature.getByRole("menuitemradio", {name: "Courier New"}).click();
    await signature.getByRole("button", {name: "Сохранить", exact: true}).click();
    await signature.waitFor({state: "hidden"});
    assert.ok((await body.innerText()).includes("Добрый день"));
    assert.ok((await body.innerHTML()).includes("Courier New"));
    assert.equal(await body.locator('a[href="https://example.org/store"]').count(), 1);
    await page.setViewportSize({width: 1280, height: 720});
    await compose.getByRole("button", {name: "Закрыть", exact: true}).click();
    await page.waitForFunction(y => Math.abs(window.scrollY - y) <= 1, previousScroll);
    await reply.click();
    assert.equal(await body.locator('a[href="https://example.org/catalog"]').count(), 1);
    await page.setViewportSize({width: 390, height: 800});
    const fits = await body.evaluate(e => e.getBoundingClientRect().right <= innerWidth + 1);
    assert.ok(fits, "Mobile editor must fit the message window");
    await compose.getByRole("button", {name: "Отправить", exact: true}).click();
    await page.waitForURL(url => url.pathname !== new URL(path, base).pathname);
    await page.frameLocator(".mail-html-reader").getByText("Команда проекта").waitFor();
  } finally {
    try {
      await browser?.close();
    } finally {
      imageServer.closeAllConnections();
      await new Promise(resolve => imageServer.close(resolve));
    }
  }
})().catch(error => {console.error(error); process.exitCode = 1;});

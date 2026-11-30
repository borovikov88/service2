const assert = require("node:assert/strict");

async function checkSignatureLinks(page, signature, editor) {
  const form = signature.locator(".ck-link-form:visible");
  const button = form.locator('button[type="submit"]');
  const first = "https://example.org/catalog";
  const second = "https://example.org/shop";
  const edited = "https://example.org/store";

  async function saveLink(url, checkWheel = false) {
    const urlField = form.locator("input").last();
    await urlField.fill(url);
    assert.ok(dark(await surface(urlField)));
    assert.ok(dark(await form.evaluate(el => getComputedStyle(el.closest(".ck-balloon-panel")).backgroundColor)));
    assert.ok(await form.evaluate(el => {
      const rect = el.getBoundingClientRect();
      return rect.left >= -1 && rect.top >= -1 && rect.right <= innerWidth + 1 && rect.bottom <= innerHeight + 1;
    }), "The link form must fit the viewport");
    const centerHitsButton = () => button.evaluate(el => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
    });
    assert.ok(await centerHitsButton(), "The insert button must be reachable before Playwright scrolls");
    if (checkWheel) {
      const positions = () => signature.evaluate(dialog => [
        window.scrollY, dialog.getBoundingClientRect().top,
        dialog.querySelector(".ck-link-form").getBoundingClientRect().top,
      ]);
      const before = await positions();
      await page.mouse.move(8, 25);
      await page.mouse.wheel(0, 450);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await positions(), before);
      assert.ok(await centerHitsButton());
    }
    await button.click();
    await form.waitFor({state: "hidden"});
  }

  const surface = locator => locator.evaluate(el => getComputedStyle(el).backgroundColor);
  const dark = value => {
    const [red, green, blue, opacity = 1] = value.match(/[\d.]+/g).map(Number);
    return opacity > 0 && Math.max(red, green, blue) < 120;
  };
  await page.evaluate(() => { document.documentElement.dataset.theme = "dark"; });
  assert.ok(dark(await surface(editor)));
  assert.ok(dark(await surface(signature.locator(".ck-toolbar").first())));
  await editor.fill("Каталог");
  await editor.press("Control+End");
  await editor.press("Enter");
  await page.keyboard.insertText("Магазин");
  await editor.press("Enter");
  await page.keyboard.insertText("Команда проекта");
  await editor.press("Control+Home");
  await editor.press("Shift+End");
  await editor.press("Control+k");
  await saveLink(first, true);
  await editor.press("Control+Home");
  await editor.press("ArrowDown");
  await editor.press("Home");
  await editor.press("Shift+End");
  await editor.press("Control+k");
  await saveLink(second);
  assert.deepEqual(await editor.locator("a").evaluateAll(links => links.map(link => link.href)), [first, second]);

  await page.setViewportSize({width: 320, height: 480});
  await editor.press("Control+End");
  await editor.locator('a[href="https://example.org/shop"]').click();
  await signature.getByRole("button", {name: "Редактировать ссылку", exact: true}).click();
  await saveLink(edited, true);
  assert.deepEqual(await editor.locator("a").evaluateAll(links => links.map(link => link.href)), [first, edited]);
  await page.evaluate(() => { document.documentElement.dataset.theme = "light"; });
  assert.ok(!dark(await surface(editor)));
  await page.setViewportSize({width: 390, height: 800});
}

module.exports = {checkSignatureLinks};

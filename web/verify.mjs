// 使用 Playwright 验证两个监控页面的交互、回放和窄屏布局。
import { chromium } from "playwright";
import assert from "node:assert/strict";
const browser = await chromium.launch({
  channel: process.env.OCS_BROWSER || undefined,
  args: ["--enable-unsafe-swiftshader", "--no-proxy-server"],
});
const url = process.env.OCS_URL || "http://127.0.0.1:8080";
const errors = [];
try {
  for (const path of ["scheduler", "telescope"]) {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 936 },
    });
    // 收集未捕获的页面异常，供测试结束时统一断言。
    page.on("pageerror", (e) => {
      errors.push(e);
      console.log(e.message);
    });
    // 输出浏览器控制台中的错误以便定位渲染问题。
    page.on("console", (m) => {
      if (m.type() === "error") console.log(m.text().slice(0, 200));
    });
    await page.goto(url + "/" + path);
    await page.waitForSelector("#phase .tag", { timeout: 12000 });
    await page.waitForTimeout(1100);
    console.log(path, await page.locator("#phase").textContent());
    await page.screenshot({ path: "/tmp/ocs-" + path + ".png" });
    if (path === "telescope") {
      await page.click("#layerBtn");
      assert.equal(await page.locator("#layers input").count(), 10);
      await page.locator("#layers input").first().click();
      await page.click("#layerBtn");
      await page.click("#globe");
      await page.waitForTimeout(500);
      await page.screenshot({ path: "/tmp/ocs-globe.png" });
      await page.click("#follow");
      await page.click("#reset");
    } else {
      assert.equal(await page.locator(".rail").count(), 2);
      await page.waitForSelector("#polls tbody tr");
      await page.waitForSelector("#queue tbody tr");
      await page.click('[data-modal="decision"]');
      await page.waitForSelector("dialog table");
      await page.click("#close");
    }
    await page.click("#replay");
    assert(await page.locator('[data-modal="alert"]').isDisabled());
    await page.click("#play");
    await page.click("#live");
    await page.click('[data-modal="fault"]');
    await page.click("#close");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(400);
    // 检查移动端页面宽度是否超出视口。
    assert.equal(await page.evaluate(() => document.body.scrollWidth), 390);
    await page.close();
  }
  assert.equal(errors.length, 0);
} finally {
  await browser.close();
}

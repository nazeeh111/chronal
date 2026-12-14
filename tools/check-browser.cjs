// Runs only on the two freshly generated offline demo reports.
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { join } = require("node:path");
const { chromium } = require("playwright-core");
const axe = require("axe-core");

async function inspect(browser, width, stage) {
  const page = await browser.newPage({viewport:{width,height:896}, reducedMotion:"reduce", offline:true});
  page.setDefaultTimeout(6000);
  const faults = [];
  page.on("request", request => { if (!request.url().startsWith("file:")) faults.push(request.url()); });
  page.on("pageerror", error => faults.push(error.message));
  await page.goto(pathToFileURL(join(process.argv[2], stage, "report.html")).href);
  const pair = page.locator(".opening-pair dd");
  const numbers = stage === "holdout" ? ["-1.46%","-4.53%","+3.07 percentage points"] :
    ["+1.78%","-10.61%","+12.38 percentage points"];
  assert.deepEqual(await pair.allTextContents(), numbers);
  const checkWidth = async () => assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    "Page overflow at " + width + " in " + stage);
  await checkWidth();
  assert.doesNotMatch(await page.locator("body").innerText(), /\$\d/);
  await page.keyboard.press("/");
  const command = page.getByRole("textbox", {name:"Terminal command"});
  assert(await command.evaluate(el => document.activeElement === el));
  await command.fill("strategy equal");
  await command.press("Enter");
  assert.equal(await page.locator("#strategy").inputValue(),"equal");
  await command.fill("strategy invalid");
  await command.press("Enter");
  assert.match(await page.locator("#command-result").innerText(),/Unknown command/);
  assert.equal(await page.locator("#strategy").inputValue(),"equal");
  assert.deepEqual(await pair.allTextContents(), numbers);
  await page.getByRole("button",{name:/Inspect the first simulated fill/}).press("Enter");
  assert.equal(await page.locator("#strategy").inputValue(),"trend60");
  assert(await page.locator("#ledger").evaluate(el => document.activeElement === el));
  assert(await page.locator("#fill-session-only").isChecked());
  if (stage === "holdout") assert.match(await page.locator("#ledger").innerText(), /SYN_C/);
  await checkWidth();
  const tables = await page.locator(".scroll").evaluateAll(nodes => nodes.map(el => ({
    name: el.getAttribute("aria-label"), overflow: el.scrollWidth > el.clientWidth, stop: el.tabIndex === 0
  })));
  assert.equal(tables.length, 12);
  assert(tables.every(el => el.name && el.overflow === el.stop));
  if (width === 320) {
    const grid = page.locator("#comparison");
    await grid.press("ArrowRight");
    await page.waitForFunction(() => document.querySelector("#comparison").scrollLeft > 0);
    assert(await grid.evaluate(el => document.activeElement === el));
  }
  await page.evaluate(axe.source);
  const errors = await page.evaluate(async () => (await window.axe.run({
    runOnly:{type:"tag",values:["wcag2a","wcag2aa","wcag21a","wcag21aa","wcag22aa"]}
  })).violations.map(v => [v.id, v.nodes.slice(0,4).map(n => [n.target, n.failureSummary])]));
  assert.deepEqual(errors, []);
  assert.deepEqual(faults, []);
  console.log(stage, width, "px, paired returns, retained selection, keyboard recovery and axe passed");
  await page.close();
}

(async () => {
  const browser = await chromium.launch({channel:"chrome"});
  try {
    for (const width of [320, 390, 768, 1440]) {
      for (const stage of ["holdout","development"]) await inspect(browser, width, stage);
    }
    const textOnly = await browser.newPage({javaScriptEnabled:false,offline:true});
    await textOnly.goto(pathToFileURL(join(process.argv[2],"holdout","report.html")).href);
    assert.match(await textOnly.locator(".orientation").innerText(), /Both portfolios lost value/);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });

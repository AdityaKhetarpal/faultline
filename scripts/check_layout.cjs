// Fails if any part of the page needs sideways scrolling, at phone to desktop widths and for every demo choice.
const { chromium } = require("playwright");
const http = require("http"), fs = require("fs"), path = require("path");

const web = path.join(__dirname, "..", "web");
const types = { ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".html": "text/html", ".json": "application/json", ".woff2": "font/woff2" };
const sizes = [[320, 640], [360, 740], [390, 844], [430, 932], [600, 960], [768, 1024], [800, 1000], [801, 1000], [844, 390], [1024, 768], [1440, 900]];

const wide = () => {
  const w = document.documentElement.clientWidth, bad = [];
  if (document.documentElement.scrollWidth > w) bad.push("page");
  for (const e of document.querySelectorAll("body *")) {
    if (!e.getClientRects().length || e.closest(".crack, .skip, svg")) continue;
    if (["auto", "scroll"].includes(getComputedStyle(e).overflowX) && e.scrollWidth > e.clientWidth + 1) bad.push(`${e.tagName} scrolls`);
    if (e.getBoundingClientRect().right > w + 1) bad.push(`${e.tagName} "${e.textContent.trim().slice(0, 30)}" is off screen`);
  }
  return [...new Set(bad)];
};

const server = http.createServer((req, res) => {
  const file = path.join(web, req.url === "/" ? "index.html" : req.url.split("?")[0]);
  fs.readFile(file, (err, body) => { res.writeHead(err ? 404 : 200, { "content-type": types[path.extname(file)] }); res.end(body); });
});

server.listen(0, async () => {
  const browser = await chromium.launch(process.env.CI ? { channel: "chrome" } : {});
  const problems = [];
  await Promise.all(sizes.map(async ([width, height]) => {
    const page = await browser.newPage({ viewport: { width, height } });
    page.on("pageerror", (e) => problems.push(`${width}: ${e.message}`));
    const check = async (state) => (await page.evaluate(wide)).forEach((b) => problems.push(`${width} ${state}: ${b}`));
    await page.goto(`http://localhost:${server.address().port}/`);
    const phone = await page.locator("#m-fault").isVisible();
    if (phone === (await page.locator("#controls fieldset").first().isVisible())) problems.push(`${width}: the demo should show menus or buttons, not both`);
    if (phone !== (width <= 800)) problems.push(`${width}: wrong demo controls for this width`);
    const values = (n) => page.$$eval(`input[name=${n}]`, (all) => all.map((i) => i.value));
    let seen = 0;
    for (const f of await values("fault")) for (const c of await values("client")) {
      for (const [n, v] of [["fault", f], ["client", c]]) {
        if (phone) await page.selectOption(`#m-${n}`, v);
        else await page.locator(`input[name=${n}][value="${v}"]`).check({ force: true });
      }
      await check(`${f}/${c}`);
      seen++;
    }
    await page.click("#browse summary");
    await page.waitForSelector("#b-out .stamp");
    await check("run browser");
    console.log(`${width}x${height}: ${seen} demo choices checked`);
  }));
  await browser.close();
  server.close();
  problems.forEach((p) => console.error(p));
  process.exitCode = problems.length ? 1 : 0;
});

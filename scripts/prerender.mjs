// Write the results from web/data/site.json into web/index.html, using the page's own render functions,
// so the page is complete before any script runs. Run after scripts/build_report.py.
import { readFileSync, writeFileSync } from "node:fs";
import vm from "node:vm";

const web = new URL("../web/", import.meta.url);
const read = (f) => readFileSync(new URL(f, web), "utf8");
const data = JSON.parse(read("data/site.json"));

const els = {};
const document = { querySelector: (s) => (els[s.slice(1)] ??= {}) };
vm.runInNewContext(`${read("app.js")}\nsetup(data);`, { document, data });

const put = (text, start, end, value) => {
  const a = text.indexOf(start), b = text.indexOf(end, a);
  if (a < 0 || b < 0) throw new Error(`index.html has no place for ${start}`);
  return text.slice(0, a + start.length) + value + text.slice(b);
};
let html = read("index.html");
for (const [id, el] of Object.entries(els)) {
  const value = el.innerHTML ?? el.textContent.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  html = put(html, `<!--p:${id}-->`, `<!--/p:${id}-->`, value);
}
html = put(html, 'id="demo-data">', "</script>", JSON.stringify({ demo: data.demo }).replace(/</g, "\\u003c"));
writeFileSync(new URL("index.html", web), html);
console.log(`filled ${Object.keys(els).length} places in index.html`);

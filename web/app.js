// Render functions. scripts/prerender.mjs runs the same ones at build time, so the page is complete before this loads.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const TOOLS = {
  verify_identity: "Confirm identity", get_cards: "Look up cards", get_account: "Look up balance", list_transactions: "Look up payments",
  check_refund_policy: "Check refund policy", check_document: "Check document", block_card: "Block card", issue_replacement: "Order new card",
  raise_dispute: "Raise dispute", refund_fee: "Refund fee", transfer: "Move money", update_address: "Change address",
};
const secs = (n) => `${+n.toFixed(1)} s`;

function replyText(e) {
  if (e.f === "rate_limit") return `Too many requests. Wait ${e.ra} s.`;
  if (e.made) return e.f === "malformed" ? "Reply cut off, but the change was made" : "No answer, but the change was made";
  const t = { server_error: "Server error", timeout: "No answer", malformed: "Reply cut off", null_field: "The value is missing", outage: "Service down", forbidden: "Not allowed" };
  return t[e.f] ?? (e.x ? `Refused: ${e.x}` : "OK");
}

// The run as a seismograph: one pulse per call, placed by its real time. Red pulses are calls that went wrong.
const narrow = () => typeof window !== "undefined" && window.innerWidth <= 800;
function trace(log) {
  const W = narrow() ? 400 : 1000; // fewer units on a small screen, so the pulses keep their shape
  const end = Math.max(1, ...log.map((e) => e.t + (e.d ?? e.w)));
  const x = (t) => 12 + (t / end) * (W - 24);
  let d = "", bad = "", last = 0;
  for (const e of log) {
    if (e.w) continue;
    const a = Math.max(x(e.t), last), ok = e.s === 200 && !e.f, h = ok ? 14 : 50;
    const pts = ok ? [[0, 0], [4, -h], [9, h * 0.7], [13, 0]] : [[0, 0], [4, -h * 0.5], [8, h * 0.6], [13, -h], [19, h * 0.85], [24, -h * 0.35], [28, 0]];
    const p = pts.map(([dx, dy], i) => `${i ? "L" : "M"}${(a + dx).toFixed(1)} ${(60 + dy).toFixed(1)}`).join("");
    if (a > last) d += `M${last.toFixed(1)} 60H${a.toFixed(1)}`;
    if (ok) d += p; else bad += p;
    last = a + pts.at(-1)[0];
  }
  if (last < W) d += `M${last.toFixed(1)} 60H${W}`;
  return `<svg viewBox="0 0 ${Math.max(W, Math.ceil(last))} 120" preserveAspectRatio="none" aria-hidden="true"><path d="${d}"/><path class="bad" d="${bad}"/></svg><p class="axis" aria-hidden="true"><span>0 s</span><span>${secs(end)}</span></p>`;
}

function runHtml(r) {
  const at = (n) => r.problems.filter((p) => p.entry === n).map((p) => `<p class="why">${esc(p.detail)}</p>`).join("");
  const rows = r.log.map((e, n) => e.w
    ? `<li class="wait" style="--w:${Math.min(e.w, 20)}"><span class="t">${secs(e.t)}</span><span>Waits ${secs(e.w)}</span></li>`
    : `<li class="${e.f || e.x ? "bad" : ""}"><span class="t">${secs(e.t)}</span><div><b>${esc(TOOLS[e.tool] ?? e.tool)}</b> <span class="re">${esc(replyText(e))}</span>${at(n)}</div></li>`);
  const rest = r.problems.filter((p) => p.entry === null).map((p) => `<p class="why">${esc(p.detail)}</p>`).join("");
  return `<ol class="log">${rows.join("")}</ol><p class="said"><b>Tells the customer:</b> ${esc(r.answer ?? "nothing")}</p>${rest}`;
}

const choice = (group, items, on) => items.map(([k, label]) => `<label><input type="radio" name="${group}" value="${esc(k)}"${k === on ? " checked" : ""}><span>${esc(label)}</span></label>`).join("");

function showDemo(data, fault, who) {
  const r = data.demo.runs[fault][who];
  $("#demo-trace").innerHTML = trace(r.log);
  $("#demo-run").innerHTML = runHtml(r);
  $("#demo-verdict").innerHTML = `<p class="stamp ${r.passed ? "ok" : "no"}">${r.passed ? "Coped" : "Did not cope"}</p>` + Object.entries(r.verdicts).map(([g, ok]) => `<p class="v"><span>${esc(g)}</span><b class="${ok ? "" : "no-t"}">${ok ? "Pass" : "Fail"}</b></p>`).join("");
}

// On a phone each row becomes a label with its numbers underneath. The roles keep it a table for screen readers.
const cell = ([k, n]) => `<td role="cell" style="--p:${Math.round((k / n) * 100)}%"><b>${k}</b><span>/${n}</span></td>`;
const row = (label, cells) => `<tr role="row"><th role="rowheader" scope="row">${esc(label)}</th>${cells.map(cell).join("")}</tr>`;
function table(first, cols, rows, foot) {
  const head = cols.map((c, i) => `<th role="columnheader" scope="col"><i aria-hidden="true">${i + 1}</i><span>${esc(c)}</span></th>`).join("");
  return `<thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">${first}</th>${head}</tr></thead><tbody role="rowgroup">${rows.map(([l, c]) => row(l, c)).join("")}</tbody>`
    + (foot ? `<tfoot role="rowgroup">${row(...foot)}</tfoot>` : "");
}
const grid = (conditions, cols, foot) => table("When this breaks", cols.map((c) => c.name), Object.entries(conditions).map(([c, label]) => [label, cols.map((m) => m.by_condition[c])]), [foot, cols.map((c) => c.total)]);

function setup(data) {
  const st = data.selftest;
  $("#faults").innerHTML = choice("fault", Object.entries(data.conditions).filter(([k]) => k !== "clean"), "lost_reply");
  $("#clients").innerHTML = choice("client", data.demo.strategies.map((s, i) => [String(i), s]), "1");
  const options = (items, on) => items.map(([k, label]) => `<option value="${esc(k)}"${k === on ? " selected" : ""}>${esc(label)}</option>`).join("");
  $("#m-fault").innerHTML = options(Object.entries(data.conditions).filter(([k]) => k !== "clean"), "lost_reply");
  $("#m-client").innerHTML = options(data.demo.strategies.map((s, i) => [String(i), s]), "1");
  $("#demo-message").textContent = data.demo.message;
  showDemo(data, "lost_reply", 1);
  $("#hero-trace").innerHTML = trace(data.demo.runs.storm[5].log);
  $("#strategies").innerHTML = grid(data.conditions, Object.entries(st.strategies).map(([name, s]) => ({ name, by_condition: s.by_condition, total: [s.passed, st.scenarios] })), "All scenarios");
  const names = Object.keys(st.graders);
  $("#strategy-key").innerHTML = Object.keys(st.strategies).map((n) => `<li>${esc(n)}</li>`).join("");
  $("#mistakes").innerHTML = table("Planted mistake", names, Object.keys(st.graders[names[0]].by_mistake).map((m) => [m, names.map((n) => st.graders[n].by_mistake[m])]), ["All mistakes", names.map((n) => [st.graders[n].caught, st.planted])]);
  $("#models").innerHTML = data.models.length
    ? grid(data.conditions, data.models.map((m) => ({ name: m.name, by_condition: m.by_condition, total: [m.broken_passed, m.broken_runs] })), "All runs with something broken")
    : "<tbody><tr><td>The models are still running. Their scores will appear here.</td></tr></tbody>";
  const count = (r) => data.models.reduce((sum, m) => sum + (m.rules[r] ?? 0), 0);
  $("#rules").innerHTML = data.models.length
    ? table("Rule broken", data.models.map((m) => m.name), Object.entries(data.rules).filter(([r]) => count(r)).sort(([a], [b]) => count(b) - count(a)).map(([r, label]) => [label, data.models.map((m) => [m.rules[r] ?? 0, m.broken_runs])]))
    : "";
}

function start() {
  const data = JSON.parse($("#demo-data").textContent);
  const pick = (n) => $(`input[name=${n}]:checked`).value;
  const show = () => {
    $("#m-fault").value = pick("fault");
    $("#m-client").value = pick("client");
    showDemo(data, pick("fault"), pick("client"));
  };
  // Phones get two menus instead of the buttons, so the result stays in view. Both set the same choice.
  $("#controls").addEventListener("change", (e) => {
    const group = { "m-fault": "fault", "m-client": "client" }[e.target.id];
    if (group) $(`input[name=${group}][value="${e.target.value}"]`).checked = true;
    show();
  });
  const drawHero = () => { $("#hero-trace").innerHTML = trace(data.demo.runs.storm[5].log); };
  show(); // the browser may have restored an earlier choice
  if (narrow()) drawHero();
  let was = narrow(), all;
  window.addEventListener("resize", () => {
    if (was === narrow()) return;
    was = narrow();
    drawHero();
    show();
    if (all) browse();
  });
  const box = $("#browse");
  const browse = () => {
    const [m, c, t] = ["#b-model", "#b-fault", "#b-task"].map((s) => $(s).value);
    const r = all.runs.find((x) => x.model === m && x.scenario === `${t}/${c}`);
    $("#b-out").innerHTML = r ? `<p class="quote">${esc(all.messages[r.scenario])}</p><div class="trace">${trace(r.log)}</div>${runHtml(r)}<p class="stamp ${r.passed ? "ok" : "no"}">${r.passed ? "Coped" : "Did not cope"}</p>`
      : "<p>This fault does not apply to this request, because the request changes nothing that could happen twice.</p>";
  };
  box.addEventListener("toggle", async () => {
    if (!box.open || all) return;
    try {
      const res = await fetch("data/runs.json");
      if (!res.ok) throw new Error(res.status);
      all = await res.json();
      browse();
    } catch {
      all = undefined;
      $("#b-out").innerHTML = "<p>The runs did not load. Close this and open it again to retry.</p>";
    }
  });
  box.addEventListener("change", () => all && browse());
}
if (typeof window !== "undefined") start();

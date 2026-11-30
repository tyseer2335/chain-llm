// prima control UI. All state lives in the Python engine: this file polls its snapshot,
// draws it, and sends every click and form to it. In the desktop window the engine is
// window.pywebview.api; with --browser it is the same API over HTTP on 127.0.0.1.
"use strict";

let isBrowser = false;  // set by ready(): true when talking to the --browser HTTP API
let screen = "devices";
let state = null;
let version = -1;
let ringKey = "";
let busyCall = false;

// ------------------------------------------------------------------ bridge
// Which bridge? pywebview serves this page over its own local HTTP server too, so the
// address doesn't tell: use pywebview's API when it appears, else our --browser API
// if it answers.
function ready() {
  const hasWebview = () => window.pywebview && window.pywebview.api && typeof window.pywebview.api.state === "function";
  if (hasWebview()) return Promise.resolve();
  return new Promise((resolve) => {
    let done = false;
    const finish = (http) => { if (!done) { done = true; isBrowser = http; resolve(); } };
    window.addEventListener("pywebviewready", () => finish(false), { once: true });
    setTimeout(async () => {
      if (done || hasWebview()) return finish(false);
      try {
        const r = await fetch("/api/state?v=-1");
        if (r.ok) finish(true);
      } catch (e) { /* not our server: keep waiting for pywebview */ }
    }, 400);
  });
}
async function call(name, ...args) {
  if (isBrowser) {
    const r = await fetch("/api/call", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, args }) });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || r.statusText);
    poll();
    return body.result;
  }
  const result = await window.pywebview.api.call(name, args);
  poll();
  return result;
}
async function getState(v) {
  if (isBrowser) return (await fetch("/api/state?v=" + v)).json();
  return window.pywebview.api.state(v);
}

// ------------------------------------------------------------------ helpers
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const show = (id, on) => $(id).classList.toggle("hidden", !on);
// The engine joins related facts with " · "; lay them out as separate items instead
const parts = (s) => String(s ?? "").split(" · ").filter(Boolean).map((p) => `<span>${esc(p)}</span>`).join("");
const clip = (s, n) => { s = String(s ?? ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
function setMsg(id, m) {
  const el = $(id);
  el.textContent = m ? m.text : "";
  el.className = "msg " + (m ? (m.ok ? "ok" : "bad") : "");
}
function setValue(el, v) { if (document.activeElement !== el && el.value !== String(v)) el.value = v; }
function setHTML(el, html) { if (el.innerHTML !== html) el.innerHTML = html; }
function keepBottom(el, html) {
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  if (el.innerHTML !== html) { el.innerHTML = html; if (atBottom) el.scrollTop = el.scrollHeight; }
}

// ------------------------------------------------------------------ light and dark
// "system" follows the OS setting (prefers-color-scheme); light or dark sets data-mode on <html>.
// The choice is kept in localStorage (read before first paint by the script in <head>) and,
// in the desktop window, by the engine too, since the window's storage may not persist.
const MODE_KEY = "prima-mode";
function readMode() { try { return localStorage.getItem(MODE_KEY) || "system"; } catch (e) { return "system"; } }
function applyMode(m) {
  if (m === "light" || m === "dark") document.documentElement.setAttribute("data-mode", m);
  else { m = "system"; document.documentElement.removeAttribute("data-mode"); }
  document.querySelectorAll(".seg-mode button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.choice === m)));
  return m;
}
function saveMode(m) {
  try { if (m === "system") localStorage.removeItem(MODE_KEY); else localStorage.setItem(MODE_KEY, m); } catch (e) { /* storage off */ }
  if (!isBrowser && window.pywebview && window.pywebview.api && window.pywebview.api.set_pref) {
    Promise.resolve(window.pywebview.api.set_pref("mode", m)).catch(() => {});
  }
}
async function loadSavedMode() {
  if (isBrowser || !(window.pywebview && window.pywebview.api && window.pywebview.api.get_pref)) return;
  try {
    const m = await window.pywebview.api.get_pref("mode");
    if (m && m !== readMode()) { applyMode(m); try { if (m === "system") localStorage.removeItem(MODE_KEY); else localStorage.setItem(MODE_KEY, m); } catch (e) {} }
  } catch (e) { /* keep what we have */ }
}
applyMode(readMode());

// ------------------------------------------------------------------ the ring
// The signature: the devices as a loop, rank 0 at the top, the prompt going round clockwise.
// nodes: [{rank, label, lines: [{text, cls}], status: ok|now|bad|todo|""}], center: {big, small}
function ringSVG(nodes, center, live) {
  const n = nodes.length;
  if (!n) return "";
  const W = 640, H = 400, cx = W / 2, cy = H / 2, r = 120, nodeR = 20, labelR = r + 40;
  const at = (k) => -Math.PI / 2 + (2 * Math.PI * k) / n;
  const f = (x) => x.toFixed(1);
  let out = `<circle class="ring-track${live ? " live" : ""}" cx="${cx}" cy="${cy}" r="${r}"/>`;
  if (n > 1) {
    for (let i = 0; i < n; i++) {
      const a = at(i + 0.5);
      out += `<path class="ring-arrow${live ? " live" : ""}" d="M -6 -5 L 4 0 L -6 5 Z" transform="translate(${f(cx + r * Math.cos(a))} ${f(cy + r * Math.sin(a))}) rotate(${f((a * 180) / Math.PI + 90)})"/>`;
    }
  }
  const desc = [];
  nodes.forEach((d, i) => {
    const a = at(i), x = cx + r * Math.cos(a), y = cy + r * Math.sin(a);
    const lx = cx + labelR * Math.cos(a), ly = cy + labelR * Math.sin(a), c = Math.cos(a), s = Math.sin(a);
    const anchor = c > 0.3 ? "start" : c < -0.3 ? "end" : "middle";
    const lines = [{ text: clip(d.label, 24), cls: "ring-label" }, ...d.lines.map((l) => ({ text: clip(l.text, 28), cls: "ring-sub " + (l.cls || "") }))];
    const step = 19;
    // above the ring the lines stack upward, below it downward, beside it centred on the node
    const y0 = anchor === "middle" ? (s < 0 ? ly - (lines.length - 1) * step : ly + 6) : ly - ((lines.length - 1) * step) / 2 + 4;
    const text = lines.map((l, k) => `<text class="${l.cls.trim()}" x="${f(lx)}" y="${f(y0 + k * step)}" text-anchor="${anchor}">${esc(l.text)}</text>`).join("");
    out += `<g class="ring-node${d.rank === 0 ? " lead" : ""}${d.status ? " st-" + d.status : ""}"><circle cx="${f(x)}" cy="${f(y)}" r="${nodeR}"/>` +
      `<text class="rank" x="${f(x)}" y="${f(y + 5)}" text-anchor="middle">${d.rank}</text>${text}</g>`;
    desc.push(`rank ${d.rank} ${d.label}${d.lines.length ? ", " + d.lines.map((l) => l.text).join(", ") : ""}`);
  });
  if (center) {
    out += `<text class="ring-center" x="${cx}" y="${cy + 10}" text-anchor="middle">${esc(center.big)}</text>`;
    if (center.small) out += `<text class="ring-center-sub" x="${cx}" y="${cy + 36}" text-anchor="middle">${esc(center.small)}</text>`;
  }
  const label = `Ring diagram: ${desc.join("; ")}${center ? `. ${center.big} ${center.small || ""}` : ""}`;
  return `<svg class="ring-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)}">${out}</svg>`;
}

// ------------------------------------------------------------------ screens
function go(name) {
  screen = name;
  document.querySelectorAll(".screen").forEach((s) => s.classList.toggle("on", s.id === "screen-" + name));
  const order = ["devices", "setup", "starting", "run"];
  document.querySelectorAll(".steps button").forEach((b) => {
    const i = order.indexOf(b.dataset.go), cur = order.indexOf(name);
    b.setAttribute("aria-current", i === cur ? "step" : "false");
    b.classList.toggle("done", i < cur);
    b.querySelector(".dot").textContent = i < cur ? "✓" : String(i + 1);
  });
  window.scrollTo(0, 0);
}

// ------------------------------------------------------------------ drawing
function render(s) {
  show("demo-badge", s.demo);

  // sidebar ring card
  show("ringcard", s.sidebar.show);
  $("rc-title").textContent = s.sidebar.title;
  setHTML($("rc-line1"), parts(s.sidebar.line1));
  setHTML($("rc-line2"), parts(s.sidebar.line2));
  show("rc-stop", s.sidebar.canStop);
  show("rc-restart", s.sidebar.canRestart);

  // 1. devices
  $("check-all").disabled = s.checkingAny;
  $("check-all").textContent = s.checkingAny ? "Checking..." : "Check all again";
  setMsg("add-msg", s.addMsg);
  setHTML($("device-rows"), s.devices.map((d) => `
    <div class="drow">
      <div class="trow">
        <label class="check"><input type="checkbox" data-change="set_selected" data-id="${esc(d.id)}" ${d.selected ? "checked" : ""} ${d.selectable ? "" : "disabled"} aria-label="Use ${esc(d.label)}"></label>
        <div class="name"><b>${esc(d.label)}</b><span>${esc(d.ssh).replace("@", "@<wbr>")}</span></div>
        <span class="cell">${esc(d.os)}</span>
        <span class="cell measured"><span class="parts">${parts(d.spec)}</span></span>
        <span class="cell"><span class="parts">${parts(d.prima)}</span></span>
        <span class="cell">${esc(d.models)}</span>
        <div class="status-cell">
          <span class="chip ${d.kind}">${esc(d.status)}</span>
          ${d.detail ? `<span class="msg bad">${esc(d.detail)}</span>` : ""}
          ${d.action ? `<button type="button" class="btn small" data-act="${d.action.kind === "build" ? "toggle_build_steps" : "check"}" data-id="${esc(d.id)}">${esc(d.action.label)}</button>` : ""}
        </div>
        <button type="button" class="btn icon" data-act="remove_device" data-id="${esc(d.id)}" data-confirm="Remove ${esc(d.label)} from the list?" aria-label="Remove ${esc(d.label)}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>
        </button>
      </div>
      ${d.showBuild ? `<div class="codeblock build">${esc(d.buildText)}</div>` : ""}
    </div>`).join("") || `<div class="empty-row">No devices yet. Add one above.</div>`);
  $("sel-line").textContent = s.selectedLine;
  $("free-line").textContent = s.freeLine;
  $("next-setup").disabled = !s.canNext;

  // 2. model and ring
  setHTML($("model-list"), s.models.map((m) => `
    <div class="model ${m.selected ? "selected" : ""}">
      <label><input type="radio" name="model" data-change="set_model" data-arg="${esc(m.file)}" ${m.selected ? "checked" : ""}>
        <span class="model-name">${esc(m.label)}<span class="small-mono"><span class="parts">${parts(m.spec)}</span></span></span></label>
      ${!m.selected && !m.copying ? `<div class="indent hint">${esc(m.summary)}</div>` : ""}
      ${m.selected && m.chips.length ? `<div class="indent">${m.chips.map((c) => `<span class="chip tiny ${c.ok ? "ok" : "warn"}">${esc(c.text)}</span>`).join("")}</div>` : ""}
      ${(m.selected && (m.canCopy || m.canUpload)) || m.copying ? `<div class="indent">
        ${m.canCopy || m.copying ? `<button type="button" class="btn small" data-act="copy_model" data-arg="${esc(m.file)}" ${m.copying ? "disabled" : ""}>${esc(m.copyLabel)}</button>` : ""}
        ${m.canUpload && !m.copying ? `<button type="button" class="btn small" data-upload="${esc(m.file)}">Upload from this computer</button>` : ""}
        ${m.copying ? `<div class="progress" role="progressbar" aria-valuenow="${m.copyPct}" aria-valuemin="0" aria-valuemax="100"><div style="transform:scaleX(${m.copyPct / 100})"></div></div>` : ""}
      </div>` : ""}
      ${m.copyError ? `<div class="indent msg bad">${esc(m.copyError)}</div>` : ""}
    </div>`).join(""));
  setMsg("model-msg", s.modelMsg);
  const halda = s.splitMode === "halda";
  setHTML($("ring-diagram"), ringSVG(s.ring.map((r) => ({
    rank: r.rank, label: r.label, status: "",
    lines: [{ text: halda ? "Halda decides" : `${r.window} layers`, cls: "" }, ...(r.rank === 0 ? [{ text: "takes the prompt", cls: "lead" }] : [])],
  })), halda ? { big: "Halda", small: "picks the split" } : { big: String(s.bar.reduce((a, b) => a + b.count, 0)), small: "layers per round" }, false));
  setHTML($("ring-list"), s.ring.map((r) => `
    <li><span class="rank${r.rank === 0 ? " lead" : ""}">rank ${r.rank}</span>
      <span class="who"><b>${esc(r.label)}</b><span class="small-mono parts"><span>${esc(r.host)}</span><span>next ${esc(r.nextHost)}</span>${r.highs ? "<span>HiGHS</span>" : ""}</span></span>
      <button type="button" class="btn icon" data-act="move" data-id="${esc(r.id)}" data-arg="-1" ${r.first ? "disabled" : ""} aria-label="Move ${esc(r.label)} up"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 15l6-6 6 6"/></svg></button>
      <button type="button" class="btn icon" data-act="move" data-id="${esc(r.id)}" data-arg="1" ${r.last ? "disabled" : ""} aria-label="Move ${esc(r.label)} down"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></button>
    </li>`).join("") || `<li class="hint">Pick ready devices on the Devices screen.</li>`);
  $("ports-line").textContent = s.portsLine;
  $("split-halda").setAttribute("aria-pressed", String(halda));
  $("split-manual").setAttribute("aria-pressed", String(!halda));
  show("split-manual-box", !halda && s.ring.length > 0);
  setHTML($("split-bar"), s.bar.map((b, i) => `<div class="s${i % 2}" style="flex:${Math.max(b.count, 0.001)}">${b.count}</div>`).join(""));
  $("split-bar").setAttribute("aria-label", "Layer windows " + s.bar.map((b) => b.count).join(", "));
  const key = s.ring.map((r) => r.id).join(",");
  if (key !== ringKey) {
    ringKey = key;
    $("split-inputs").innerHTML = s.ring.map((r) => `<label class="field">${esc(r.label)}<input type="number" min="1" max="999" class="measured" data-change="set_window" data-id="${esc(r.id)}" value="${r.window}"></label>`).join("");
  } else {
    s.ring.forEach((r) => { const el = document.querySelector(`input[data-change="set_window"][data-id="${CSS.escape(r.id)}"]`); if (el) setValue(el, r.window); });
  }
  // a prima.cpp flag is something the devices read: set it in the measured face
  setHTML($("split-line"), esc(s.splitLine).replace(/(^|\s)(--[\w-]+(?: [\d,]+)?)/g, '$1<span class="measured">$2</span>'));
  $("split-line").className = "msg " + (s.splitWarn ? "bad" : "");
  $("opt-pipelining").checked = s.pipelining;
  $("pipe-label").textContent = s.pipelining ? "On" : "Off";
  setValue($("opt-chunk"), s.chunk);
  setValue($("opt-depth"), s.depth);
  $("opt-depth").disabled = !s.pipelining;
  setValue($("opt-ctx"), s.ctx);
  setValue($("opt-extra"), s.extraArgs);
  setHTML($("commands"), s.commands.map((c) => `<div class="codeblock">${esc(c)}</div>`).join("") || `<span class="hint">Pick devices first.</span>`);
  setHTML($("setup-summary"), parts(s.setupSummary));
  $("setup-problem").textContent = s.problem || "Ready: the app will start prima.cpp on each device over SSH.";
  $("setup-problem").className = "small " + (s.problem ? "bad" : "");
  $("start-btn").disabled = !s.canStart;
  $("start-btn").textContent = s.startLabel;

  // 3. start the ring
  const active = ["starting", "running", "failed", "benchmark"].includes(s.ringStatus);
  $("h-start").textContent = s.ringTitle;
  $("start-line").textContent = s.ringLine;
  show("cancel-btn", s.ringStatus === "starting");
  show("start-idle", !active || s.ringStatus === "failed");
  $("start-idle-line").textContent = s.ringStatus === "failed" ? "Fix the problem above, then try again." :
    (s.ringStatus === "stopped" ? "The ring is stopped. Start it again with the same settings." : (s.ring.length ? `Ready to start on ${s.ring.length} devices.` : "Pick devices first."));
  $("start-btn-2").disabled = !s.canStart;
  $("start-btn-2").textContent = s.startLabel;
  show("start-active", active);
  const layersFor = (m) => {
    const got = (s.measured || []).find((r) => r.label === m.label);
    if (got) return `${got.layers} layers`;
    const r = s.ring.find((x) => x.label === m.label);
    return r && s.splitMode !== "halda" ? `${r.window} layers` : "";
  };
  const ready = s.members.filter((m) => m.status === "Ready").length;
  setHTML($("start-ring"), active ? ringSVG(s.members.map((m) => {
    const st = m.status === "Ready" ? "ok" : (m.error ? "bad" : (m.checks.some((k) => k.state === "now") ? "now" : "todo"));
    const layers = layersFor(m);
    return { rank: m.rank, label: m.label, status: st,
      lines: [{ text: m.status, cls: st === "ok" ? "ok" : st === "bad" ? "bad" : "" }, ...(layers ? [{ text: layers, cls: "" }] : [])] };
  }), { big: `${ready}/${s.members.length}`, small: s.ringStatus === "failed" ? "failed to start" : "devices ready" }, s.ringStatus === "running") : "");
  setHTML($("members"), s.members.map((m) => `
    <div class="member">
      <div class="head"><span class="who"><span class="measured${m.rank === 0 ? " lead" : ""}">rank ${m.rank}</span><b>${esc(m.label)}</b></span><span class="msg ${m.status === "Ready" ? "ok" : (m.error ? "bad" : "")}">${esc(m.status)}</span></div>
      <ol class="checks">${m.checks.map((k) => `<li class="${k.state}"><span class="tick" aria-hidden="true">${k.state === "done" ? "✓" : ""}</span>${esc(k.text)}</li>`).join("")}</ol>
      ${m.error ? `<span class="msg bad">${esc(m.error)}</span>` : ""}
    </div>`).join(""));
  keepBottom($("logbox"), s.log.map((l) => esc(l)).join("\n"));
  show("measured", !!(s.measured && s.measured.length));
  setHTML($("measured-rows"), (s.measured || []).map((r) => `<div class="mtable"><b>${esc(r.label)}</b><span class="measured">${esc(r.gflops)}</span><span class="measured">${esc(r.mem)}</span><span class="measured">${esc(r.disk)}</span><span class="measured layers">${esc(r.layers)}</span></div>`).join(""));
  $("open-line").textContent = s.ringStatus === "running" ? "Every device has joined. The chat is ready." : "The chat opens when every device has joined the ring.";
  $("open-chat").disabled = s.ringStatus !== "running";

  // 4. chat and benchmark
  show("not-running", s.ringStatus !== "running");
  $("not-running-text").textContent = s.ringStatus === "starting" ? "The ring is starting. The chat opens when every device has joined." :
    (s.ringStatus === "benchmark" ? "A benchmark is restarting the ring; the chat comes back when it finishes." : "The ring isn’t running, so prompts can’t be sent.");
  show("not-running-btn", !["starting", "benchmark"].includes(s.ringStatus));
  keepBottom($("chatlog"), s.chat.messages.length ? s.chat.messages.map((m) => `
    <div class="bubble ${m.who}${m.error ? " error" : ""}"><span class="meta">${esc(m.meta)}</span><span class="text">${esc(m.text)}</span></div>`).join("")
    : `<span class="empty">Prompts go to rank 0’s chat server. Each reply shows its time to first word.</span>`);
  $("chat-line").textContent = s.chat.line;
  $("send-btn").disabled = !s.chat.canSend;
  $("send-btn").textContent = s.chat.busy ? "Waiting..." : "Send";
  show("stop-chat", s.chat.busy);
  $("clear-chat").disabled = s.chat.busy || !s.chat.messages.length;
  setMsg("chat-msg", s.chat.msg);
  $("bench-btn").disabled = !s.bench.canRun;
  $("bench-btn").textContent = s.bench.busy ? "Running..." : "Run benchmark";
  $("bench-msg").textContent = s.bench.msg || "";
  show("bench-busy", s.bench.busy);
  $("bench-line").textContent = s.bench.line;
  $("bench-pct").style.transform = `scaleX(${(s.bench.pct || 0) / 100})`;
  const r = s.bench.result;
  show("bench-empty", !r);
  show("bench-has", !!r);
  if (r) {
    $("bench-headline").textContent = r.headline;
    $("bench-off").textContent = r.offText;
    $("bench-on").textContent = r.onText;
    $("bench-on-bar").style.width = r.onPct + "%";
    $("bench-same").textContent = r.same ? "Same answer both ways (output fingerprints match)" : "The outputs differ between the two runs";
    $("bench-same").className = "chip " + (r.same ? "ok" : "warn");
    $("bench-note").textContent = r.note;
    setHTML($("bench-charts"), r.charts.length ? `<div class="chart-head"><b>Busy and waiting on each device, from stage timing</b><span class="legend"><span><i aria-hidden="true"></i>busy</span><span><i class="wait" aria-hidden="true"></i>waiting</span></span></div>` +
      r.charts.map((ch) => `<div class="chart"><b>${esc(ch.title)}</b>${ch.rows.map((row) => `
        <div class="busyrow"><span class="label">${esc(row.label)}</span>
          <div class="track" style="width:${row.totalPct}%"><div style="width:${row.busyPct}%"></div></div>
          <span class="measured">${esc(row.text)}</span></div>`).join("")}</div>`).join("") : "");
  }
}

// ------------------------------------------------------------------ polling
async function poll() {
  try {
    const s = await getState(version);
    if (!s.unchanged) { state = s; version = s.version; render(s); }
  } catch (e) { console.error(e); }
}

// ------------------------------------------------------------------ events
// A .gguf on this computer: the window's file dialog, or (--browser, for testing) a typed path
async function pickModelFile() {
  if (!isBrowser) return window.pywebview.api.pick_model_file();
  return prompt("Full path of the .gguf file on this computer:") || "";
}

document.addEventListener("click", async (e) => {
  const modeBtn = e.target.closest(".seg-mode button");
  if (modeBtn) { saveMode(applyMode(modeBtn.dataset.choice)); return; }
  const goEl = e.target.closest("[data-go]");
  if (goEl && !goEl.disabled) { go(goEl.dataset.go); return; }
  const up = e.target.closest("[data-upload]");
  if (up) {
    if (busyCall) return;
    busyCall = true;
    try {
      const path = await pickModelFile();
      if (path) await call("upload_model", path, up.dataset.upload);
    } catch (err) { alert(err.message); } finally { busyCall = false; }
    return;
  }
  const el = e.target.closest("[data-act]");
  if (!el || el.disabled || busyCall) return;
  if (el.dataset.confirm && !confirm(el.dataset.confirm)) return;
  const args = [];
  if (el.dataset.id) args.push(el.dataset.id);
  if (el.dataset.arg !== undefined) args.push(/^-?\d+$/.test(el.dataset.arg) ? Number(el.dataset.arg) : el.dataset.arg);
  busyCall = true;
  try {
    const ok = await call(el.dataset.act, ...args);
    if (ok && el.dataset.then) go(el.dataset.then);
  } catch (err) { alert(err.message); } finally { busyCall = false; }
});

document.addEventListener("change", (e) => {
  const el = e.target.closest("[data-change]");
  if (!el) return;
  const act = el.dataset.change;
  if (act === "set_selected") call(act, el.dataset.id, el.checked);
  else if (act === "set_model") call(act, el.dataset.arg);
  else if (act === "set_window") call(act, el.dataset.id, el.value);
});

$("opt-pipelining").addEventListener("change", (e) => call("set_option", "pipelining", e.target.checked));
$("opt-chunk").addEventListener("change", (e) => call("set_option", "chunk", Number(e.target.value)));
$("opt-depth").addEventListener("change", (e) => call("set_option", "depth", Number(e.target.value)));
$("opt-ctx").addEventListener("change", (e) => call("set_option", "ctx", Number(e.target.value)));
$("opt-extra").addEventListener("change", (e) => call("set_option", "extra_args", e.target.value));
$("toggle-commands").addEventListener("click", (e) => {
  const open = $("commands").classList.toggle("hidden") === false;
  e.target.textContent = open ? "Hide commands" : "Show commands";
  e.target.setAttribute("aria-expanded", String(open));
});

$("add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target.elements;
  const ok = await call("add_device", f.host.value, f.user.value, f.port.value, f.prima_dir.value, f.models_dir.value, f.label.value);
  if (ok) { f.host.value = ""; f.label.value = ""; }
});
$("model-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (await call("add_model", e.target.elements.spec.value)) e.target.elements.spec.value = "";
});
$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = e.target.elements.prompt;
  if (await call("send_chat", box.value)) box.value = "";
});
$("chat-form").elements.prompt.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("chat-form").requestSubmit(); }
});
$("bench-form").addEventListener("submit", (e) => { e.preventDefault(); call("run_benchmark", e.target.elements.prompt.value); });

ready().then(() => { loadSavedMode(); go("devices"); poll(); setInterval(poll, 500); });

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
function setMsg(id, m) {
  const el = $(id);
  el.textContent = m ? m.text : "";
  el.className = "msg " + (m ? (m.ok ? "ok" : "bad") : "");
}
function setValue(el, v) { if (document.activeElement !== el && el.value !== String(v)) el.value = v; }
function keepBottom(el, html) {
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  if (el.innerHTML !== html) { el.innerHTML = html; if (atBottom) el.scrollTop = el.scrollHeight; }
}
const SHADES = [["#1D4ED8", "#fff"], ["#3B6CF6", "#fff"], ["#7C9CF9", "#14171C"], ["#C3D3FC", "#14171C"], ["#93A4C8", "#14171C"], ["#DCE6FD", "#14171C"]];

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
  $("rc-line1").textContent = s.sidebar.line1;
  $("rc-line2").textContent = s.sidebar.line2;
  show("rc-stop", s.sidebar.canStop);
  show("rc-restart", s.sidebar.canRestart);

  // 1. devices
  $("check-all").disabled = s.checkingAny;
  $("check-all").textContent = s.checkingAny ? "Checking..." : "Check all again";
  setMsg("add-msg", s.addMsg);
  $("device-rows").innerHTML = s.devices.map((d) => `
    <div style="border-bottom:1px solid var(--line)">
      <div class="trow" style="border:0">
        <label class="check"><input type="checkbox" data-change="set_selected" data-id="${esc(d.id)}" ${d.selected ? "checked" : ""} ${d.selectable ? "" : "disabled"} aria-label="Use ${esc(d.label)}"></label>
        <div class="name"><b>${esc(d.label)}</b><span>${esc(d.ssh)}</span></div>
        <span>${esc(d.os)}</span>
        <span class="mono" style="font-size:13px">${esc(d.spec)}</span>
        <span style="font-size:13px;color:var(--ink2)">${esc(d.prima)}</span>
        <span style="font-size:13px;color:var(--ink2);overflow-wrap:anywhere">${esc(d.models)}</span>
        <div class="status-cell">
          <span class="chip ${d.kind}">${esc(d.status)}</span>
          ${d.detail ? `<span class="msg bad" style="font-size:12px">${esc(d.detail)}</span>` : ""}
          ${d.action ? `<button type="button" class="btn small" data-act="${d.action.kind === "build" ? "toggle_build_steps" : "check"}" data-id="${esc(d.id)}">${esc(d.action.label)}</button>` : ""}
        </div>
        <button type="button" class="btn icon" data-act="remove_device" data-id="${esc(d.id)}" data-confirm="Remove ${esc(d.label)} from the list?" aria-label="Remove ${esc(d.label)}">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>
        </button>
      </div>
      ${d.showBuild ? `<div class="codeblock build">${esc(d.buildText)}</div>` : ""}
    </div>`).join("") || `<div class="trow"><span></span><span class="hint" style="grid-column: span 6">No devices yet. Add one above.</span></div>`;
  $("sel-line").textContent = s.selectedLine;
  $("free-line").textContent = s.freeLine;
  $("next-setup").disabled = !s.canNext;

  // 2. model and ring
  $("model-list").innerHTML = s.models.map((m) => `
    <div class="model ${m.selected ? "selected" : ""}">
      <label><input type="radio" name="model" data-change="set_model" data-arg="${esc(m.file)}" ${m.selected ? "checked" : ""}>
        <span><b style="font-size:15px">${esc(m.label)}</b><br><span class="small-mono" style="overflow-wrap:anywhere">${esc(m.spec)}</span></span></label>
      ${!m.selected && !m.copying ? `<div class="indent hint">${esc(m.summary)}</div>` : ""}
      ${m.selected && m.chips.length ? `<div class="indent">${m.chips.map((c) => `<span class="chip tiny ${c.ok ? "ok" : "warn"}">${esc(c.text)}</span>`).join("")}</div>` : ""}
      ${(m.selected && (m.canCopy || m.canUpload)) || m.copying ? `<div class="indent">
        ${m.canCopy || m.copying ? `<button type="button" class="btn small" data-act="copy_model" data-arg="${esc(m.file)}" ${m.copying ? "disabled" : ""}>${esc(m.copyLabel)}</button>` : ""}
        ${m.canUpload && !m.copying ? `<button type="button" class="btn small" data-upload="${esc(m.file)}">Upload from this computer</button>` : ""}
        ${m.copying ? `<div class="progress" role="progressbar" aria-valuenow="${m.copyPct}" aria-valuemin="0" aria-valuemax="100"><div style="width:${m.copyPct}%"></div></div>` : ""}
      </div>` : ""}
      ${m.copyError ? `<div class="indent msg bad">${esc(m.copyError)}</div>` : ""}
    </div>`).join("");
  setMsg("model-msg", s.modelMsg);
  $("ring-list").innerHTML = s.ring.map((r) => `
    <li><span class="rank">rank ${r.rank}</span>
      <span class="who"><b>${esc(r.label)}</b><span class="small-mono">${esc(r.host)} · next ${esc(r.nextHost)}${r.highs ? " · HiGHS" : ""}</span></span>
      <button type="button" class="btn icon" data-act="move" data-id="${esc(r.id)}" data-arg="-1" ${r.first ? "disabled" : ""} aria-label="Move ${esc(r.label)} up"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 15l6-6 6 6"/></svg></button>
      <button type="button" class="btn icon" data-act="move" data-id="${esc(r.id)}" data-arg="1" ${r.last ? "disabled" : ""} aria-label="Move ${esc(r.label)} down"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></button>
    </li>`).join("") || `<li class="hint">Pick ready devices on the Devices screen.</li>`;
  $("ports-line").textContent = s.portsLine;
  const halda = s.splitMode === "halda";
  $("split-halda").setAttribute("aria-pressed", String(halda));
  $("split-manual").setAttribute("aria-pressed", String(!halda));
  show("split-manual-box", !halda && s.ring.length > 0);
  $("split-bar").innerHTML = s.bar.map((b, i) => `<div style="flex:${Math.max(b.count, 0.001)};background:${SHADES[i % 6][0]};color:${SHADES[i % 6][1]}">${b.count}</div>`).join("");
  $("split-bar").setAttribute("aria-label", "Layer windows " + s.bar.map((b) => b.count).join(", "));
  const key = s.ring.map((r) => r.id).join(",");
  if (key !== ringKey) {
    ringKey = key;
    $("split-inputs").innerHTML = s.ring.map((r) => `<label class="field">${esc(r.label)}<input type="number" min="1" max="999" class="mono" data-change="set_window" data-id="${esc(r.id)}" value="${r.window}"></label>`).join("");
  } else {
    s.ring.forEach((r) => { const el = document.querySelector(`input[data-change="set_window"][data-id="${CSS.escape(r.id)}"]`); if (el) setValue(el, r.window); });
  }
  $("split-line").textContent = s.splitLine;
  $("split-line").className = "msg " + (s.splitWarn ? "bad" : "");
  $("opt-pipelining").checked = s.pipelining;
  $("pipe-label").textContent = s.pipelining ? "On" : "Off";
  setValue($("opt-chunk"), s.chunk);
  setValue($("opt-depth"), s.depth);
  $("opt-depth").disabled = !s.pipelining;
  setValue($("opt-ctx"), s.ctx);
  setValue($("opt-extra"), s.extraArgs);
  $("commands").innerHTML = s.commands.map((c) => `<div class="codeblock">${esc(c)}</div>`).join("") || `<span class="hint">Pick devices first.</span>`;
  $("setup-summary").textContent = s.setupSummary;
  $("setup-problem").textContent = s.problem || "Ready: the app will start prima.cpp on each device over SSH.";
  $("setup-problem").className = "small " + (s.problem ? "bad" : "");
  $("start-btn").disabled = !s.canStart;

  // 3. start the ring
  const active = ["starting", "running", "failed", "benchmark"].includes(s.ringStatus);
  $("h-start").textContent = s.ringTitle;
  $("start-line").textContent = s.ringLine;
  show("cancel-btn", s.ringStatus === "starting");
  show("start-idle", !active || s.ringStatus === "failed");
  $("start-idle-line").textContent = s.ringStatus === "failed" ? "Fix the problem above, then try again." :
    (s.ringStatus === "stopped" ? "The ring is stopped. Start it again with the same settings." : (s.ring.length ? `Ready to start on ${s.ring.length} devices.` : "Pick devices first."));
  $("start-btn-2").disabled = !s.canStart;
  show("start-active", active);
  $("members").innerHTML = s.members.map((m) => `
    <div class="member">
      <div class="head"><b>rank ${m.rank} · ${esc(m.label)}</b><span class="msg ${m.status === "Ready" ? "ok" : (m.error ? "bad" : "")}">${esc(m.status)}</span></div>
      <ol class="checks">${m.checks.map((k) => `<li class="${k.state}"><span class="tick">${k.state === "done" ? "✓" : ""}</span>${esc(k.text)}</li>`).join("")}</ol>
      ${m.error ? `<span class="msg bad">${esc(m.error)}</span>` : ""}
    </div>`).join("");
  keepBottom($("logbox"), s.log.map((l) => esc(l)).join("\n"));
  show("measured", !!(s.measured && s.measured.length));
  $("measured-rows").innerHTML = (s.measured || []).map((r) => `<div class="mtable"><b style="font-weight:500">${esc(r.label)}</b><span class="mono">${esc(r.gflops)}</span><span class="mono">${esc(r.mem)}</span><span class="mono">${esc(r.disk)}</span><span class="mono" style="font-weight:600;color:var(--accent)">${esc(r.layers)}</span></div>`).join("");
  $("open-line").textContent = s.ringStatus === "running" ? "Every device has joined. The chat is ready." : "The chat opens when every device has joined the ring.";
  $("open-chat").disabled = s.ringStatus !== "running";

  // 4. chat and benchmark
  show("not-running", s.ringStatus !== "running");
  $("not-running-text").textContent = s.ringStatus === "starting" ? "The ring is starting. The chat opens when every device has joined." :
    (s.ringStatus === "benchmark" ? "A benchmark is restarting the ring; the chat comes back when it finishes." : "The ring isn't running, so prompts can't be sent.");
  show("not-running-btn", !["starting", "benchmark"].includes(s.ringStatus));
  keepBottom($("chatlog"), s.chat.messages.length ? s.chat.messages.map((m) => `
    <div class="bubble ${m.who}${m.error ? " error" : ""}"><span class="meta">${esc(m.meta)}</span><span class="text">${esc(m.text)}</span></div>`).join("")
    : `<span class="empty">Prompts go to rank 0's chat server. Each reply shows its time to first word.</span>`);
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
  $("bench-pct").style.width = s.bench.pct + "%";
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
    $("bench-charts").innerHTML = r.charts.length ? `<div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px"><b>Busy and waiting on each device, from stage timing</b><span class="legend"><span>busy</span><span class="wait">waiting</span></span></div>` +
      r.charts.map((ch) => `<div style="display:flex;flex-direction:column;gap:6px"><b style="font-size:13px">${esc(ch.title)}</b>${ch.rows.map((row) => `
        <div class="busyrow"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(row.label)}</span>
          <div class="track" style="width:${row.totalPct}%"><div style="width:${row.busyPct}%"></div></div>
          <span class="mono" style="color:var(--muted);text-align:right">${esc(row.text)}</span></div>`).join("")}</div>`).join("") : "";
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

ready().then(() => { go("devices"); poll(); setInterval(poll, 500); });

// Quark workspace for the CNMS lab agent: session threads, streaming chat
// (/api/chat NDJSON), one-click instrument actions (/api/tool).
// All untrusted text is escaped (md) or set via textContent.
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const app = $("#app"), body = $("#thread-body"), convo = $("#conversation");
  const prompt = $("#prompt"), send = $("#send"), errorEl = $("#error");

  const newThread = (title = "New lab thread", meta = "Session only") =>
    ({ id: Math.random().toString(36).slice(2), title, meta, items: [] });
  const state = { threads: [newThread("Lab session", "Instrument & materials")], active: 0,
                  ctrl: null, status: null };
  const cur = () => state.threads[state.active];
  const busy = () => state.ctrl !== null;

  // ── tiny DOM + markdown helpers ──────────────────────────────────────────
  function el(tag, attrs = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") n.className = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) n.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null) n.append(k.nodeType ? k : String(k));
    return n;
  }
  const icon = (id) => {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true");
    const u = document.createElementNS("http://www.w3.org/2000/svg", "use");
    u.setAttribute("href", "#i-" + id); s.append(u); return s;
  };
  const esc = (s) => s.replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const inline = (s) => s
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  function md(src) {             // escape first, then a small safe subset of markdown
    return src.split(/```[\w-]*\n?([\s\S]*?)```/).map((part, i) => {
      if (i % 2) return "<pre><code>" + esc(part) + "</code></pre>";
      return esc(part).split(/\n{2,}/).map((blk) => {
        const lines = blk.split("\n").filter((l) => l.trim());
        if (!lines.length) return "";
        if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
          const tag = /^\s*\d+\./.test(lines[0]) ? "ol" : "ul";
          return `<${tag}>` + lines.map((l) => "<li>" + inline(l.replace(/^\s*([-*]|\d+\.)\s+/, "")) + "</li>").join("") + `</${tag}>`;
        }
        return "<p>" + lines.map((l) => inline(l.replace(/^#+\s*/, ""))).join("<br>") + "</p>";
      }).join("");
    }).join("");
  }
  const nearBottom = () => convo.scrollHeight - convo.scrollTop - convo.clientHeight < 120;
  const toBottom = () => { convo.scrollTop = convo.scrollHeight; };

  // ── tool results as cards ────────────────────────────────────────────────
  const TITLES = {
    scan_hardware: ["NanoVNA scan", "plug"], guided_sol_calibration: ["SOL calibration", "target"],
    acquire_qcm_sweep: ["QCM sweep", "activity"], search_materials_db: ["Materials database", "atom"],
    build_or_explain_slab_model: ["Slab model", "layers"], lab_setup_and_troubleshooting: ["Lab setup help", "help"],
  };
  const SKIP = new Set(["ok", "error", "instruction", "warnings", "glossary", "modalfit_build_stack_body", "tunnel", "completeease", "local_ports"]);
  const show = (v) => (typeof v === "object" && v !== null) ? JSON.stringify(v) : String(v);

  function facts(r) {
    const rows = [];
    const add = (k, v) => { if (v !== null && v !== "" && v !== undefined && rows.length < 12) rows.push([k.replace(/_/g, " "), show(v)]); };
    for (const [k, v] of Object.entries(r || {})) {
      if (SKIP.has(k)) continue;
      if (Array.isArray(v) && v.length && typeof v[0] === "object" && v[0] && "name" in v[0]) {
        v.forEach((m) => add(m.name, m.status || m.formula || ""));
      } else if (v && typeof v === "object" && !Array.isArray(v)) {
        for (const [k2, v2] of Object.entries(v)) if (typeof v2 !== "object" && k2 !== "ok") add(k + " " + k2, v2);
      } else add(k, Array.isArray(v) ? v.join("\n") : v);
    }
    return rows.length ? el("dl", { class: "facts" }, rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])) : null;
  }

  function cardActions(item) {
    const r = item.result;
    if (item.name !== "guided_sol_calibration" || item.used || !r) return null;
    const next = r.next, btns = [];
    const step = (s, label, primary = true) => el("button", {
      class: "btn " + (primary ? "btn-primary" : "btn-outline"), type: "button",
      onclick: () => {
        item.used = true;
        item.node.replaceWith(renderItem(item));     // old card loses its buttons
        runTool("guided_sol_calibration", { step: s });
      } }, label);
    if (["open", "short", "load"].includes(next)) btns.push(step(next, (r.ok ? "Sweep " : "Retry ") + next.toUpperCase()));
    if (next === "save") btns.push(step("save", "Save calibration"));
    if (next) btns.push(step("cancel", "Cancel", false));
    return btns.length ? el("div", { class: "card-actions" }, btns) : null;
  }

  function renderCard(item) {
    const [title, ic] = TITLES[item.name] || [item.name, "help"];
    const r = item.result;
    const pill = !r ? el("span", { class: "pill" }, "Running…")
      : el("span", { class: "pill" + (r.ok === false ? " bad" : "") }, r.ok === false ? "Problem" : "OK");
    return el("div", { class: "card" },
      el("div", { class: "card-head" }, icon(ic), title, pill),
      r && r.error ? el("p", { class: "card-error" }, r.error) : null,
      r && r.instruction ? el("p", { class: "card-note" }, r.instruction) : null,
      ...((r && r.warnings) || []).map((w) => el("p", { class: "card-note warn" }, w)),
      r ? facts(r) : null,
      cardActions(item),
      r ? el("details", { class: "tool" }, el("summary", {}, "raw result"),
             el("pre", {}, JSON.stringify(r, null, 1))) : null);
  }

  // ── rendering ────────────────────────────────────────────────────────────
  function renderAssistant(item, node) {
    node = node || el("div");
    node.className = "msg-assistant" + (!item.text && !item.tools.length && !item.error ? " pending" : "");
    node.replaceChildren(
      ...item.tools.map((t) => el("details", { class: "tool" + (t.result && t.result.ok === false ? " failed" : "") },
        el("summary", {}, t.name + " " + JSON.stringify(t.args || {})),
        t.result ? el("pre", {}, JSON.stringify(t.result, null, 1).slice(0, 6000)) : null)));
    const textNode = el("div");
    if (item.text) textNode.innerHTML = md(item.text);
    else if (!item.tools.length && !item.error) textNode.textContent = "Connecting to local model…";
    node.append(textNode);
    if (item.error) node.append(el("p", { class: "msg-error" }, item.error));
    return node;
  }

  function renderItem(item) {
    if (item.role === "user" || item.role === "expert-user") return el("div", { class: "msg-user" }, item.text);
    if (item.role === "expert") return (item.node = renderExpert(item));
    if (item.role === "assistant") return (item.node = renderAssistant(item));
    return (item.node = renderCard(item));
  }

  function renderExpert(item) {
    if (item.result) return window.Expert.render(item.result);
    return el("div", { class: "msg-assistant" + (item.error ? "" : " pending") },
      item.error ? el("p", { class: "msg-error" }, item.error) : item.stage);
  }

  const STARTERS = [
    ["scan", "plug", "Scan NanoVNA", "Find the VNA over USB or the ORNL tunnel, firmware, calibration"],
    ["calibrate", "target", "Run calibration", "Guided Open → Short → 50 Ω Load, 4.5–88 MHz"],
    ["sweep", "activity", "Acquire QCM sweep", "Real sweep → f₀, D, Δf, ΔD with .s1p/.csv + SHA-256"],
    ["materials", "atom", "Query materials DB", "n, k, SLD and density, with missing data flagged"],
  ];

  function hero() {
    return el("div", { class: "hero" },
      el("p", { class: "eyebrow" }, "Evidence-first lab automation"),
      el("h2", {}, "What are we measuring?"),
      el("p", { class: "lede" }, "Ask Quark to check the NanoVNA, calibrate the fixture, sweep a QCM harmonic, look up material records, or build a slab model."),
      el("div", { class: "starters" }, STARTERS.map(([a, ic, label, sub]) =>
        el("button", { class: "btn btn-outline starter", type: "button", onclick: () => ACTIONS[a]() },
          icon(ic), el("span", {}, el("b", {}, label), el("small", {}, sub))))));
  }

  function render() {
    const t = cur();
    $("#threads").replaceChildren(...state.threads.map((th, i) =>
      el("button", { class: "thread", type: "button", "aria-current": String(i === state.active),
                     onclick: () => { state.active = i; app.classList.remove("rail-open"); render(); } },
        el("b", {}, th.title), el("small", {}, th.meta))));
    $("#thread-title").textContent = t.title;
    body.replaceChildren(...(t.items.length ? t.items.map(renderItem) : [hero()]));
    toBottom();
  }

  // ── actions ──────────────────────────────────────────────────────────────
  async function runTool(name, args) {
    const t = cur(), item = { role: "card", name, args, result: null };
    t.items.push(item);
    if (t.title === "New lab thread") t.title = TITLES[name][0];
    render();
    try {
      const r = await fetch("/api/tool", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify({ name, args }) });
      item.result = await r.json();
    } catch (e) {
      item.result = { ok: false, error: "Dashboard server unreachable: " + e.message };
    }
    if (item.node) item.node.replaceWith(renderItem(item));
    toBottom();
    refreshStatus();
  }

  function formDialog(id, onOk) {
    const dlg = $(id);
    dlg.querySelector("form").reset();
    dlg.onclose = () => { if (dlg.returnValue === "ok") onOk(new FormData(dlg.querySelector("form"))); };
    dlg.returnValue = "";
    dlg.showModal();
  }

  // Cancel is type=button so Enter submits the form instead of cancelling it
  document.querySelectorAll("dialog [data-close]").forEach((b) =>
    b.addEventListener("click", () => b.closest("dialog").close("cancel")));

  const ACTIONS = {
    scan: () => runTool("scan_hardware", {}),
    calibrate: () => runTool("guided_sol_calibration", { step: state.status && state.status.calibrating ? "status" : "start" }),
    sweep: () => formDialog("#dlg-sweep", (f) => runTool("acquire_qcm_sweep", {
      start_mhz: Number(f.get("start_mhz")), stop_mhz: Number(f.get("stop_mhz")),
      points: Number(f.get("points")), save_dir: f.get("save_dir") || null })),
    materials: () => formDialog("#dlg-materials", (f) => runTool("search_materials_db", {
      query: f.get("query"), technique: f.get("technique") || null })),
  };
  document.querySelectorAll("[data-action]").forEach((b) =>
    b.addEventListener("click", () => { app.classList.remove("rail-open"); ACTIONS[b.dataset.action](); }));

  // ── chat ─────────────────────────────────────────────────────────────────
  function setBusy(on) {
    send.replaceChildren(icon(on ? "stop" : "enter"));
    send.setAttribute("aria-label", on ? "Stop" : "Send");
  }

  async function ask(text) {
    const t = cur();
    const history = t.items.filter((i) => i.role === "user" || i.role === "assistant")
      .map((i) => ({ role: i.role, content: i.text }));
    history.push({ role: "user", content: text });
    t.items.push({ role: "user", text });
    if (t.title === "New lab thread") t.title = text.slice(0, 38);
    const item = { role: "assistant", text: "", tools: [], error: null };
    t.items.push(item);
    render();
    errorEl.hidden = true;
    state.ctrl = new AbortController();
    setBusy(true);
    const model = $("#model").value || undefined;
    try {
      const resp = await fetch("/api/chat", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: history, model }), signal: state.ctrl.signal });
      if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).error || resp.statusText);
      const reader = resp.body.getReader(), dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl).trim();
          buf = buf.slice(nl + 1);
          if (!line) continue;
          const ev = JSON.parse(line);
          if (ev.type === "text") item.text += ev.delta;
          else if (ev.type === "tool_call") item.tools.push({ name: ev.name, args: ev.args, result: null });
          else if (ev.type === "tool_result" && item.tools.length) item.tools[item.tools.length - 1].result = ev.result;
          else if (ev.type === "error") item.error = ev.message;
          const stick = nearBottom();
          renderAssistant(item, item.node);
          if (stick) toBottom();
        }
      }
      if (!item.text && !item.error) item.error = "The model returned no answer.";
    } catch (e) {
      if (e.name !== "AbortError") item.error = "Quark could not reach the agent: " + e.message;
    } finally {
      state.ctrl = null;
      setBusy(false);
      renderAssistant(item, item.node);
      prompt.focus();
    }
  }

  // Expert mode: each question stands alone and never joins the operational chat history
  const expertBox = $("#expert-mode"), chatPlaceholder = prompt.placeholder;
  expertBox.addEventListener("change", () => {
    prompt.placeholder = expertBox.checked
      ? "Ask about a technique, instrument or package. Name the model and version, and give units…" : chatPlaceholder;
  });

  async function askExpert(text) {
    const t = cur(), item = { role: "expert", stage: "Starting…", result: null, error: null };
    t.items.push({ role: "expert-user", text }, item);
    if (t.title === "New lab thread") t.title = text.slice(0, 38);
    render();
    const update = () => {
      const old = item.node;
      old.replaceWith(renderItem(item));
      toBottom();
    };
    state.ctrl = new AbortController();
    setBusy(true);
    try {
      if (!window.Expert) throw new Error("Expert mode is not available on this server.");
      item.result = await window.Expert.ask(text, { model: $("#model").value || undefined, signal: state.ctrl.signal,
        onStage: (m) => { item.stage = m; update(); } });
    } catch (e) {
      item.error = e.name === "AbortError" ? "Stopped." : e.message;
    } finally {
      state.ctrl = null;
      setBusy(false);
      update();
      item.node.scrollIntoView({ block: "start" });      // long results: show the answer, not the end
      prompt.focus();
    }
  }

  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    if (busy()) { state.ctrl.abort(); return; }
    const text = prompt.value.trim();
    if (!text) return;
    prompt.value = "";
    (expertBox.checked ? askExpert : ask)(text);
  });
  prompt.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); }
  });

  // ── rail, header, status ─────────────────────────────────────────────────
  $("#btn-new").addEventListener("click", () => {
    state.threads.push(newThread());
    state.active = state.threads.length - 1;
    app.classList.remove("rail-open");
    render();
    prompt.focus();
  });
  $("#btn-hide").addEventListener("click", () => app.classList.add("collapsed"));
  $("#btn-menu").addEventListener("click", () => {
    if (window.matchMedia("(max-width: 767px)").matches) app.classList.add("rail-open");
    else app.classList.remove("collapsed");
  });
  $("#scrim").addEventListener("click", () => app.classList.remove("rail-open"));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") app.classList.remove("rail-open"); });

  const sel = $("#model");
  sel.addEventListener("change", () => {
    try { localStorage.setItem("quark-model", sel.value); } catch (_) { /* storage blocked: fine */ }
    $("#context-line").textContent = "MultiMULES · ModalFit · " + sel.value;
  });

  async function refreshStatus() {
    try {
      const s = await (await fetch("/api/status")).json();
      state.status = s;
      if (!sel.options.length) {
        let saved = null;
        try { saved = localStorage.getItem("quark-model"); } catch (_) { /* ignore */ }
        s.models.forEach((m) => sel.append(el("option", { value: m }, m)));
        sel.value = s.models.includes(saved) ? saved : s.model;
      }
      $("#context-line").textContent = "MultiMULES · ModalFit · " + sel.value;
      $("#runtime").textContent = (s.ollama ? "Ollama · " : "Ollama offline · ") + s.runtime;
      for (const d of [$("#rail-dot"), $("#chip-dot")]) d.classList.toggle("off", !s.ollama);
      $("#cal-note").textContent = (s.calibrating ? "Calibration in progress. " : "") + (s.calibration || "");
    } catch (_) {
      $("#runtime").textContent = "Dashboard server offline";
      for (const d of [$("#rail-dot"), $("#chip-dot")]) d.classList.add("off");
    }
  }

  setBusy(false);
  render();
  refreshStatus();
  setInterval(refreshStatus, 15000);
  prompt.focus();
})();

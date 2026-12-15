// AI assistant drawer: POST /api/chat, read the NDJSON event stream.
// Independent of app.js; all text goes through textContent (no HTML injection).
(function () {
  const drawer = document.getElementById("chat-drawer");
  const toggle = document.getElementById("btn-open-chat");
  const log = document.getElementById("chat-log");
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const send = document.getElementById("chat-send");
  if (!drawer || !toggle) return;

  const history = [];

  function setOpen(open) {
    drawer.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open) input.focus();
  }
  toggle.addEventListener("click", () => setOpen(drawer.hidden));
  document.getElementById("chat-close").addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !drawer.hidden) setOpen(false);
  });

  function bubble(role, text) {
    const el = document.createElement("div");
    el.className = "chat-msg chat-" + role;
    el.textContent = text || "";
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    return el;
  }

  function toolNote(ev) {
    const d = document.createElement("details");
    d.className = "chat-tool";
    const s = document.createElement("summary");
    s.textContent = "⚙ " + ev.name;
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(ev.args || {}, null, 1);
    d.append(s, pre);
    log.appendChild(d);
    return d;
  }

  async function ask(text) {
    history.push({ role: "user", content: text });
    bubble("user", text);
    const out = bubble("assistant", "…");
    let answer = "", lastTool = null;
    send.disabled = true;
    try {
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: history }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.error || resp.statusText);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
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
          if (ev.type === "text") {
            answer += ev.delta;
            out.textContent = answer;
          } else if (ev.type === "tool_call") {
            lastTool = toolNote(ev);
            log.appendChild(out);           // keep the answer below the tool notes
          } else if (ev.type === "tool_result" && lastTool) {
            const pre = document.createElement("pre");
            pre.textContent = JSON.stringify(ev.result, null, 1).slice(0, 4000);
            lastTool.appendChild(pre);
            if (ev.result && ev.result.ok === false) lastTool.classList.add("chat-tool-failed");
          } else if (ev.type === "error") {
            answer += (answer ? "\n" : "") + ev.message;
            out.textContent = answer;
            out.classList.add("chat-error");
          }
          log.scrollTop = log.scrollHeight;
        }
      }
    } catch (e) {
      answer = "Assistant error: " + e.message;
      out.textContent = answer;
      out.classList.add("chat-error");
    } finally {
      send.disabled = false;
      if (!answer) out.textContent = "(no answer)";
      history.push({ role: "assistant", content: answer });
    }
  }

  // Expert mode: each question stands alone and never joins the operational chat history.
  // A ticked box never falls back to the operational chat, even if view.js did not load.
  // The box is missing when a site-specific index.html predates it: operational chat only.
  const expertBox = document.getElementById("expert-mode");
  const expertOn = () => Boolean(expertBox && expertBox.checked);

  async function askExpert(text) {
    bubble("user", text);
    const out = bubble("assistant", "…");
    send.disabled = true;
    try {
      if (!window.Expert) throw new Error("not available on this server.");
      const result = await window.Expert.ask(text, { onStage: (m) => { out.textContent = m; } });
      const view = window.Expert.render(result);
      out.replaceWith(view);
      view.scrollIntoView({ block: "start" });      // long results: show the answer, not the end
    } catch (e) {
      out.textContent = "Expert mode: " + e.message;
      out.classList.add("chat-error");
    } finally {
      send.disabled = false;
    }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || send.disabled) return;
    input.value = "";
    (expertOn() ? askExpert : ask)(text);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
  drawer.querySelectorAll("[data-prompt]").forEach((b) =>
    b.addEventListener("click", () => { if (!send.disabled) (expertOn() ? askExpert : ask)(b.dataset.prompt); }));
})();

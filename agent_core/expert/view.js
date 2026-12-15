// Expert mode client shared by the dashboard and ModalFit: streams /api/expert and
// renders the result. All text goes through textContent (documents and model are untrusted).
window.Expert = (() => {
  "use strict";
  const STATES = { answered: "Answered", abstained: "No supported answer", blocked: "Answer blocked" };
  const STATUS = { pass: "Pass", warn: "Warning", fail: "Fail", insufficient_evidence: "Insufficient evidence" };
  const ORIGIN = { literature: "Technique reference", implementation: "ModalFit implementation", checker: "Checker reference", check: "Built-in check" };

  function el(tag, cls, ...kids) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    n.append(...kids.flat().filter((k) => k != null && k !== ""));
    return n;
  }
  const section = (title, ...kids) => el("section", "", el("h4", "", title), ...kids);

  function source(c) {
    const about = [c.software_package && `${c.software_package} ${c.software_version || ""}`.trim(),
                   ...(c.instrument_model || []), `revision ${c.revision}`, c.locator, c.review_status, c.url].filter(Boolean).join(" · ");
    return el("details", "expert-source",
      el("summary", "", c.n ? `[${c.n}] ` : "", el("b", "", c.title), " ", el("span", "", about)),
      el("blockquote", "", c.text));
  }

  function finding(f) {
    const known = { verified_in_checkout: "Verified in this checkout", indexed_docs: "Indexed documentation", unknown: "Unknown" };
    return el("div", "expert-finding " + f.status,
      el("p", "", el("strong", "", STATUS[f.status] || f.status), " · ", f.check.replace(/_/g, " "), " · ", f.method),
      f.claim && el("p", "expert-claim", f.claim),
      (f.reasons || []).map((r) => el("p", "", r)),
      Object.entries(known).flatMap(([k, label]) => (f.values[k] || []).map((x) => el("p", "", el("b", "", label + ": "), x))),
      f.citations && f.citations.length ? el("p", "", "Sources: ", f.citations.map((n) => `[${n}]`).join(" ")) : null,
      f.sources.length ? el("p", "expert-small", "Source: " + f.sources.join("; ")) : null,
      f.review && el("p", "expert-small", f.review),
      el("p", "expert-small", "Does not establish: " + f.does_not_establish));
  }

  function render(r) {
    const c = r.checker;
    return el("div", "expert",
      el("p", "expert-state " + r.state, STATES[r.state] || r.state),
      r.notice && el("p", "expert-notice", r.notice),
      r.answer.length ? section("Answer", r.answer.map((s) => el("div", "expert-statement",
        el("p", "", s.text, " ", el("span", "expert-small", s.citations.map((n) => `[${n}]`).join("") + " " + ORIGIN[s.origin])),
        s.warning && el("p", "expert-warning", "Warning: " + s.warning)))) : null,
      r.withheld.length ? section("Withheld: not established", r.withheld.map((w) =>
        el("div", "expert-statement", el("p", "", w.text), el("p", "expert-warning", w.reason)))) : null,
      r.citations.length ? section("Sources", r.citations.map(source)) : null,
      r.background.length ? section("Related excerpts: background, not an answer", r.background.map(source)) : null,
      c.invoked ? section("Checker findings" + (c.status ? ": " + STATUS[c.status] : ""),
        c.findings.length ? c.findings.map(finding) : el("p", "", "No findings.")) : null,
      el("p", "expert-small", `Search: ${r.retrieval.mode}. Model: ${r.model}. `, r.retrieval.warnings.join(" ")));
  }

  // Resolves to the result; onStage(message) reports progress.
  async function ask(question, { model, signal, onStage } = {}) {
    const resp = await fetch("/api/expert", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode: "expert", question, model }), signal });
    if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).error || resp.statusText);
    const reader = resp.body.getReader(), dec = new TextDecoder();
    let buf = "", result = null;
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
        if (ev.type === "stage" && onStage) onStage(ev.message + "…");
        else if (ev.type === "expert") result = ev.result;
        else if (ev.type === "error") throw new Error(ev.message);
      }
    }
    if (!result) throw new Error("The answer was cut off.");
    return result;
  }
  return { ask, render };
})();

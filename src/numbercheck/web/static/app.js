// Keyboard, panel, filters, copying and dropping files. Nothing from a report is stored here.
"use strict";
(() => {
  const $ = (q, from = document) => from.querySelector(q);
  const $$ = (q, from = document) => [...from.querySelectorAll(q)];
  const narrow = matchMedia("(max-width: 61.99rem)");
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const review = () => $("#review");
  let chosen = "";
  let asking = null; // the request for a number that is still running
  let cameFrom = null; // where the focus goes back to when the panel closes

  let sayTimer = 0;
  function say(text) {
    clearTimeout(sayTimer);
    sayTimer = setTimeout(() => { $("#say").textContent = text; }, 60);
  }

  // The panel ------------------------------------------------------------------------------------

  function openSheet(open) {
    $("#panel")?.classList.toggle("open", open);
    document.body.classList.toggle("sheet", open);
  }

  function showDetail(on) {
    $("#detail").hidden = !on;
    $("#list").hidden = on;
  }

  function mark(id) {
    $$('.n[aria-current]').forEach((n) => n.removeAttribute("aria-current"));
    if (id) $("#m-" + id)?.setAttribute("aria-current", "true");
  }

  function reveal(id) {
    const n = $("#m-" + id);
    if (!n) return;
    const box = n.getBoundingClientRect();
    const bottom = document.body.classList.contains("sheet") && narrow.matches ? innerHeight * 0.26 : innerHeight - 60;
    if (box.top < 60 || box.bottom > bottom) {
      n.scrollIntoView({ block: document.body.classList.contains("sheet") && narrow.matches ? "start" : "center", behavior: calm.matches ? "instant" : "auto" });
    }
  }

  async function select(id, focus) {
    if (!id) return;
    chosen = id;
    mark(id);
    if (focus) openSheet(true);
    reveal(id);
    // keys can be faster than answers: a newer request always ends the one before it
    asking?.abort();
    const mine = asking = new AbortController();
    let text;
    try {
      const got = await fetch(`/checks/${review().dataset.check}/numbers/${id}`, { signal: mine.signal });
      if (!got.ok) { location.reload(); return; } // the session or the check is gone, and the page says so
      text = await got.text();
    } catch {
      if (!mine.signal.aborted) stopped();
      return;
    }
    if (mine.signal.aborted) return;
    htmx.swap("#detail", text, { swapStyle: "innerHTML", swapDelay: 0, settleDelay: 0 });
    showDetail(true);
    $("#panel").scrollTop = 0;
    if (focus) $("#detail-title").focus({ preventScroll: true });
  }

  function close() {
    asking?.abort();
    const back = cameFrom && cameFrom.isConnected ? cameFrom : $("#m-" + chosen);
    showDetail(false);
    openSheet(false);
    mark("");
    chosen = "";
    back?.focus({ preventScroll: false });
    cameFrom = null;
  }

  function wanted() {
    const show = review().dataset.show;
    const kinds = show === "todo" ? ".v-wrong, .v-check, .v-unchecked" : show === "all" ? ".n" : ".v-" + show;
    return $$(".paper .n").filter((n) => n.matches(kinds));
  }

  function step(by, focusPanel) {
    const all = wanted();
    if (!all.length) { say("There is no number of this kind."); return; }
    let at = all.findIndex((n) => n.dataset.n === chosen);
    if (at < 0) {
      // start from the place in the report that has the focus, or from the top
      const here = document.activeElement?.closest?.(".paper .n");
      const after = here ? all.findIndex((n) => here.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) : 0;
      at = by > 0 ? (after < 0 ? all.length : after) - 1 : (after < 0 ? all.length : after);
    }
    const next = at + by;
    if (next < 0 || next >= all.length) { say(by > 0 ? "This was the last one." : "This was the first one."); return; }
    const n = all[next];
    cameFrom = n;
    if (!focusPanel) n.focus({ preventScroll: true });
    select(n.dataset.n, focusPanel);
  }

  // Clicks ---------------------------------------------------------------------------------------

  document.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const d = b.dataset;
    if (d.n) { cameFrom = d.from ? $("#m-" + d.n) : b; select(d.n, true); }
    else if (d.step) step(Number(d.step), true);
    else if ("back" in d) { showDetail(false); mark(""); chosen = ""; cameFrom = null; openSheet(narrow.matches); $("#list-title").focus(); }
    else if ("list" in d) { cameFrom = b; showDetail(false); openSheet(true); $("#list-title").focus(); }
    else if (d.close === "panel") close();
    else if (d.close === "problem") $("#problem").replaceChildren();
    else if (d.clear) { $("#" + d.clear).replaceChildren(); $("#" + d.focus)?.focus(); }
    else if ("help" in d) $("#help").showModal();
    else if (d.filter) {
      review().dataset.show = d.filter;
      $$("[data-filter]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      if (!narrow.matches && !$("#detail").hidden) { showDetail(false); mark(""); chosen = ""; }
      say(`${wanted().length} numbers shown.`);
    } else if ("copy" in d) copy(b);
  });

  async function copy(b) {
    try {
      await navigator.clipboard.writeText(b.dataset.copy);
      const before = b.textContent;
      b.textContent = "Copied";
      say(`Copied ${b.dataset.copy}`);
      setTimeout(() => { if (b.isConnected) b.textContent = before; }, 1600);
    } catch {
      say("Copying was not allowed.");
      problem("It could not be copied.", "Your browser did not allow it. Select the figure and copy it yourself.");
    }
  }

  // Keys -----------------------------------------------------------------------------------------

  const KEYS = "numbercheck-single-keys";
  const keysOn = () => { try { return localStorage.getItem(KEYS) !== "off"; } catch { return true; } };
  const typing = (el) => el?.closest?.("input:not([type=checkbox]), textarea, select, [contenteditable]");

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || !review() || $("dialog[open]")) return;
    if (e.key === "Escape") {
      if (typing(e.target)) { e.target.blur(); return; }
      if (!$("#detail").hidden || $("#panel").classList.contains("open")) { e.preventDefault(); close(); }
      return;
    }
    if (typing(e.target) || !keysOn()) return;
    const key = e.key.toLowerCase();
    if (key === "j" || key === "k") { e.preventDefault(); step(key === "j" ? 1 : -1, narrow.matches && $("#panel").classList.contains("open")); }
    else if (e.key === "?") { e.preventDefault(); $("#help").showModal(); }
    else if (e.key === "Enter" && chosen && e.target === document.body) select(chosen, true);
  });

  document.addEventListener("change", (e) => {
    if (e.target.id !== "keys-on") return;
    try { localStorage.setItem(KEYS, e.target.checked ? "on" : "off"); } catch { /* the default stays */ }
  });

  // Dropping files -------------------------------------------------------------------------------

  function give(input, files) {
    const all = new DataTransfer();
    files.forEach((f) => all.items.add(f));
    input.files = all.files;
  }

  const form = $("#files");
  if (form) {
    const accepts = (id) => $("#" + id).accept.split(",");
    const fits = (f, id) => accepts(id).some((end) => f.name.toLowerCase().endsWith(end));
    ["dragenter", "dragover"].forEach((t) => document.addEventListener(t, (e) => { e.preventDefault(); form.classList.add("over"); }));
    document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) form.classList.remove("over"); });
    document.addEventListener("drop", (e) => {
      e.preventDefault();
      form.classList.remove("over");
      const files = [...e.dataTransfer.files];
      const reports = files.filter((f) => fits(f, "report"));
      const data = files.filter((f) => fits(f, "data"));
      const setup = files.filter((f) => fits(f, "setup"));
      const other = files.filter((f) => ![reports, data, setup].some((x) => x.includes(f)));
      if (reports.length) give($("#report"), reports.slice(0, 1));
      if (data.length) give($("#data"), [...$("#data").files, ...data]);
      if (setup.length) { give($("#setup"), setup.slice(0, 1)); $("#setup").closest("details").open = true; }
      if (other.length) problem("Some files can't be used.", other.map((f) => f.name).join(", ") + ". A report is .docx, .pdf, .md or .txt; data is .csv or .xlsx.");
      else if (reports.length > 1) problem("One report at a time.", `${reports[0].name} was taken.`);
      say(`${files.length - other.length} files added.`);
    });
  }

  // Messages and swaps ---------------------------------------------------------------------------

  function problem(title, text) {
    const box = document.createElement("div");
    box.className = "notice bad";
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = title;
    p.append(strong, " " + text);
    const b = document.createElement("button");
    b.type = "button"; b.className = "quiet"; b.dataset.close = "problem"; b.textContent = "Close";
    box.append(p, b);
    $("#problem").replaceChildren(box);
  }

  function stopped() {
    problem("NumberCheck doesn't answer.", "It may have been stopped in the terminal. Your files are safe. Start it again with “numbercheck serve”.");
  }

  document.addEventListener("htmx:sendError", (e) => {
    stopped();
    e.detail.elt?.removeAttribute?.("hx-trigger");
  });
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (e.detail.requestConfig.verb === "post") $("#problem").replaceChildren();
  });
  document.addEventListener("htmx:beforeSwap", (e) => {
    // a whole page as an answer, such as an ended session, takes the place of this one
    if (e.detail.isError && !e.detail.xhr.getResponseHeader("HX-Retarget")) { e.detail.shouldSwap = false; location.reload(); }
  });

  let open = [];
  let shown = "todo";
  document.addEventListener("htmx:beforeSwap", (e) => {
    if (e.detail.target?.id === "main") {
      open = $$("details[id][open]").map((d) => d.id);
      shown = review()?.dataset.show ?? "todo";
    }
  });
  document.addEventListener("htmx:afterSwap", (e) => {
    const progress = $("#progress");
    if (progress) { if (e.detail.target?.id === "progress") tell(progress.dataset.say); return; }
    if (!review()) return;
    open.forEach((id) => { const d = $("#" + id); if (d) d.open = true; });
    if (open.length || shown !== "todo") {
      review().dataset.show = shown;
      $$("[data-filter]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.filter === shown)));
    }
    open = [];
    if (chosen) mark(chosen);
    if (e.detail.target?.id === "main" || e.detail.requestConfig?.verb === "post") say($("#summary").textContent.trim());
  });

  let told = 0;
  function tell(text) { // at most every five seconds, or a screen reader never falls silent
    if (Date.now() - told > 5000) { told = Date.now(); say(text); }
  }

  const keys = $("#keys-on");
  if (keys) keys.checked = keysOn();
  if (location.hash === "#terms") { const t = $("#terms"); if (t) t.open = true; }
  addEventListener("hashchange", () => { const t = location.hash === "#terms" && $("#terms"); if (t) t.open = true; });
})();

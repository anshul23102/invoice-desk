"use strict";
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const money = (v, cur = "INR") => v == null || v === "" ? "–" : ({ USD: "$", EUR: "€", GBP: "£" }[cur] || "₹") + inr.format(Number(v));
const when = t => t ? new Date(t * 1000).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
const secs = ms => ms == null ? "" : (ms / 1000).toFixed(1) + " s";
const LABEL = { cleared: "Cleared", review: "Needs review", duplicate: "Duplicate", failed: "Couldn't read", rejected: "Rejected", running: "Running", queued: "Queued" };
const GLYPH = { cleared: "✓", review: "!", duplicate: "⧉", failed: "✕", rejected: "✕", running: "…", queued: "…" };
const REASON = {
  PO_BALANCE_EXCEEDED: "Over PO balance", ARITHMETIC_MISMATCH: "Amounts don't add up", TAX_TYPE_MISMATCH: "Wrong GST type", MISSING_REQUIRED_FIELD: "Missing field", BUYER_MISMATCH: "Wrong buyer",
  VENDOR_NOT_APPROVED: "Vendor not approved", VENDOR_BLOCKED: "Vendor blocked", AMBIGUOUS_VENDOR: "Ambiguous vendor", BANK_DETAILS_CHANGED: "Bank details changed",
  DUPLICATE_FILE_HASH: "Same file again", DUPLICATE_OF_EXISTING: "Already cleared", POSSIBLE_REVISION: "Possible revision", POSSIBLE_DUPLICATE_NUMBER: "Number looks like a cleared invoice", PO_REFERENCE_MISSING: "No PO number",
  PO_NOT_FOUND: "PO not found", PO_VENDOR_MISMATCH: "PO belongs to another vendor", PO_NOT_OPEN: "PO not open", CURRENCY_MISMATCH: "Currency mismatch",
  AMBIGUOUS_PO_LINE: "Ambiguous PO line", UNIT_PRICE_MISMATCH: "Unit rate differs from PO", NOT_AN_INVOICE_CREDIT_NOTE: "Credit note", NOT_AN_INVOICE_DELIVERY_NOTE: "Delivery note",
  NOT_AN_INVOICE_RECEIPT: "Receipt, not an invoice", NOT_AN_INVOICE_OTHER: "Not an invoice", MULTIPLE_DOCUMENTS: "Several documents", UNREADABLE_ENCRYPTED: "Locked PDF",
  UNREADABLE_CORRUPT: "Damaged file", UNSUPPORTED_FILE: "Unsupported file", UNREADABLE_NO_TEXT: "Nothing readable", PROCESSING_ERROR: "Processing error", READER_DISAGREEMENT: "Readers disagree",
};
const reason = c => REASON[c] || c;
// Notes worth a human's attention. Routine bookkeeping flags (e.g. both readers agreed) stay out of the way.
const NOTE = {
  OCR_AMOUNT_REPAIRED: "OCR slip repaired", INVOICE_NUMBER_OCR_REPAIRED: "Invoice number repaired from the page image", PO_REFERENCE_FROM_SECOND_READER: "PO reference taken from the second reader", EARLY_PAYMENT_DISCOUNT: "Early-payment discount available", INVOICE_BEFORE_PO: "Invoice dated before its PO", WITHIN_PO_TOLERANCE: "Slightly over the PO line, inside tolerance", GSTIN_INVALID: "A tax ID on the invoice is not valid", VENDOR_MASTER_GSTIN_INVALID: "Vendor master tax ID is not valid", NEAR_DUPLICATE_NUMBER: "Number is one typo from a cleared invoice", BANK_ACCOUNT_BELONGS_TO_OTHER_VENDOR: "Account belongs to another vendor", TEXT_LAYER_CONFLICT: "Text layer overruled by the page", LLM_PRIMARY: "Gemini read it", LLM_DISCARDED: "Gemini reading rejected",
  SUBTOTAL_DERIVED: "Subtotal derived", SUBTOTAL_DERIVED_FROM_INCLUSIVE_TOTAL: "Pre-tax derived from GST-inclusive total", CURRENCY_INFERRED: "Currency assumed",
  CURRENCY_INFERRED_FROM_TAX_ID: "Currency assumed", VENDOR_FUZZY_NAME: "Vendor name near-match", VENDOR_RESOLVED_BY_GSTIN: "Vendor matched by tax ID",
  PO_REFERENCE_NORMALISED: "PO reference reformatted", PO_LINE_MATCHED_BY_WORDING: "PO line matched by wording", BUYER_OTHER_STATE_REGISTRATION: "Other-state GST registration",
  READER_ALTERNATE_USED: "Second reader's value used", SECOND_READER_UNAVAILABLE: "Gemini unavailable", APPROVED_AFTER_REVIEW: "Approved after review",
  LEARNED_PO_MATCH: "Matched from a past reviewer decision", LEARNED_VENDOR_ALIAS: "Vendor recognised from a past reviewer decision", LEARNED_PO_LINE: "PO line matched from a past reviewer decision",
  LINE_ITEMS_REPAIRED_FROM_ROW_ORDER: "Line items re-paired", LINE_AMOUNT_INFERRED_FROM_SUBTOTAL: "One line amount inferred",
  OCR_ROW_ORDER_REPAIRED: "OCR row order repaired", GSTIN_OCR_TOLERANCE: "Tax ID OCR slip tolerated", INVOICE_DATE_OLD: "Old invoice date", INVOICE_DATE_IN_FUTURE: "Future invoice date",
  MULTIPLE_ATTACHMENTS: "Several attachments", PAGES_TRUNCATED: "Long document truncated",
};
const notes = flags => (flags || []).filter(f => NOTE[f]);

let timers = [], es = null;
function cleanup() { timers.forEach(clearInterval); timers = []; if (es) { es.close(); es = null; } }
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); setTimeout(() => t.classList.remove("show"), 2600); }
function announce(msg) { const r = $("#sr"); if (r) r.textContent = msg; }
async function api(path, opts = {}) {
  const tok = sessionStorage.getItem("adminToken");
  if (tok) opts = { ...opts, headers: { ...(opts.headers || {}), "X-Admin-Token": tok } };
  const r = await fetch("/api" + path, opts);
  if (r.status === 401 && /Admin token/i.test(await r.clone().text()) && !opts._retried) {
    const t = prompt("This action needs the admin token for this deployment:");
    if (t) { sessionStorage.setItem("adminToken", t); return api(path, { ...opts, _retried: true }); }
  }
  if (!r.ok) {
    let m = r.statusText;
    try { const d = (await r.json()).detail; m = typeof d === "string" ? d : Array.isArray(d) ? d.map(x => x.msg || JSON.stringify(x)).join("; ") : d ? JSON.stringify(d) : m; } catch (e) {}
    throw new Error(m);
  }
  return r.json();
}
const pill = (o, text) => `<span class="pill ${esc(o)}"><span aria-hidden="true">${GLYPH[o] || ""}</span> ${esc(text || LABEL[o] || o)}</span>`;
const skeleton = (n = 4) => `<div class="skel-list" aria-hidden="true">${Array.from({ length: n }, () => `<div class="skel"></div>`).join("")}</div>`;

async function refreshBadge() {
  try {
    const n = (await api("/runs")).filter(r => r.outcome === "review").length;
    const b = $("#qcount"); b.hidden = !n; b.textContent = n; b.setAttribute("aria-label", `${n} waiting for review`);
  } catch (e) {}
}

/* ------------------------------------------------------------------ status light */
const AI_STATE = { ready: "ok", busy: "warn", down: "bad", idle: "idle", off: "idle" };
async function refreshStatus(force) {
  try {
    const st = await api("/status");
    const ocrBad = st.ocr && !st.ocr.ok;
    const state = ocrBad ? "down" : st.ai.state;
    $("#sdot").className = "dot2 " + (AI_STATE[state] || "idle");
    $("#slabel").textContent = ocrBad ? "Scanner problem" : st.ai.label;
    window._status = st;
    const n = $("#notice"); if (st.notice) { n.hidden = false; n.textContent = st.notice; } else n.hidden = true;
    if (!$("#statuspop").hidden) paintStatusPop();
  } catch (e) { $("#slabel").textContent = "Offline"; $("#sdot").className = "dot2 bad"; }
}
function paintStatusPop(probing, probeRes) {
  const st = window._status; if (!st) return;
  const ai = probeRes || st.ai;
  $("#statuspop").innerHTML = `
    <div class="sp-row"><span class="dot2 ${AI_STATE[ai.state] || "idle"}" aria-hidden="true"></span><b>${esc(ai.label)}</b></div>
    <p>${esc(ai.detail || "")}</p>
    ${ai.probe_seconds != null ? `<p class="muted">Check took ${ai.probe_seconds} s.</p>` : ""}
    <div class="sp-row"><span class="dot2 ${st.ocr.ok ? "ok" : "bad"}" aria-hidden="true"></span><b>Scanner</b> <span class="muted">${esc(st.ocr.engine || "none")} ${st.ocr.ok ? "working" : "not working"}</span></div>
    <div class="sp-row"><span class="muted">Invoices running now: ${st.running}</span></div>
    ${st.ai.state === "off" ? "" : `<button class="btn small" id="probe" ${probing ? "disabled" : ""}>${probing ? "Checking…" : "Check AI now"}</button>`}
    <p class="muted" style="margin-top:10px">If the AI is busy or down, invoices are still read by the rule reader and held for review when unsure. Nothing is guessed.</p>`;
  const b = $("#probe"); if (b) b.onclick = async () => { paintStatusPop(true); try { const r = await api("/status/probe", { method: "POST" }); window._status.ai = r; paintStatusPop(false, r); refreshStatus(); } catch (e) { toast(e.message); paintStatusPop(false); } };
}
$("#status").onclick = e => { const pop = $("#statuspop"); const open = pop.hidden; pop.hidden = !open; $("#status").setAttribute("aria-expanded", open); if (open) paintStatusPop(); e.stopPropagation(); };
document.addEventListener("click", e => { const pop = $("#statuspop"); if (!pop.hidden && !e.target.closest(".statuswrap")) { pop.hidden = true; $("#status").setAttribute("aria-expanded", false); } });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#statuspop").hidden) { $("#statuspop").hidden = true; $("#status").setAttribute("aria-expanded", false); $("#status").focus(); } });
refreshStatus(); setInterval(refreshStatus, 20000);

/* ------------------------------------------------------------------ router */
const TITLES = { "": "Process an invoice", runs: "Runs", run: "Run", review: "Review queue", ledger: "PO ledger", rules: "Rules", integrate: "Integrate", about: "How it works" };
function route() {
  cleanup();
  const [name, arg] = location.hash.replace(/^#\/?/, "").split("/");
  document.querySelectorAll("#nav a").forEach(a => { const on = a.dataset.r === (name === "run" ? "runs" : name || ""); a.classList.toggle("on", on); on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"); });
  document.title = `${TITLES[name] ?? "Invoice Desk"} · Invoice Desk`;
  ({ "": pageProcess, runs: pageRuns, run: () => pageRun(arg), review: pageReview, ledger: pageLedger, rules: pageRules, integrate: pageIntegrate, about: pageAbout }[name] || pageProcess)();
  view.focus({ preventScroll: true });
  refreshBadge();
}
window.addEventListener("hashchange", route);

/* ------------------------------------------------------------------ process / upload / samples */
const catOf = sc => /^S01_format_|^U\d/.test(sc) ? "Files & formats" : /^H\d/.test(sc) ? "Clean invoices" : /^R\d/.test(sc) ? "Real-world variety" : "Edge cases";
const VARIANT = { digital: "Digital PDF", scan: "Scan", degraded: "Blurry scan", photo: "Phone photo", hybrid_stale: "Bad text layer" };
const ext = f => (f.split(".").pop() || "").toUpperCase();
function titleOf(sc) {
  if (/^S01_format_/.test(sc)) return sc.replace("S01_format_", "").replace(/_/g, " ").replace(/^./, c => c.toUpperCase()) + " upload";
  return sc.replace(/^[A-Z]+\d+[a-z]?_/, "").replace(/_/g, " ").replace(/^./, c => c.toUpperCase()).replace(/\b(igst|cgst|sgst|gst|po)\b/gi, m => m.toUpperCase());
}

async function pageProcess() {
  view.innerHTML = `
    <h1>Process an invoice</h1>
    <p class="sub">Upload an invoice in almost any format. Every stage runs for real and is shown as it happens. Fixed rules make the decision, never the AI reader.</p>
    <p class="proof" id="proof" hidden></p>
    <div class="grid2">
      <div>
        <section class="card" aria-labelledby="up-h">
          <h2 id="up-h" class="sr-only">Upload</h2>
          <button id="drop" class="drop" type="button"><b>Drop files here, or choose files</b><span>PDF · photos (JPG, PNG, HEIC) · Word · Excel · CSV · e-mail (.eml) · text · ZIP. Up to 15 MB each.</span></button>
          <input id="file" type="file" multiple hidden aria-label="Choose invoice files">
          <div id="pick" hidden></div>
          <div id="uerr" class="err" role="alert"></div>
        </section>
        <section class="card" aria-labelledby="rec-h"><div class="spread"><h2 id="rec-h" style="margin:0">Recent runs</h2><a href="#/runs">All runs</a></div><div id="recent" style="margin-top:8px">${skeleton(3)}</div></section>
      </div>
      <section class="card" aria-labelledby="smp-h">
        <h2 id="smp-h" style="margin:0 0 4px">No invoice at hand? Try it in three steps</h2>
        <p class="muted" style="margin:0 0 12px">Synthetic invoices. Run them in this order: the second depends on what the first leaves on the purchase order.</p>
        <ol class="starters" id="starters">
          <li><div><b>A clean invoice</b><span>Matches PO-104 and clears by itself. ₹60,000 is reserved on the PO.</span></div><button class="btn small primary" data-f="S01_clean_clearance__digital.pdf">Run it</button></li>
          <li><div><b>Then a photographed invoice that goes over budget</b><span>Only ₹40,000 is left on PO-104, so it is held, with the exact overage.</span></div><button class="btn small primary" data-f="S02_over_balance_scan__scan.pdf">Run it</button></li>
          <li><div><b>An invoice with new bank details</b><span>A classic fraud pattern. It is held until someone phones the vendor on a number you already have.</span></div><button class="btn small primary" data-f="S16_bank_details_changed__digital.pdf">Run it</button></li>
        </ol>
        <details class="more"><summary>More examples (<span id="mcount">…</span>)</summary>
          <div class="row" style="margin-top:10px"><div class="chips" id="scat" role="group" aria-label="Sample category"></div></div>
          <input id="sq" type="search" placeholder="Search samples" aria-label="Search samples" style="margin:10px 0">
          <div id="samples" class="samples" aria-live="polite">${skeleton(5)}</div>
        </details>
      </section>
    </div>`;
  api("/benchmark").then(b => {
    if (!b || !b.files) return;
    const hold = b.unnecessary_holds ? `${b.unnecessary_holds} cleared invoice${b.unnecessary_holds === 1 ? "" : "s"} sent to a person unnecessarily (it errs toward review)` : "no unnecessary holds";
    $("#proof").innerHTML = `Tested on ${b.files} invoices covering ${b.situations} situations: <b>${b.wrong_clearances === 0 ? "none wrongly cleared" : b.wrong_clearances + " wrongly cleared"}</b>, ${b.decisions_correct} of ${b.files} decided exactly right, ${hold}. <a href="#/about">How it was tested</a>`;
    $("#proof").hidden = false;
  }).catch(() => {});
  const drop = $("#drop"), file = $("#file");
  $("#starters").onclick = async e => {
    const b = e.target.closest("button[data-f]"); if (!b) return;
    b.disabled = true;
    try { const r = await api("/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: b.dataset.f }) }); location.hash = "#/run/" + r.id; }
    catch (err) { toast(err.message); b.disabled = false; }
  };
  const send = async (list, combine) => {
    $("#uerr").textContent = "";
    if (!list.length) return;
    const fd = new FormData(); list.forEach(f => fd.append("files", f)); fd.append("combine", combine ? "true" : "false");
    drop.disabled = true;
    try { const r = await api("/runs", { method: "POST", body: fd }); location.hash = r.ids.length > 1 ? "#/runs" : "#/run/" + r.id; }
    catch (e) { $("#uerr").textContent = e.message; drop.disabled = false; }
  };
  const choose = list => {
    list = [...list]; if (!list.length) return;
    if (list.length === 1) return send(list, false);
    const box = $("#pick"); box.hidden = false;
    const allImg = list.every(f => f.type.startsWith("image/"));
    box.innerHTML = `<div class="next"><b>${list.length} files selected</b>${list.map(f => esc(f.name)).join("<br>")}
      <label class="cb"><input type="checkbox" id="comb" ${allImg ? "checked" : ""}> These are pages of one invoice: combine them in this order</label>
      <div class="row"><button class="btn primary" id="go">Process ${list.length} files</button><button class="btn" id="cancel">Cancel</button></div></div>`;
    $("#go").onclick = () => { box.hidden = true; send(list, $("#comb").checked); };
    $("#cancel").onclick = () => { box.hidden = true; file.value = ""; };
  };
  drop.onclick = () => file.click();
  file.onchange = () => choose(file.files);
  ["dragover", "dragenter"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => choose(e.dataTransfer.files));
  const [runs, samples] = await Promise.all([api("/runs"), api("/samples")]);
  $("#recent").innerHTML = runs.length ? runTable(runs.slice(0, 5), true) : emptyState("No runs yet", "Drop an invoice above, or try a sample on the right.");
  bindRows();
  paintSamples(samples);
}

function emptyState(title, body) { return `<div class="empty"><b>${esc(title)}</b><div>${esc(body)}</div></div>`; }

function paintSamples(samples) {
  const el = $("#samples");
  if (!samples.length) { el.innerHTML = emptyState("No sample set bundled", "Upload your own invoice instead."); return; }
  const m = new Map();
  for (const s of samples) {
    if (!m.has(s.scenario)) m.set(s.scenario, { scenario: s.scenario, description: s.description, expected: s.expected, cat: catOf(s.scenario), variants: [] });
    m.get(s.scenario).variants.push({ file: s.file, label: s.variant === "format" ? ext(s.file) : VARIANT[s.variant] || s.variant });
  }
  const all = [...m.values()];
  $("#mcount").textContent = all.length;
  let cat = "All", q = "";
  const cats = ["All", "Clean invoices", "Edge cases", "Real-world variety", "Files & formats"];
  const draw = () => {
    $("#scat").innerHTML = cats.map(c => `<button class="chip ${cat === c ? "on" : ""}" data-c="${esc(c)}" aria-pressed="${cat === c}">${esc(c)} <span class="muted-on">${c === "All" ? all.length : all.filter(x => x.cat === c).length}</span></button>`).join("");
    document.querySelectorAll("#scat .chip").forEach(b => b.onclick = () => { cat = b.dataset.c; draw(); });
    const list = all.filter(x => (cat === "All" || x.cat === cat) && (!q || (x.scenario + " " + x.description).toLowerCase().includes(q)));
    el.innerHTML = list.length ? list.map(x => `
      <article class="sample" aria-label="${esc(titleOf(x.scenario))}">
        <div class="spread"><h3>${esc(titleOf(x.scenario))}</h3>${pill(x.expected === "one_of_group_cleared" ? "info" : x.expected, x.expected === "one_of_group_cleared" ? "one clears" : "expect " + (LABEL[x.expected] || x.expected))}</div>
        <p>${esc(x.description)}</p>
        <div class="row">${x.variants.map(v => `<button class="btn small" data-f="${esc(v.file)}" aria-label="Run ${esc(titleOf(x.scenario))} as ${esc(v.label)}">${esc(v.label)}</button>`).join("")}</div>
      </article>`).join("") : emptyState("No samples match", "Clear the search or pick another category.");
  };
  $("#sq").oninput = e => { q = e.target.value.toLowerCase(); draw(); };
  el.onclick = async e => {
    const b = e.target.closest("button[data-f]"); if (!b) return;
    b.disabled = true;
    try { const r = await api("/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: b.dataset.f }) }); location.hash = "#/run/" + r.id; }
    catch (err) { toast(err.message); b.disabled = false; }
  };
  draw();
}

function whyHtml(r) {
  if (r.outcome === "cleared") { const n = notes(r.flags); return n.length ? `<span class="muted" title="${esc(n.map(f => NOTE[f]).join("; "))}">${n.length} note${n.length > 1 ? "s" : ""}</span>` : `<span class="muted">–</span>`; }
  const rs = r.reasons.slice(0, 2).map(c => `<span class="tag reason">${esc(reason(c))}</span>`).join("");
  return rs + (r.reasons.length > 2 ? `<span class="muted"> +${r.reasons.length - 2}</span>` : "");
}
function runTable(runs, compact) {
  return `<div class="tablewrap"><table><thead><tr><th scope="col">When</th><th scope="col">File</th>${compact ? "" : `<th scope="col">Vendor</th><th scope="col">Invoice</th><th scope="col" class="num">Pre-tax</th>`}<th scope="col">Outcome</th>${compact ? "" : `<th scope="col">Why</th><th scope="col" class="num">Time</th>`}</tr></thead><tbody>` +
    runs.map(r => `<tr class="link" data-id="${esc(r.id)}"><td class="muted nowrap">${when(r.created_at)}</td><td class="mono"><a class="rowlink" href="#/run/${esc(r.id)}">${esc(r.filename)}</a></td>` +
      (compact ? "" : `<td>${esc(r.vendor || "–")}</td><td class="mono">${esc(r.invoice_number || "–")}</td><td class="num">${money(r.pretax, r.currency)}</td>`) +
      `<td>${pill(r.outcome || r.status)}${r.resolved ? ` <span class="tag flag">${esc(r.resolved)}</span>` : ""}</td>` +
      (compact ? "" : `<td>${whyHtml(r)}</td><td class="num muted">${secs(r.duration_ms)}</td>`) + `</tr>`).join("") + `</tbody></table></div>`;
}
function bindRows() { document.querySelectorAll("tr.link").forEach(tr => tr.onclick = e => { if (!e.target.closest("a")) location.hash = "#/run/" + tr.dataset.id; }); }

/* ------------------------------------------------------------------ run view: the verdict first, the working second */
const PHASES = [
  { k: "receive", t: "Receive, convert and triage the file", match: s => ["intake", "ingest", "triage", "duplicate-hash"].includes(s) },
  { k: "read", t: "Read every page (text layer and pixels)", match: s => ["route", "ocr"].includes(s) },
  { k: "extract", t: "Extract the fields, with evidence", match: s => s === "extract" },
  { k: "verify", t: "Cross-check the reading", match: s => s === "verify" },
  { k: "checks", t: "Business checks (fixed rules)", match: s => s.startsWith("check:") },
  { k: "commit", t: "Commit to the PO ledger", match: s => s === "commit" },
  { k: "decide", t: "Decision", match: s => s === "decide" || s === "error" },
];
const worst = a => a.some(e => e.status === "fail") ? "fail" : a.some(e => e.status === "warn") ? "warn" : a.length ? "ok" : "";
const ICON = { ok: "✓", warn: "!", fail: "✕", skip: "–" };
const fixTitle = t => t.replace(/^Po /, "PO ").replace(/^Unit price$/, "Unit price vs PO");

async function pageRun(id) {
  view.innerHTML = skeleton(5);
  let run;
  try { run = await api("/runs/" + id); } catch (e) { view.innerHTML = emptyState("Run not found", "It may have been reset. Go back to Runs."); return; }
  const events = [...run.events];
  paintRun(run, events);
  if (run.status === "completed" || run.status === "failed") return;
  let last = events.length ? events[events.length - 1].id : 0;
  const finish = async () => { run = await api("/runs/" + id); events.length = 0; run.events.forEach(e => events.push(e)); paintRun(run, events); announce(`Finished: ${LABEL[run.outcome] || run.outcome}`); refreshBadge(); };
  es = new EventSource(`/api/runs/${id}/stream`);
  es.onmessage = m => { const e = JSON.parse(m.data); if (e.id > last) { last = e.id; events.push(e); paintRun(run, events); } };
  es.addEventListener("done", () => { es.close(); es = null; finish(); });
  timers.push(setInterval(async () => { try { const r = await api("/runs/" + id); if (r.status === "completed" || r.status === "failed") { cleanup(); run = r; events.length = 0; r.events.forEach(e => events.push(e)); paintRun(run, events); } } catch (e) {} }, 3000));
}

function detailHtml(e) {
  const d = e.detail || {};
  if (d.detail) return `<div class="d">${esc(d.detail)}</div>`;
  if (d.changes) return `<div class="d">${d.changes.map(esc).join("<br>")}</div>`;
  if (d.text_layer) return `<div class="d">Text layer says ${Object.entries(d.text_layer).map(([k, v]) => `${esc(k)} ${esc(v)}`).join(", ")}. The page shows ${Object.entries(d.pixels).map(([k, v]) => `${esc(k)} ${esc(v)}`).join(", ")}.</div>`;
  if (d.reason || d.message) return `<div class="d">${esc(d.reason || d.message)}</div>`;
  if (d.next_action) return `<div class="d">${esc(d.next_action)}</div>`;
  const keys = Object.keys(d).filter(k => !["evidence", "trace", "allocations"].includes(k) && d[k] != null);
  if (!keys.length) return "";
  if (["intake", "triage", "route", "ocr", "ingest"].includes(e.stage)) return `<div class="d">${keys.map(k => `${esc(k.replace(/_/g, " "))} ${esc(typeof d[k] === "object" ? JSON.stringify(d[k]) : d[k])}`).join(" · ")}</div>`;
  return `<dl class="kv">${keys.map(k => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd>${esc(typeof d[k] === "object" ? JSON.stringify(d[k]) : d[k])}</dd>`).join("")}</dl>`;
}

function timelineHtml(run, events, running) {
  const groups = PHASES.map(p => events.filter(e => p.match(e.stage)));
  const lastPhase = groups.reduce((a, g, i) => g.length ? i : a, -1);
  const t0 = events.length ? events[0].ts : run.created_at;
  const phases = PHASES.map((p, i) => {
    const evs = groups[i], st = worst(evs);
    const active = running && (i === lastPhase || (i === lastPhase + 1 && !evs.length));
    const cls = evs.length ? st : active ? "active" : "pending";
    const counts = ["ok", "warn", "fail"].map(k => [k, evs.filter(e => e.status === k).length]).filter(c => c[1]);
    const sum = !evs.length ? (active ? "Working…" : "Waiting") : p.k === "checks" ? counts.map(([k, n]) => `${n} ${k === "ok" ? "passed" : k === "warn" ? "noted" : "failed"}`).join(" · ") : fixTitle(evs[evs.length - 1].title);
    const open = running ? i === lastPhase : (st === "warn" || st === "fail");
    return `<details class="step ${cls}" ${open ? "open" : ""}><summary><span class="sdot" aria-hidden="true">${active && !evs.length ? "" : ICON[st] || ""}</span><span class="st">${esc(p.t)}</span><span class="ss">${esc(sum)}</span></summary>` +
      evs.map(e => `<div class="ev"><div class="i ${e.status}" aria-hidden="true">${ICON[e.status] || ""}</div><div class="b"><div class="t">${esc(fixTitle(e.title))}</div>${detailHtml(e)}</div><div class="ts">+${(e.ts - t0).toFixed(1)}s</div></div>`).join("") + `</details>`;
  }).join("");
  const stage = Math.max(lastPhase + 1, 1);
  return `<section class="card" aria-labelledby="tl-h"><div class="spread"><h2 id="tl-h" style="margin:0">${running ? `Working: step ${Math.min(stage, PHASES.length)} of ${PHASES.length}` : "How this was decided"}</h2>${running ? `<div class="bar indet" role="progressbar" aria-label="Processing"><i></i></div>` : `<span class="muted mono">${events.length} steps${run.duration_ms ? " · " + secs(run.duration_ms) : ""}</span>`}</div><div class="steps">${phases}</div></section>`;
}

function paintRun(run, events) {
  const running = run.status === "queued" || run.status === "running";
  const d = run.decision, ex = run.extraction || {};
  const decisionParts = d && !running ? decisionCard(run, ex) : ["", ""];
  view.innerHTML = `
    <div class="spread" style="margin-bottom:16px">
      <div><div class="row"><h1 style="margin:0" class="mono-title">${esc(run.filename)}</h1>${pill(running ? "running" : run.outcome || run.status, running ? "Running…" : "")}</div>
      <div class="muted mono" style="margin-top:2px">run ${esc(run.id)} · ${when(run.created_at)}${run.duration_ms ? " · " + secs(run.duration_ms) : ""}${run.versions ? " · " + esc(run.versions.reader || "") : ""}</div></div>
      <div class="row"><a class="btn" href="/api/runs/${esc(run.id)}/memo" target="_blank" rel="noopener">Decision memo</a><a class="btn" href="/api/runs/${esc(run.id)}/export" download>Case file (JSON)</a><a class="btn" href="#/">Process another</a>${run.status === "failed" ? `<button class="btn primary" id="retry">Retry</button>` : ""}</div>
    </div>
    <div class="grid-run">
      <div>
        ${d && !running ? decisionParts[0] : ""}
        ${d && !running && run.outcome === "review" ? reviewCard(run) : ""}
        ${d && !running ? decisionParts[1] : ""}
        ${timelineHtml(run, events, running)}
        ${run.reviews && run.reviews.length ? auditCard(run.reviews) : ""}
      </div>
      <aside class="preview" aria-label="Source document"><div class="card" style="padding:10px"><div class="spread" style="margin:2px 6px 8px"><h2 style="margin:0">Source document</h2><span><a href="/api/runs/${esc(run.id)}/original" target="_blank" rel="noopener">Original</a> · <a href="/api/runs/${esc(run.id)}/pdf" target="_blank" rel="noopener">PDF</a></span></div><iframe title="Invoice document" src="/api/runs/${esc(run.id)}/pdf"></iframe></div></aside>
    </div>`;
  const rb = $("#retry"); if (rb) rb.onclick = async () => { await api(`/runs/${run.id}/retry`, { method: "POST" }); location.reload(); };
  bindReview(run);
}

function decisionCard(run, ex) {
  const d = run.decision, cur = ex.currency || "INR", o = run.outcome;
  const num = [];
  if (ex.subtotal || d.pretax) num.push([ex.tax_inclusive_rate && !ex.subtotal ? "Pre-tax (derived from inclusive total)" : "Pre-tax amount tracked against the PO", d.pretax || ex.subtotal, true]);
  (ex.adjustments || []).filter(a => a.kind !== "deduction").forEach(a => num.push([a.label || a.kind, a.amount]));
  if (ex.tax) num.push(["Tax", ex.tax]);
  if (ex.gross) num.push(["Invoice total", ex.gross]);
  if (ex.prepaid) num.push(["Less advance already paid", "-" + ex.prepaid]);
  if (ex.amount_due) num.push(["Balance due to vendor", ex.amount_due]);
  const al = d.allocations || [], evid = ex.evidence || {};
  const fields = [["Vendor", ex.vendor_name, "vendor_name"], ["Tax ID", ex.vendor_gstin], ["Invoice number", ex.invoice_number, "number"], ["Invoice date", ex.invoice_date, "date"], ["PO reference", ex.po_reference, "po"], ["Currency", ex.currency], ["Bank account", ex.bank_account && "…" + String(ex.bank_account).slice(-4)], ["Billed to", ex.buyer_name]];
  const facts = [["Vendor", ex.vendor_name], ["Invoice", ex.invoice_number], ["Date", ex.invoice_date], ["PO", d.po_number || ex.po_reference], ["Total", ex.gross ? money(ex.gross, cur) : null]].filter(f => f[1]);
  const nt = notes(d.flags);
  const head = `<section class="card decision ${esc(o)}" aria-labelledby="dec-h">
    <div class="verdict"><span class="vg" aria-hidden="true">${GLYPH[o] || ""}</span><div><h2 id="dec-h" class="big">${esc(LABEL[o] || o)}</h2>
      <div class="row">${(d.reason_codes || []).map(c => `<span class="tag reason">${esc(reason(c))}</span>`).join("")}</div></div></div>
    <p class="why">${esc(d.explanation || "")}</p>
    <div class="next"><b>Next action</b>${esc(d.next_action || "")}</div>
  </section>`;
  const rest = `<section class="card evidence" aria-label="Evidence behind the decision">
    ${facts.length ? `<dl class="facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : ""}
    ${nt.length ? `<div class="notes"><b>Worth knowing:</b> ${nt.map(f => `<span class="tag flag">${esc(NOTE[f])}</span>`).join("")}</div>` : ""}
    ${al.length ? `<h3>PO ${esc(d.po_number || "")}: effect on the balance</h3><table class="numbers"><tbody>${al.map(a => `<tr><th scope="row">Line ${a.line_no}: authorised pre-tax</th><td>${money(a.authorized, cur)}</td></tr><tr><th scope="row">Already cleared</th><td>${money(a.already_cleared, cur)}</td></tr><tr><th scope="row">Remaining before this invoice</th><td>${money(a.remaining, cur)}</td></tr><tr class="hl"><th scope="row">This invoice, pre-tax</th><td>${money(a.pretax, cur)}</td></tr>`).join("")}</tbody></table>` : ""}
    ${num.length ? `<details ${o === "cleared" ? "" : "open"}><summary>Amounts read from the page</summary><table class="numbers"><tbody>${num.map(([l, v, hl]) => `<tr class="${hl ? "hl" : ""}"><th scope="row">${esc(l)}</th><td>${String(v).startsWith("-") ? "-" + money(String(v).slice(1), cur) : money(v, cur)}</td></tr>`).join("")}</tbody></table></details>` : ""}
    <details><summary>Fields and where each was read from</summary><table class="numbers"><tbody>${fields.filter(f => f[1]).map(f => `<tr><th scope="row">${esc(f[0])}</th><td style="font-weight:500">${esc(f[1])}${f[2] && evid[f[2]] ? `<div class="muted mono" style="font-weight:400">p${evid[f[2]].page}: ${esc(evid[f[2]].quote)}</div>` : ""}</td></tr>`).join("")}</tbody></table></details>
    ${d.draft ? `<details open><summary>Draft message to ${esc(d.draft.audience)}</summary><div class="draft">${esc(d.draft.text)}</div><div class="row" style="margin-top:8px"><button class="btn small" id="copydraft">Copy message</button><a class="btn small" href="mailto:?subject=${encodeURIComponent(`Invoice ${ex.invoice_number || ""} from ${ex.vendor_name || "vendor"}`.replace("  ", " "))}&body=${encodeURIComponent(d.draft.text)}">Open in email</a></div></details>` : ""}
  </section>`;
  return [head, rest];
}

let vendorCache = null;
function reviewCard(run) {
  const d = run.decision, codes = d.reason_codes || [];
  const resolvable = new Set(["AMBIGUOUS_VENDOR", "PO_REFERENCE_MISSING", "AMBIGUOUS_PO_LINE", "PO_BALANCE_EXCEEDED", "BANK_DETAILS_CHANGED", "POSSIBLE_DUPLICATE_NUMBER"]);
  const blocked = codes.filter(c => !resolvable.has(c));
  const poOpts = (d.candidates || []).filter(c => c.po_number).map(c => `<option value="${esc(c.po_number)}|${c.line_no}">${esc(c.po_number)} line ${c.line_no}: ${esc(c.description)} (remaining ${money(c.remaining)})</option>`).join("");
  return `<section class="card" aria-labelledby="rv-h"><h2 id="rv-h">Your decision</h2>
    ${blocked.length ? `<p class="muted">${esc(blocked.map(reason).join(", "))} can't be overridden because the invoice itself needs correcting. Send the draft message below, or reject this one.</p>` : `
      ${codes.includes("AMBIGUOUS_VENDOR") ? `<label class="f" for="rv-vendor">Which vendor is this?</label><select id="rv-vendor"><option value="">Choose a vendor</option></select>` : ""}
      ${poOpts && (codes.includes("PO_REFERENCE_MISSING") || codes.includes("AMBIGUOUS_PO_LINE")) ? `<label class="f" for="rv-po">Which PO line applies?</label><select id="rv-po"><option value="">Choose a PO line</option>${poOpts}</select>` : ""}
      ${codes.includes("PO_BALANCE_EXCEEDED") ? `<label class="cb"><input type="checkbox" id="rv-over"> The PO owner has authorised the extra amount</label>` : ""}
      ${codes.includes("POSSIBLE_DUPLICATE_NUMBER") ? `<label class="cb"><input type="checkbox" id="rv-dup"> I checked: this is a different invoice, not a resend</label>` : ""}
      ${codes.includes("BANK_DETAILS_CHANGED") ? `<label class="cb"><input type="checkbox" id="rv-bank"> I confirmed the new bank account by phone, on a number we already hold</label>` : ""}`}
    <label class="f" for="rv-reason">Reason (kept in the audit trail)</label><textarea id="rv-reason" placeholder="What did you check, and with whom?"></textarea>
    <div class="row decide" style="margin-top:12px">${blocked.length ? "" : `<button class="btn primary" id="rv-approve">Approve and reserve</button>`}<button class="btn danger" id="rv-reject">Reject invoice</button></div>
    <div id="rv-err" class="err" role="alert" style="margin-top:8px"></div></section>`;
}
function auditCard(rs) {
  return `<section class="card" aria-labelledby="au-h"><h2 id="au-h">Audit trail</h2>${rs.map(r => `<div class="ev"><div class="i ${r.action === "approve" ? "ok" : "fail"}" aria-hidden="true">${r.action === "approve" ? "✓" : "✕"}</div><div class="b"><div class="t">${esc(r.actor)} ${r.action === "approve" ? "approved" : "rejected"}</div><div class="d">${esc(r.reason)}</div></div><div class="ts">${when(r.ts)}</div></div>`).join("")}</section>`;
}
async function bindReview(run) {
  const cp = $("#copydraft"); if (cp) cp.onclick = () => { navigator.clipboard.writeText(run.decision.draft.text); toast("Message copied"); };
  const sel = $("#rv-vendor");
  if (sel) { vendorCache = vendorCache || await api("/vendors"); sel.innerHTML = `<option value="">Choose a vendor</option>` + vendorCache.map(v => `<option value="${esc(v.vendor_id)}">${esc(v.name)}${v.status !== "approved" ? " (" + esc(v.status) + ")" : ""}</option>`).join(""); }
  const send = async action => {
    const body = { action, reason: $("#rv-reason").value, vendor_id: sel && sel.value || null, authorize_overage: !!($("#rv-over") && $("#rv-over").checked), bank_verified: !!($("#rv-bank") && $("#rv-bank").checked), not_duplicate: !!($("#rv-dup") && $("#rv-dup").checked) };
    const po = $("#rv-po"); if (po && po.value) { const [n, l] = po.value.split("|"); body.po_number = n; body.line_no = Number(l); }
    try { const res = await api(`/runs/${run.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); toast(action === "approve" ? (res.learned && res.learned.length ? "Approved. Learned: " + res.learned[0] : "Approved and reserved") : "Invoice rejected"); const r = await api("/runs/" + run.id); paintRun(r, r.events); refreshBadge(); announce(action === "approve" ? "Approved" : "Rejected");
      const waiting = (await api("/runs")).filter(x => x.outcome === "review");
      if (waiting.length) view.querySelector(".spread .row:last-child").insertAdjacentHTML("afterbegin", `<a class="btn primary" href="#/run/${esc(waiting[0].id)}">Next to review (${waiting.length})</a>`); }
    catch (e) { $("#rv-err").textContent = e.message; }
  };
  const a = $("#rv-approve"), r = $("#rv-reject");
  if (a) a.onclick = () => send("approve");
  if (r) r.onclick = () => send("reject");
}

/* ------------------------------------------------------------------ runs dashboard */
const OUTCOME_ORDER = ["cleared", "review", "duplicate", "failed", "rejected"];
function outcomeChart(by, total) {
  if (!total) return emptyState("Nothing to chart yet", "Process a few invoices and the mix appears here.");
  const segs = OUTCOME_ORDER.filter(k => by[k]);
  return `<div class="stack" role="img" aria-label="Outcomes: ${segs.map(k => `${by[k]} ${LABEL[k]}`).join(", ")}">${segs.map(k => `<i class="seg ${k}" style="flex:${by[k]}" title="${LABEL[k]}: ${by[k]}"></i>`).join("")}</div>
    <ul class="legend">${segs.map(k => `<li><span class="sw ${k}" aria-hidden="true">${GLYPH[k]}</span><span>${LABEL[k]}</span><b>${by[k]}</b><span class="muted">${Math.round(by[k] / total * 100)}%</span></li>`).join("")}</ul>`;
}
function reasonChart(rs) {
  if (!rs.length) return emptyState("No holds yet", "Reasons invoices were held will rank here.");
  const max = Math.max(...rs.map(r => r[1]));
  return `<ul class="hbars">${rs.slice(0, 6).map(([c, n]) => `<li><span class="hl">${esc(reason(c))}</span><span class="hb"><i style="width:${n / max * 100}%"></i></span><b>${n}</b></li>`).join("")}</ul>`;
}

async function pageRuns() {
  let filter = "all", q = "", limit = 15;
  view.innerHTML = `<div class="spread" style="align-items:flex-start"><div><h1>Runs</h1><p class="sub">Every invoice, its decision and the reasons. Open one to see the evidence behind it.</p></div><a class="btn" href="/api/export/runs.csv" download>Export CSV</a></div><div id="kpis" class="kpis">${skeleton(1)}</div><div id="impact"></div><div class="grid2" id="charts"></div>
    <section class="card" aria-labelledby="all-h"><div class="spread" style="margin-bottom:10px"><h2 id="all-h" class="sr-only">All runs</h2><div class="chips" id="chips" role="group" aria-label="Filter by outcome"></div><input id="q" type="search" placeholder="Search file, vendor, invoice no." aria-label="Search runs" style="max-width:280px"></div><div id="tbl">${skeleton(4)}</div></section>`;
  let runs = [];
  const paint = () => {
    const list = runs.filter(r => (filter === "all" || r.outcome === filter) && (!q || [r.filename, r.vendor, r.invoice_number].join(" ").toLowerCase().includes(q)));
    $("#tbl").innerHTML = list.length ? runTable(list.slice(0, limit)) + (list.length > limit ? `<div class="row" style="justify-content:center;margin-top:12px"><button class="btn" id="moreruns">Show ${Math.min(25, list.length - limit)} more <span class="muted">(${list.length - limit} left)</span></button></div>` : "") : emptyState(runs.length ? "No runs match" : "No runs yet", runs.length ? "Try another filter or search." : "Upload an invoice or try a sample from the Process page.");
    bindRows();
    const mr = $("#moreruns"); if (mr) mr.onclick = () => { limit += 25; paint(); };
    const c = { all: runs.length }; runs.forEach(r => c[r.outcome || r.status] = (c[r.outcome || r.status] || 0) + 1);
    $("#chips").innerHTML = ["all", ...OUTCOME_ORDER].filter(k => c[k] || k === "all").map(k => `<button class="chip ${filter === k ? "on" : ""}" data-k="${k}" aria-pressed="${filter === k}">${k === "all" ? "All" : LABEL[k]} ${c[k] || 0}</button>`).join("");
    document.querySelectorAll(".chip").forEach(b => b.onclick = () => { filter = b.dataset.k; limit = 15; paint(); });
  };
  const load = async () => {
    const [rs, st, im] = await Promise.all([api("/runs"), api("/stats"), api("/impact")]);
    runs = rs;
    $("#impact").innerHTML = impactCard(im) + (st.demo_history ? `<p class="muted" style="margin:-4px 0 14px">${st.demo_history} of these runs are recorded examples from the test set, added when this free server woke up with an empty disk. Your own runs appear above them.</p>` : "");
    $("#kpis").innerHTML = [
      [Math.round(st.touchless_rate * 100) + "%", "Cleared with no human touch"], [secs(st.avg_ms) || "–", "Average processing time"],
      [money(st.held_value), "Waiting on review"], [money(st.reserved_pretax), "Pre-tax reserved on POs"],
    ].map(([v, l]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
    $("#charts").innerHTML = `<section class="card" aria-labelledby="oc-h"><h2 id="oc-h">Outcomes</h2>${outcomeChart(st.by_outcome, st.total)}</section><section class="card" aria-labelledby="rc-h" style="margin-top:0"><h2 id="rc-h">Why invoices were held</h2>${reasonChart(st.top_reasons)}</section>`;
    paint();
  };
  $("#q").oninput = e => { q = e.target.value.toLowerCase(); paint(); };
  await load();
  timers.push(setInterval(load, 4000));
}

function impactCard(im) {
  if (!im.invoices) return `<section class="card impact"><h2>What this has done</h2>${emptyState("No invoices processed yet", "Process a few and the business impact appears here: hours saved, cost avoided, payments stopped.")}</section>`;
  const a = im.assumptions, cur = v => money(v);
  const cell = (big, label, sub) => `<div class="icell"><div class="iv">${big}</div><div class="il">${label}</div><div class="is">${sub}</div></div>`;
  return `<section class="card impact" aria-labelledby="imp-h"><div class="spread"><h2 id="imp-h" style="margin:0">What this has done</h2><span class="muted">across ${im.invoices} invoice${im.invoices > 1 ? "s" : ""}</span></div>
    <div class="igrid">
      ${cell(im.hours_avoided + " h", "Manual handling avoided", `${im.touchless} cleared with no person (${Math.round(im.touchless_rate * 100)}%), at about ${a.manual_minutes} min each by hand`)}
      ${cell(cur(im.cost_avoided), "Handling cost avoided (estimate)", `at ${cur(a.manual_cost)} per invoice processed manually`)}
      ${cell(cur(im.held_back_value), "Risky payments stopped", `${im.held_back_count} invoice${im.held_back_count === 1 ? "" : "s"} held: over budget, duplicate, changed bank details, wrong vendor, wrong amounts`)}
      ${cell(cur(im.duplicates_value), "Duplicate payments prevented", `${im.duplicates_count} duplicate${im.duplicates_count === 1 ? "" : "s"} caught`)}
    </div>
    <p class="muted foot">Average ${im.avg_seconds} s per invoice here. ${im.needing_a_person} needed a person (about ${im.review_hours} h of review at ${a.review_minutes} min each). The manual-effort numbers are assumptions you can change in <a href="#/rules">Rules</a>; the cost figure is the commonly quoted manual AP cost of about $9.40 per invoice.</p></section>`;
}

/* ------------------------------------------------------------------ how it works / assumptions */
const EDGE = [
  ["Over-budget scan", "A photographed invoice prints two totals. The PO is tested on the pre-tax figure, against what earlier invoices already used.", "S02_over_balance_scan__scan.pdf", "Run S01 first"],
  ["Re-scanned duplicate", "The same invoice scanned again has a different file but the same vendor, number and amount.", "S03_rescan_duplicate__scan.pdf", ""],
  ["Revised invoice, same number", "Same invoice number as one already paid, but the amount changed: a revision or a second charge?", "S04_revised_same_number__digital.pdf", ""],
  ["Missing PO number", "No PO printed. The app suggests the best candidates and a person confirms. Next time it remembers.", "S05_missing_po_reference__digital.pdf", ""],
  ["It learns", "After you resolve 'Missing PO number' and approve it, run this similar invoice: it clears by itself, and the Rules page shows what was learned.", "S05b_missing_po_again__digital.pdf", "Do the one above first"],
  ["Wrong unit rate", "The total fits the PO, but the price per shipment is 50% above the agreed rate.", "S07_unit_rate_mismatch__digital.pdf", ""],
  ["Totals don't add up", "The printed total differs from the lines plus tax.", "S08_arithmetic_mismatch__digital.pdf", ""],
  ["Changed bank details", "A classic payment-fraud pattern. Held until someone phones the vendor. Never learned automatically.", "S16_bank_details_changed__digital.pdf", ""],
  ["Lying text layer", "A scan hides different amounts in its invisible text. The picture wins, but only if the numbers add up.", "S10_stale_text_layer__hybrid_stale.pdf", ""],
  ["Foreign currency", "A US dollar invoice against a rupee PO. Not converted silently.", "S14_foreign_currency__digital.pdf", ""],
  ["Discount, freight, round-off", "Real-world totals with a discount, packing charge and a round-off row.", "R01_discount_freight_roundoff__digital.pdf", ""],
  ["Tax deducted at source", "The vendor is paid less than the invoice total after a TDS deduction.", "R09_tds_deduction__digital.pdf", ""],
  ["Credit note", "Not an invoice, so it is not cleared as one.", "S12_credit_note__digital.pdf", ""],
  ["Phone photo, sideways", "A photo taken the wrong way up is turned upright before reading.", "S01_format_sideways.jpg", ""],
];
async function pageAbout() {
  view.innerHTML = `<h1>How it works</h1><p class="sub">The brief: take an invoice in and produce a clear, reasoned decision, with everything in between visible. This page is the process map, what we assumed, and the situations we built for.</p>
  <section class="card" aria-labelledby="pm-h"><h2 id="pm-h">The process, step by step</h2>
    <ol class="flow">
      <li><span class="fn">1</span><b>Receive</b><span>Any file: PDF, photo, Word, Excel, e-mail, ZIP. Kept exactly as sent.</span><i class="ai no">no AI</i></li>
      <li><span class="fn">2</span><b>Convert</b><span>Everything becomes pages. Sideways photos are turned upright.</span><i class="ai no">no AI</i></li>
      <li><span class="fn">3</span><b>Read</b><span>Two independent readers: text-reading software with a scanner, and Google's Gemini looking at the picture.</span><i class="ai yes">AI reads</i></li>
      <li><span class="fn">4</span><b>Cross-check</b><span>Do the readers agree? Do the numbers add up? Scanner slips are repaired only if the sums then work.</span><i class="ai no">no AI</i></li>
      <li><span class="fn">5</span><b>Apply the rules</b><span>Real invoice? Right buyer, approved vendor, same bank, not a duplicate, matching PO, right price, enough budget?</span><i class="ai no">no AI</i></li>
      <li><span class="fn">6</span><b>Decide and reserve</b><span>Cleared, needs review, duplicate or unreadable. Cleared amounts are reserved on the PO once.</span><i class="ai no">no AI</i></li>
      <li><span class="fn">7</span><b>Explain and learn</b><span>A plain-English reason and next action. A reviewer's answer is remembered for next time.</span><i class="ai no">no AI</i></li>
    </ol></section>
  <div class="grid2">
    <section class="card"><h2>What the AI does, and does not do</h2>
      <h3>Does</h3><ul class="plain"><li>Reads what is printed on the page, including unfamiliar layouts, photos and scans.</li><li>Fills in fields the other reader missed, when the page text confirms them.</li></ul>
      <h3>Does not</h3><ul class="plain"><li>Make the decision. Fixed rules do, so the same facts always get the same decision.</li><li>See purchase orders, balances or vendor bank details.</li><li>Approve, reject or pay anything.</li><li>Get trusted blindly: every amount it reports must also appear in the page text, and the totals must add up.</li></ul></section>
    <section class="card"><h2>Where it can be wrong, and what happens</h2><ul class="plain"><li><b>Blurry or handwritten pages.</b> The numbers can't be confirmed, so the invoice is held for a person.</li><li><b>The AI is down or busy.</b> The rule reader carries on alone (see the status light, top right).</li><li><b>Two readers disagree.</b> Held for review, never guessed.</li><li><b>A rule is too strict for a real vendor.</b> Tolerances are editable in Rules.</li><li><b>A new kind of document.</b> Anything that isn't clearly a vendor invoice is held with a reason.</li></ul></section>
  </div>
  <section class="card" aria-labelledby="as-h"><h2 id="as-h">What we assumed</h2><p class="muted">Where the brief left something open, this is the call we made. Change a tolerance and the behaviour changes.</p>
    <ol class="assume">
      <li>All data is synthetic: vendors, purchase orders, bank details and starting balances. In production these would come from the ERP.</li>
      <li>We are one buyer, Hexa Retail Pvt Ltd. An invoice billed to another state registration of the same company (same PAN) is accepted.</li>
      <li>A purchase order tracks the <b>pre-tax</b> value. Freight and packing use up PO budget, a discount gives budget back, and tax and round-off never count.</li>
      <li>A small PO overrun, up to 1% of the line and never more than ₹5,000, clears with a note; anything bigger is held. Arithmetic rounding up to ₹1 and unit-rate differences up to 0.5% are tolerated. All editable in Rules.</li>
      <li>The tool proposes and reserves. It never releases a payment: people approve every exception.</li>
      <li>Money uses exact decimals. Other currencies are never converted silently; they are held for finance.</li>
      <li>A vendor is identified by tax ID first, then by name. Blocked vendors are never cleared, and ambiguous names are held.</li>
      <li>Bank details must match the vendor master. Any difference is held until someone confirms by phone. This is never learned automatically.</li>
      <li>Same vendor, invoice number and amount is a duplicate. Same number with a different amount is a possible revision.</li>
      <li>A PO line is matched by exact wording, or by wording when one line is a clear winner. Otherwise a person chooses.</li>
      <li>Two readers must agree on the important fields. If a scan's hidden text and its picture disagree, the picture wins, but only when the numbers add up.</li>
      <li>Dates are read day-first, the Indian convention.</li>
      <li>Receipts, credit notes and delivery notes are not cleared as invoices.</li>
      <li>The hours and cost on the impact card are assumptions, not measurements.</li>
      <li>Reviewer answers that are safe to repeat (which vendor, which PO, which line) are learned. Money and fraud decisions (bank changes, overspend) never are.</li>
    </ol></section>
  <section class="card" aria-labelledby="ed-h"><h2 id="ed-h">Situations we built for</h2><p class="muted">Each one runs the real process on a prepared invoice. Order matters only for the first.</p>
    <div class="edges">${EDGE.map(e => `<article class="edge"><h3>${esc(e[0])}</h3><p>${esc(e[1])}</p><div class="row"><button class="btn small" data-run="${esc(e[2])}">Run it</button>${e[3] ? `<span class="muted">${esc(e[3])}</span>` : ""}</div></article>`).join("")}</div></section>
  <div class="grid2">
    <section class="card"><h2>Data and privacy</h2><ul class="plain"><li>Files are processed by Google's Gemini and kept on this server for a few days, then deleted.</li><li>Check your Gemini plan's data-use terms before sending real vendor invoices; free plans may allow Google to use submitted content.</li><li>Bank details are masked on screen to the last four digits.</li><li>Destructive actions (reset, policy changes) can be locked behind an admin token.</li></ul></section>
    <section class="card"><h2>Connecting it to other systems</h2><p class="muted">A REST API, a webhook, exports and an agent tool server let another system or an AI agent submit invoices and read decisions, without being able to approve or pay.</p><a class="btn small" href="#/integrate">See the integration options</a></section>
  </div>`;
  view.onclick = async e => {
    const b = e.target.closest("button[data-run]"); if (!b) return;
    b.disabled = true;
    try { const r = await api("/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: b.dataset.run }) }); location.hash = "#/run/" + r.id; }
    catch (err) { toast(err.message); b.disabled = false; }
  };
}

/* ------------------------------------------------------------------ review queue */
async function pageReview() {
  view.innerHTML = `<h1>Review queue</h1><p class="sub">Invoices the rules wouldn't clear on their own, each with one specific question.</p><div id="rq">${skeleton(3)}</div>`;
  const rs = (await api("/runs")).filter(r => r.outcome === "review");
  $("#rq").innerHTML = rs.length ? rs.map(r => `<a class="card qcard" href="#/run/${esc(r.id)}"><div class="spread"><div><b>${esc(r.vendor || r.filename)}</b> <span class="mono muted">${esc(r.invoice_number || "")}</span><div class="row" style="margin-top:6px">${r.reasons.map(c => `<span class="tag reason">${esc(reason(c))}</span>`).join("")}</div></div><div style="text-align:right"><div style="font-weight:650">${money(r.gross, r.currency)}</div><div class="muted">${when(r.created_at)}</div></div></div></a>`).join("")
    : `<div class="card">${emptyState("Nothing waiting for review", "Invoices that need a person show up here. Process a few to see.")}</div>`;
}

/* ------------------------------------------------------------------ ledger */
async function pageLedger() {
  view.innerHTML = `<h1>PO ledger</h1><p class="sub">What each purchase order can still pay for. Only a committed clearance changes it.</p>
    <section class="card"><div class="row" style="margin-bottom:10px"><input id="lq" type="search" placeholder="Filter by PO, vendor or description" aria-label="Filter ledger" style="max-width:320px"><label class="cb" style="margin:0"><input type="checkbox" id="lact"> Only POs with spend</label></div><div id="lg">${skeleton(5)}</div></section>`;
  let rows = [];
  const draw = () => {
    const q = $("#lq").value.toLowerCase(), act = $("#lact").checked;
    const list = rows.filter(l => (!q || [l.po_number, l.vendor_id, l.description].join(" ").toLowerCase().includes(q)) && (!act || Number(l.cleared) > 0));
    $("#lg").innerHTML = list.length ? `<div class="tablewrap"><table><thead><tr><th scope="col">PO</th><th scope="col">Line</th><th scope="col" class="num">Authorised (pre-tax)</th><th scope="col" class="num">Cleared</th><th scope="col" class="num">Remaining</th><th scope="col"><span class="sr-only">Used</span></th></tr></thead><tbody>` + list.map(l => {
      const a = Number(l.authorized), c = Number(l.cleared), pct = a ? Math.min(100, c / a * 100) : 0;
      return `<tr><td class="mono nowrap"><b>${esc(l.po_number)}</b> <span class="muted">${esc(l.vendor_id)}</span></td><td>${l.line_no}. ${esc(l.description)}</td><td class="num">${money(l.authorized, l.currency)}</td><td class="num">${money(l.cleared, l.currency)}</td><td class="num"><b>${money(l.remaining, l.currency)}</b></td><td><div class="bar ${pct >= 100 ? "out" : pct > 75 ? "low" : ""}" role="img" aria-label="${Math.round(pct)}% used"><i style="width:${pct}%"></i></div></td></tr>`;
    }).join("") + `</tbody></table></div>` : emptyState("No purchase orders match", "Clear the filter to see them all.");
  };
  const load = async () => { rows = await api("/balances"); draw(); };
  $("#lq").oninput = draw; $("#lact").onchange = draw;
  await load(); timers.push(setInterval(load, 4000));
}

/* ------------------------------------------------------------------ integrate */
async function pageIntegrate() {
  const info = await api("/integration");
  const base = location.origin;
  const key = info.api_key_required ? ` -H "X-API-Key: $INVOICE_DESK_API_KEY"` : "";
  const curl = `curl -X POST ${base}/api/v1/invoices${key} \\\n  -F "file=@invoice.pdf"`;
  const mcp = JSON.stringify({ mcpServers: { "invoice-desk": { command: "/Users/aj.ts1758/zamp-ps1/.venv313/bin/python", args: ["/Users/aj.ts1758/zamp-ps1/mcp_server.py"], env: { INVOICE_DESK_URL: base } } } }, null, 2);
  const runs = await api("/runs");
  let sample = "Process one invoice to see a real response here.";
  const done = runs.find(r => r.status === "completed");
  if (done) { try { sample = JSON.stringify(await api("/v1/invoices/" + done.id), null, 2); } catch (e) {} }
  view.innerHTML = `<h1>Integrate</h1><p class="sub">Connect this decision engine to an existing agent or system. It accepts any invoice file and returns a structured decision; it never approves or pays anything on its own.</p>
    <div class="grid2">
      <section class="card"><h2>REST API</h2><p class="muted">Submit one file. The response arrives when the decision is ready (or add <span class="mono">-F wait=false</span> and poll).</p>
        <div class="codebox" id="c1">${esc(curl)}</div><div class="row" style="margin-top:10px"><button class="btn small" data-copy="c1">Copy</button><a class="btn small" href="/docs" target="_blank" rel="noopener">OpenAPI docs</a></div>
        <p class="muted" style="margin-top:14px">Also: <span class="mono">GET /api/v1/invoices/{id}</span> · <span class="mono">GET /api/v1/review-queue</span> · API key ${info.api_key_required ? "<b>required</b> (X-API-Key)" : "not required (set <span class='mono'>PS1_API_KEY</span> to require one)"}.</p></section>
      <section class="card"><h2>Agent tool (MCP)</h2><p class="muted">Gives an MCP-capable agent four tools: <span class="mono">process_invoice</span>, <span class="mono">get_invoice_decision</span>, <span class="mono">list_review_queue</span>, <span class="mono">po_balances</span>. Approval stays with people in this app.</p>
        <div class="codebox" id="c2">${esc(mcp)}</div><div class="row" style="margin-top:10px"><button class="btn small" data-copy="c2">Copy config</button></div></section>
      <section class="card"><h2>Webhook</h2><p class="muted">Get the decision pushed to your system the moment a run finishes. Set these before starting the server:</p>
        <div class="codebox" id="c3">PS1_WEBHOOK_URL=https://your-system.example/hooks/invoices\nPS1_WEBHOOK_SECRET=a-long-random-string</div>
        <p class="muted" style="margin-top:12px">Status: ${info.webhook_configured ? "<b>configured</b>" + (info.webhook_signed ? ", signed with HMAC-SHA256 in <span class='mono'>X-InvoiceDesk-Signature</span>" : ", unsigned") : "not configured"}.</p></section>
      <section class="card"><h2>Exports and audit</h2><p class="muted">Every decision keeps a full case file: what was read and where, every check, the reviewer trail, the file's hash.</p>
        <div class="row"><a class="btn small" href="/api/export/runs.csv" download>All runs (CSV)</a><a class="btn small" href="#/runs">Open a run for its case file</a></div>
        <h3>Safeguards for connected agents</h3><ul class="muted" style="margin:0;padding-left:18px"><li>They can submit and read. They cannot approve, reject or pay.</li><li>The AI reader never sees PO balances or the ledger.</li><li>Money amounts are exact decimals; each reservation is written once.</li></ul></section>
    </div>
    <section class="card"><h2>Response shape</h2><div class="codebox" id="c4" style="max-height:420px">${esc(sample)}</div><div class="row" style="margin-top:10px"><button class="btn small" data-copy="c4">Copy</button></div></section>`;
  view.onclick = e => { const b = e.target.closest("[data-copy]"); if (b) { navigator.clipboard.writeText($("#" + b.dataset.copy).textContent); toast("Copied"); } };
}

/* ------------------------------------------------------------------ rules */
async function pageRules() {
  const [p, asm, learned] = await Promise.all([api("/policy"), api("/assumptions"), api("/learned")]);
  view.innerHTML = `<h1>Rules</h1><p class="sub">The policy the decision layer applies. Changes take effect on the next run and are not retroactive.</p>
  <div class="grid2"><section class="card" aria-labelledby="tol-h"><h2 id="tol-h">Tolerances</h2>
    <label class="f" for="p1">Arithmetic rounding allowed (INR)</label><input id="p1" inputmode="decimal" value="${esc(p.arithmetic_tolerance)}">
    <label class="f" for="p2">Overspend always allowed on a PO line (INR)</label><input id="p2" inputmode="decimal" value="${esc(p.overspend_tolerance)}">
    <label class="f" for="p5">…and up to this % of the PO line</label><input id="p5" inputmode="decimal" value="${esc(p.overspend_tolerance_pct)}">
    <label class="f" for="p6">…but never more than (INR)</label><input id="p6" inputmode="decimal" value="${esc(p.overspend_tolerance_cap)}">
    <label class="f" for="p3">Unit-rate difference allowed vs PO (INR)</label><input id="p3" inputmode="decimal" value="${esc(p.price_tolerance)}">
    <label class="f" for="p4">…or this % of the PO rate, whichever is larger</label><input id="p4" inputmode="decimal" value="${esc(p.price_tolerance_pct)}">
    <div class="row" style="margin-top:14px"><button class="btn primary" id="save">Save tolerances</button><span id="perr" class="err" role="alert"></span></div>
    <p class="muted"><b>Why these defaults.</b> Rounding of ₹1 absorbs the paise vendors drop when they print totals. A PO line may be overrun by 1%, but never by more than ₹5,000: the usual AP practice is a small percentage band so that a rounding-sized difference does not stop a good invoice, and the rupee cap keeps that band from becoming real money on a big PO. Anything beyond it is a decision for the PO owner, so it is asked about, never absorbed. The overrun is added up across invoices, so small overages cannot be stacked. The rate check allows 0.5% because unit rates are often rounded on the page; a real price change is far larger. There is no industry standard, so each is a setting you can change.</p>
    <p class="muted">Buyer: ${esc(p.buyer_name)} · ${esc(p.buyer_gstin)}</p></section>
  <section class="card" aria-labelledby="as2-h"><h2 id="as2-h">Business assumptions (for the impact card)</h2>
    <label class="f" for="a1">Minutes to process one invoice by hand</label><input id="a1" inputmode="decimal" value="${esc(asm.manual_minutes)}">
    <label class="f" for="a2">Cost of processing one invoice by hand (INR)</label><input id="a2" inputmode="decimal" value="${esc(asm.manual_cost)}">
    <label class="f" for="a3">Minutes a person spends on one held invoice</label><input id="a3" inputmode="decimal" value="${esc(asm.review_minutes)}">
    <div class="row" style="margin-top:14px"><button class="btn primary" id="saveA">Save assumptions</button><span id="aerr" class="err" role="alert"></span></div>
    <p class="muted">The default cost is the often-quoted $9.40 per manually processed invoice, converted at about ₹83 per dollar. Hours and cost are estimates, not measurements.</p></section>
  <section class="card" aria-labelledby="ln-h" style="grid-column:1 / -1"><h2 id="ln-h">What it has learned from reviewers</h2>
    <p class="muted">When a reviewer answers a question the rules could not (which vendor, which PO, which line), the answer is remembered and the same situation clears on its own next time. Bank-detail and overspend approvals are never learned. Forget a rule and the question comes back to a person.</p>
    ${learned.filter(l => l.active).length ? `<div class="tablewrap"><table><thead><tr><th scope="col">Learned</th><th scope="col">From run</th><th scope="col" class="num">Confirmed</th><th scope="col" class="num">Reviews saved</th><th scope="col"><span class="sr-only">Forget</span></th></tr></thead><tbody>${learned.filter(l => l.active).map(l => `<tr><td>${esc(l.label)}</td><td class="mono"><a href="#/run/${esc(l.source_run)}">${esc(l.source_run)}</a></td><td class="num">${l.confirmations}×</td><td class="num">${l.uses}</td><td><button class="btn small" data-forget="${l.id}">Forget</button></td></tr>`).join("")}</tbody></table></div>` : emptyState("Nothing learned yet", "Resolve a held invoice (for example pick a PO for one with no PO number) and it appears here.")}</section>
  <section class="card" aria-labelledby="how-h"><h2 id="how-h">How a decision is made</h2><ol class="order"><li>Document type: credit notes, delivery notes, receipts and multi-invoice files are not cleared as invoices.</li><li>Required fields and arithmetic (exact decimals): subtotal, discounts, charges, round-off and tax add up to the total; line items add up. The GST type must fit the supply: CGST and SGST in equal halves inside a state, IGST across states.</li><li>Buyer is our legal entity (any state registration).</li><li>Vendor: matched by tax ID, then name. Blocked or ambiguous vendors stop here.</li><li>Bank account equals the vendor master.</li><li>Duplicate or revision of an already-cleared invoice, checked before any balance.</li><li>PO exists, is open, belongs to the vendor, same currency; the PO line is matched.</li><li>Unit rate equals the PO rate (within tolerance).</li><li>Pre-tax amount fits the remaining balance of that PO line. A small overrun (1%, at most ₹5,000, in total) clears with a note; more is held.</li><li>Commit: every check re-runs inside a write lock, then the amount is reserved once.</li></ol>
  <p class="muted">The AI reader never sees the PO balance and cannot approve anything.</p>
  <h3 style="margin-top:20px">Demo data</h3><p class="muted">Restore the starting ledger and clear every run.</p><button class="btn danger" id="reset">Reset demo data</button></section></div>`;
  $("#save").onclick = async () => { try { await api("/policy", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ arithmetic_tolerance: $("#p1").value, overspend_tolerance: $("#p2").value, price_tolerance: $("#p3").value, price_tolerance_pct: $("#p4").value, overspend_tolerance_pct: $("#p5").value, overspend_tolerance_cap: $("#p6").value }) }); $("#perr").textContent = ""; toast("Tolerances saved"); } catch (e) { $("#perr").textContent = e.message; } };
  $("#saveA").onclick = async () => { try { await api("/assumptions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ manual_minutes: $("#a1").value, manual_cost: $("#a2").value, review_minutes: $("#a3").value }) }); $("#aerr").textContent = ""; toast("Assumptions saved"); } catch (e) { $("#aerr").textContent = e.message; } };
  view.onclick = async e => { const b = e.target.closest("[data-forget]"); if (!b) return; if (confirm("Forget this? The same situation will go back to a person.")) { await api("/learned/" + b.dataset.forget, { method: "DELETE" }); pageRules(); } };
  $("#reset").onclick = async () => { if (confirm("Delete all runs and restore the starting PO balances? This can't be undone.")) { await api("/reset", { method: "POST" }); toast("Demo data reset"); refreshBadge(); } };
}

route();

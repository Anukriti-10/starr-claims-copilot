// Officer workbench: a small hash-routed app over the JSON API. No build step.
const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
const inr = (n) => n == null ? "–" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const DOC = { bill: "Final bill", discharge: "Discharge summary", prescription: "Prescription", id: "Member ID card", lab: "Lab report", other: "Other", unknown: "Unclassified" };
const FIELD = { patient_name: "Patient", admission_date: "Admitted", discharge_date: "Discharged", diagnosis: "Diagnosis", procedure: "Procedure", age: "Age", policy_number: "Policy no.", plan: "Plan (ID card)", sum_insured: "Sum insured (ID card)", dob: "Date of birth", hospital: "Hospital", bill_no: "Bill no.", bill_date: "Bill date", room: "Room" };
const TYPE = { inpatient: "Inpatient", daycare: "Day-care" };
let me = null;

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}, ...opts });
  if (r.status === 401) { me = null; location.hash = "#/login"; throw new Error("Sign in to continue."); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) throw new Error(data?.detail?.[0]?.msg || data?.detail || `Request failed (${r.status})`);
  return data;
}

function chip(d) { return d ? `<span class="chip d-${d}">${d}</span>` : `<span class="muted">–</span>`; }
function nav(name) { document.querySelectorAll("[data-nav]").forEach(a => a.classList.toggle("on", a.dataset.nav === name)); }

async function route() {
  const [, page, id] = location.hash.split("/");
  if (!me && page !== "login") {
    try { me = await api("/api/auth/me"); } catch { return renderLogin(); }
  }
  $("#bar").hidden = !me;
  if (me) $("#who").textContent = `${me.name}`;
  if (page === "login" || !me) return renderLogin();
  if (page === "claim" && id) return renderClaim(decodeURIComponent(id));
  if (page === "metrics") return renderMetrics();
  if (page === "upload") return renderUpload();
  return renderQueue();
}

function renderLogin() {
  $("#bar").hidden = true;
  app.innerHTML = `<form class="login panel" id="f">
    <h1>Sign in</h1><p class="sub">Starr Health claims officers only.</p>
    <label for="u">Username</label><input id="u" autocomplete="username" required>
    <label for="p">Password</label><input id="p" type="password" autocomplete="current-password" required>
    <p style="margin-top:18px"><button class="btn">Sign in</button></p><p class="err" id="e"></p>
    <p class="hint">Demo logins are listed in the project README.</p></form>`;
  $("#f").onsubmit = async (e) => {
    e.preventDefault();
    try { me = await api("/api/auth/login", { method: "POST", body: JSON.stringify({ username: $("#u").value, password: $("#p").value }) }); location.hash = "#/queue"; route(); }
    catch (err) { $("#e").textContent = err.message; }
  };
}

let queueTimer;
async function renderQueue() {
  nav("queue");
  app.innerHTML = `<h1>Claims queue</h1><p class="sub">Queried claims come first, then claims with deductions. Open a claim to check the numbers against the documents.</p>
  <div class="filters"><input id="q" placeholder="Search claim, policy or patient" aria-label="Search">
  <select id="fd" aria-label="Decision"><option value="">All decisions</option><option>query</option><option>reject</option><option>partial</option><option>approve</option></select>
  <select id="fr" aria-label="Review"><option value="pending">Waiting for review</option><option value="">All claims</option><option value="approved">Approved by officer</option><option value="overridden">Overridden</option></select></div>
  <div class="tablewrap"><table><thead><tr><th>Claim</th><th>Patient</th><th>Type</th><th>Plan</th><th>Copilot decision</th><th class="money">Payable</th><th class="money">Billed</th><th>Signals</th><th>Status</th></tr></thead><tbody id="rows"><tr><td colspan="9" class="muted">Loading claims…</td></tr></tbody></table></div>`;
  const load = async () => {
    const p = new URLSearchParams({ q: $("#q").value, decision: $("#fd").value, review: $("#fr").value });
    [...p.keys()].forEach(k => !p.get(k) && p.delete(k));
    const { claims } = await api("/api/claims?" + p);
    $("#rows").innerHTML = claims.length ? claims.map(c => `<tr data-id="${esc(c.claim_id)}" tabindex="0">
      <td><b>${esc(c.claim_id)}</b><div class="hint">${esc(c.policy_number || "")}</div></td>
      <td>${esc(c.patient_name || "–")}<div class="hint">${esc(c.diagnosis || "")}</div></td>
      <td>${c.status === "ready" ? `<span class="type t-${esc(c.claim_type)}">${esc(TYPE[c.claim_type] || c.claim_type)}</span>${c.network === false ? '<div class="hint">non-network</div>' : ""}` : '<span class="muted">–</span>'}</td>
      <td>${esc(c.plan || "–")}</td><td>${chip(c.decision)}${c.final_decision && c.final_decision !== c.decision ? `<div class="hint">officer: ${esc(c.final_decision)}</div>` : ""}</td>
      <td class="money num">${inr(c.payable_amount)}</td><td class="money num">${inr(c.total_billed)}</td>
      <td>${(c.fraud_flags || []).map(f => `<span class="flag">${esc(f.replaceAll("_", " "))}</span>`).join("") || '<span class="muted">none</span>'}</td>
      <td>${c.status === "ready" ? (c.review_status === "pending" ? "Ready for review" : "Reviewed") : esc(c.stage)}${c.status !== "ready" ? `<div class="bar-progress"><i style="width:${c.progress}%"></i></div>` : ""}</td></tr>`).join("")
      : `<tr><td colspan="9">No claims match. <a href="#/upload">Add a claim</a> or clear the filters.</td></tr>`;
    document.querySelectorAll("#rows tr[data-id]").forEach(tr => { tr.onclick = tr.onkeydown = (e) => { if (e.type === "click" || e.key === "Enter") location.hash = "#/claim/" + encodeURIComponent(tr.dataset.id); }; });
  };
  ["#q", "#fd", "#fr"].forEach(s => $(s).oninput = load);
  await load();
  clearInterval(queueTimer);
  queueTimer = setInterval(() => location.hash.startsWith("#/queue") || location.hash === "" ? load().catch(() => {}) : clearInterval(queueTimer), 5000);
}

let C = null, curPage = 0;
async function renderClaim(id) {
  nav("");
  app.innerHTML = `<p class="muted">Loading ${esc(id)}…</p>`;
  C = await api("/api/claims/" + encodeURIComponent(id));
  if (C.status !== "ready") {
    app.innerHTML = `<h1>${esc(C.claim_id)}</h1><p class="sub">${C.status === "failed" ? "Processing failed: " + esc(C.error || "") : `Working on it: ${esc(C.stage)} (${C.progress}%)`}</p>
    <p><button class="btn ghost" id="rp">Process again</button></p>`;
    $("#rp").onclick = async () => { await api(`/api/claims/${id}/reprocess`, { method: "POST" }); renderClaim(id); };
    if (C.status !== "failed") setTimeout(() => location.hash.includes(id) && renderClaim(id), 3000);
    return;
  }
  const d = C.detail, adj = d.adjudication;
  const final = C.final_decision ? `<p class="hint">Officer ${C.review_status} by ${esc(C.reviewed_by)}: ${esc(C.final_decision)} ${inr(C.final_payable)}${C.core_status ? `, core system: ${esc(C.core_status)}` : ""}${["failed", "mismatch"].includes(C.core_status) ? ' <button class="src" id="again">Send again</button>' : ""}</p>` : "";
  app.innerHTML = `<p><a href="#/queue">Back to queue</a></p>
  <h1>${esc(C.claim_id)} <span class="muted" style="font-weight:500">${esc(C.result.fields.patient_name || "")}</span></h1>
  <p class="sub">${esc(d.plan_name || "Plan unknown")}, sum insured ${inr(d.member?.sum_insured)}, age ${esc(d.age_at_admission ?? "–")}. Member data from ${d.member_source === "id_card" ? "the ID card" : "the core system"}.</p>
  ${corePanel(d)}
  <div class="claim">
    <section class="viewer" aria-label="Documents"><div class="thumbs" id="thumbs"></div><div class="page" id="page"></div><div class="pagecap" id="cap"></div></section>
    <section class="stack">
      <div class="panel"><div class="verdict"><div><div class="amount num">${inr(C.payable_amount)}</div><div class="of">${C.decision === "query" ? "provisional, until an officer confirms: " : ""}payable of ${inr(C.total_billed)} billed</div></div><span class="stamp d-${C.decision}">${esc(C.decision)}</span></div>
        <div class="facts"><span class="type t-${esc(C.claim_type)}">${esc(TYPE[C.claim_type] || C.claim_type)} claim</span><span>${esc(d.rules_version || "2026")} policy rules, by admission date</span></div>
        ${d.reasons?.length ? `<ul class="reasons">${d.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}${final}</div>
      ${d.fraud?.length ? `<div class="panel fraud"><h2>Why this needs an officer</h2><ul>${d.fraud.map(f => `<li><b>${esc(f.flag.replaceAll("_", " "))}</b>: ${esc(f.detail)} ${(f.evidence || []).filter(e => e.file_index != null).map(e => srcBtn(e)).join(" ")}</li>`).join("")}</ul><p class="hint">Clause 7.4: claims with duplicate, altered or inconsistent documents are investigated.</p></div>` : ""}
      ${networkPanel(d)}
      <div class="panel"><h2>Extracted details</h2><dl class="fields">${fieldRows(d)}</dl></div>
      <div class="panel"><h2>Bill, line by line</h2>${itemsTable(adj)}</div>
      <div class="panel"><h2>How the payable amount was worked out</h2><ol class="steps">${adj.steps.map(s => `<li class="${s.applied ? "on" : ""}"><span class="rule">${esc(s.rule)}</span> ${s.clause ? s.clause.split(", ").map(cl => `<button class="clause" data-cl="${esc(cl)}">${esc(cl)}</button>`).join(" ") : ""}<span class="chg num">${esc(s.before)}${s.before !== s.after ? " to " + esc(s.after) : ""}</span><div class="hint">${esc(s.explanation)}</div></li>`).join("")}</ol>
        <div id="cite"></div><p><button class="btn ghost small" id="ex">Explain in plain words</button></p><div id="exo"></div>${adj.notes?.length ? `<p class="hint">${adj.notes.map(esc).join(" ")}</p>` : ""}</div>
      ${reviewPanel()}
      <div class="panel"><h2>Ask about this claim's documents</h2><form id="chat" class="row" style="display:flex;gap:8px"><input id="cq" placeholder="For example: what was the room rent per day?" aria-label="Question"><button class="btn ghost">Ask</button></form><div id="ca" class="hint" style="white-space:pre-wrap;margin-top:8px"></div></div>
      <div class="panel"><h2>Audit trail</h2><ul class="timeline">${C.audit.map(a => `<li><b>${esc(a.action.replaceAll("_", " "))}</b> by ${esc(a.actor)}, ${new Date(a.ts).toLocaleString("en-IN")} <code>${esc(a.hash)}</code>${a.payload?.reason ? `<div>${esc(a.payload.reason)}</div>` : ""}</li>`).join("")}</ul></div>
    </section></div>`;
  $("#thumbs").innerHTML = C.pages.map((p, i) => `<button class="thumb" data-i="${i}" aria-label="${esc(DOC[p.doc_type] || p.doc_type)} page"><img loading="lazy" alt="" src="/api/claims/${encodeURIComponent(C.claim_id)}/pages/${p.file_index}/${p.page_index}.jpg">${esc(DOC[p.doc_type] || p.doc_type)}${pageMeta(p).language === "hi" ? ' <span class="type">Hindi</span>' : ""}</button>`).join("");
  document.querySelectorAll(".thumb").forEach(b => b.onclick = () => showPage(+b.dataset.i));
  document.querySelectorAll("[data-src]").forEach(b => b.onclick = () => { const [fi, pi, bb] = JSON.parse(b.dataset.src); showPage(C.pages.findIndex(p => p.file_index === fi && p.page_index === pi), bb); });
  document.querySelectorAll(".clause").forEach(b => b.onclick = () => { const c = d.citations?.[b.dataset.cl]; $("#cite").innerHTML = c ? `<div class="cite"><b>${esc(c.policy)}, clause ${esc(c.clause)}</b><br>${esc(c.text)}</div>` : ""; });
  wireReview();
  if ($("#rp")) $("#rp").onclick = async () => { try { await api(`/api/claims/${encodeURIComponent(C.claim_id)}/reprocess`, { method: "POST" }); renderClaim(C.claim_id); } catch (e) { $("#rpe").textContent = e.message; } };
  $("#ex").onclick = explain;
  document.querySelectorAll("[data-net]").forEach(b => b.onclick = async () => { try { await api(`/api/claims/${encodeURIComponent(C.claim_id)}/network`, { method: "POST", body: JSON.stringify({ network: b.dataset.net === "true" }) }); renderClaim(C.claim_id); } catch (e) { $("#ne").textContent = e.message; } });
  if ($("#again")) $("#again").onclick = async () => { try { await api(`/api/claims/${encodeURIComponent(C.claim_id)}/push`, { method: "POST" }); } catch (e) { $("#re").textContent = e.message; } renderClaim(C.claim_id); };
  $("#chat").onsubmit = async (e) => { e.preventDefault(); $("#ca").textContent = "Reading the documents…"; try { const r = await api(`/api/claims/${C.claim_id}/chat`, { method: "POST", body: JSON.stringify({ question: $("#cq").value }) }); $("#ca").textContent = r.answer; } catch (err) { $("#ca").textContent = err.message; } };
  showPage(Math.max(0, C.pages.findIndex(p => p.doc_type === "bill")));
}

function corePanel(d) {
  if (!(d.hard_blockers || []).includes("core_unavailable")) return "";
  return `<div class="panel ask"><h2>The core system did not confirm this member</h2><p>The policy start date is not known, so the waiting periods are not checked. Do not pay on this answer yet.</p>
  ${C.review_status === "pending" ? '<p><button class="btn small" id="rp">Process again</button></p>' : ""}<p class="hint">${esc(d.core_error || "")}</p><p class="err" id="rpe"></p></div>`;
}
async function explain() {
  $("#exo").innerHTML = '<p class="hint">Reading the clauses…</p>';
  try {
    const r = await api(`/api/claims/${encodeURIComponent(C.claim_id)}/explain`, { method: "POST" });
    $("#exo").innerHTML = (r.points.map(p => `<div class="cite"><b>Clause ${esc(p.clause)}</b><br>${p.plain ? `${esc(p.plain)}<br><span class="hint">Policy wording: “${esc(p.quote)}”</span>` : esc(p.text)}</div>`).join("") || '<p class="hint">No clause changed the amount on this claim.</p>')
      + `<p class="hint">${r.mode === "llm" ? "Written by the model from the clause wording. It can explain the wording, but it never decides the money: a sentence with a wrong quote or a new number is not shown." : "This is the policy wording itself. No model is switched on."}</p>`;
  } catch (e) { $("#exo").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
function pageMeta(p) { return C.detail.pages.find(x => x.file_index === p.file_index && x.page_index === p.page_index) || {}; }

function networkPanel(d) {
  const say = C.network === true ? "In Starr's network" : C.network === false ? "Outside Starr's network" : "Not known";
  const open = C.review_status === "pending";
  const btn = (v, label) => C.network === v ? "" : `<button class="btn ghost small" data-net="${v}">${label}</button>`;
  return `<div class="panel${C.network == null && d.rules_version !== "2026" ? " ask" : ""}"><h2>Hospital</h2><p class="nets"><span><b>${esc(d.fields.hospital?.value || "Name not read")}</b><br><span class="hint">${say}${C.network == null ? "" : ` (${esc(d.network_source || "stated on the claim")})`}</span></span>
  ${open ? `<span class="netb">${btn(true, "Mark as network")}${btn(false, "Mark as non-network")}</span>` : ""}</p><p class="hint">For admissions from 1 Jan 2027, a non-network hospital adds a 15% co-pay (CR-2). Changing this works the claim out again.</p><p class="err" id="ne"></p></div>`;
}

function srcBtn(ev, label = "source") {
  if (!ev || ev.file_index == null) return "";
  return `<button class="src" data-src='${JSON.stringify([ev.file_index, ev.page_index, ev.bbox || null])}' title="Show where this was read">${label}</button>`;
}
function fmt(name, v) {
  if (v == null) return "–";
  if (name === "diagnosis" && typeof v === "object") return v.name + (v.icd10 ? ` (${v.icd10})` : "");
  if (name === "age" && typeof v === "object") return `${v.age} ${v.sex || ""}`;
  if (name === "room" && typeof v === "object") return `${v.room_type === "icu" ? "ICU" : v.label || "Room"} at ${inr(v.rate_per_day)}/day for ${v.days} day${v.days > 1 ? "s" : ""}`;
  if (name === "sum_insured") return inr(v);
  return String(v);
}
function fieldRows(d) {
  return Object.entries(FIELD).map(([k, label]) => {
    const f = d.fields[k]; if (!f) return "";
    const alts = (d.alternatives[k] || []).filter(a => fmt(k, a.value) !== fmt(k, f.value));
    return `<dt>${label}</dt><dd>${esc(fmt(k, f.value))}${f.confidence < 0.7 ? ' <span class="flag" style="background:#fff6e0;color:#8a5a00">check</span>' : ""}</dd><dd>${srcBtn(f.evidence, DOC[f.doc_type] || f.doc_type)}</dd>
    ${alts.length ? `<div class="alt">Also read as ${alts.map(a => `${esc(fmt(k, a.value))} on the ${esc(DOC[a.doc_type] || a.doc_type)} ${srcBtn(a.evidence, "view")}`).join(", ")}</div>` : ""}`;
  }).join("");
}
function itemsTable(adj) {
  const rows = adj.lines.map(l => `<tr class="${l.payable === 0 ? "np" : ""}"><td>${esc(l.description)}<div class="why">${esc(l.category_label)}${l.reasons.length ? ". " + l.reasons.map(esc).join(" ") : ""}</div></td><td class="money num">${inr(l.claimed)}</td><td class="money num">${inr(l.payable)}</td><td>${srcBtn(l.evidence)}</td></tr>`).join("");
  const sumPay = adj.lines.reduce((a, l) => a + l.payable, 0);
  return `<table class="items"><thead><tr><th>Item</th><th class="money">Billed</th><th class="money">Admissible</th><th></th></tr></thead><tbody>${rows}</tbody>
  <tfoot><tr><td>Total before sub-limits and co-pay</td><td class="money num">${inr(adj.total_billed)}</td><td class="money num">${inr(sumPay)}</td><td></td></tr></tfoot></table>`;
}
function showPage(i, bbox) {
  if (i < 0 || !C.pages[i]) return;
  curPage = i; const p = C.pages[i];
  document.querySelectorAll(".thumb").forEach((t, k) => t.classList.toggle("on", k === i));
  $("#page").innerHTML = `<img alt="${esc(DOC[p.doc_type])} page" src="/api/claims/${encodeURIComponent(C.claim_id)}/pages/${p.file_index}/${p.page_index}.jpg">${bbox ? `<div class="hl" style="left:${bbox[0] * 100 - .6}%;top:${bbox[1] * 100 - .4}%;width:${(bbox[2] - bbox[0]) * 100 + 1.2}%;height:${(bbox[3] - bbox[1]) * 100 + .8}%"></div>` : ""}`;
  const meta = pageMeta(p);
  const fname = C.files.find(f => f.position === p.file_index)?.filename || "";
  $("#cap").innerHTML = `<span>${esc(DOC[p.doc_type])}, file ${p.file_index + 1}${fname ? ` (${esc(fname)})` : ""}</span><span>${meta.language === "hi" ? "Hindi page, " : ""}read by ${esc(meta.engine || "OCR")}</span>`;
  if (bbox) $("#page").scrollIntoView({ block: "nearest", behavior: "smooth" });
}
function reviewPanel() {
  const done = C.review_status !== "pending";
  return `<div class="panel review"><h2>${done ? "Change the decision" : "Your decision"}</h2>
  <p class="hint">Approving sends the copilot's decision to the core system. Overriding needs a reason, which is kept in the audit trail.</p>
  <div class="row"><div><label for="rd">Decision</label><select id="rd">${["approve", "partial", "reject", "query"].map(x => `<option ${x === (C.final_decision || C.decision) ? "selected" : ""}>${x}</option>`).join("")}</select></div>
  <div><label for="ra">Payable (₹)</label><input id="ra" type="number" min="0" step="1" value="${C.final_payable ?? C.payable_amount}"></div></div>
  <label for="rr">Reason or note</label><textarea id="rr" placeholder="Required when you change the decision or amount"></textarea>
  <p style="display:flex;gap:10px;margin-top:12px"><button class="btn" id="ok">Approve copilot decision</button><button class="btn ghost" id="ov">Save override</button></p><p class="err" id="re"></p></div>`;
}
function wireReview() {
  const send = async (action) => {
    $("#re").textContent = "";
    try {
      await api(`/api/claims/${C.claim_id}/review`, { method: "POST", body: JSON.stringify({ action, decision: $("#rd").value, payable_amount: Number($("#ra").value), reason: $("#rr").value }) });
      renderClaim(C.claim_id);
    } catch (e) { $("#re").textContent = e.message; }
  };
  $("#ok").onclick = () => send("approve");
  $("#ov").onclick = () => send("override");
}

async function renderMetrics() {
  nav("metrics");
  const m = await api("/api/metrics");
  const k = (v, l) => `<div class="panel kpi"><b class="num">${v ?? "–"}</b><span>${l}</span></div>`;
  app.innerHTML = `<h1>Pilot metrics</h1><p class="sub">Today's turnaround is ${m.baseline_turnaround_days} days. These numbers update as officers work the queue.</p>
  <div class="grid4">${k(m.claims_total, "claims received")}${k(m.awaiting_review, "waiting for an officer")}${k(m.processing_minutes_median != null ? m.processing_minutes_median + " min" : null, "median time to a copilot decision")}${k(m.decision_turnaround_minutes_median != null ? m.decision_turnaround_minutes_median + " min" : null, "median time to an officer decision")}${k(m.override_rate != null ? Math.round(m.override_rate * 100) + "%" : null, "of reviewed claims overridden")}${k(inr(m.llm_cost_inr_per_claim), "model cost per claim")}</div>
  <div class="claim" style="margin-top:18px;grid-template-columns:1fr 1fr"><div class="panel"><h2>Copilot decisions</h2>${Object.entries(m.decisions).map(([d, n]) => `<p>${chip(d)} <span class="num">${n}</span></p>`).join("") || '<p class="muted">No decisions yet.</p>'}</div>
  <div class="panel"><h2>Fraud and quality signals</h2>${Object.entries(m.fraud_flags).map(([f, n]) => `<p><span class="flag">${esc(f.replaceAll("_", " "))}</span> <span class="num">${n}</span></p>`).join("") || '<p class="muted">No signals raised.</p>'}<p id="chain" class="hint"></p></div></div>`;
  const v = await api("/api/audit/verify");
  $("#chain").textContent = v.ok ? `Audit trail intact: ${v.checked} events, hash chain verified.` : `Audit trail broken at event ${v.broken_at}. Investigate before relying on it.`;
}

function renderUpload() {
  nav("upload");
  app.innerHTML = `<h1>New claim</h1><p class="sub">Upload every document the hospital sent: bills, discharge summary, prescriptions, reports and the member ID card. PDFs and photos both work.</p>
  <form class="panel" id="up" style="max-width:640px"><label for="pn">Policy number</label><input id="pn" placeholder="STH2400074" required pattern="[A-Za-z]{3}[0-9]{7}">
  <label for="nw">Is the hospital in Starr's network?</label><select id="nw"><option value="unknown">Not known yet</option><option value="true">Network hospital</option><option value="false">Non-network hospital</option></select>
  <label for="fs">Documents</label><div class="drop"><input id="fs" type="file" multiple accept=".pdf,image/*" required></div>
  <p style="margin-top:16px"><button class="btn">Upload and process</button></p><p class="err" id="ue"></p></form>`;
  $("#up").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(); fd.append("policy_number", $("#pn").value.toUpperCase()); fd.append("network", $("#nw").value);
    [...$("#fs").files].forEach(f => fd.append("files", f));
    try { const r = await api("/api/claims", { method: "POST", body: fd }); location.hash = "#/claim/" + r.claim_id; }
    catch (err) { $("#ue").textContent = err.message; }
  };
}

$("#logout").onclick = async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); me = null; location.hash = "#/login"; route(); };
window.addEventListener("hashchange", route);
route();

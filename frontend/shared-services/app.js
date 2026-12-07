"use strict";
// Shared Services: on-prem services from uploaded JSON; AWS ones by account number or name, with a shared flag per account (first: DCaaS Attestation Service).
// The latest upload of each service is the source of truth; every upload is a version with a saved
// JSON copy, and a re-upload shows exactly what it adds, removes or changes before it is saved.
// Routes: #/ services, #/upload, #/service/<slug>[?env=…|tab=history|tab=json][&v=N].
(() => {
  const $ = s => document.querySelector(s);
  const view = $("#view");
  const API = "/api/onprem-inventory";
  const ENV_ORDER = ["dev", "stage", "mtf", "prod"];
  const ENV_LABEL = {dev: "Dev", stage: "Stage", mtf: "MTF", prod: "Prod"};
  const KIND = {added: ["Added", "ok"], removed: ["Removed", "bad"], changed: ["Changed", "warn"]};

  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const chip = ([t, k]) => `<span class="chip ${k}">${esc(t)}</span>`;
  const when = v => { if (!v) return "—"; const d = new Date(v); return Number.isNaN(d.getTime()) ? v : d.toLocaleString(undefined, {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"}); };
  // dev, stage, stage_int, mtf, prod, prod_b2e: a variant sits right after its environment.
  const envRank = e => { const base = ENV_ORDER.findIndex(x => e === x || e.startsWith(x + "_")); return (base < 0 ? 99 : base) * 2 + (ENV_ORDER.includes(e) ? 0 : 1); };
  const envSort = list => [...list].sort((a, b) => envRank(a) - envRank(b) || a.localeCompare(b));
  const envClass = e => { const base = ENV_ORDER.find(x => e === x || e.startsWith(x + "_")); return base ? `env env-${base}` : "env"; };
  const label = k => String(k).replace(/_/g, " ");

  async function call(path, method = "GET", body) {
    const r = await fetch(API + path, {method, cache: "no-store", headers: body ? {"Content-Type": "application/json"} : {}, body: body ? JSON.stringify(body) : undefined});
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : Array.isArray(data.detail) ? data.detail.map(d => d.msg).join("\n") : `${r.status} ${r.statusText}`);
    return data;
  }
  // A file as the request body (PDFs), the backend's message on failure.
  async function upload(path, file) {
    const r = await fetch(API + path, {method: "POST", headers: {"Content-Type": file.type || "application/pdf"}, body: file});
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : `${r.status} ${r.statusText}`);
    return data;
  }
  const PDF_ICON = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>';
  const showError = (box, e) => { box.innerHTML = `<div class="error" role="alert">${esc(e.message)}</div>`; };

  // Copy buttons: any element with data-copy copies its text (one click, no selection needed).
  const ICON = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="5" y="5" width="9" height="9" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M3.5 10.5h-.3A1.2 1.2 0 0 1 2 9.3V3.2A1.2 1.2 0 0 1 3.2 2h6.1a1.2 1.2 0 0 1 1.2 1.2v.3" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const copyable = v => v !== null && v !== "" && (typeof v === "string" || typeof v === "number");
  const TICK = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const copyBtn = (text, what = "value", wide = "") => `<button type="button" class="copy${wide ? " wide" : ""}" data-copy="${esc(text)}" title="Copy ${esc(what)}" aria-label="Copy ${esc(what)}">${ICON}${wide ? `<span>${esc(wide)}</span>` : ""}</button>`;
  const scalar = v => copyable(v) ? `<span class="val"><span class="mono">${esc(v)}</span>${copyBtn(v, String(v))}</span>` : `<span class="mono">${esc(v)}</span>`;
  // Every IPv4 address in a value (with or without a port), once each, in order.
  const ips = value => [...new Set((JSON.stringify(value).match(/\b(?:\d{1,3}\.){3}\d{1,3}\b/g) || []))];
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; }
    catch {
      const area = Object.assign(document.createElement("textarea"), {value: text});
      area.style.cssText = "position:fixed;left:-9999px"; document.body.append(area); area.select();
      const ok = document.execCommand("copy"); area.remove(); return ok;
    }
  }
  document.addEventListener("click", async e => {
    const btn = e.target.closest("button[data-copy]");
    if (!btn) return;
    e.preventDefault();
    if (btn.dataset.busy) return;
    const ok = await copyText(btn.dataset.copy);
    // A tick and "Copied" for a second, then the button as it was.
    btn.dataset.busy = "1";
    const before = btn.innerHTML;
    btn.classList.add(ok ? "done" : "failed");
    btn.innerHTML = ok ? `${TICK}<span class="copied">Copied</span>` : `<span class="copied">Copy failed</span>`;
    setTimeout(() => { btn.innerHTML = before; btn.classList.remove("done", "failed"); delete btn.dataset.busy; }, 1000);
  });

  // Any JSON value as readable blocks: objects become boxes, plain lists become chips; every value can be copied.
  function render(value) {
    if (Array.isArray(value)) {
      if (!value.length) return '<span class="muted">empty</span>';
      if (value.every(v => v === null || typeof v !== "object")) return `<div class="chips">${value.map(v => `<span class="chip plain mono">${esc(v)}${copyable(v) ? copyBtn(v, String(v)) : ""}</span>`).join("")}${value.length > 1 ? copyBtn(value.join("\n"), `all ${value.length}`, "All") : ""}</div>`;
      return value.map((v, i) => `<div class="nest"><h3>Item ${i + 1}</h3>${render(v)}</div>`).join("");
    }
    if (value && typeof value === "object") {
      const plain = Object.entries(value).filter(([, v]) => v === null || typeof v !== "object" || (Array.isArray(v) && v.every(x => x === null || typeof x !== "object")));
      const nested = Object.entries(value).filter(([k]) => !plain.some(([p]) => p === k));
      return `${plain.length ? `<dl class="kv">${plain.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${Array.isArray(v) ? render(v) : scalar(v)}</dd>`).join("")}</dl>` : ""}
        ${nested.length ? `<div class="grid">${nested.map(([k, v]) => `<div class="nest"><h3>${esc(label(k))}</h3>${render(v)}</div>`).join("")}</div>` : ""}`;
    }
    return scalar(value);
  }

  function changesTable(changes) {
    if (!changes.length) return '<p class="muted">No differences.</p>';
    return `<div class="table-box"><table><thead><tr><th>Change</th><th>Where</th><th>Before</th><th>After</th></tr></thead><tbody>
      ${changes.map(c => `<tr class="ch-${c.kind}"><td>${chip(KIND[c.kind])}</td><td class="mono">${esc(c.path)}</td>
        <td class="mono">${c.old == null ? "" : esc(c.old)}</td><td class="mono">${c.new == null ? "" : esc(c.new)}</td></tr>`).join("")}</tbody></table></div>`;
  }
  const countsText = c => `${c.added} added · ${c.removed} removed · ${c.changed} changed`;

  // ------------------------------------------------------------------ pages

  // Shared / Not shared / Auto for an AWS account, saved with the account in AWS Inventory.
  function wireSharedFlags() {
    document.querySelectorAll(".shared-flag").forEach(sel => sel.addEventListener("change", async () => {
      const msg = $("#aws-msg") || $("#shared-msg");
      try {
        const r = await fetch(`/api/aws-inventory/accounts/${encodeURIComponent(sel.dataset.profile)}/shared`, {method: "PUT",
          headers: {"Content-Type": "application/json"}, body: JSON.stringify({shared: sel.value === "" ? null : sel.value === "true"})});
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
        if (msg) { msg.className = "muted"; msg.textContent = "Saved."; }
      } catch (e) { if (msg) { msg.className = "error"; msg.textContent = e.message; } }
    }));
  }

  async function servicesPage() {
    const [{services}, {uploads}] = await Promise.all([call("/services"), call("/recent?limit=15")]);
    const inv = await fetch("/api/aws-inventory/home", {cache: "no-store"}).then(r => r.ok ? r.json() : null).catch(() => null);
    const accts = (inv && inv.accounts) || [];
    const order = s => !s.location ? 2 : s.platform === "aws" ? 1 : 0;
    const locs = [...new Map(services.map(s => [s.location || "No location set", order(s)])).entries()].sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0]));
    view.innerHTML = `<div class="head"><div><h1>Shared Services</h1><p>On-prem shared services (DAS, AKMS, API Gateway, …) come from uploaded JSON. In AWS nothing is uploaded: say which of your AWS accounts are shared, and add a service by its account number or name.</p></div>
        <div class="actions"><a class="button primary" href="#/add-aws">Add AWS service</a><a class="button" href="#/upload">Upload on-prem JSON &amp; PDFs</a></div></div>
      ${accts.length ? `<section class="card"><div class="card-head"><div><h2>AWS accounts</h2><p class="muted" style="margin:2px 0 0">Say which accounts are shared-services accounts. Auto follows the account's name (shared, central, transit, hub …). Project maps in AWS Inventory use this.</p></div><span id="shared-msg" class="muted" role="status"></span></div>
        <div class="table-box"><table class="found aws-accts"><thead><tr><th>Account</th><th>Number</th><th>Environment</th><th>Shared account</th></tr></thead><tbody>
        ${accts.map(a => `<tr><td><strong>${esc(a.name || a.alias || a.profile)}</strong>${a.name || a.alias ? `<br><span class="mono muted">${esc(a.profile)}</span>` : ""}</td>
          <td class="mono">${esc(a.account_id || "not known yet")}</td><td><span class="env-pill">${esc(a.env || "—")}</span></td>
          <td><select class="shared-flag" data-profile="${esc(a.profile)}" aria-label="Is ${esc(a.profile)} a shared account">
            <option value=""${a.shared === null || a.shared === undefined ? " selected" : ""}>Auto (${a.is_shared ? "shared" : "not shared"})</option>
            <option value="true"${a.shared === true ? " selected" : ""}>Shared</option>
            <option value="false"${a.shared === false ? " selected" : ""}>Not shared</option></select></td></tr>`).join("")}</tbody></table></div></section>` : ""}
      ${services.length ? locs.map(([loc, o], i) => `${i === 0 || locs[i - 1][1] !== o ? `<h2 class="platform-title">${["On-prem", "AWS", "Location not set"][o]} <span class="count">${services.filter(s => order(s) === o).length}</span></h2>` : ""}<section style="display:flex;flex-direction:column;gap:12px">
        ${o === 2 ? "" : `<h3 style="margin:4px 0 0;font-size:15px;color:var(--muted)">${esc(loc.replace(/^AWS › /, ""))}</h3>`}
        <div class="grid">${services.filter(s => (s.location || "No location set") === loc).map(s => `<a class="card" href="#/service/${encodeURIComponent(s.slug)}" style="text-decoration:none;color:inherit">
          <div class="card-head"><span class="mono muted">${esc(s.slug)}</span>${chip([`Version ${s.version}`, ""])}</div>
          <h2>${esc(s.name)}</h2>
          <div class="chips">${envSort(s.environments).map(e => `<span class="${envClass(e)} env-mini">${esc(ENV_LABEL[e] || e)}</span>`).join("")}</div>
          <small class="muted">Uploaded ${esc(when(s.uploaded_at))} · ${s.versions} upload${s.versions === 1 ? "" : "s"}${s.documents ? ` · ${s.documents} PDF${s.documents === 1 ? "" : "s"}` : ""}${s.source_file ? " · from " + esc(s.source_file) : ""}</small>
          ${s.location ? "" : `<span class="assign">Assign location ›</span>`}</a>`).join("")}</div></section>`).join("")
        : `<div class="empty"><strong>No services yet.</strong><span>Add an AWS service by its account number or name, or upload an on-prem service's JSON.</span><a class="button primary" href="#/add-aws">Add AWS service</a></div>`}
      ${uploads.length ? `<section class="card"><h2>Recent uploads</h2><div class="table-box"><table><thead><tr><th>Uploaded</th><th>Service</th><th>Version</th><th>What changed</th><th>File</th><th>Note</th></tr></thead><tbody>
        ${uploads.map(u => `<tr><td style="white-space:nowrap">${esc(when(u.uploaded_at))}</td><td><a href="#/service/${encodeURIComponent(u.slug)}?tab=history&v=${u.version}">${esc(u.name)}</a></td>
          <td>v${u.version}</td><td>${u.version === 1 ? "First upload" : esc(countsText(u))}</td><td class="mono">${esc(u.filename)}</td><td>${esc(u.note)}</td></tr>`).join("")}</tbody></table></div></section>` : ""}`;
    wireSharedFlags();
  }

  // One or many files: each is previewed (new, changed, identical, or an error) before anything is saved.
  // An AWS shared service is not uploaded: give its account number or name, and ~/.aws/config says the rest.
  async function addAwsPage() {
    const inv = await fetch("/api/aws-inventory/home", {cache: "no-store"}).then(r => r.ok ? r.json() : null).catch(() => null);
    const accts = (inv && inv.accounts) || [];
    view.innerHTML = `<a class="back" href="#/">‹ All services</a>
      <div class="head"><div><h1>Add an AWS shared service</h1><p>Pick one or more of the accounts in AWS Inventory. Nothing is uploaded; the service is made of the accounts you pick.</p></div></div>
      <form class="card" id="aws-form" style="max-width:760px">
        <div class="field"><span>Accounts</span>
          <div class="multi" id="multi">
            <button type="button" class="button multi-btn" id="multi-btn" aria-haspopup="listbox" aria-expanded="false">Select accounts ▾</button>
            <div class="multi-panel" id="multi-panel" hidden>
              <input type="search" id="multi-q" placeholder="Filter by name, profile or number" autocomplete="off" aria-label="Filter accounts">
              <div class="multi-actions"><button type="button" class="button small" id="multi-all">Select all shown</button><button type="button" class="button small" id="multi-none">Clear</button></div>
              <div class="multi-list" role="listbox" aria-multiselectable="true">${accts.length ? accts.map(a => `<label class="multi-row" data-text="${esc([a.name, a.alias, a.profile, a.account_id].join(" ").toLowerCase())}">
                <input type="checkbox" value="${esc(a.profile)}"><span><strong>${esc(a.name || a.alias || a.profile)}</strong>
                <small class="mono muted">${esc(a.profile)} · ${esc(a.account_id || "number not known yet")}</small></span><span class="env-pill">${esc(a.env || "—")}</span></label>`).join("")
                : `<p class="muted" style="margin:8px">No accounts in AWS Inventory yet. Add them there first.</p>`}</div>
            </div>
          </div>
          <div class="chips" id="picked" style="margin-top:8px"></div>
        </div>
        <label class="field">Service name <small class="muted">optional; the shared part of the first profile's name if empty</small><input type="text" name="name" autocomplete="off" placeholder="e.g. Secure Access"></label>
        <div class="form-message"></div>
        <div class="actions"><button type="submit" class="button primary" id="aws-go" disabled>Add the service</button></div>
      </form>`;
    const form = $("#aws-form"), go = $("#aws-go"), panel = $("#multi-panel"), btn = $("#multi-btn");
    const boxes = () => [...panel.querySelectorAll('input[type="checkbox"]')];
    const refresh = () => {
      const on = boxes().filter(b => b.checked);
      btn.textContent = on.length ? `${on.length} account${on.length === 1 ? "" : "s"} selected ▾` : "Select accounts ▾";
      $("#picked").innerHTML = on.map(b => `<span class="chip plain">${esc(b.value)}</span>`).join("");
      go.disabled = !on.length;
    };
    const setOpen = open => { panel.hidden = !open; btn.setAttribute("aria-expanded", String(open)); if (open) $("#multi-q").focus(); };
    btn.addEventListener("click", () => setOpen(panel.hidden));
    document.addEventListener("click", function away(e) {
      if (!document.body.contains(panel)) { document.removeEventListener("click", away); return; }
      if (!$("#multi").contains(e.target)) setOpen(false);
    });
    panel.addEventListener("change", refresh);
    $("#multi-q").addEventListener("input", e => {
      const q = e.target.value.trim().toLowerCase();
      panel.querySelectorAll(".multi-row").forEach(r => { r.hidden = !!q && !q.split(/\s+/).every(w => r.dataset.text.includes(w)); });
    });
    $("#multi-all").addEventListener("click", () => { panel.querySelectorAll(".multi-row:not([hidden]) input").forEach(b => { b.checked = true; }); refresh(); });
    $("#multi-none").addEventListener("click", () => { boxes().forEach(b => { b.checked = false; }); refresh(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      go.disabled = true;
      try {
        const r = await call("/aws/services/accounts", "POST", {name: form.name.value.trim(), profiles: boxes().filter(b => b.checked).map(b => b.value)});
        location.hash = `#/service/${encodeURIComponent(r.slug)}`;
      } catch (e) { showError(form.querySelector(".form-message"), e); go.disabled = false; }
    });
  }

  async function uploadPage(params) {
    view.innerHTML = `<div class="head"><div><h1>Upload</h1><p>Drop JSON files and their PDFs (TADs) together, or either alone. Each JSON is matched to its service by its application name, so OWL tells you whether it is new, unchanged, or exactly what changed; each PDF goes to the service whose JSON names it as its source file. Nothing is saved until you press Save.</p></div></div>
      <section class="card"><form id="pick" class="form">
        <label class="drop" id="drop"><strong>Choose or drop JSON and PDF files</strong><span class="muted">One JSON per service, each with an "application" name and an "environments" object. A JSON for an existing service becomes its next version; a PDF is kept with its service and opens from its page.</span>
          <input type="file" name="file" accept=".json,application/json,.pdf,application/pdf" multiple required></label>
        <div class="form-row">
          <label class="field">New services are<select name="platform"><option value="">Read from each file (AWS when it names an AWS account or region)</option><option value="onprem">On-prem</option><option value="aws">AWS</option></select></label>
          <label class="field">Note for these versions (optional)<input type="text" name="note" placeholder="Where the values come from, e.g. TADs approved 5 Dec"></label>
        </div>
      </form><div id="result"></div></section>`;
    const box = $("#result");
    let pending = [], previews = [], pdfs = [], services = [];

    const headline = p => p.status === "new" ? `${chip(["New service", "ok"])} version 1`
      : p.status === "identical" ? `${chip(["Identical", "plain"])} same as v${p.current_version}`
      : `${chip(["Changed", "warn"])} ${esc(countsText(p.counts))} vs v${p.current_version}`;

    function show() {
      const ok = previews.filter(p => p.ok), bad = previews.filter(p => !p.ok);
      const saving = ok.filter(p => p.status !== "identical");
      const one = previews.length === 1 && !pdfs.length;
      // Services a PDF can go to: those already here and new ones in this upload.
      const targets = [...services.map(s => [s.slug, s.name]), ...ok.filter(p => p.status === "new").map(p => [p.slug, `${p.name} (new)`])];
      box.innerHTML = `${bad.length ? `<div class="error" role="alert">${bad.length} of ${previews.length} JSON file${previews.length === 1 ? "" : "s"} can't be saved and ${bad.length === 1 ? "is" : "are"} left out. Fix ${bad.length === 1 ? "it" : "them"} and upload again; the others can be saved now.</div>` : ""}
        ${previews.length ? `<div class="table-box"><table><thead><tr><th>Save</th><th>File</th><th>Service</th><th>Platform</th><th>Result</th><th>Environments</th></tr></thead><tbody>
        ${previews.map((p, i) => `<tr><td><input type="checkbox" data-i="${i}" aria-label="Save ${esc(p.filename)}"${p.ok && p.status !== "identical" ? " checked" : " disabled"}></td>
          <td class="mono">${esc(p.filename)}</td><td>${p.slug ? `<strong>${esc(p.name || p.slug)}</strong> <small class="muted mono">${esc(p.slug)}</small>` : "—"}</td>
          <td>${p.ok ? `<span class="plat plat-${esc(p.platform)}">${p.platform === "aws" ? "AWS" : "On-prem"}</span>${p.status === "new" ? "" : ' <small class="muted">as before</small>'}` : ""}</td>
          <td>${p.ok ? headline(p) : `${chip(["Error", "bad"])} ${esc(p.error)}`}</td>
          <td>${p.ok ? envSort(p.environments).map(e => esc(ENV_LABEL[e] || e)).join(", ") : ""}</td></tr>`).join("")}</tbody></table></div>
        ${ok.filter(p => p.changes.length).map(p => `<details${one && p.status === "changed" ? " open" : ""}><summary class="link-button" style="text-decoration:none">${esc(p.name)}: ${p.status === "new" ? `${p.counts.added} values` : esc(countsText(p.counts))}</summary>${changesTable(p.changes)}</details>`).join("")}` : ""}
        ${pdfs.length ? `<h3 style="margin:8px 0 0;font-size:15px">PDFs</h3><div class="table-box"><table><thead><tr><th>PDF</th><th>Keep with</th><th></th></tr></thead><tbody>
          ${pdfs.map((d, i) => `<tr><td class="mono">${PDF_ICON} ${esc(d.file.name)} <small class="muted">${esc((d.file.size / 1048576).toFixed(1))} MB</small></td>
            <td><select data-pdf="${i}" aria-label="Service for ${esc(d.file.name)}"><option value="">Don't keep</option>${targets.map(([slug, name]) => `<option value="${esc(slug)}"${slug === d.slug ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></td>
            <td><small class="muted">${d.auto ? "Its JSON names this file" : "Choose its service"}</small></td></tr>`).join("")}</tbody></table></div>` : ""}
        ${saving.length || pdfs.length ? `<div class="actions"><button type="button" class="button primary" id="save"></button><button type="button" class="button" id="cancel">Cancel</button></div>`
          : `<p class="muted">${bad.length ? "" : "Nothing to save: every file is identical to the current version."}</p>`}
        <div id="save-error"></div>`;
      const boxes = [...box.querySelectorAll("input[data-i]")];
      box.querySelectorAll("[data-pdf]").forEach(sel => sel.addEventListener("change", () => { pdfs[+sel.dataset.pdf].slug = sel.value; label(); }));
      const save = $("#save");
      const label = () => {
        const n = boxes.filter(b => b.checked).length, k = pdfs.filter(d => d.slug).length;
        if (!save) return;
        save.disabled = !n && !k;
        const parts = [];
        if (n) parts.push(one && saving.length ? `Save as version ${saving[0].current_version + 1}` : `Save ${n} service${n === 1 ? "" : "s"}`);
        if (k) parts.push(`${n ? "keep" : "Keep"} ${k} PDF${k === 1 ? "" : "s"}`);
        save.textContent = parts.join(" and ") || "Nothing chosen";
      };
      boxes.forEach(b => b.addEventListener("change", label));
      label();
      if (save) save.addEventListener("click", async () => {
        const chosen = boxes.filter(b => b.checked).map(b => pending[Number(b.dataset.i)]);
        save.disabled = true;
        try {
          const saved = chosen.length ? (await call("/upload-batch", "POST", {files: chosen, note: $("#pick").note.value, platform: $("#pick").platform.value})).files.filter(f => f.saved) : [];
          const kept = [];
          for (const d of pdfs.filter(x => x.slug)) {
            const r = await upload(`/services/${encodeURIComponent(d.slug)}/documents?${new URLSearchParams({filename: d.file.name, note: $("#pick").note.value})}`, d.file);
            kept.push({...r, slug: d.slug});
          }
          const slugs = [...new Set([...saved.map(f => f.slug), ...kept.map(k => k.slug)])];
          if (slugs.length === 1) { location.hash = `#/service/${encodeURIComponent(slugs[0])}`; return; }
          box.innerHTML = `<div class="hint" style="color:var(--text)">${chip(["Saved", "ok"])} ${saved.length} service${saved.length === 1 ? "" : "s"}${kept.length ? ` and ${kept.length} PDF${kept.length === 1 ? "" : "s"}` : ""}.</div>
            <div class="table-box"><table><thead><tr><th>Service</th><th>Saved</th></tr></thead><tbody>
            ${slugs.map(slug => `<tr><td><a href="#/service/${encodeURIComponent(slug)}">${esc((saved.find(f => f.slug === slug) || services.find(s => s.slug === slug) || {name: slug}).name)}</a></td>
              <td>${[...saved.filter(f => f.slug === slug).map(f => `v${f.version} from ${esc(f.filename)}`), ...kept.filter(k => k.slug === slug).map(k => `${esc(k.filename)}${k.duplicate ? " (already there)" : ""}`)].join("<br>")}</td></tr>`).join("")}</tbody></table></div>
            <div class="actions"><a class="button primary" href="#/">All services</a></div>`;
          railStatus();
        } catch (e) { showError($("#save-error"), e); label(); }
      });
      const cancel = $("#cancel");
      if (cancel) cancel.addEventListener("click", () => route());
    }

    async function pick(list) {
      const all = [...list];
      const jsons = all.filter(f => /\.json$/i.test(f.name) || f.type === "application/json");
      const pdfFiles = all.filter(f => /\.pdf$/i.test(f.name) || f.type === "application/pdf");
      if (!jsons.length && !pdfFiles.length) { showError(box, new Error("Choose .json or .pdf files.")); return; }
      box.innerHTML = '<p class="muted">Checking…</p>';
      try {
        pending = await Promise.all(jsons.map(async f => ({filename: f.name, text: await f.text()})));
        previews = pending.length ? (await call("/preview-batch", "POST", {files: pending, platform: $("#pick").platform.value})).files : [];
        services = (await call("/services")).services;
        // A PDF goes to the service whose JSON names it as source_file (in this upload, or already saved).
        const sources = previews.map((p, i) => { let src = ""; try { src = JSON.parse(pending[i].text).source_file || ""; } catch { /* not JSON */ } return [p.slug || "", src]; })
          .filter(([slug]) => slug);
        const {matches} = pdfFiles.length ? await call("/documents/match", "POST", {filenames: pdfFiles.map(f => f.name), pending: sources}) : {matches: {}};
        pdfs = pdfFiles.map(file => ({file, slug: matches[file.name] || "", auto: Boolean(matches[file.name])}));
        show();
      } catch (e) { showError(box, e); }
    }

    $("#pick").file.addEventListener("change", e => pick(e.target.files));
    $("#pick").platform.addEventListener("change", () => { const files = $("#pick").file.files; if (files.length) pick(files); });
    const drop = $("#drop");
    drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); pick(e.dataTransfer.files); });
  }

  async function servicePage(slug, params) {
    const [s, {locations, aws_accounts: awsAccounts = []}] = await Promise.all([call(`/services/${encodeURIComponent(slug)}`), call("/locations")]);
    const envs = envSort(Object.keys(s.data.environments || {}));
    // Two tabs: every environment on one page, and JSON & settings (history and the JSON). Old links
    // (?tab=history, ?env=…) land on the right one.
    const tab = ["json", "history"].includes(params.get("tab")) ? "json" : "details";
    const env = envs.includes(params.get("env")) ? params.get("env") : envs[0];
    const link = extra => `#/service/${encodeURIComponent(slug)}?` + new URLSearchParams(extra).toString();
    const others = Object.entries(s.data).filter(([k]) => !["application", "source_file", "environments"].includes(k));
    const openLoc = params.get("loc") === "1" || !s.location;
    const pdfKey = n => String(n || "").toLowerCase().replace(/^.*[\\/]/, "").replace(/\.pdf$/, "").replace(/\s*\(\d+\)$/, "").replace(/[^a-z0-9]+/g, "");
    const sourceDoc = s.data.source_file ? s.documents.find(d => pdfKey(d.filename) === pdfKey(s.data.source_file)) : null;
    const size = b => b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`;
    const acctName = id => (awsAccounts.find(a => a.account_id === id) || {}).profile || "";
    const placeRow = p => `<div class="place-row">
        <label class="field">Account<input type="text" data-place="account" list="aws-accounts" class="mono" value="${esc(p.account || "")}" placeholder="12-digit account number"></label>
        <span class="place-name muted">${esc(p.name || acctName(p.account))}</span>
        <label class="field">Region<input type="text" data-place="region" list="aws-regions" class="mono" value="${esc(p.region || "")}" placeholder="us-east-1"></label>
        <button type="button" class="doc-x place-x" data-place-remove aria-label="Remove this account" title="Remove">×</button></div>`;
    const locationCard = `
        <section class="card" id="loc-card"${openLoc ? "" : " hidden"}><div class="card-head"><h2>Platform and location</h2><button type="button" class="link-button" id="loc-close">Close</button></div><p class="muted" style="margin:0">On-prem: the site and zones it lives in (one or more); BMC Helix checks a project includes at least one of them. AWS: the accounts (one or more) and regions it lives in.</p>
          <form id="loc" style="display:flex;flex-direction:column;gap:14px;margin-top:12px">
            <div class="segmented" role="radiogroup" aria-label="Platform">${[["onprem", "On-prem"], ["aws", "AWS"]].map(([k, l]) => `<label><input type="radio" name="platform" value="${k}"${s.platform === k ? " checked" : ""}> ${l}</label>`).join("")}</div>
            <div id="loc-onprem"${s.platform === "aws" ? " hidden" : ""} style="display:flex;flex-direction:column;gap:14px">${locations.map(l => `<fieldset><legend>${esc(l.label)}</legend><div class="toggles">
              ${l.zones.map(z => `<label class="toggle"><input type="checkbox" data-site="${esc(l.site)}" value="${esc(z)}"${s.platform !== "aws" && s.site === l.site && (s.zones || []).includes(z) ? " checked" : ""}>${esc(z)}</label>`).join("")}</div></fieldset>`).join("")}</div>
            <div id="loc-aws"${s.platform === "aws" ? "" : " hidden"} style="display:flex;flex-direction:column;gap:10px">
              <p class="muted" style="margin:0">One row per account it lives in, e.g. mc-secureaccess-nonp and mc-secureaccess-prod. Pick an account AWS Inventory knows or type its number.</p>
              <div id="place-rows" style="display:flex;flex-direction:column;gap:8px">${(s.places.length ? s.places : [{account: "", region: ""}]).map(placeRow).join("")}</div>
              <div><button type="button" class="button small" id="add-place">Add another account</button></div>
              <datalist id="aws-accounts">${awsAccounts.map(a => `<option value="${esc(a.account_id)}">${esc(a.profile || "")}</option>`).join("")}</datalist>
              <datalist id="aws-regions">${[...new Set(["us-east-1", "us-east-2", "us-west-2", "eu-west-1", ...awsAccounts.flatMap(a => a.regions)])].map(r => `<option value="${esc(r)}">`).join("")}</datalist>
            </div>
            <div class="actions"><button class="button" type="submit">Save</button><span id="loc-msg"></span></div></form></section>
`;
    let body = "";
    if (tab === "details") {
      // Every environment on one page, each in its own block: its values, then the sections kept per
      // environment (firewall_targets.mtf, dns_entries.mtf_ksc), with a bar to jump between them.
      const keyedFor = e => others.filter(([, v]) => v && typeof v === "object" && !Array.isArray(v)).map(([section, v]) => {
        const mine = Object.fromEntries(Object.entries(v).filter(([k]) => k === e || (k.startsWith(e + "_") && !envs.includes(k))));
        return [section, mine];
      }).filter(([, mine]) => Object.keys(mine).length);
      const used = new Set(envs.flatMap(e => keyedFor(e).map(([section]) => section)));
      const plainOthers = others.filter(([k, v]) => !(v && typeof v === "object" && !Array.isArray(v)) || !used.has(k));
      const ipsBtn = (value, what) => (n => n.length ? copyBtn(n.join("\n"), `all ${n.length} IPs ${what}`, `Copy ${n.length} IP${n.length === 1 ? "" : "s"}`) : "")(ips(value));
      // AWS service: its accounts as linked from ~/.aws/config, and whether AWS Inventory has each one.
      let awsCard = "";
      if (s.platform === "aws" && s.places.some(p => p.profile)) {
        const status = await call(`/services/${encodeURIComponent(slug)}/aws-status`).catch(() => null);
        const inv = Object.fromEntries(((status && status.members) || []).map(m => [m.profile, m]));
        const linked = new Set(s.places.map(p => p.profile));
        const fresh = ((status && status.members) || []).filter(m => !linked.has(m.profile));
        const missing = ((status && status.members) || []).filter(m => !m.in_inventory);
        awsCard = `<section class="card" id="aws-card"><div class="card-head"><div><h2>AWS accounts</h2><p class="muted" style="margin:2px 0 0">Linked from your AWS config by name and number, and to AWS Inventory.</p></div>
          <div class="actions"><button type="button" class="button small" id="aws-relink">Read the AWS config again</button>
          ${missing.length ? `<button type="button" class="button small primary" id="aws-add-inv">Add ${missing.length} to AWS Inventory</button>` : ""}</div></div>
          <table class="found aws-accts"><thead><tr><th>Environment</th><th>Profile</th><th>Account number</th><th>Region</th><th>Shared account</th><th>AWS Inventory</th></tr></thead><tbody>
          ${s.places.map(p => { const m = inv[p.profile];
            return `<tr><td><span class="env-pill">${esc(p.env || "—")}</span></td>
            <td class="mono"><span class="val">${esc(p.profile || p.name || "—")}${p.profile ? copyBtn(p.profile, "the profile name") : ""}</span></td>
            <td class="mono"><span class="val">${esc(p.account || "not known yet")}${p.account ? copyBtn(p.account, "the account number") : ""}</span></td>
            <td>${esc(p.region || "—")}</td>
            <td>${m && m.in_inventory ? `<select class="shared-flag" data-profile="${esc(m.inventory_profile)}" aria-label="Is ${esc(p.profile)} a shared account">
              <option value=""${m.shared === null || m.shared === undefined ? " selected" : ""}>Auto (${m.is_shared ? "shared" : "not shared"})</option>
              <option value="true"${m.shared === true ? " selected" : ""}>Shared</option>
              <option value="false"${m.shared === false ? " selected" : ""}>Not shared</option></select>` : `<span class="muted" title="Add it to AWS Inventory first">—</span>`}</td>
            <td>${m && m.in_inventory ? `<a href="../aws-inventory/#/accounts/${encodeURIComponent(m.inventory_profile)}">Open in AWS Inventory ›</a>` : m ? `<span class="chip warn">Not in AWS Inventory yet</span>` : `<span class="muted">—</span>`}</td></tr>`; }).join("")}</tbody></table>
          ${fresh.length ? `<p class="chip warn" style="align-self:flex-start">${fresh.length} more environment${fresh.length === 1 ? "" : "s"} in your AWS config: ${esc(fresh.map(m => m.profile).join(", "))}. Press “Read the AWS config again”.</p>` : ""}
          <span id="aws-msg"></span></section>`;
      }
      body = `
        ${awsCard}
        ${envs.length > 1 ? `<nav class="env-jump" aria-label="Environments">${envs.map(e => `<a href="#env-${esc(e)}" data-jump="${esc(e)}" class="${envClass(e)}">${esc(ENV_LABEL[e] || e)}</a>`).join("")}</nav>` : ""}
        ${plainOthers.length ? `<section class="card"><h2>About</h2>${render(Object.fromEntries(plainOthers))}</section>` : ""}
        ${envs.map(e => {
          const keyed = keyedFor(e);
          const everything = {env: s.data.environments[e], ...Object.fromEntries(keyed)};
          return `<section class="env-block ${envClass(e)}" id="env-${esc(e)}">
            <div class="env-block-head"><h2>${esc(ENV_LABEL[e] || e)}</h2>${ipsBtn(everything, `in ${ENV_LABEL[e] || e}`)}</div>
            <div class="env-block-body">
              ${render(s.data.environments[e])}
              ${keyed.map(([section, mine]) => `<div class="env-sub"><div class="card-head"><h3>${esc(label(section))}</h3>${(n => n.length > 1 ? copyBtn(n.join("\n"), `all ${n.length} IPs`, `Copy ${n.length} IPs`) : "")(ips(mine))}</div>
                ${render(Object.keys(mine).length === 1 && mine[e] !== undefined ? mine[e] : mine)}</div>`).join("")}
            </div></section>`;
        }).join("")}
        ${!envs.length && !awsCard ? `<div class="empty"><strong>No environments in this JSON.</strong></div>` : ""}`;
    } else {
      // JSON & settings: the version history, the current JSON, and deleting the service.
      const {versions} = await call(`/services/${encodeURIComponent(slug)}/history`);
      const v = params.get("v") ? +params.get("v") : null;
      body = `<section class="card"><div class="card-head"><h2>Current JSON (v${s.version})</h2><div class="actions">${copyBtn(JSON.stringify(s.data, null, 2), "the JSON", "Copy JSON")}<a href="${API}/services/${encodeURIComponent(slug)}/versions/${s.version}/download">Download</a></div></div>
        <details${params.get("json") === "1" ? " open" : ""}><summary class="link-button" style="text-decoration:none">Show the JSON</summary><pre class="json">${esc(JSON.stringify(s.data, null, 2))}</pre></details></section>
        <section class="card"><div class="card-head"><div><h2>Version history</h2><p>${versions.length} upload${versions.length === 1 ? "" : "s"}; first on ${esc(when(versions[versions.length - 1]?.uploaded_at))}. Each keeps the exact JSON file that was uploaded.</p></div></div>
        <ol class="timeline">${versions.map(x => `<li id="v${x.version}"${x.version === v ? ' class="focus"' : ""}>
          <div class="tl-head"><strong>v${x.version}</strong>${x.version === s.version ? chip(["Current", "ok"]) : ""}
            <span>Uploaded <strong>${esc(when(x.uploaded_at))}</strong></span>
            <span class="muted mono">${esc(x.filename)}</span>
            <span>${x.version === 1 ? chip([`First upload · ${x.added} values`, "plain"]) : [["added", "ok"], ["removed", "bad"], ["changed", "warn"]].filter(([k]) => x[k]).map(([k, c]) => chip([`${x[k]} ${k}`, c])).join(" ") || chip(["No differences", "plain"])}</span>
            <a href="${API}/services/${encodeURIComponent(slug)}/versions/${x.version}/download">JSON copy</a></div>
          ${x.note ? `<p class="tl-note">${esc(x.note)}</p>` : ""}
          ${x.version === 1 ? `<details><summary class="link-button" style="text-decoration:none">Show the ${x.changes.length} values</summary>${changesTable(x.changes)}</details>`
            : changesTable(x.changes)}</li>`).join("")}</ol></section>
        <details class="card"><summary><strong>Delete service</strong></summary><p class="muted">Deletes this service and its versions from Shared Services. The JSON copies on disk stay.</p>
          <div class="actions"><input type="text" id="confirm" placeholder="Type ${esc(slug)}" aria-label="Type the service id to confirm" style="max-width:220px"><button class="button danger" id="delete" type="button">Delete</button></div><div id="del-error"></div></details>`;
    }
    view.innerHTML = `<a class="back" href="#/">‹ All services</a>
      <div class="head"><div><p class="mono" style="margin:0 0 4px">${esc(slug)}${copyBtn(slug, "the service id")}</p><h1>${esc(s.name)}</h1>
        <p><span class="plat plat-${esc(s.platform)}">${esc(s.platform_label)}</span> ${s.platform === "aws" && s.places.length ? `<span class="acct-list">${s.places.map(p => `<span class="acct"><strong>${esc(p.name || "AWS account")}</strong> <span class="mono">${esc(p.account || "number not set")}</span>${p.account ? copyBtn(p.account, "the account number") : ""}${p.region ? `<span class="svc-zone">${esc(p.region)}</span>` : ""}</span>`).join("")}</span>`
          : s.location ? `<strong>${esc(s.location.replace(/^AWS › /, ""))}</strong>` : `<span class="chip warn">Location not set</span>`}
          <button type="button" class="link-button" id="loc-open">${s.location ? "Change location" : "Assign location"}</button>
          ${s.version ? `· Version ${s.version} · uploaded ${esc(when(s.uploaded_at))}` : "· linked from the AWS config"}${s.data.source_file ? ` · from ${sourceDoc ? `<a href="${API}/documents/${sourceDoc.id}" target="_blank" rel="noopener">${esc(s.data.source_file)}</a>` : esc(s.data.source_file)}` : ""}</p></div>
      </div>
      ${locationCard}
      <section class="docs" aria-label="Documents">
        <strong>Documents</strong>
        ${s.documents.map(d => `<span class="doc"><a href="${API}/documents/${d.id}" target="_blank" rel="noopener" title="${esc(d.note || d.filename)} · ${esc(size(d.bytes))} · added ${esc(when(d.uploaded_at))}">${PDF_ICON}<span>${esc(d.filename)}</span></a><button type="button" class="doc-x" data-doc-remove="${d.id}" aria-label="Remove ${esc(d.filename)}" title="Remove from this service">×</button></span>`).join("")
          || '<span class="muted">No PDF yet.</span>'}
        <label class="button small attach">Attach PDF<input type="file" id="attach" accept=".pdf,application/pdf" multiple hidden></label>
        <span id="doc-msg"></span>
        ${(s.removed_documents || []).length ? `<details class="removed-docs"><summary>Removed PDFs (${s.removed_documents.length})</summary>
          ${s.removed_documents.map(d => `<span class="doc removed">${PDF_ICON}<span>${esc(d.filename)}</span><button type="button" class="button small" data-doc-restore="${d.id}">Restore</button></span>`).join("")}</details>` : ""}
      </section>
      <nav class="tabs" role="tablist"><a role="tab" href="${link({})}" aria-selected="${tab === "details"}">Details${envs.length ? ` · ${envs.length} environment${envs.length === 1 ? "" : "s"}` : ""}</a>
        <a role="tab" href="${link({tab: "json"})}" aria-selected="${tab === "json"}">JSON &amp; settings · ${s.versions.length} version${s.versions.length === 1 ? "" : "s"}</a></nav>
      ${body}`;
    wireSharedFlags();
    const relink = $("#aws-relink");
    if (relink) relink.addEventListener("click", async () => {
      try { await call(`/services/${encodeURIComponent(slug)}/relink`, "POST"); await servicePage(slug, params); }
      catch (e) { showError($("#aws-msg"), e); }
    });
    const addInv = $("#aws-add-inv");
    if (addInv) addInv.addEventListener("click", async () => {
      addInv.disabled = true; addInv.textContent = "Adding…";
      try {
        const q = (s.places.find(p => p.profile) || {}).profile;
        const r = await fetch("/api/aws-inventory/accounts/lookup", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({q})});
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "AWS Inventory could not add them.");
        await servicePage(slug, params);
        $("#aws-msg").innerHTML = `<span class="chip ok">Added ${data.added.length} to AWS Inventory</span>${data.failed.length ? ` <span class="chip warn">${data.failed.length} failed: ${esc(data.failed.map(x => x.profile).join(", "))}</span>` : ""}`;
      } catch (e) { addInv.disabled = false; showError($("#aws-msg"), e); }
    });
    view.querySelectorAll("[data-jump]").forEach(a => a.addEventListener("click", event => {
      event.preventDefault();
      document.getElementById(`env-${a.dataset.jump}`).scrollIntoView({block: "start", behavior: "smooth"});
    }));
    if (tab === "details" && params.get("env") && envs.includes(params.get("env"))) {
      setTimeout(() => document.getElementById(`env-${params.get("env")}`).scrollIntoView({block: "start"}), 50);
    }
    const focus = view.querySelector(".timeline li.focus");
    if (focus) setTimeout(() => focus.scrollIntoView({block: "start", behavior: "smooth"}), 50);
    const locCard = $("#loc-card");
    $("#loc-open").addEventListener("click", () => { locCard.hidden = false; locCard.scrollIntoView({block: "nearest"}); });
    $("#loc-close").addEventListener("click", () => { locCard.hidden = true; });
    $("#attach").addEventListener("change", async event => {
      const box = $("#doc-msg");
      try {
        const added = [];
        for (const file of event.target.files) {
          if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") throw new Error(`${file.name} is not a PDF.`);
          added.push(await upload(`/services/${encodeURIComponent(slug)}/documents?${new URLSearchParams({filename: file.name})}`, file));
        }
        await servicePage(slug, params);
        const dup = added.filter(d => d.duplicate).length;
        $("#doc-msg").innerHTML = `<span class="chip ok">Added ${added.length - dup}</span>${dup ? ` <span class="muted">${dup} already here</span>` : ""}`;
      } catch (e) { showError(box, e); }
    });
    view.querySelectorAll("[data-doc-remove]").forEach(b => b.addEventListener("click", async () => {
      // No pop-up: nothing is erased, so a slip of the mouse is undone with one click.
      try {
        await call(`/documents/${b.dataset.docRemove}`, "DELETE");
        await servicePage(slug, params);
        const name = b.getAttribute("aria-label").replace(/^Remove /, "");
        $("#doc-msg").innerHTML = `<span class="chip warn">Removed ${esc(name)}</span> <button type="button" class="link-button" id="undo-doc">Undo</button>`;
        $("#undo-doc").addEventListener("click", async () => { await call(`/documents/${b.dataset.docRemove}/restore`, "POST"); await servicePage(slug, params); });
      } catch (e) { showError($("#doc-msg"), e); }
    }));
    view.querySelectorAll("[data-doc-restore]").forEach(b => b.addEventListener("click", async () => {
      try { await call(`/documents/${b.dataset.docRestore}/restore`, "POST"); await servicePage(slug, params); }
      catch (e) { showError($("#doc-msg"), e); }
    }));
    const loc = $("#loc");
    const wirePlaces = () => loc.querySelectorAll(".place-row").forEach(row => {
      row.querySelector("[data-place-remove]").onclick = () => { row.remove(); if (!loc.querySelector(".place-row")) addPlace(); };
      row.querySelector("[data-place=account]").oninput = event => {
        const a = awsAccounts.find(x => x.account_id === event.target.value.trim());
        row.querySelector(".place-name").textContent = a ? a.profile : "";
        const region = row.querySelector("[data-place=region]");
        if (a && !region.value && a.regions.length === 1) region.value = a.regions[0];
      };
    });
    const addPlace = () => { $("#place-rows").insertAdjacentHTML("beforeend", placeRow({account: "", region: ""})); wirePlaces(); };
    if (loc) { wirePlaces(); $("#add-place").addEventListener("click", addPlace); }
    if (loc) loc.querySelectorAll("input[data-site]").forEach(el => el.addEventListener("change", () => {
      if (el.checked) loc.querySelectorAll("input[data-site]").forEach(o => { if (o.dataset.site !== el.dataset.site) o.checked = false; });
    }));
    if (loc) loc.querySelectorAll("input[name=platform]").forEach(el => el.addEventListener("change", () => {
      $("#loc-onprem").hidden = loc.platform.value !== "onprem";
      $("#loc-aws").hidden = loc.platform.value !== "aws";
    }));
    if (loc) loc.addEventListener("submit", async e => {
      e.preventDefault();
      let body;
      if (loc.platform.value === "aws") {
        body = {platform: "aws", places: [...loc.querySelectorAll(".place-row")].map(row => ({
          account: row.querySelector("[data-place=account]").value.trim(), region: row.querySelector("[data-place=region]").value.trim()}))
          .filter(p => p.account || p.region)};
      } else {
        const ticked = [...loc.querySelectorAll("input[data-site]:checked")];
        const sites = [...new Set(ticked.map(el => el.dataset.site))];
        if (sites.length > 1) { $("#loc-msg").innerHTML = '<span class="chip warn">Pick zones of one site only</span>'; return; }
        body = {platform: "onprem", site: sites[0] || "", zone: ticked.map(el => el.value).join(",")};
      }
      try {
        await call(`/services/${encodeURIComponent(slug)}/location`, "PUT", body);
        railStatus();
        await servicePage(slug, new URLSearchParams([...params].filter(([k]) => k !== "loc")));
        $("#doc-msg").innerHTML = '<span class="chip ok">Location saved</span>';
      }
      catch (err) { showError($("#loc-msg"), err); }
    });
    const del = $("#delete");
    if (del) del.addEventListener("click", async () => {
      try { await call(`/services/${encodeURIComponent(slug)}?confirm=${encodeURIComponent($("#confirm").value.trim())}`, "DELETE"); location.hash = "#/"; }
      catch (e) { showError($("#del-error"), e); }
    });
  }

  async function route() {
    const [path, query = ""] = location.hash.replace(/^#/, "").split("?");
    const params = new URLSearchParams(query);
    const parts = path.split("/").filter(Boolean);
    const nav = parts[0] === "upload" ? "upload" : parts[0] === "add-aws" ? "add-aws" : "services";
    document.querySelectorAll(".rail a[data-nav]").forEach(a => a.dataset.nav === nav && parts[0] !== "service" ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    markRail();
    try {
      if (parts[0] === "upload") await uploadPage(params);
      else if (parts[0] === "add-aws") await addAwsPage();
      else if (parts[0] === "service" && parts[1]) await servicePage(decodeURIComponent(parts[1]), params);
      else await servicesPage();
    } catch (e) { view.innerHTML = `<div class="error" role="alert">Could not load this page: ${esc(e.message)}. Check that OWL's backend is running.</div>`; }
  }
  // The rail lists every service in folders that fold: platform (On-prem, AWS), then site or account.
  // Folded folders are remembered in this browser. Its search box finds a service by any value it holds.
  function markRail() {
    const parts = location.hash.replace(/^#/, "").split("?")[0].split("/").filter(Boolean);
    const current = parts[0] === "service" ? decodeURIComponent(parts[1] || "") : "";
    document.querySelectorAll("#rail-services a[data-slug]").forEach(a => a.dataset.slug === current ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  }
  const FOLD_KEY = "shared-services:folded";
  const folded = () => { try { return new Set(JSON.parse(localStorage.getItem(FOLD_KEY) || "[]")); } catch { return new Set(); } };
  const setFolded = set => { try { localStorage.setItem(FOLD_KEY, JSON.stringify([...set])); } catch { /* storage off */ } };
  // "API Gateway (APIGW)" reads as "API Gateway" with APIGW as its code.
  const nameParts = name => { const m = name.match(/^(.*?)\s*\(([^)]+)\)\s*$/); return m ? [m[1], m[2]] : [name, ""]; };
  const railItem = (s, extra = "") => {
    const [title, code] = nameParts(s.name);
    const zones = !s.location ? [] : s.platform === "aws" ? [...new Set((s.places || []).some(p => p.profile) ? s.places.map(p => p.env).filter(Boolean) : (s.places || []).flatMap(p => [p.account, p.region]).filter(Boolean))] : s.location.split(" › ")[1].split(" / ");
    return `<a href="#/service/${encodeURIComponent(s.slug)}" data-slug="${esc(s.slug)}" title="${esc(s.name)}${s.location ? " · " + esc(s.location) : ""}">
      <span class="svc-name">${esc(title)}</span>
      <span class="svc-meta"><span class="svc-code">${esc(code || s.slug)}</span>${zones.map(z => `<span class="svc-zone">${esc(z)}</span>`).join("")}</span>${extra}</a>`;
  };
  let railServices = [];
  function drawRail() {
    const closed = folded();
    const platformOf = s => !s.location ? "none" : s.platform === "aws" ? "aws" : "onprem";
    // An AWS service sits under each account it lives in.
    const placesOf = s => s.platform === "aws" ? (s.places.length ? s.places.map(p => p.name ? `${p.name} · ${p.account}` : p.account || "Account not set") : ["Account not set"])
      : [s.location.split(" › ")[0]];
    const platforms = [["onprem", "On-prem"], ["aws", "AWS"], ["none", "Location not set"]];
    const folder = (key, summary, count, inner, cls) => `<details class="${cls}" data-fold="${esc(key)}"${closed.has(key) ? "" : " open"}>
      <summary><span class="chev" aria-hidden="true"></span><span class="grow">${esc(summary)}</span><span class="count">${count}</span></summary>${inner}</details>`;
    $("#rail-services").innerHTML = platforms.map(([p, label]) => {
      const list = railServices.filter(s => platformOf(s) === p).sort((a, b) => a.name.localeCompare(b.name));
      if (!list.length) return "";
      if (p === "none") return folder(p, label, list.length, list.map(s => railItem(s)).join(""), "rail-platform");
      // AWS services linked from the AWS config list their environments as tags; the rest sit under their account.
      const linked = p === "aws" ? list.filter(s => (s.places || []).some(x => x.profile)) : [];
      const manual = list.filter(s => !linked.includes(s));
      const places = [...new Set(manual.flatMap(placesOf))].sort();
      return folder(p, label, list.length, linked.map(s => railItem(s)).join("") + places.map(place => {
        const here = manual.filter(s => placesOf(s).includes(place));
        return folder(`${p}:${place}`, place, here.length, here.map(s => railItem(s)).join(""), "rail-place");
      }).join(""), "rail-platform");
    }).join("");
    $("#rail-services").querySelectorAll("details[data-fold]").forEach(d => d.addEventListener("toggle", event => {
      event.stopPropagation();
      const set = folded();
      d.open ? set.delete(d.dataset.fold) : set.add(d.dataset.fold);
      setFolded(set);
    }));
    markRail();
  }
  let railTimer = null;
  async function railSearch() {
    const q = $("#rail-q").value.trim();
    if (!q) { drawRail(); return; }
    try {
      const {results} = await call(`/search?${new URLSearchParams({q})}`);
      if ($("#rail-q").value.trim() !== q) return;  // typed on meanwhile
      const by = Object.fromEntries(railServices.map(s => [s.slug, s]));
      const terms = q.split(/\s+/).filter(Boolean);
      $("#rail-services").innerHTML = results.length ? `<p class="rail-sub">${results.length} match${results.length === 1 ? "" : "es"}</p>` + results.map(r =>
        railItem(by[r.slug] || {slug: r.slug, name: r.name, location: ""},
          `<span class="svc-hits">${r.matches.map(m => `<span>${hl(m, terms)}</span>`).join("")}${r.more ? `<span class="muted">+${r.more} more</span>` : ""}</span>`)).join("")
        : `<p class="rail-sub">Nothing matches “${esc(q)}”.</p>`;
      markRail();
    } catch { /* keep the list as it is */ }
  }
  const hl = (text, terms) => {
    let html = esc(text);
    for (const t of terms) html = html.replace(new RegExp(esc(t).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"), m => `<mark>${m}</mark>`);
    return html;
  };
  const railStatus = () => call("/services").then(({services}) => {
    $("#rail-status").textContent = `${services.length} service${services.length === 1 ? "" : "s"}`;
    railServices = services;
    if ($("#rail-q").value.trim()) railSearch(); else drawRail();
  }).catch(() => {});
  $("#rail-q").addEventListener("input", () => { clearTimeout(railTimer); railTimer = setTimeout(railSearch, 200); });
  $("#rail-q").addEventListener("keydown", event => { if (event.key === "Escape") { event.target.value = ""; drawRail(); } });
  window.addEventListener("hashchange", () => { route(); railStatus(); window.scrollTo(0, 0); });
  route();
  railStatus();
})();

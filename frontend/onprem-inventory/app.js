"use strict";
// On-prem Inventory: on-prem service details from uploaded JSON (first: DCaaS Attestation Service).
// The latest upload of each service is the source of truth; every upload is a version with a saved
// JSON copy, and a re-upload shows exactly what it adds, removes or changes before it is saved.
// Routes: #/ services, #/upload[?slug=], #/service/<slug>[?env=…|tab=history|tab=json][&v=N].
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
  const envSort = list => [...list].sort((a, b) => (ENV_ORDER.indexOf(a) + 1 || 99) - (ENV_ORDER.indexOf(b) + 1 || 99));
  const envClass = e => ENV_ORDER.includes(e) ? `env env-${e}` : "env";
  const label = k => String(k).replace(/_/g, " ");

  async function call(path, method = "GET", body) {
    const r = await fetch(API + path, {method, cache: "no-store", headers: body ? {"Content-Type": "application/json"} : {}, body: body ? JSON.stringify(body) : undefined});
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : Array.isArray(data.detail) ? data.detail.map(d => d.msg).join("\n") : `${r.status} ${r.statusText}`);
    return data;
  }
  const showError = (box, e) => { box.innerHTML = `<div class="error" role="alert">${esc(e.message)}</div>`; };

  // Any JSON value as readable blocks: objects become boxes, plain lists become chips.
  function render(value) {
    if (Array.isArray(value)) {
      if (!value.length) return '<span class="muted">empty</span>';
      if (value.every(v => v === null || typeof v !== "object")) return `<div class="chips">${value.map(v => `<span class="chip plain mono">${esc(v)}</span>`).join("")}</div>`;
      return value.map((v, i) => `<div class="nest"><h3>Item ${i + 1}</h3>${render(v)}</div>`).join("");
    }
    if (value && typeof value === "object") {
      const plain = Object.entries(value).filter(([, v]) => v === null || typeof v !== "object" || (Array.isArray(v) && v.every(x => x === null || typeof x !== "object")));
      const nested = Object.entries(value).filter(([k]) => !plain.some(([p]) => p === k));
      return `${plain.length ? `<dl class="kv">${plain.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${Array.isArray(v) ? render(v) : `<span class="mono">${esc(v)}</span>`}</dd>`).join("")}</dl>` : ""}
        ${nested.length ? `<div class="grid">${nested.map(([k, v]) => `<div class="nest"><h3>${esc(label(k))}</h3>${render(v)}</div>`).join("")}</div>` : ""}`;
    }
    return `<span class="mono">${esc(value)}</span>`;
  }

  function changesTable(changes) {
    if (!changes.length) return '<p class="muted">No differences.</p>';
    return `<div class="table-box"><table><thead><tr><th>Change</th><th>Where</th><th>Before</th><th>After</th></tr></thead><tbody>
      ${changes.map(c => `<tr class="ch-${c.kind}"><td>${chip(KIND[c.kind])}</td><td class="mono">${esc(c.path)}</td>
        <td class="mono">${c.old == null ? "" : esc(c.old)}</td><td class="mono">${c.new == null ? "" : esc(c.new)}</td></tr>`).join("")}</tbody></table></div>`;
  }
  const countsText = c => `${c.added} added · ${c.removed} removed · ${c.changed} changed`;

  // ------------------------------------------------------------------ pages

  async function servicesPage() {
    const {services} = await call("/services");
    view.innerHTML = `<div class="head"><div><h1>On-prem Inventory</h1><p>Shared services (DAS, AKMS, API Gateway, …) from uploaded JSON. The latest upload of each service is the source of truth.</p></div>
        <div class="actions"><a class="button primary" href="#/upload">Upload JSON</a></div></div>
      ${services.length ? [...new Set(services.map(s => s.location || "No location set"))].sort().map(loc => `<section style="display:flex;flex-direction:column;gap:12px">
        <h2 style="margin:8px 0 0;font-size:17px">${esc(loc)}</h2>
        <div class="grid">${services.filter(s => (s.location || "No location set") === loc).map(s => `<a class="card" href="#/service/${encodeURIComponent(s.slug)}" style="text-decoration:none;color:inherit">
          <div class="card-head"><span class="mono muted">${esc(s.slug)}</span>${chip([`Version ${s.version}`, ""])}</div>
          <h2>${esc(s.name)}</h2>
          <div class="chips">${envSort(s.environments).map(e => `<span class="${envClass(e)} env-mini">${esc(ENV_LABEL[e] || e)}</span>`).join("")}</div>
          <small class="muted">Updated ${esc(when(s.uploaded_at))} · ${s.versions} upload${s.versions === 1 ? "" : "s"}${s.source_file ? " · from " + esc(s.source_file) : ""}</small></a>`).join("")}</div></section>`).join("")
        : `<div class="empty"><strong>No services yet.</strong><span>Upload a service's JSON, for example the DCaaS Attestation Service file.</span><a class="button primary" href="#/upload">Upload JSON</a></div>`}`;
  }

  async function uploadPage(params) {
    const slug = params.get("slug");
    view.innerHTML = `<a class="back" href="${slug ? `#/service/${encodeURIComponent(slug)}` : "#/"}">‹ Back</a>
      <div class="head"><div><h1>Upload JSON</h1><p>Choose the file. You see what it adds, removes or changes before anything is saved.</p></div></div>
      <section class="card"><form id="pick" class="form">
        <label class="drop"><strong>Choose a JSON file</strong><span class="muted">It needs an "application" name and an "environments" object. A file for an existing application becomes its next version.</span>
          <input type="file" name="file" accept=".json,application/json" required></label>
        <label class="field">Note for this version (optional)<input type="text" name="note" placeholder="Where the values come from, e.g. TAD v3 approved 5 Dec"></label>
      </form><div id="result"></div></section>`;
    let pending = null;
    $("#pick").file.addEventListener("change", async event => {
      const file = event.target.files[0];
      const box = $("#result");
      if (!file) return;
      try {
        const text = await file.text();
        pending = {filename: file.name, text};
        const p = await call("/preview", "POST", pending);
        const head = p.status === "new" ? `${chip(["New service", "ok"])} <strong>${esc(p.name)}</strong> will be saved as version 1.`
          : p.status === "identical" ? `${chip(["Identical", "plain"])} This is the same as version ${p.current_version} of <strong>${esc(p.name)}</strong>. Nothing to save.`
          : `${chip(["Changed", "warn"])} <strong>${esc(p.name)}</strong>: ${esc(countsText(p.counts))} compared with version ${p.current_version}.`;
        box.innerHTML = `<div class="hint" style="color:var(--text)">${head}</div>
          <p class="muted" style="margin:0">Environments in the file: ${envSort(p.environments).map(e => esc(ENV_LABEL[e] || e)).join(", ")}</p>
          ${p.status === "changed" ? changesTable(p.changes) : p.status === "new" ? `<details><summary class="link-button" style="text-decoration:none">${p.counts.added} values</summary>${changesTable(p.changes)}</details>` : ""}
          ${p.status !== "identical" ? `<div class="actions"><button type="button" class="button primary" id="save">Save as version ${p.current_version + 1}</button><button type="button" class="button" id="cancel">Cancel</button></div>` : ""}
          <div id="save-error"></div>`;
        const save = $("#save");
        if (save) save.addEventListener("click", async () => {
          save.disabled = true;
          try { const r = await call("/upload", "POST", {...pending, note: $("#pick").note.value}); location.hash = `#/service/${encodeURIComponent(r.slug)}`; }
          catch (e) { showError($("#save-error"), e); save.disabled = false; }
        });
        const cancel = $("#cancel");
        if (cancel) cancel.addEventListener("click", () => route());
      } catch (e) { showError(box, e); }
    });
  }

  async function servicePage(slug, params) {
    const [s, {locations}] = await Promise.all([call(`/services/${encodeURIComponent(slug)}`), call("/locations")]);
    const envs = envSort(Object.keys(s.data.environments || {}));
    const tab = params.get("tab") || "env";
    const env = envs.includes(params.get("env")) ? params.get("env") : envs[0];
    const link = extra => `#/service/${encodeURIComponent(slug)}?` + new URLSearchParams(extra).toString();
    const others = Object.entries(s.data).filter(([k]) => !["application", "source_file", "environments"].includes(k));
    let body = "";
    if (tab === "env" && env) {
      // Top-level sections keyed by environment (firewall_targets.mtf, dns_entries.mtf_ksc) shown with this environment.
      const keyed = others.filter(([, v]) => v && typeof v === "object" && !Array.isArray(v)).map(([section, v]) => {
        const mine = Object.fromEntries(Object.entries(v).filter(([k]) => k === env || (k.startsWith(env + "_") && !envs.includes(k))));
        return [section, mine];
      }).filter(([, mine]) => Object.keys(mine).length);
      const plainOthers = others.filter(([k, v]) => !(v && typeof v === "object" && !Array.isArray(v)));
      body = `<section class="card ${envClass(env)}"><div class="card-head"><h2>${esc(ENV_LABEL[env] || env)}</h2></div>${render(s.data.environments[env])}</section>
        ${keyed.map(([section, mine]) => `<section class="card"><h2>${esc(label(section))} · ${esc(ENV_LABEL[env] || env)}</h2>${render(Object.keys(mine).length === 1 && mine[env] !== undefined ? mine[env] : mine)}</section>`).join("")}
        ${plainOthers.length ? `<section class="card"><h2>About</h2>${render(Object.fromEntries(plainOthers))}</section>` : ""}`;
    } else if (tab === "history") {
      const v = params.get("v") ? +params.get("v") : null;
      const detail = v ? await call(`/services/${encodeURIComponent(slug)}/versions/${v}`) : null;
      body = `<section class="card"><h2>Versions</h2><div class="table-box"><table><thead><tr><th>Version</th><th>Uploaded</th><th>File</th><th>Differences</th><th>Note</th><th></th></tr></thead><tbody>
        ${s.versions.map(x => `<tr${x.version === v ? ' style="background:var(--soft)"' : ""}><td><a href="${link({tab: "history", v: x.version})}">v${x.version}</a>${x.version === s.version ? " " + chip(["Current", "ok"]) : ""}</td>
          <td>${esc(when(x.uploaded_at))}</td><td class="mono">${esc(x.filename)}</td><td>${x.version === 1 ? "First upload" : esc(countsText(x))}</td><td>${esc(x.note)}</td>
          <td><a href="${API}/services/${encodeURIComponent(slug)}/versions/${x.version}/download">JSON copy</a></td></tr>`).join("")}</tbody></table></div></section>
        ${detail ? `<section class="card"><div class="card-head"><h2>v${detail.version}: what changed</h2><small class="muted mono" title="${esc(detail.sha256)}">sha256 ${esc(detail.sha256.slice(0, 12))}…</small></div>
          ${detail.version === 1 ? `<details><summary class="link-button" style="text-decoration:none">${detail.changes.length} values in the first upload</summary>${changesTable(detail.changes)}</details>` : changesTable(detail.changes)}</section>` : ""}`;
    } else {
      body = `<section class="card"><div class="card-head"><h2>Current JSON (v${s.version})</h2><a href="${API}/services/${encodeURIComponent(slug)}/versions/${s.version}/download">Download</a></div>
        <pre class="json">${esc(JSON.stringify(s.data, null, 2))}</pre></section>
        <section class="card"><h2>Location</h2><p class="muted" style="margin:0">The on-prem site and zones this service lives in (one or more). BMC Helix checks a project includes at least one of them.</p>
          <form id="loc" style="display:flex;flex-direction:column;gap:14px;margin-top:12px">${locations.map(l => `<fieldset><legend>${esc(l.label)}</legend><div class="toggles">
            ${l.zones.map(z => `<label class="toggle"><input type="checkbox" data-site="${esc(l.site)}" value="${esc(z)}"${s.site === l.site && (s.zones || []).includes(z) ? " checked" : ""}>${esc(z)}</label>`).join("")}</div></fieldset>`).join("")}
            <div class="actions"><button class="button" type="submit">Save location</button><span id="loc-msg"></span></div></form></section>
        <details class="card"><summary><strong>Delete service</strong></summary><p class="muted">Deletes this service and its versions from On-prem Inventory. The JSON copies on disk stay.</p>
          <div class="actions"><input type="text" id="confirm" placeholder="Type ${esc(slug)}" aria-label="Type the service id to confirm" style="max-width:220px"><button class="button danger" id="delete" type="button">Delete</button></div><div id="del-error"></div></details>`;
    }
    view.innerHTML = `<a class="back" href="#/">‹ All services</a>
      <div class="head"><div><p class="mono" style="margin:0 0 4px">${esc(slug)}</p><h1>${esc(s.name)}</h1>
        <p>${s.location ? `<strong>${esc(s.location)}</strong> · ` : ""}Version ${s.version} · updated ${esc(when(s.uploaded_at))}${s.data.source_file ? " · from " + esc(s.data.source_file) : ""}</p></div>
        <div class="actions"><a class="button primary" href="#/upload?slug=${encodeURIComponent(slug)}">Upload new version</a></div></div>
      <nav class="tabs" role="tablist">${envs.map(e => `<a role="tab" href="${link({env: e})}" aria-selected="${tab === "env" && e === env}">${esc(ENV_LABEL[e] || e)}</a>`).join("")}
        <a role="tab" href="${link({tab: "history"})}" aria-selected="${tab === "history"}">History · ${s.versions.length}</a>
        <a role="tab" href="${link({tab: "json"})}" aria-selected="${tab === "json"}">JSON &amp; settings</a></nav>
      ${body}`;
    const loc = $("#loc");
    if (loc) loc.querySelectorAll("input[data-site]").forEach(el => el.addEventListener("change", () => {
      if (el.checked) loc.querySelectorAll("input[data-site]").forEach(o => { if (o.dataset.site !== el.dataset.site) o.checked = false; });
    }));
    if (loc) loc.addEventListener("submit", async e => {
      e.preventDefault();
      const ticked = [...loc.querySelectorAll("input[data-site]:checked")];
      const sites = [...new Set(ticked.map(el => el.dataset.site))];
      if (sites.length > 1) { $("#loc-msg").innerHTML = '<span class="chip warn">Pick zones of one site only</span>'; return; }
      const site = sites[0] || "", zone = ticked.map(el => el.value).join(",");
      try { await call(`/services/${encodeURIComponent(slug)}/location`, "PUT", {site, zone}); $("#loc-msg").innerHTML = '<span class="chip ok">Saved</span>'; }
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
    const nav = parts[0] === "upload" ? "upload" : "services";
    document.querySelectorAll(".rail a[data-nav]").forEach(a => a.dataset.nav === nav ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    try {
      if (parts[0] === "upload") await uploadPage(params);
      else if (parts[0] === "service" && parts[1]) await servicePage(decodeURIComponent(parts[1]), params);
      else await servicesPage();
    } catch (e) { view.innerHTML = `<div class="error" role="alert">Could not load this page: ${esc(e.message)}. Check that OWL's backend is running.</div>`; }
  }
  const railStatus = () => call("/services").then(d => { $("#rail-status").textContent = `${d.services.length} service${d.services.length === 1 ? "" : "s"}`; }).catch(() => {});
  window.addEventListener("hashchange", () => { route(); railStatus(); window.scrollTo(0, 0); });
  route();
  railStatus();
})();

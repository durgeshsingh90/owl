"use strict";
// Shared Services: on-prem and AWS shared services from uploaded JSON (first: DCaaS Attestation Service).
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

  // Copy buttons: any element with data-copy copies its text (one click, no selection needed).
  const ICON = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="5" y="5" width="9" height="9" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M3.5 10.5h-.3A1.2 1.2 0 0 1 2 9.3V3.2A1.2 1.2 0 0 1 3.2 2h6.1a1.2 1.2 0 0 1 1.2 1.2v.3" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const copyable = v => v !== null && v !== "" && (typeof v === "string" || typeof v === "number");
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
    const ok = await copyText(btn.dataset.copy);
    btn.classList.add(ok ? "done" : "failed");
    setTimeout(() => btn.classList.remove("done", "failed"), 1200);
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

  async function servicesPage() {
    const [{services}, {uploads}] = await Promise.all([call("/services"), call("/recent?limit=15")]);
    const order = s => !s.location ? 2 : s.platform === "aws" ? 1 : 0;
    const locs = [...new Map(services.map(s => [s.location || "No location set", order(s)])).entries()].sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0]));
    view.innerHTML = `<div class="head"><div><h1>Shared Services</h1><p>Shared services on-prem (DAS, AKMS, API Gateway, …) and in AWS, from uploaded JSON. The latest upload of each service is the source of truth.</p></div>
        <div class="actions"><a class="button primary" href="#/upload">Upload JSON</a></div></div>
      ${services.length ? locs.map(([loc, o], i) => `${i === 0 || locs[i - 1][1] !== o ? `<h2 class="platform-title">${["On-prem", "AWS", "Location not set"][o]} <span class="count">${services.filter(s => order(s) === o).length}</span></h2>` : ""}<section style="display:flex;flex-direction:column;gap:12px">
        ${o === 2 ? "" : `<h3 style="margin:4px 0 0;font-size:15px;color:var(--muted)">${esc(loc.replace(/^AWS › /, ""))}</h3>`}
        <div class="grid">${services.filter(s => (s.location || "No location set") === loc).map(s => `<a class="card" href="#/service/${encodeURIComponent(s.slug)}" style="text-decoration:none;color:inherit">
          <div class="card-head"><span class="mono muted">${esc(s.slug)}</span>${chip([`Version ${s.version}`, ""])}</div>
          <h2>${esc(s.name)}</h2>
          <div class="chips">${envSort(s.environments).map(e => `<span class="${envClass(e)} env-mini">${esc(ENV_LABEL[e] || e)}</span>`).join("")}</div>
          <small class="muted">Uploaded ${esc(when(s.uploaded_at))} · ${s.versions} upload${s.versions === 1 ? "" : "s"}${s.source_file ? " · from " + esc(s.source_file) : ""}</small></a>`).join("")}</div></section>`).join("")
        : `<div class="empty"><strong>No services yet.</strong><span>Upload a service's JSON, for example the DCaaS Attestation Service file.</span><a class="button primary" href="#/upload">Upload JSON</a></div>`}
      ${uploads.length ? `<section class="card"><h2>Recent uploads</h2><div class="table-box"><table><thead><tr><th>Uploaded</th><th>Service</th><th>Version</th><th>What changed</th><th>File</th><th>Note</th></tr></thead><tbody>
        ${uploads.map(u => `<tr><td style="white-space:nowrap">${esc(when(u.uploaded_at))}</td><td><a href="#/service/${encodeURIComponent(u.slug)}?tab=history&v=${u.version}">${esc(u.name)}</a></td>
          <td>v${u.version}</td><td>${u.version === 1 ? "First upload" : esc(countsText(u))}</td><td class="mono">${esc(u.filename)}</td><td>${esc(u.note)}</td></tr>`).join("")}</tbody></table></div></section>` : ""}`;
  }

  // One or many files: each is previewed (new, changed, identical, or an error) before anything is saved.
  async function uploadPage(params) {
    view.innerHTML = `<div class="head"><div><h1>Upload JSON</h1><p>Drop one file or all of them at once. Each file is matched to its service by its application name, so OWL tells you whether it is new, unchanged, or exactly what changed, before anything is saved.</p></div></div>
      <section class="card"><form id="pick" class="form">
        <label class="drop" id="drop"><strong>Choose or drop JSON files</strong><span class="muted">One file per service, each with an "application" name and an "environments" object. A file for an existing service becomes its next version.</span>
          <input type="file" name="file" accept=".json,application/json" multiple required></label>
        <div class="form-row">
          <label class="field">New services are<select name="platform"><option value="">Read from each file (AWS when it names an AWS account or region)</option><option value="onprem">On-prem</option><option value="aws">AWS</option></select></label>
          <label class="field">Note for these versions (optional)<input type="text" name="note" placeholder="Where the values come from, e.g. TADs approved 5 Dec"></label>
        </div>
      </form><div id="result"></div></section>`;
    const box = $("#result");
    let pending = [], previews = [];

    const headline = p => p.status === "new" ? `${chip(["New service", "ok"])} version 1`
      : p.status === "identical" ? `${chip(["Identical", "plain"])} same as v${p.current_version}`
      : `${chip(["Changed", "warn"])} ${esc(countsText(p.counts))} vs v${p.current_version}`;

    function show() {
      const ok = previews.filter(p => p.ok), bad = previews.filter(p => !p.ok);
      const saving = ok.filter(p => p.status !== "identical");
      const one = previews.length === 1;
      box.innerHTML = `${bad.length ? `<div class="error" role="alert">${bad.length} of ${previews.length} file${previews.length === 1 ? "" : "s"} can't be saved and ${bad.length === 1 ? "is" : "are"} left out. Fix ${bad.length === 1 ? "it" : "them"} and upload again; the others can be saved now.</div>` : ""}
        <div class="table-box"><table><thead><tr><th>Save</th><th>File</th><th>Service</th><th>Platform</th><th>Result</th><th>Environments</th></tr></thead><tbody>
        ${previews.map((p, i) => `<tr><td><input type="checkbox" data-i="${i}" aria-label="Save ${esc(p.filename)}"${p.ok && p.status !== "identical" ? " checked" : " disabled"}></td>
          <td class="mono">${esc(p.filename)}</td><td>${p.slug ? `<strong>${esc(p.name || p.slug)}</strong> <small class="muted mono">${esc(p.slug)}</small>` : "—"}</td>
          <td>${p.ok ? `<span class="plat plat-${esc(p.platform)}">${p.platform === "aws" ? "AWS" : "On-prem"}</span>${p.status === "new" ? "" : ' <small class="muted">as before</small>'}` : ""}</td>
          <td>${p.ok ? headline(p) : `${chip(["Error", "bad"])} ${esc(p.error)}`}</td>
          <td>${p.ok ? envSort(p.environments).map(e => esc(ENV_LABEL[e] || e)).join(", ") : ""}</td></tr>`).join("")}</tbody></table></div>
        ${ok.filter(p => p.changes.length).map(p => `<details${one && p.status === "changed" ? " open" : ""}><summary class="link-button" style="text-decoration:none">${esc(p.name)}: ${p.status === "new" ? `${p.counts.added} values` : esc(countsText(p.counts))}</summary>${changesTable(p.changes)}</details>`).join("")}
        ${saving.length ? `<div class="actions"><button type="button" class="button primary" id="save"></button><button type="button" class="button" id="cancel">Cancel</button></div>`
          : `<p class="muted">${bad.length ? "" : "Nothing to save: every file is identical to the current version."}</p>`}
        <div id="save-error"></div>`;
      const boxes = [...box.querySelectorAll("input[data-i]")];
      const save = $("#save");
      const label = () => {
        const n = boxes.filter(b => b.checked).length;
        if (!save) return;
        save.disabled = !n;
        save.textContent = one && saving.length ? `Save as version ${saving[0].current_version + 1}` : `Save ${n} service${n === 1 ? "" : "s"}`;
      };
      boxes.forEach(b => b.addEventListener("change", label));
      label();
      if (save) save.addEventListener("click", async () => {
        const chosen = boxes.filter(b => b.checked).map(b => pending[Number(b.dataset.i)]);
        save.disabled = true;
        try {
          const {files} = await call("/upload-batch", "POST", {files: chosen, note: $("#pick").note.value, platform: $("#pick").platform.value});
          const saved = files.filter(f => f.saved);
          if (saved.length === 1) { location.hash = `#/service/${encodeURIComponent(saved[0].slug)}`; return; }
          box.innerHTML = `<div class="hint" style="color:var(--text)">${chip(["Saved", "ok"])} ${saved.length} service${saved.length === 1 ? "" : "s"}.</div>
            <div class="table-box"><table><thead><tr><th>Service</th><th>Version</th><th>From</th></tr></thead><tbody>
            ${saved.map(f => `<tr><td><a href="#/service/${encodeURIComponent(f.slug)}">${esc(f.name)}</a></td><td>v${f.version}</td><td class="mono">${esc(f.filename)}</td></tr>`).join("")}</tbody></table></div>
            <div class="actions"><a class="button primary" href="#/">All services</a></div>`;
        } catch (e) { showError($("#save-error"), e); label(); }
      });
      const cancel = $("#cancel");
      if (cancel) cancel.addEventListener("click", () => route());
    }

    async function pick(list) {
      const files = [...list].filter(f => /\.json$/i.test(f.name) || f.type === "application/json");
      if (!files.length) { showError(box, new Error("Choose .json files.")); return; }
      box.innerHTML = '<p class="muted">Checking…</p>';
      try {
        pending = await Promise.all(files.map(async f => ({filename: f.name, text: await f.text()})));
        previews = (await call("/preview-batch", "POST", {files: pending, platform: $("#pick").platform.value})).files;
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
      body = `<section class="card ${envClass(env)}"><div class="card-head"><h2>${esc(ENV_LABEL[env] || env)}</h2>${(n => n.length ? copyBtn(n.join("\n"), `all ${n.length} IPs in ${ENV_LABEL[env] || env}`, `Copy ${n.length} IPs`) : "")(ips(s.data.environments[env]))}</div>${render(s.data.environments[env])}</section>
        ${keyed.map(([section, mine]) => `<section class="card"><div class="card-head"><h2>${esc(label(section))} · ${esc(ENV_LABEL[env] || env)}</h2>${(n => n.length > 1 ? copyBtn(n.join("\n"), `all ${n.length} IPs`, `Copy ${n.length} IPs`) : "")(ips(mine))}</div>${render(Object.keys(mine).length === 1 && mine[env] !== undefined ? mine[env] : mine)}</section>`).join("")}
        ${plainOthers.length ? `<section class="card"><h2>About</h2>${render(Object.fromEntries(plainOthers))}</section>` : ""}`;
    } else if (tab === "history") {
      // Every version, newest first: when it was uploaded, from which file, and exactly what it changed.
      const {versions} = await call(`/services/${encodeURIComponent(slug)}/history`);
      const v = params.get("v") ? +params.get("v") : null;
      body = `<section class="card"><div class="card-head"><div><h2>Version history</h2><p>${versions.length} upload${versions.length === 1 ? "" : "s"}; first on ${esc(when(versions[versions.length - 1]?.uploaded_at))}. Each keeps the exact JSON file that was uploaded.</p></div></div>
        <ol class="timeline">${versions.map(x => `<li id="v${x.version}"${x.version === v ? ' class="focus"' : ""}>
          <div class="tl-head"><strong>v${x.version}</strong>${x.version === s.version ? chip(["Current", "ok"]) : ""}
            <span>Uploaded <strong>${esc(when(x.uploaded_at))}</strong></span>
            <span class="muted mono">${esc(x.filename)}</span>
            <span>${x.version === 1 ? chip([`First upload · ${x.added} values`, "plain"]) : [["added", "ok"], ["removed", "bad"], ["changed", "warn"]].filter(([k]) => x[k]).map(([k, c]) => chip([`${x[k]} ${k}`, c])).join(" ") || chip(["No differences", "plain"])}</span>
            <a href="${API}/services/${encodeURIComponent(slug)}/versions/${x.version}/download">JSON copy</a></div>
          ${x.note ? `<p class="tl-note">${esc(x.note)}</p>` : ""}
          ${x.version === 1 ? `<details><summary class="link-button" style="text-decoration:none">Show the ${x.changes.length} values</summary>${changesTable(x.changes)}</details>`
            : changesTable(x.changes)}</li>`).join("")}</ol></section>`;
    } else {
      body = `<section class="card"><div class="card-head"><h2>Current JSON (v${s.version})</h2><div class="actions">${copyBtn(JSON.stringify(s.data, null, 2), "the JSON", "Copy JSON")}<a href="${API}/services/${encodeURIComponent(slug)}/versions/${s.version}/download">Download</a></div></div>
        <pre class="json">${esc(JSON.stringify(s.data, null, 2))}</pre></section>
        <section class="card"><h2>Platform and location</h2><p class="muted" style="margin:0">On-prem: the site and zones it lives in (one or more); BMC Helix checks a project includes at least one of them. AWS: the account and region it lives in.</p>
          <form id="loc" style="display:flex;flex-direction:column;gap:14px;margin-top:12px">
            <div class="segmented" role="radiogroup" aria-label="Platform">${[["onprem", "On-prem"], ["aws", "AWS"]].map(([k, l]) => `<label><input type="radio" name="platform" value="${k}"${s.platform === k ? " checked" : ""}> ${l}</label>`).join("")}</div>
            <div id="loc-onprem"${s.platform === "aws" ? " hidden" : ""} style="display:flex;flex-direction:column;gap:14px">${locations.map(l => `<fieldset><legend>${esc(l.label)}</legend><div class="toggles">
              ${l.zones.map(z => `<label class="toggle"><input type="checkbox" data-site="${esc(l.site)}" value="${esc(z)}"${s.platform !== "aws" && s.site === l.site && (s.zones || []).includes(z) ? " checked" : ""}>${esc(z)}</label>`).join("")}</div></fieldset>`).join("")}</div>
            <div id="loc-aws" class="form-row"${s.platform === "aws" ? "" : " hidden"}>
              <label class="field">AWS account<input type="text" name="account" list="aws-accounts" class="mono" value="${esc(s.account || "")}" placeholder="12-digit account number">
                <datalist id="aws-accounts">${awsAccounts.map(a => `<option value="${esc(a.account_id)}">${esc(a.profile || "")}</option>`).join("")}</datalist></label>
              <label class="field">Region<input type="text" name="region" list="aws-regions" class="mono" value="${esc(s.region || "")}" placeholder="us-east-1">
                <datalist id="aws-regions">${[...new Set(awsAccounts.flatMap(a => a.regions))].map(r => `<option value="${esc(r)}">`).join("")}</datalist></label>
            </div>
            <div class="actions"><button class="button" type="submit">Save</button><span id="loc-msg"></span></div></form></section>
        <details class="card"><summary><strong>Delete service</strong></summary><p class="muted">Deletes this service and its versions from Shared Services. The JSON copies on disk stay.</p>
          <div class="actions"><input type="text" id="confirm" placeholder="Type ${esc(slug)}" aria-label="Type the service id to confirm" style="max-width:220px"><button class="button danger" id="delete" type="button">Delete</button></div><div id="del-error"></div></details>`;
    }
    view.innerHTML = `<a class="back" href="#/">‹ All services</a>
      <div class="head"><div><p class="mono" style="margin:0 0 4px">${esc(slug)}${copyBtn(slug, "the service id")}</p><h1>${esc(s.name)}</h1>
        <p>${s.location ? `<strong>${esc(s.location)}</strong> · ` : ""}Version ${s.version} · uploaded ${esc(when(s.uploaded_at))}${s.data.source_file ? " · from " + esc(s.data.source_file) : ""}</p></div>
</div>
      <nav class="tabs" role="tablist">${envs.map(e => `<a role="tab" href="${link({env: e})}" aria-selected="${tab === "env" && e === env}">${esc(ENV_LABEL[e] || e)}</a>`).join("")}
        <a role="tab" href="${link({tab: "history"})}" aria-selected="${tab === "history"}">History · ${s.versions.length}</a>
        <a role="tab" href="${link({tab: "json"})}" aria-selected="${tab === "json"}">JSON &amp; settings</a></nav>
      ${body}`;
    const focus = view.querySelector(".timeline li.focus");
    if (focus) setTimeout(() => focus.scrollIntoView({block: "start", behavior: "smooth"}), 50);
    const loc = $("#loc");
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
        body = {platform: "aws", account: loc.account.value.trim(), region: loc.region.value.trim()};
      } else {
        const ticked = [...loc.querySelectorAll("input[data-site]:checked")];
        const sites = [...new Set(ticked.map(el => el.dataset.site))];
        if (sites.length > 1) { $("#loc-msg").innerHTML = '<span class="chip warn">Pick zones of one site only</span>'; return; }
        body = {platform: "onprem", site: sites[0] || "", zone: ticked.map(el => el.value).join(",")};
      }
      try { await call(`/services/${encodeURIComponent(slug)}/location`, "PUT", body); $("#loc-msg").innerHTML = '<span class="chip ok">Saved</span>'; railStatus(); }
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
    document.querySelectorAll(".rail a[data-nav]").forEach(a => a.dataset.nav === nav && parts[0] !== "service" ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    markRail();
    try {
      if (parts[0] === "upload") await uploadPage(params);
      else if (parts[0] === "service" && parts[1]) await servicePage(decodeURIComponent(parts[1]), params);
      else await servicesPage();
    } catch (e) { view.innerHTML = `<div class="error" role="alert">Could not load this page: ${esc(e.message)}. Check that OWL's backend is running.</div>`; }
  }
  // The rail lists every service, grouped by location, so any of them is one click away.
  function markRail() {
    const parts = location.hash.replace(/^#/, "").split("?")[0].split("/").filter(Boolean);
    const current = parts[0] === "service" ? decodeURIComponent(parts[1] || "") : "";
    document.querySelectorAll("#rail-services a").forEach(a => a.dataset.slug === current ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  }
  const railStatus = () => call("/services").then(({services}) => {
    $("#rail-status").textContent = `${services.length} service${services.length === 1 ? "" : "s"}`;
    // Grouped by platform and place: "On-prem · US Traditional", "AWS · shared-network-prod".
    const groupOf = s => !s.location ? [9, "Location not set"] : s.platform === "aws"
      ? [1, `AWS · ${s.account_name || s.account || "account not set"}`] : [0, `On-prem · ${s.location.split(" › ")[0]}`];
    const groups = {}, rank = {};
    services.forEach(s => { const [r, g] = groupOf(s); rank[g] = r; (groups[g] ||= []).push(s); });
    // "API Gateway (APIGW)" reads as "API Gateway" with APIGW as its code.
    const parts = name => { const m = name.match(/^(.*?)\s*\(([^)]+)\)\s*$/); return m ? [m[1], m[2]] : [name, ""]; };
    $("#rail-services").innerHTML = Object.entries(groups).sort(([a], [b]) => rank[a] - rank[b] || a.localeCompare(b))
      .map(([site, list]) => `<div class="rail-site"><p class="rail-sub"><span>${esc(site)}</span><span class="count">${list.length}</span></p>
        ${list.sort((a, b) => a.name.localeCompare(b.name)).map(s => {
          const [title, code] = parts(s.name);
          const zones = !s.location ? [] : s.platform === "aws" ? [s.region].filter(Boolean) : s.location.split(" › ")[1].split(" / ");
          return `<a href="#/service/${encodeURIComponent(s.slug)}" data-slug="${esc(s.slug)}" title="${esc(s.name)}${s.location ? " · " + esc(s.location) : ""}">
            <span class="svc-name">${esc(title)}</span>
            <span class="svc-meta"><span class="svc-code">${esc(code || s.slug)}</span>${zones.map(z => `<span class="svc-zone">${esc(z)}</span>`).join("")}</span></a>`;
        }).join("")}</div>`).join("");
    markRail();
  }).catch(() => {});
  window.addEventListener("hashchange", () => { route(); railStatus(); window.scrollTo(0, 0); });
  route();
  railStatus();
})();

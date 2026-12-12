"use strict";
// BMC Helix: prepare Smart IT change records for approved patterns, Dev → Stage → MTF → Prod,
// and track every change number raised. Data comes from /api/bmc-helix (its own database,
// plus the AWS Inventory database for account details). Pages are hash routes:
// #/ projects, #/new, #/project/<id>[?env=dev], #/project/<id>/edit,
// #/changes?view=env|project&status=&q=, #/patterns?tab=aws|azure|onprem, #/connections.
(() => {
  const $ = selector => document.querySelector(selector);
  const view = $("#view");
  const API = "/api/bmc-helix";

  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const words = text => String(text || "").trim() ? String(text).trim().split(/\s+/).length : 0;
  const ENV_LABEL = {dev: "Dev", stage: "Stage", mtf: "MTF", prod: "Prod"};
  const ENV_TITLE = {dev: "Development", stage: "Staging", mtf: "MTF", prod: "Production"};
  const ENVS = ["dev", "stage", "mtf", "prod"];
  const STATUS = {pending_approval: ["Pending approval", "warn"], scheduled: ["Scheduled", ""], implemented: ["Implemented", "warn"],
    closed: ["Closed", "ok"], cancelled: ["Cancelled", "plain"], failed: ["Failed", "bad"]};
  const STATE = {done: ["Done", "ok"], raised: ["Raised", ""], ready: ["Ready", "ready"], blocked: ["Blocked", "warn"], waiting: ["Account pending", "plain"], out_of_scope: ["Not in scope", "plain"]};
  const CHECK = {pass: ["Passed", "ok"], fail: ["Failed", "bad"], warn: ["Warning", "warn"]};
  const RULE_TYPE = {required: "Required", format: "Format", check: "Check", prerequisite: "Prerequisite", process_step: "Process step"};
  const CHECKED_AT = {discovery: "Discovery", excel: "Excel", before_raise: "Before raise", after_change: "After change"};

  const chip = ([text, kind]) => `<span class="chip ${kind}">${esc(text)}</span>`;
  const statusChip = s => chip(STATUS[s] || [s, "plain"]);
  const envBadge = env => `<span class="env env-${env} env-badge">${esc(ENV_LABEL[env] || env)}</span>`;
  const envMini = (env, text) => `<span class="env env-${env} env-mini">${esc(text)}</span>`;
  const when = value => {
    if (!value) return "—";
    const date = new Date(value.length === 16 ? value + ":00" : value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString(undefined, {weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"});
  };
  const day = value => {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"});
  };
  const windowText = c => c.window_start ? `${when(c.window_start)}${c.window_end ? " – " + new Date(c.window_end.length === 16 ? c.window_end + ":00" : c.window_end).toLocaleTimeString(undefined, {hour: "2-digit", minute: "2-digit"}) : ""}` : "Not scheduled";
  const crqLink = c => c.url ? `<a class="mono" style="white-space:nowrap" href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.crq)} ↗</a>` : `<span class="mono">${esc(c.crq)}</span>`;

  async function call(path, method = "GET", body = undefined) {
    const response = await fetch(API + path, {method, cache: "no-store",
      headers: body === undefined ? {} : {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data.detail;
      let message = `${response.status} ${response.statusText}`;
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail)) message = detail.map(d => `${(d.loc || []).slice(1).join(" › ")}: ${d.msg}`).join("\n");
      else if (detail && detail.message) message = [detail.message, ...(detail.errors || [])].join("\n");
      throw new Error(message);
    }
    return data;
  }

  let catalog = null;
  async function getCatalog(fresh = false) {
    if (!catalog || fresh) catalog = await call("/catalog");
    return catalog;
  }

  function failed(error) {
    view.innerHTML = `<div class="error" role="alert">Could not load this page: ${esc(error.message)}. Check that OWL's backend is running.</div>`;
  }

  function showError(box, error) {
    box.innerHTML = `<div class="error" role="alert">${esc(error.message)}</div>`;
    box.scrollIntoView({block: "nearest"});
  }

  // ------------------------------------------------------------------ projects

  // One project with everything the project form holds, read-only; the buttons open it or edit it.
  function projectCard(p, data) {
    const d = p.details || {};
    const names = data.service_names || {}, siteLabel = data.zone_labels || {};
    const dash = '<span class="muted">-</span>';
    const val = v => String(v || "").trim() ? esc(v) : dash;
    const row = (label, html) => `<div class="kv"><dt>${esc(label)}</dt><dd>${html}</dd></div>`;
    const list = items => items.length ? items.map(x => `<span class="chip plain">${esc(x)}</span>`).join(" ") : dash;
    const scope = way => {
      const L = d[way] || {services: [], zones: []};
      const svc = L.services.map(s => names[s] || s), zones = L.zones.map(z => `${siteLabel[z.site] || z.site} ${z.zone}`);
      return list([...svc, ...zones]);
    };
    const accounts = ["aws", "azure"].filter(c => (d.clouds || []).includes(c)).map(c => {
      const rows = (d.cloud_accounts || []).filter(a => a.cloud === c);
      return rows.length ? `<div class="table-box"><table><thead><tr><th>${c === "aws" ? "AWS" : "Azure"}</th><th>Account / subscription</th><th>Region</th><th>VPC / VNet</th></tr></thead><tbody>${rows.map(a =>
        `<tr><td>${envBadge(a.env)}</td><td>${a.account_name ? esc(a.account_name) + " " : ""}<span class="mono">${esc(a.account_id) || "-"}</span></td><td>${val(a.region)}</td><td class="mono">${val(a.network_id)}</td></tr>`).join("")}</tbody></table></div>` : "";
    }).join("");
    const assets = (d.tech_assets || []).length ? `<div class="table-box"><table><thead><tr><th>Tech asset</th><th>Name</th><th>Owner</th><th>UUID</th><th>TAT</th></tr></thead><tbody>${d.tech_assets.map(a =>
      `<tr><td class="mono">${esc(a.asset_id)}</td><td>${val(a.name)}</td><td>${val(a.owner)}</td><td class="mono">${val(a.uuid)}</td><td class="mono">${val(a.tat)}</td></tr>`).join("")}</tbody></table></div>` : dash;
    const daus = (d.deployable_assets || []).length ? `<div class="table-box"><table><thead><tr><th>Tech asset</th><th>Deployable asset</th><th>UUID (dauuid)</th><th>AKMS</th><th>DCaaS attestation</th></tr></thead><tbody>${d.deployable_assets.map(x =>
      `<tr><td class="mono">${esc(x.tech_asset)}</td><td>${val(x.name)}</td><td class="mono">${val(x.uuid)}</td><td>${"AKMS" in (x.services || {}) ? esc(x.services.AKMS || "yes") : dash}</td><td>${"DCaaS" in (x.services || {}) ? "443" : dash}</td></tr>`).join("")}</tbody></table></div>` : dash;
    const text = (label, v) => String(v || "").trim() ? `<details class="kv-text"><summary>${esc(label)}</summary><p style="white-space:pre-wrap;margin:6px 0 0">${esc(v)}</p></details>` : "";
    return `<section class="card project-card">
      <div class="card-head"><div><h2 style="margin:0"><a href="#/project/${p.id}">${esc(p.name)}</a></h2>
        <p class="muted" style="margin:2px 0 0"><span class="mono">${esc(p.code)}</span>${p.owner ? " · " + esc(p.owner) : ""} · updated ${day(p.updated_at)}</p></div>
        <div class="actions"><a class="button small" href="#/project/${p.id}">Open</a><a class="button small" href="#/project/${p.id}/edit">Edit</a></div></div>
      <dl class="kv-grid">
        ${row("Use case", p.use_case ? `<strong class="mono">${esc(p.use_case)}</strong> ${esc(p.use_case_name)}` : '<span class="muted">Not chosen</span>')}
        ${row("Program", val(d.program_name))}${row("Product", val(d.product_name))}${row("Product type", val(d.product_type))}
        ${row("Product ID", `<span class="mono">${val(d.product_id)}</span>`)}${row("Product UUID", `<span class="mono">${val(d.product_uuid)}</span>`)}
        ${row("Jira feature", `<span class="mono">${val(d.jira_feature)}</span>`)}${row("Reference", val(d.reference))}${row("Change owner", val(d.change_owner))}
        ${row("Environments", list((d.envs || []).map(e => ENV_LABEL[e] || e)))}${row("Clouds", list((d.clouds || []).map(c => ({aws: "AWS", azure: "Azure", onprem: "On-prem"})[c] || c)))}
        ${row("Ingress scope", scope("ingress"))}${row("Egress scope", scope("egress"))}
      </dl>
      ${text("Summary", d.summary)}${text("Description", d.description)}${text("Justification", d.justification)}
      <h3 class="kv-h">Cloud accounts</h3>${accounts || dash}
      <h3 class="kv-h">Tech assets</h3>${assets}
      <h3 class="kv-h">Deployable assets</h3>${daus}
    </section>`;
  }

  async function projectsPage() {
    const [data, overview] = await Promise.all([call("/projects"), call("/overview")]);
    const counts = overview.changes || {};
    const open = (counts.pending_approval || 0) + (counts.scheduled || 0) + (counts.implemented || 0);
    view.innerHTML = `
      <div class="head"><div><h1>Projects</h1><p>Each project moves one approved pattern through Dev, Stage, MTF and Prod.</p></div>
        <div class="actions"><a class="button primary" href="#/new">New project</a></div></div>
      <div class="tiles">
        <div class="tile"><span>Projects</span><strong>${overview.projects}</strong></div>
        <div class="tile"><span>Changes open</span><strong>${open}</strong></div>
        <div class="tile"><span>Scheduled next 7 days</span><strong>${overview.scheduled_next_7_days}</strong></div>
        <div class="tile"><span>Changes closed</span><strong>${counts.closed || 0}</strong></div>
      </div>
      ${data.projects.length ? data.projects.map(p => projectCard(p, data)).join("")
      : `<div class="empty"><strong>No projects yet.</strong><span>Create one to start preparing changes.</span><a class="button primary" href="#/new">New project</a></div>`}`;
  }

  // ------------------------------------------------------------------ project form

  const blankProject = () => ({name: "", program_name: "", product_name: "", product_type: "", product_id: "", product_uuid: "", jira_feature: "",
    use_case: "", reference: "", change_owner: "", summary: "", description: "", justification: "",
    envs: ["dev", "stage", "mtf", "prod"], clouds: ["aws"], zones: [], shared_services: [],
    tech_assets: [{asset_id: "", name: "", owner: "", uuid: "", tat: ""}], deployable_assets: [], eks_scope: {all: true, assets: []}, dbx: {}, uaa: {}, cloud_accounts: [], onprem_services: [], ingress: {services: [], zones: []}, egress: {services: [], zones: []}});

  let awsAccounts = null;
  const networks = {};
  async function loadAws() {
    if (!awsAccounts) awsAccounts = await call("/inventory/aws/accounts").catch(() => ({ready: false, accounts: []}));
    return awsAccounts;
  }
  async function loadNetworks(accountId) {
    if (!accountId) return [];
    if (!networks[accountId]) networks[accountId] = (await call(`/inventory/aws/accounts/${encodeURIComponent(accountId)}/networks`).catch(() => ({networks: []}))).networks;
    return networks[accountId];
  }

  async function formPage(projectId) {
    awsAccounts = null;  // accounts get added to AWS Inventory as environments are created; always show the current list
    const [cat, aws, onprem] = await Promise.all([getCatalog(true), loadAws(), fetch("/api/onprem-inventory/services", {cache: "no-store"}).then(r => r.ok ? r.json() : {services: []}).catch(() => ({services: []}))]);
    let project = blankProject();
    if (projectId) project = (await call(`/projects/${projectId}`)).project;
    const state = JSON.parse(JSON.stringify(project));
    const DEFAULT_FLAGS = () => ({vpcEndpoints: true, s3GatewayEndpoint: true, dynamoDbGatewayEndpoint: false});  // the sheet's defaults
    if (!state.deployable_assets) state.deployable_assets = [];
    state.deployable_assets.forEach(d => { d.services = d.services || {}; d.flags = {...DEFAULT_FLAGS(), ...(d.flags || {})}; });
    if (!state.eks_scope) state.eks_scope = {all: true, assets: []};
    if (!state.dbx) state.dbx = {};
    if (!state.uaa) state.uaa = {};
    state.onprem_services = state.onprem_services || [];
    for (const way of ["ingress", "egress"]) state[way] = {services: [...((state[way] || {}).services || [])], zones: [...((state[way] || {}).zones || [])]};
    // What is typed is kept in this browser until it is saved, so a reload or a closed tab loses nothing.
    const draftKey = `bmc-helix:draft:${projectId || "new"}`, base = project.updated_at || "";
    accountRows();  // the blank account rows the form adds, so an untouched form is not a draft
    const initial = JSON.stringify(state);
    let restored = null;
    try {
      const draft = JSON.parse(localStorage.getItem(draftKey) || "null");
      if (draft && draft.base === base && draft.state) { Object.assign(state, draft.state); restored = draft.at; }
      else if (draft) localStorage.removeItem(draftKey);
    } catch { /* storage off: the form still works */ }
    const saveDraft = () => {
      try {
        const now = JSON.stringify(state);
        if (now === initial) localStorage.removeItem(draftKey);
        else localStorage.setItem(draftKey, JSON.stringify({base, at: new Date().toISOString(), state: JSON.parse(now)}));
      } catch { /* storage full or off */ }
    };
    const dropDraft = () => { try { localStorage.removeItem(draftKey); } catch { /* ignore */ } };
    const limit = cat.settings.summary_words || 80;
    await Promise.all(state.cloud_accounts.filter(a => a.cloud === "aws").map(a => loadNetworks(a.account_id)));

    function accountRows() {
      const rows = [];
      for (const env of ENVS.filter(e => state.envs.includes(e)))
        for (const cloud of state.clouds.filter(c => c === "aws" || c === "azure")) {
          let row = state.cloud_accounts.find(a => a.env === env && a.cloud === cloud);
          if (!row) { row = {env, cloud, account_id: "", account_name: "", region: "", network_id: "", source: cloud === "aws" ? "aws_inventory" : "manual"}; state.cloud_accounts.push(row); }
          rows.push(row);
        }
      return rows;
    }

    function awsRow(row, i) {
      const account = aws.accounts.find(a => a.account_id === row.account_id);
      const regions = account ? account.regions : (row.region ? [row.region] : []);
      const nets = (networks[row.account_id] || []).filter(n => !row.region || n.region === row.region);
      return `<td><select data-acct="${i}" data-key="account_id" aria-label="${ENV_LABEL[row.env]} AWS account">
          <option value="">${aws.ready ? "Choose an account" : "AWS Inventory not ready"}</option>
          ${aws.accounts.map(a => `<option value="${esc(a.account_id)}"${a.account_id === row.account_id ? " selected" : ""}>${esc(a.name || a.profile)} · ${esc(a.account_id)}</option>`).join("")}
          ${row.account_id && !account ? `<option value="${esc(row.account_id)}" selected>${esc(row.account_id)} (not in inventory)</option>` : ""}
        </select></td>
        <td><select data-acct="${i}" data-key="region" aria-label="${ENV_LABEL[row.env]} AWS region"><option value="">Region</option>
          ${regions.map(r => `<option${r === row.region ? " selected" : ""}>${esc(r)}</option>`).join("")}</select></td>
        <td><select data-acct="${i}" data-key="network_id" aria-label="${ENV_LABEL[row.env]} VPC"><option value="">VPC</option>
          ${nets.map(n => `<option value="${esc(n.vpc_id)}"${n.vpc_id === row.network_id ? " selected" : ""}>${esc(n.name || n.vpc_id)} · ${esc(n.vpc_id)}</option>`).join("")}
          ${row.network_id && !nets.some(n => n.vpc_id === row.network_id) ? `<option value="${esc(row.network_id)}" selected>${esc(row.network_id)}</option>` : ""}</select></td>
        <td>${account ? `<span class="chip ok">AWS Inventory</span>` : row.account_id ? `<span class="chip warn">Not in inventory</span>` : `<span class="chip plain" title="Leave it empty for now; this environment waits until it is added">Not created yet</span>`}</td>`;
    }

    function azureRow(row, i) {
      return `<td><input type="text" data-acct="${i}" data-key="account_id" value="${esc(row.account_id)}" placeholder="Subscription ID" aria-label="${ENV_LABEL[row.env]} Azure subscription"></td>
        <td><input type="text" data-acct="${i}" data-key="region" value="${esc(row.region)}" placeholder="westeurope" aria-label="${ENV_LABEL[row.env]} Azure region"></td>
        <td><input type="text" data-acct="${i}" data-key="network_id" value="${esc(row.network_id)}" placeholder="VNet" aria-label="${ENV_LABEL[row.env]} VNet"></td>
        <td><span class="chip plain">${row.account_id ? "Manual · Azure Inventory planned" : "Not created yet"}</span></td>`;
    }

    // Boxes that must be filled: red once left empty, or for all of them after Create is pressed.
    let checkedAll = false;
    const touched = new Set();
    const ASSETS = "Tech assets (every column)";
    const REQUIRED = {program_name: "Program name", product_name: "Product name", product_type: "Product type",
      product_id: "Product ID", product_uuid: "Product UUID", 
      envs: "Environments involved", clouds: "Clouds involved"};
    function missing() {
      const gaps = Object.keys(REQUIRED).filter(k => Array.isArray(state[k]) ? !state[k].length : !String(state[k] || "").trim());
      if (!state.tech_assets.length || state.tech_assets.some(a => ["asset_id", "name", "owner", "uuid", "tat"].some(k => !String(a[k] || "").trim())))
        gaps.push("tech_assets");
      return gaps;
    }
    function markMissing() {
      const form = $("#project-form"), gaps = new Set(missing());
      const show = k => gaps.has(k) && (checkedAll || touched.has(k));
      form.querySelectorAll("input[name]")
        .forEach(el => { if (el.name in REQUIRED) el.classList.toggle("invalid", show(el.name)); });
      form.querySelectorAll("[data-asset]").forEach(el => el.classList.toggle("invalid",
        (checkedAll || touched.has("tech_assets")) && !String(state.tech_assets[+el.dataset.asset][el.dataset.key] || "").trim()));
      ["envs", "clouds"].forEach(k => {
        const box = form.querySelector(`[data-scope="${k}"]`);
        if (box) box.closest("fieldset").classList.toggle("invalid", show(k));
      });
      return [...gaps];
    }

    function projectName() {
      return [state.product_name.trim() || state.program_name.trim(), state.use_case].filter(Boolean).join(" · ") || state.name || "Untitled project";
    }

    function patternNote() {
      const uc = cat.use_cases.find(u => u.code === state.use_case);
      if (!uc) return '<small class="muted">Reference, change owner and business justification come from the approved pattern.</small>';
      const d = uc.change_details || {};
      const parts = [d.reference && "Reference " + d.reference, d.change_owner && "Owner " + d.change_owner, d.justification && "justification set"].filter(Boolean);
      return parts.length
        ? `<small class="muted">Change details from ${esc(uc.code)}: ${esc(parts.join(" · "))}. <a href="#/patterns?tab=${esc(uc.platform)}#uc-${esc(uc.code)}">Edit on the pattern</a></small>`
        : `<small class="error-text">${esc(uc.code)} has no change details yet. <a href="#/patterns?tab=${esc(uc.platform)}#uc-${esc(uc.code)}">Add them on the pattern</a>.</small>`;
    }

    function useCaseOptions() {
      const groups = [["aws", "AWS"], ["azure", "Azure"]];
      return groups.map(([platform, label]) => `<optgroup label="${label}">${cat.use_cases.filter(u => u.platform === platform).map(u =>
        `<option value="${esc(u.code)}"${u.code === state.use_case ? " selected" : ""}>${esc(u.code)} · ${esc(u.name)}${u.status !== "approved" ? ` (${esc(u.status)})` : ""}</option>`).join("")}</optgroup>`).join("");
    }

    function render() {
      const rows = accountRows();
      const n = words(state.summary);
      const uc = cat.use_cases.find(u => u.code === state.use_case);
      const dirOf = u => { const n = String((u && u.name) || "").toLowerCase(); return n.startsWith("ingress") ? "ingress" : n.startsWith("egress") ? "egress" : "both"; };
      const pickerHtml = way => { const L = state[way]; const zoneOn = (site, zone) => L.zones.some(z => z.site === site && z.zone === zone); return `
            <fieldset><legend>${way === "ingress" ? "Ingress" : "Egress"}: shared services and on-prem zones <small style="font-weight:400" class="muted">${way === "ingress" ? "what reaches the project from outside" : "what the project reaches"}. On-prem services bring their zones; Shared AWS ones are the shared accounts in AWS Inventory, one entry per service with all its environments</small></legend>
              ${onprem.services.length ? [["onprem", "On-prem"], ["aws", "Shared AWS"]].map(([platform, title]) => {
                const list = onprem.services.filter(s => (s.platform || "onprem") === platform);
                if (platform === "aws") {
                  // One entry per shared service, however many environments (nonp, prod, work …) it has: ticking it takes them all.
                  const groups = new Map();
                  list.forEach(s => {
                    const key = String(s.name).toLowerCase().replace(/[\s(_-]+(nonp|nonprod|non-prod|prod|dev|work|stage|mtf|uat|qa)\)?\s*$/, "").trim();
                    const g = groups.get(key) || {name: String(s.name).replace(/[\s(_-]+(nonp|nonprod|non-prod|prod|dev|work|stage|mtf|uat|qa)\)?\s*$/i, "").trim() || s.name, slugs: [], count: 0};
                    g.slugs.push(s.slug); g.count += Math.max(1, (s.places || []).length);
                    groups.set(key, g);
                  });
                  return groups.size ? `<div class="svc-group"><strong>${title}</strong><div class="toggles">${[...groups.values()].sort((a, b) => a.name.localeCompare(b.name)).map(g => `<label class="toggle"><input type="checkbox" data-dir="${way}" data-svc="${esc(g.slugs[0])}" data-slugs="${esc(g.slugs.join(","))}" data-platform="aws" data-site="" data-zone-of=""${g.slugs.some(x => L.services.includes(x)) ? " checked" : ""}>${esc(g.name)} <small class="muted">· ${g.count} environment${g.count === 1 ? "" : "s"}</small></label>`).join("")}</div></div>` : "";
                }
                return list.length ? `<div class="svc-group"><strong>${title}</strong><div class="toggles">${list.map(s => `<label class="toggle"><input type="checkbox" data-dir="${way}" data-svc="${esc(s.slug)}" data-platform="${esc(platform)}" data-site="${esc(s.site)}" data-zone-of="${esc((s.zones || []).join(","))}"${L.services.includes(s.slug) ? " checked" : ""}>${esc(s.name)}${s.location ? ` <small class="muted">· ${esc(s.location.replace(/^AWS › /, ""))}</small>` : ""}</label>`).join("")}</div></div>` : "";
              }).join("")
                : '<p class="muted" style="margin:0">No shared services yet. <a href="../shared-services/#/upload">Upload on-prem JSON</a> or <a href="../aws-inventory/#/shared">mark AWS accounts as shared</a>.</p>'}
              ${state.clouds.includes("onprem") || (uc && uc.reaches_onprem) || L.zones.length ? `<details class="zones-detail"${L.zones.length && !L.services.length ? " open" : ""}>
                <summary><span class="muted">On-prem zones:</span> ${L.zones.length ? esc(L.zones.map(z => `${(cat.zones.find(x => x.site === z.site) || {}).label || z.site} ${z.zone}`).join(", ")) : '<span class="muted">none yet</span>'} <span class="link-button" style="text-decoration:none">change</span></summary>
                <div class="grid" style="margin-top:10px">${cat.zones.map(x => `<div class="site"><strong>${esc(x.label)}</strong>
                  <div class="toggles">${x.zones.map(z => `<label class="toggle"><input type="checkbox" data-dir="${way}" data-zone="${esc(x.site)}" value="${esc(z)}"${zoneOn(x.site, z) ? " checked" : ""}>${esc(z)}</label>`).join("")}</div></div>`).join("")}</div>
                <p class="muted" style="margin:8px 0 0;font-size:13px">Set by the on-prem shared services above; tick a zone here only for on-prem work that has no service in the inventory.</p></details>` : ""}
            </fieldset>
`; };
      view.innerHTML = `
        <a class="back" href="${projectId ? `#/project/${projectId}` : "#/"}">‹ ${projectId ? "Back to project" : "Projects"}</a>
        <div class="head"><div><h1>${projectId ? "Edit project" : "New project"}</h1><p>Nothing is saved until you press ${projectId ? "Save changes" : "Create project"}. Readiness is checked on the project page.</p></div></div>
        ${restored ? `<div class="notice" id="draft-note">Restored what you had filled in before the page was reloaded (${esc(new Date(restored).toLocaleString(undefined, {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"}))}). Nothing is saved to the project until you press ${projectId ? "Save changes" : "Create project"}. <button type="button" class="link-button" id="discard-draft">Discard and start again</button></div>` : ""}
        <div id="form-error"></div>
        <form id="project-form" class="form" novalidate>

          <section class="card"><h2>Program &amp; product</h2><div class="form-grid">
            <label class="field">Program name<input type="text" name="program_name" value="${esc(state.program_name)}"></label>
            <label class="field">Product name<input type="text" name="product_name" value="${esc(state.product_name)}"></label>
            <label class="field">Product type<input type="text" name="product_type" list="product-types" value="${esc(state.product_type)}">
              <datalist id="product-types">${cat.product_types.map(t => `<option value="${esc(t)}">`).join("")}</datalist></label>
            <label class="field">Product ID<input type="text" name="product_id" value="${esc(state.product_id)}"></label>
            <label class="field">Jira feature number <span class="muted">(optional)</span><input type="text" name="jira_feature" class="mono" value="${esc(state.jira_feature)}" placeholder="G1457-183"></label>
            <label class="field wide">Product UUID<input type="text" name="product_uuid" class="mono" value="${esc(state.product_uuid)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"></label>
          </div></section>

          <section class="card"><div class="card-head"><div><h2>Tech assets</h2><p>Every tech asset the change touches, each with its owner, UUID and TAT.</p></div>
            <button type="button" class="button small" id="add-asset">Add tech asset</button></div>
            <div class="table-box"><table><thead><tr><th>Asset ID</th><th>Name</th><th>Owner</th><th>UUID</th><th>TAT</th><th><span class="sr">Remove</span></th></tr></thead>
            <tbody>${state.tech_assets.map((a, i) => `<tr class="asset-row">
              ${["asset_id", "name", "owner", "uuid", "tat"].map(k => `<td><input type="text" data-asset="${i}" data-key="${k}" value="${esc(a[k])}" aria-label="Tech asset ${i + 1} ${k.replace("_", " ")}"${k === "uuid" || k === "tat" ? ' class="mono"' : ""}></td>`).join("")}
              <td><button type="button" class="link-button" data-remove-asset="${i}" aria-label="Remove tech asset ${i + 1}">Remove</button></td></tr>`).join("")}</tbody></table></div>
          </section>

          <section class="card"><div class="card-head"><div><h2>Deployable assets</h2><p>Program › product › tech asset › deployable asset. Each deployable asset (dauuid) belongs to one tech asset.</p></div>
            <button type="button" class="button small" id="add-da">Add deployable asset</button></div>
            ${state.deployable_assets.length ? `<div class="table-box"><table><thead><tr><th>Tech asset</th><th>Name</th><th>UUID (dauuid)</th><th>AKMS</th><th>DCaaS attestation</th><th>vpcEndpoints</th><th>s3GatewayEndpoint</th><th>dynamoDbGatewayEndpoint</th><th><span class="sr">Remove</span></th></tr></thead>
            <tbody>${state.deployable_assets.map((d, i) => `<tr>
              <td><select data-da="${i}" data-key="tech_asset" aria-label="Deployable asset ${i + 1} tech asset"><option value="">Pick a tech asset</option>${state.tech_assets.filter(a => a.asset_id).map(a => `<option value="${esc(a.asset_id)}"${a.asset_id === d.tech_asset ? " selected" : ""}>${esc(a.asset_id)}${a.name ? ` · ${esc(a.name)}` : ""}</option>`).join("")}</select></td>
              <td><input type="text" data-da="${i}" data-key="name" value="${esc(d.name)}" aria-label="Deployable asset ${i + 1} name"></td>
              <td><input type="text" class="mono" data-da="${i}" data-key="uuid" value="${esc(d.uuid)}" aria-label="Deployable asset ${i + 1} UUID" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"></td>
              ${["AKMS", "DCaaS"].map(k => `<td><label><input type="checkbox" data-daserv="${i}" data-serv="${k}"${k in (d.services || {}) ? " checked" : ""}> used</label>${k === "DCaaS" ? (k in (d.services || {}) ? ` <small class="muted">port 443</small>` : "") : k in (d.services || {}) ? ` <input type="text" class="mono" style="width:80px" data-daport="${i}" data-serv="${k}" value="${esc(d.services[k])}" placeholder="port" aria-label="Deployable asset ${i + 1} ${k} port">` : ""}</td>`).join("")}
              ${["vpcEndpoints", "s3GatewayEndpoint", "dynamoDbGatewayEndpoint"].map(f => `<td><select data-daflag="${i}" data-flag="${f}" aria-label="Deployable asset ${i + 1} ${f}"><option value="1"${d.flags[f] ? " selected" : ""}>TRUE</option><option value="0"${d.flags[f] ? "" : " selected"}>FALSE</option></select></td>`).join("")}
              <td><button type="button" class="link-button" data-remove-da="${i}">Remove</button></td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">None yet.</p>`}
            <fieldset style="margin-top:12px"><legend>EKS egress (UC-5) covers</legend><div class="toggles">
              <label><input type="radio" name="eks_all" value="1"${state.eks_scope.all ? " checked" : ""}> All tech assets</label>
              <label><input type="radio" name="eks_all" value="0"${state.eks_scope.all ? "" : " checked"}> Only the ones I tick (one or several)</label></div>
              ${state.eks_scope.all ? "" : `<div class="toggles" style="margin-top:6px">${state.tech_assets.filter(a => a.asset_id).map(a => `<label><input type="checkbox" data-eks="${esc(a.asset_id)}"${state.eks_scope.assets.includes(a.asset_id) ? " checked" : ""}> ${esc(a.asset_id)}${a.name ? ` · ${esc(a.name)}` : ""}</label>`).join("") || '<span class="muted">Give the tech assets an Asset ID first.</span>'}</div>`}
            </fieldset>
          </section>

          <section class="card"><div class="card-head"><div><h2>User authenticated access</h2><p>For the firewall access request form (UC-10): the AD group and the destination .sep record per environment. The destination IPs come from nslookup on that record; the port is 443 and the protocol TCP.</p></div></div>
            ${state.envs.length ? `<div class="table-box"><table><thead><tr><th>Env</th><th>AD user group name</th><th>Destination .sep record</th></tr></thead><tbody>${state.envs.map(e => `<tr><td>${esc(ENV_LABEL[e])}</td>
              <td><input type="text" class="mono" data-uaa="${e}" data-key="ad_group" value="${esc((state.uaa[e] || {}).ad_group || "")}" placeholder="fw-group-107703-nonp-stbcon" aria-label="${esc(ENV_LABEL[e])} AD group"></td>
              <td><input type="text" class="mono" data-uaa="${e}" data-key="sep" value="${esc((state.uaa[e] || {}).sep || "")}" placeholder="test-stablecoin-security-gateway.test.aws-us-east-1.sep" aria-label="${esc(ENV_LABEL[e])} destination .sep record"></td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">Pick the environments first.</p>`}
          </section>

          <section class="card"><h2>Scope</h2>
            <fieldset><legend>Environments involved</legend><div class="toggles">${ENVS.map(e =>
              `<label class="toggle"><input type="checkbox" data-scope="envs" value="${e}"${state.envs.includes(e) ? " checked" : ""}>${ENV_LABEL[e]}</label>`).join("")}</div></fieldset>
            <fieldset><legend>Clouds involved</legend><div class="toggles">${cat.clouds.map(c =>
              `<label class="toggle"><input type="checkbox" data-scope="clouds" value="${c.id}"${state.clouds.includes(c.id) ? " checked" : ""}>${esc(c.label)}</label>`).join("")}</div></fieldset>
${["ingress", "egress"].filter(w => dirOf(uc) === "both" || dirOf(uc) === w).map(pickerHtml).join("")}
          </section>

          <section class="card"><div class="card-head"><div><h2>Cloud account details</h2><p>One row per environment and cloud. AWS accounts, regions and VPCs come from AWS Inventory.
              Leave an environment empty if its account is not created yet: the earlier environments go ahead, and you add it here once it exists.</p></div>
            <div class="actions">${aws.ready ? "" : '<span class="chip warn">AWS Inventory database not found</span>'}
              <a class="button small" href="../aws-inventory/#/" target="_blank" rel="noopener">Add account in AWS Inventory</a>
              <button type="button" class="button small" id="reload-accounts">Reload accounts</button></div></div>
            ${rows.length ? `<div class="table-box"><table><thead><tr><th>Env</th><th>Cloud</th><th>Account / subscription</th><th>Region</th><th>VPC / VNet</th><th>Source</th></tr></thead>
            <tbody>${rows.map(row => { const i = state.cloud_accounts.indexOf(row); return `<tr class="account-row"><td>${envBadge(row.env)}</td><td><strong>${row.cloud === "aws" ? "AWS" : "Azure"}</strong></td>
              ${row.cloud === "aws" ? awsRow(row, i) : azureRow(row, i)}</tr>`; }).join("")}</tbody></table></div>`
            : '<p class="muted">Choose environments and AWS or Azure in Scope to add accounts.</p>'}
          </section>


          <div class="save-bar"><span class="muted">${projectId ? esc(project.code) : "New project"}</span>
            <a class="button" href="${projectId ? `#/project/${projectId}` : "#/"}">Cancel</a>
            <button type="submit" class="button primary">${projectId ? "Save changes" : "Create project"}</button></div>
        </form>`;
      bind();
    }

    function bind() {
      const form = $("#project-form");
      form.querySelectorAll("input[name], textarea[name], select[name]").forEach(el => el.addEventListener("input", () => {
        state[el.name] = el.value;
      }));
      form.querySelectorAll("input[name], textarea[name], select[name]").forEach(el => {
        el.addEventListener("blur", () => { if (el.name in REQUIRED) { touched.add(el.name); markMissing(); } });
        el.addEventListener("input", () => { if (el.name in REQUIRED) markMissing(); });
      });
      form.querySelectorAll("[data-asset]").forEach(el => {
        el.addEventListener("blur", () => { touched.add("tech_assets"); markMissing(); });
        el.addEventListener("input", () => { state.tech_assets[+el.dataset.asset][el.dataset.key] = el.value; markMissing(); });
      });
      form.querySelectorAll("[data-scope]").forEach(el => el.addEventListener("change", () => {
        const list = state[el.dataset.scope];
        if (el.checked && !list.includes(el.value)) list.push(el.value);
        if (!el.checked) state[el.dataset.scope] = list.filter(v => v !== el.value);
        if (el.dataset.scope in REQUIRED) touched.add(el.dataset.scope);
        if (el.dataset.scope !== "shared_services") render();
      }));
      const zonesOf = (way, slug) => {
        const el = form.querySelector(`[data-dir="${way}"][data-svc="${CSS.escape(slug)}"]`);
        return el && el.dataset.site ? (el.dataset.zoneOf || "").split(",").filter(Boolean).map(zone => ({site: el.dataset.site, zone})) : [];
      };
      form.querySelectorAll("[data-svc]").forEach(el => el.addEventListener("change", () => {
        const way = el.dataset.dir, L = state[way];
        const before = L.services.flatMap(s => zonesOf(way, s));
        const slugs = (el.dataset.slugs || el.dataset.svc).split(",");  // a Shared AWS entry stands for all its environments
        L.services = L.services.filter(s => !slugs.includes(s));
        if (el.checked) L.services.push(...slugs);
        // A service's zones come with it and go with it (unless another chosen service is in the same zone).
        const after = L.services.flatMap(s => zonesOf(way, s));
        const key = z => `${z.site}|${z.zone}`, keep = new Set(after.map(key)), was = new Set(before.map(key));
        L.zones = L.zones.filter(z => keep.has(key(z)) || !was.has(key(z)));
        after.forEach(z => { if (!L.zones.some(x => key(x) === key(z))) L.zones.push(z); });
        // Ticking a service ticks its platform: On-prem, or AWS.
        const cloud = el.dataset.platform === "aws" ? "aws" : "onprem";
        if (el.checked && !state.clouds.includes(cloud)) state.clouds.push(cloud);
        render();
      }));
      form.querySelectorAll("[data-zone]").forEach(el => el.addEventListener("change", () => {
        const L = state[el.dataset.dir];
        L.zones = L.zones.filter(z => !(z.site === el.dataset.zone && z.zone === el.value));
        if (el.checked) L.zones.push({site: el.dataset.zone, zone: el.value});
      }));
      $("#reload-accounts").addEventListener("click", async () => {
        awsAccounts = null;
        Object.assign(aws, await loadAws());
        render();
      });
      form.querySelectorAll("[data-acct]").forEach(el => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", async () => {
        const row = state.cloud_accounts[+el.dataset.acct];
        row[el.dataset.key] = el.value;
        if (row.cloud === "aws" && el.dataset.key === "account_id") {
          const account = aws.accounts.find(a => a.account_id === el.value);
          row.account_name = account ? (account.name || account.profile) : "";
          row.region = account && account.regions.length === 1 ? account.regions[0] : "";
          row.network_id = "";
          row.source = account ? "aws_inventory" : "manual";
          await loadNetworks(el.value);
          render();
        } else if (row.cloud === "aws" && el.dataset.key === "region") { row.network_id = ""; render(); }
      }));
      form.querySelectorAll("[data-remove-asset]").forEach(el => el.addEventListener("click", () => { state.tech_assets.splice(+el.dataset.removeAsset, 1); render(); }));
      form.querySelectorAll("[data-da]").forEach(el => el.addEventListener("input", () => { state.deployable_assets[+el.dataset.da][el.dataset.key] = el.value; }));
      form.querySelectorAll("[data-uaa]").forEach(el => el.addEventListener("input", () => { (state.uaa[el.dataset.uaa] = state.uaa[el.dataset.uaa] || {})[el.dataset.key] = el.value; }));
      form.querySelectorAll("[data-daserv]").forEach(el => el.addEventListener("change", () => {
        const d = state.deployable_assets[+el.dataset.daserv]; d.services = d.services || {};
        if (el.checked) d.services[el.dataset.serv] = el.dataset.serv === "DCaaS" ? "443" : (d.services[el.dataset.serv] || ""); else delete d.services[el.dataset.serv]; render(); }));
      form.querySelectorAll("[data-daport]").forEach(el => el.addEventListener("input", () => { state.deployable_assets[+el.dataset.daport].services[el.dataset.serv] = el.value; }));
      form.querySelectorAll("[data-daflag]").forEach(el => el.addEventListener("change", () => { state.deployable_assets[+el.dataset.daflag].flags[el.dataset.flag] = el.value === "1"; }));
      form.querySelectorAll("[data-remove-da]").forEach(el => el.addEventListener("click", () => { state.deployable_assets.splice(+el.dataset.removeDa, 1); render(); }));
      $("#add-da").addEventListener("click", () => { state.deployable_assets.push({tech_asset: state.tech_assets.length === 1 ? state.tech_assets[0].asset_id : "", name: "", uuid: "", services: {}, flags: DEFAULT_FLAGS()}); render(); });
      form.querySelectorAll("[name=eks_all]").forEach(el => el.addEventListener("change", () => { state.eks_scope.all = el.value === "1"; render(); }));
      form.querySelectorAll("[data-eks]").forEach(el => el.addEventListener("change", () => {
        const set = new Set(state.eks_scope.assets); el.checked ? set.add(el.dataset.eks) : set.delete(el.dataset.eks); state.eks_scope.assets = [...set]; }));
      $("#add-asset").addEventListener("click", () => { state.tech_assets.push({asset_id: "", name: "", owner: "", uuid: "", tat: ""}); render(); });
      markMissing();
      form.addEventListener("submit", async event => {
        event.preventDefault();
        checkedAll = true;
        state.name = projectName();
        const gaps = markMissing();
        if (gaps.length) {
          showError($("#form-error"), new Error("Fill in the boxes marked in red: " + gaps.map(k => REQUIRED[k] || ASSETS).join(", ") + "."));
          const first = form.querySelector(".invalid");
          if (first) { first.scrollIntoView({block: "center"}); if (first.focus) first.focus({preventScroll: true}); }
          return;
        }
        const button = form.querySelector("button[type=submit]");
        button.disabled = true;
        try {
          const body = {...state, cloud_accounts: accountRows()};
          delete body.id; delete body.code; delete body.created_at; delete body.updated_at;
          const saved = projectId ? await call(`/projects/${projectId}`, "PUT", body) : await call("/projects", "POST", body);
          dropDraft();
          location.hash = `#/project/${saved.project.id}`;
        } catch (error) {
          showError($("#form-error"), error);
          button.disabled = false;
        }
      });
      form.addEventListener("input", saveDraft);
      form.addEventListener("change", saveDraft);
      saveDraft();
      const discard = $("#discard-draft");
      if (discard) discard.addEventListener("click", () => { dropDraft(); restored = null; Object.keys(state).forEach(k => delete state[k]); Object.assign(state, JSON.parse(initial)); render(); });
      view.querySelectorAll("a.button[href], a.back").forEach(a => { if (a.textContent.trim() === "Cancel") a.addEventListener("click", dropDraft); });
    }

    render();
  }

  // ------------------------------------------------------------------ project detail

  let poller = null;
  const stopPolling = () => { clearTimeout(poller); poller = null; };
  const PHASE = {starting: ["Starting", ""], waiting_login: ["Waiting for sign-in", "warn"], filling: ["Filling", ""], verifying: ["Reading back", ""],
    waiting_save: ["Waiting for you to save", "warn"], done: ["Change captured", "ok"], stopped: ["Stopped", "plain"],
    failed: ["Failed", "bad"], timeout: ["No change number seen", "warn"]};
  const TABS = [["readiness", "Readiness"], ["discovery", "Discovery"], ["plan", "Plan"], ["raise", "Raise change"], ["history", "History"]];

  async function projectPage(projectId, params) {
    const data = await call(`/projects/${projectId}`);
    const p = data.project;
    const inScope = ENVS.filter(e => p.envs.includes(e));
    const firstOpen = inScope.find(e => ["ready", "blocked", "raised", "waiting"].includes(data.envs[e].state)) || inScope[0] || "dev";
    const env = params.get("env") && p.envs.includes(params.get("env")) ? params.get("env") : firstOpen;
    const tab = TABS.some(([id]) => id === params.get("tab")) ? params.get("tab") : "readiness";
    const here = (changes = {}) => `#/project/${p.id}?` + new URLSearchParams({env, tab, ...changes}).toString();
    const current = data.envs[env];
    const latest = list => list[list.length - 1];

    view.innerHTML = `
      <a class="back" href="#/">‹ Projects</a>
      <div class="head"><div><p class="mono" style="margin:0 0 4px">${esc(p.code)}</p><h1>${esc(p.name)}</h1>
        <p>${p.jira_feature ? `<span class="mono">${esc(p.jira_feature)}</span> · ` : ""}${data.use_case ? `${esc(data.use_case.code)} · ${esc(data.use_case.name)}` : "No use case chosen"}${p.change_owner ? " · " + esc(p.change_owner) : ""}${p.plan.locked_at ? " · Plan locked" : ""}</p></div>
        <div class="actions"><a class="button" href="#/project/${p.id}/edit">Edit project</a></div></div>
      <section aria-label="Environments" class="pipeline">${ENVS.map(e => {
        const info = data.envs[e];
        const on = p.envs.includes(e);
        const last = latest(info.changes || []);
        return `<button type="button" class="env env-${e} stage-card${on ? "" : " off"}" data-env="${e}" aria-pressed="${e === env}"${on ? "" : " disabled"}>
          <span class="top">${envBadge(e)}${chip(STATE[info.state])}</span>
          <span>${last ? `<span class="mono">${esc(last.crq)}</span><br><small class="muted">${esc((STATUS[last.status] || [last.status])[0])} · ${esc(windowText(last))}</small>` : `<small class="muted">${on ? "No change raised" : "Not in scope"}</small>`}</span>
        </button>`; }).join("")}</section>
      ${inScope.length ? `<nav class="tabs" role="tablist">${TABS.map(([id, label]) => `<a role="tab" href="${here({tab: id})}" aria-selected="${id === tab}">${label}${id === "plan" || id === "history" ? "" : ` · ${ENV_LABEL[env]}`}</a>`).join("")}</nav>
      <div id="tab"></div>` : `<div class="empty">No environments in scope. <a href="#/project/${p.id}/edit">Edit the project</a> to choose them.</div>`}
      <details class="card"><summary><strong>Delete project</strong></summary>
        <p class="muted">Deletes the project and its change history in BMC Helix. Nothing in Smart IT changes.</p>
        <div class="actions"><input type="text" id="delete-code" placeholder="Type ${esc(p.code)}" aria-label="Type the project code to confirm" style="max-width:220px">
          <button type="button" class="button danger" id="delete">Delete</button></div><div id="delete-error"></div></details>`;

    view.querySelectorAll(".stage-card[data-env]:not(.off)").forEach(b => b.addEventListener("click", () => { location.hash = here({env: b.dataset.env}); }));
    $("#delete").addEventListener("click", async () => {
      try { await call(`/projects/${p.id}?confirm=${encodeURIComponent($("#delete-code").value.trim())}`, "DELETE"); location.hash = "#/"; }
      catch (error) { showError($("#delete-error"), error); }
    });
    if (!inScope.length) return;
    const box = $("#tab");
    if (tab === "readiness") readinessTab(box, data, env);
    else if (tab === "discovery") await discoveryTab(box, p, env);
    else if (tab === "plan") await planTab(box, p);
    else if (tab === "raise") await raiseTab(box, data, env);
    else historyTab(box, data);
  }

  function checksList(checks) {
    return `<ul class="checks">${checks.map(c => `<li>${chip(CHECK[c.status])}<div><strong>${esc(c.name)}</strong>${c.detail ? `<small>${esc(c.detail)}</small>` : ""}</div></li>`).join("")}</ul>`;
  }

  function readinessTab(box, data, env) {
    const p = data.project;
    const checks = data.envs[env].checks;
    const fails = checks.filter(c => c.status === "fail");
    const acct = p.cloud_accounts.filter(a => a.env === env);
    const zones = p.zones.map(z => z.zone).join(", ");
    const waiting = data.envs[env].state === "waiting";
    box.innerHTML = `${waiting ? `<div class="hint" style="margin-bottom:14px"><strong>The ${ENV_LABEL[env]} account is not created yet.</strong>
        The other environments are not held up by it. Once the account exists, add it in AWS Inventory and sync it, then choose it here.
        <div class="actions" style="margin-top:8px"><a class="button small" href="../aws-inventory/#/" target="_blank" rel="noopener">Add account in AWS Inventory</a>
        <a class="button small primary" href="#/project/${p.id}/edit">Choose the ${ENV_LABEL[env]} account</a></div></div>` : ""}
    <div class="grid" style="grid-template-columns:minmax(0,3fr) minmax(300px,2fr)">
      <section class="card env env-${env}"><div class="card-head"><h2>${ENV_TITLE[env]} readiness</h2>
        ${fails.length ? chip([`${fails.length} failing`, "bad"]) : chip(["Nothing blocking", "ok"])}</div>
        ${checksList(checks)}
        ${data.to_confirm.length ? `<details><summary><strong>Rules to confirm yourself (${data.to_confirm.length})</strong></summary>
          <p class="muted" style="margin:8px 0">From the rule sets of ${esc(data.use_case.code)}. These are not checked automatically yet.</p>
          <ul class="checks">${data.to_confirm.map(r => `<li><span class="mono">${esc(r.id)}</span><div><span>${esc(r.text)}</span>
            <small>${esc(r.set_name)} · ${esc(CHECKED_AT[r.checked_at] || r.checked_at)} · ${r.severity === "block" ? "Blocks" : "Warns"}${r.example ? " · " + esc(r.example) : ""}</small></div></li>`).join("")}</ul></details>` : ""}
      </section>
      <section class="card"><h2>${ENV_LABEL[env]} details</h2><dl class="dl">
        ${acct.length ? acct.map(a => `<dt>${a.cloud === "aws" ? "AWS" : "Azure"}</dt><dd><span class="mono">${esc(a.account_id || "—")}</span>${a.account_name ? " · " + esc(a.account_name) : ""}<br><small class="muted">${esc(a.region || "no region")} · ${esc(a.network_id || "no VPC/VNet")}</small></dd>`).join("") : "<dt>Accounts</dt><dd class=muted>None set</dd>"}
        ${zones ? `<dt>On-prem</dt><dd>${esc(zones)}</dd>` : ""}
        ${(p.onprem_services || []).length ? `<dt>Shared services</dt><dd>${p.onprem_services.map(s => `<a href="../shared-services/#/service/${encodeURIComponent(s)}?env=${env}">${esc(s)}</a>`).join(", ")}</dd>` : ""}
        <dt>Window</dt><dd>${(p.plan.windows || {})[env] && p.plan.windows[env].start ? esc(when(p.plan.windows[env].start)) + " – " + esc(when(p.plan.windows[env].end)) : '<span class="muted">Not planned</span>'}</dd>
        <dt>Tech assets</dt><dd>${p.tech_assets.length ? p.tech_assets.map(a => `${esc(a.name || a.asset_id)} <span class="mono muted">${esc(a.tat)}</span>`).join("<br>") : "—"}</dd></dl>
        <div class="actions"><a class="button primary" href="#/project/${p.id}?env=${env}&tab=raise">Raise ${ENV_LABEL[env]} change</a></div></section>
    </div>`;
  }

  async function discoveryTab(box, p, env) {
    const data = await call(`/projects/${p.id}/discovery?env=${env}`);
    let targets = data.targets.map(t => ({kind: t.kind, host: t.host, port: t.port || "", label: t.label}));
    const KIND = {dns: "DNS lookup", tcp: "Port check", route: "Route (traceroute)"};
    const resultRows = data.results.map(r => `<tr>
      <td>${r.status === "pass" ? chip(["Passed", "ok"]) : r.expected_reason ? chip(["Expected", "plain"]) : chip(["Failed", "bad"])}</td>
      <td><strong>${esc(r.name)}</strong><br><small class="muted">${esc(r.kind === "inventory" ? "AWS Inventory" : "This machine")}</small></td>
      <td class="mono" style="max-width:360px;overflow-wrap:anywhere">${esc(r.observed)}${r.output ? `<details><summary class="link-button" style="text-decoration:none">Output</summary><pre class="hint mono" style="white-space:pre-wrap;max-height:260px;overflow:auto">${esc(r.command)}\n${esc(r.output)}</pre></details>` : ""}</td>
      <td>${r.status === "fail" ? (r.expected_reason ? `<small>${esc(r.expected_reason)}</small><br><button type="button" class="link-button" data-unexpect="${r.id}">Clear</button>`
        : `<form class="expect" data-id="${r.id}" style="display:flex;gap:6px"><input type="text" name="reason" placeholder="Why it is expected" aria-label="Reason" style="min-height:34px"><button class="button small" type="submit">Mark expected</button></form>`) : ""}</td></tr>`).join("");

    function render() {
      box.innerHTML = `<div class="grid" style="grid-template-columns:minmax(0,2fr) minmax(0,3fr)">
        <section class="card"><div class="card-head"><div><h2>What to check for ${ENV_LABEL[env]}</h2><p>Runs from the machine OWL runs on. The account and VPC are always checked against AWS Inventory.</p></div></div>
          <div class="table-box"><table><thead><tr><th>Check</th><th>Host or IP</th><th>Port</th><th><span class="sr">Remove</span></th></tr></thead><tbody>
          ${targets.map((t, i) => `<tr class="asset-row"><td><select data-t="${i}" data-k="kind" aria-label="Check ${i + 1} type" style="min-width:170px">${Object.entries(KIND).map(([k, v]) => `<option value="${k}"${k === t.kind ? " selected" : ""}>${v}</option>`).join("")}</select></td>
            <td><input type="text" data-t="${i}" data-k="host" value="${esc(t.host)}" placeholder="service.example.internal" aria-label="Check ${i + 1} host"></td>
            <td><input type="number" data-t="${i}" data-k="port" value="${esc(t.port)}" min="1" max="65535" aria-label="Check ${i + 1} port"${t.kind === "tcp" ? "" : " disabled"} style="width:96px"></td>
            <td><button type="button" class="link-button" data-remove="${i}">Remove</button></td></tr>`).join("")}
          </tbody></table></div>
          <div class="actions"><button type="button" class="button small" id="add-target">Add check</button>
            <button type="button" class="button small" id="save-targets">Save checks</button>
            <button type="button" class="button primary" id="run">Save and run</button></div>
          <div id="disc-error"></div></section>
        <section class="card"><div class="card-head"><div><h2>Results</h2><p>${data.ran_at ? `Last run ${esc(when(data.ran_at))}` : "Not run yet"}. Failed checks block this environment until fixed or marked expected.</p></div></div>
          ${data.results.length ? `<div class="table-box"><table><thead><tr><th>Status</th><th>Check</th><th>Seen</th><th></th></tr></thead><tbody>${resultRows}</tbody></table></div>` : '<p class="muted">Run the checks to see results.</p>'}
        </section></div>`;
      box.querySelectorAll("[data-t]").forEach(el => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", () => {
        targets[+el.dataset.t][el.dataset.k] = el.value;
        if (el.dataset.k === "kind") render();
      }));
      box.querySelectorAll("[data-remove]").forEach(el => el.addEventListener("click", () => { targets.splice(+el.dataset.remove, 1); render(); }));
      $("#add-target").addEventListener("click", () => { targets.push({kind: "dns", host: "", port: "", label: ""}); render(); });
      const save = () => call(`/projects/${p.id}/discovery/targets?env=${env}`, "PUT",
        {targets: targets.filter(t => t.host.trim()).map(t => ({kind: t.kind, host: t.host.trim(), port: t.kind === "tcp" ? +t.port || null : null, label: t.label || ""}))});
      $("#save-targets").addEventListener("click", async () => { try { await save(); route(); } catch (error) { showError($("#disc-error"), error); } });
      $("#run").addEventListener("click", async event => {
        event.target.disabled = true;
        event.target.textContent = "Running…";
        try { await save(); await call(`/projects/${p.id}/discovery/run?env=${env}`, "POST"); route(); }
        catch (error) { showError($("#disc-error"), error); event.target.disabled = false; event.target.textContent = "Save and run"; }
      });
      box.querySelectorAll("form.expect").forEach(form => form.addEventListener("submit", async event => {
        event.preventDefault();
        try { await call(`/discovery/results/${form.dataset.id}`, "PUT", {reason: form.reason.value}); route(); }
        catch (error) { showError($("#disc-error"), error); }
      }));
      box.querySelectorAll("[data-unexpect]").forEach(b => b.addEventListener("click", async () => {
        await call(`/discovery/results/${b.dataset.unexpect}`, "PUT", {reason: ""}); route();
      }));
    }
    render();
  }

  async function planTab(box, p) {
    const data = await call(`/projects/${p.id}/plan`);
    const locked = !!data.locked_at;
    const state = {work_items: data.work_items.map(w => ({name: w.name, team: w.team, envs: {...w.envs}})),
      prerequisites: data.prerequisites.map(x => ({text: x.text, done: !!x.done})),
      windows: Object.fromEntries(data.envs.map(e => [e, {start: "", end: "", change_class: "", ...(data.windows[e] || {})}]))};
    const dis = locked ? " disabled" : "";
    const S = {needed: "Needed", exists: "Exists", not_needed: "Not needed"};

    function render() {
      box.innerHTML = `<div id="plan-error"></div>
        <section class="card"><div class="card-head"><div><h2>What needs to be done</h2><p>From the use case steps; mark per environment what is needed.</p></div>
          <div class="actions">${locked ? chip(["Locked " + day(data.locked_at), "plain"]) : `<button type="button" class="button small" id="generate">Add steps from ${esc(p.use_case || "use case")}</button>`}</div></div>
          ${state.work_items.length ? `<div class="table-box"><table><thead><tr><th>Work item</th><th>Done by</th>${data.envs.map(e => `<th>${envMini(e, ENV_LABEL[e])}</th>`).join("")}<th></th></tr></thead><tbody>
          ${state.work_items.map((w, i) => `<tr class="asset-row"><td><input type="text" data-w="${i}" data-k="name" value="${esc(w.name)}" aria-label="Work item ${i + 1}"${dis}></td>
            <td><input type="text" data-w="${i}" data-k="team" value="${esc(w.team)}" aria-label="Work item ${i + 1} team"${dis}></td>
            ${data.envs.map(e => `<td><select data-w="${i}" data-env="${e}" aria-label="${esc(w.name)} in ${ENV_LABEL[e]}"${dis}>${Object.entries(S).map(([k, v]) => `<option value="${k}"${(w.envs[e] || "needed") === k ? " selected" : ""}>${v}</option>`).join("")}</select></td>`).join("")}
            <td>${locked ? "" : `<button type="button" class="link-button" data-del-w="${i}">Remove</button>`}</td></tr>`).join("")}</tbody></table></div>`
          : '<p class="muted">No work items yet.</p>'}
          ${locked ? "" : '<div class="actions"><button type="button" class="button small" id="add-w">Add work item</button></div>'}</section>
        <section class="card"><h2>Change sequence and windows</h2>
          <div class="pipeline">${data.envs.map((e, i) => `<div class="env env-${e} stage-card" style="cursor:default">${envBadge(e)}
            <small class="muted">Change ${i + 1} of ${data.envs.length}${i ? ` · opens after ${ENV_LABEL[data.envs[i - 1]]} is closed` : ""}</small>
            <label class="field">Start<input type="datetime-local" data-win="${e}" data-k="start" value="${esc(state.windows[e].start)}"${dis}></label>
            <label class="field">End<input type="datetime-local" data-win="${e}" data-k="end" value="${esc(state.windows[e].end)}"${dis}></label>
            <label class="field">Class<select data-win="${e}" data-k="change_class"${dis}><option value="">Choose</option>${data.change_classes.map(c => `<option${c === state.windows[e].change_class ? " selected" : ""}>${c}</option>`).join("")}</select></label>
            <small class="muted">${state.work_items.filter(w => (w.envs[e] || "needed") === "needed").length} work items</small></div>`).join("")}</div></section>
        <section class="card"><h2>Outside the change records</h2>
          ${state.prerequisites.map((x, i) => `<div class="actions"><label class="toggle"><input type="checkbox" data-pq="${i}"${x.done ? " checked" : ""}${dis}>${esc(x.text)}</label>${locked ? "" : `<button type="button" class="link-button" data-del-pq="${i}">Remove</button>`}</div>`).join("") || '<p class="muted">Nothing listed, for example partner confirmation, firewall request or CAB approval.</p>'}
          ${locked ? "" : `<form id="add-pq" class="actions"><input type="text" name="text" placeholder="Add a prerequisite" aria-label="New prerequisite" style="max-width:420px"><button class="button small" type="submit">Add</button></form>`}</section>
        <div class="save-bar"><span class="muted">${locked ? "Locked plans keep work items and dates fixed. Unlocking is possible until a change is recorded." : "Changes here are saved when you press Save plan."}</span>
          ${locked ? '<button type="button" class="button" id="unlock">Unlock plan</button>' : '<button type="button" class="button" id="lock">Save and lock</button><button type="button" class="button primary" id="save-plan">Save plan</button>'}</div>`;
      bind();
    }
    const body = () => ({work_items: state.work_items.filter(w => w.name.trim()), prerequisites: state.prerequisites,
      windows: Object.fromEntries(Object.entries(state.windows).filter(([, w]) => w.start || w.end || w.change_class))});
    function bind() {
      box.querySelectorAll("[data-w][data-k]").forEach(el => el.addEventListener("input", () => { state.work_items[+el.dataset.w][el.dataset.k] = el.value; }));
      box.querySelectorAll("[data-w][data-env]").forEach(el => el.addEventListener("change", () => { state.work_items[+el.dataset.w].envs[el.dataset.env] = el.value; render(); }));
      box.querySelectorAll("[data-win]").forEach(el => el.addEventListener(el.tagName === "SELECT" ? "change" : "input", () => { state.windows[el.dataset.win][el.dataset.k] = el.value; }));
      box.querySelectorAll("[data-pq]").forEach(el => el.addEventListener("change", () => { state.prerequisites[+el.dataset.pq].done = el.checked; }));
      box.querySelectorAll("[data-del-w]").forEach(el => el.addEventListener("click", () => { state.work_items.splice(+el.dataset.delW, 1); render(); }));
      box.querySelectorAll("[data-del-pq]").forEach(el => el.addEventListener("click", () => { state.prerequisites.splice(+el.dataset.delPq, 1); render(); }));
      const add = $("#add-w");
      if (add) add.addEventListener("click", () => { state.work_items.push({name: "", team: "", envs: Object.fromEntries(data.envs.map(e => [e, "needed"]))}); render(); });
      const addPq = $("#add-pq");
      if (addPq) addPq.addEventListener("submit", e => { e.preventDefault(); const t = addPq.text.value.trim(); if (t) { state.prerequisites.push({text: t, done: false}); render(); } });
      const fail = error => showError($("#plan-error"), error);
      const gen = $("#generate");
      if (gen) gen.addEventListener("click", async () => { try { await call(`/projects/${p.id}/plan`, "PUT", body()); await call(`/projects/${p.id}/plan/generate`, "POST"); route(); } catch (error) { fail(error); } });
      const save = $("#save-plan");
      if (save) save.addEventListener("click", async () => { try { await call(`/projects/${p.id}/plan`, "PUT", body()); route(); } catch (error) { fail(error); } });
      const lock = $("#lock");
      if (lock) lock.addEventListener("click", async () => { try { await call(`/projects/${p.id}/plan`, "PUT", body()); await call(`/projects/${p.id}/plan/lock`, "POST"); route(); } catch (error) { fail(error); } });
      const unlock = $("#unlock");
      if (unlock) unlock.addEventListener("click", async () => { try { await call(`/projects/${p.id}/plan/unlock`, "POST"); route(); } catch (error) { fail(error); } });
    }
    render();
  }

  async function raiseTab(box, data, env) {
    const p = data.project;
    const [files, smart] = await Promise.all([call(`/projects/${p.id}/excel?env=${env}`), call("/smartit/status")]);
    const checks = data.envs[env].checks;
    const fails = checks.filter(c => c.status === "fail");
    const gate = checks.find(c => c.id === "E-GATE" && c.status === "fail");
    const dup = checks.find(c => c.id === "E-DUP" && c.status === "fail");
    const window = (p.plan.windows || {})[env] || {};
    const job = smart.active && smart.active.project_id === p.id ? smart.active : null;
    box.innerHTML = `<div class="grid" style="grid-template-columns:minmax(0,3fr) minmax(320px,2fr)">
      <div style="display:flex;flex-direction:column;gap:16px;min-width:0">
        <section class="card env env-${env}"><div class="card-head"><h2>1 · Readiness</h2>${fails.length ? chip([`${fails.length} failing`, "bad"]) : chip(["Nothing blocking", "ok"])}</div>
          ${fails.length ? checksList(fails) : '<p class="muted" style="margin:0">All blocking checks pass. Warnings are on the Readiness tab.</p>'}</section>
        <section class="card"><div class="card-head"><div><h2>2 · Excel attachment</h2><p>${data.use_case && data.use_case.excel_template ? `Template ${esc(data.use_case.excel_template)} with its cell map` : "Default workbook (no template for this use case yet)"}. Each file is read back and fingerprinted.</p></div>
          <button type="button" class="button small" id="excel">Generate ${ENV_LABEL[env]} Excel</button></div>
          <div id="excel-message"></div>
          ${files.files.length ? `<div class="table-box"><table><thead><tr><th>File</th><th>Created</th><th>SHA-256</th></tr></thead><tbody>
            ${files.files.map(f => `<tr><td>${f.exists ? `<a href="${API}/excel/${f.id}/download">${esc(f.filename)}</a>` : esc(f.filename) + " (missing)"}</td><td class="muted">${esc(when(f.created_at))}</td><td class="mono muted" title="${esc(f.sha256)}">${esc(f.sha256.slice(0, 12))}…</td></tr>`).join("")}</tbody></table></div>`
            : '<p class="muted" style="margin:0">None yet. Starting the Smart IT automation makes a fresh one.</p>'}</section>
        <section class="card"><div class="card-head"><div><h2>3 · Fill Smart IT</h2><p>Opens Smart IT in Chrome, fills the form from the field map, reads every field back, then waits for <strong>you</strong> to click Save. BMC Helix never saves.</p></div></div>
          ${!smart.playwright ? `<div class="hint">Playwright is not installed for OWL's Python. In the owl folder run <code>backend/.venv/bin/pip install playwright</code> and restart OWL. It uses your installed Chrome.</div>` : ""}
          ${dup ? `<div class="hint">Already open: <strong class="mono">${esc(dup.detail)}</strong>.</div>` : ""}
          <div class="actions">
            <button type="button" class="button primary" id="start"${!smart.playwright || dup || (smart.active && !job) ? " disabled" : ""}>Open Smart IT and fill ${ENV_LABEL[env]}</button>
            ${fails.length && !dup ? `<label class="toggle"><input type="checkbox" id="force">Start despite ${fails.length} failing check${fails.length === 1 ? "" : "s"}</label>` : ""}
            <a class="link-button" href="#/connections">Field map</a></div>
          ${smart.active && !job ? `<div class="hint">Another Smart IT job is running for a different project.</div>` : ""}
          <div id="job">${job ? "" : ""}</div></section>
      </div>
      <section class="card"><h2>Record by hand</h2><p class="muted" style="margin:0">If you raised the change yourself, record its number here.</p>
        ${dup ? "" : `<form id="change-form" class="form" novalidate><div id="change-error"></div>
          <label class="field">Change number<input type="text" name="crq" class="mono" placeholder="CRQ000001234567" required></label>
          <label class="field">Smart IT link<input type="url" name="url" placeholder="${esc(data.settings.smartit_url)}…"></label>
          <div class="form-grid" style="grid-template-columns:1fr 1fr">
            <label class="field">Window start<input type="datetime-local" name="window_start" value="${esc(window.start || "")}"></label>
            <label class="field">Window end<input type="datetime-local" name="window_end" value="${esc(window.end || "")}"></label></div>
          <label class="field">Status<select name="status">${Object.entries(STATUS).filter(([k]) => !["closed", "cancelled", "failed"].includes(k)).map(([k, v]) => `<option value="${k}">${v[0]}</option>`).join("")}</select></label>
          <label class="field">Summary<textarea name="summary" rows="3">[${ENV_LABEL[env].toUpperCase()}] ${esc(p.summary)}</textarea></label>
          ${gate ? `<label class="field">Reason to record out of order<textarea name="override_reason" rows="2"></textarea><small>${esc(gate.detail)}. The reason is stored with the change.</small></label>` : ""}
          <button type="submit" class="button">Record change</button></form>`}
      </section></div>`;

    $("#excel").addEventListener("click", async () => {
      try { await call(`/projects/${p.id}/excel?env=${env}`, "POST"); route(); }
      catch (error) { showError($("#excel-message"), error); }
    });
    $("#start").addEventListener("click", async event => {
      event.target.disabled = true;
      const force = $("#force") && $("#force").checked;
      try { const r = await call(`/projects/${p.id}/smartit?env=${env}${force ? "&force=true" : ""}`, "POST"); follow(r.job.id); }
      catch (error) { showError($("#job"), error); event.target.disabled = false; }
    });
    const form = $("#change-form");
    if (form) form.addEventListener("submit", async event => {
      event.preventDefault();
      const body = {project_id: p.id, env};
      for (const [k, v] of new FormData(form).entries()) body[k] = String(v).trim();
      try { await call("/changes", "POST", body); route(); } catch (error) { showError($("#change-error"), error); }
    });
    if (job) follow(job.id);

    async function follow(jobId) {
      stopPolling();
      let r;
      try { r = await call(`/smartit/jobs/${jobId}`); } catch (error) { showError($("#job"), error); return; }
      const box = $("#job");
      if (!box) return;
      const s = r.status || {}, j = r.job;
      const fields = s.fields || [];
      const active = ["starting", "waiting_login", "filling", "verifying", "waiting_save"].includes(j.phase);
      box.innerHTML = `<div class="card" style="background:var(--raised)">
        <div class="card-head"><div>${chip(PHASE[j.phase] || [j.phase, "plain"])} <span class="muted">Job ${j.id}</span></div>
          ${active ? `<button type="button" class="button small danger" id="stop">Stop</button>` : ""}</div>
        <p style="margin:0">${esc(j.message || s.message || "")}</p>
        ${fields.length ? `<div class="table-box"><table><thead><tr><th>Field</th><th>Filled with</th><th>Smart IT shows</th><th>Check</th></tr></thead><tbody>
          ${fields.map(f => `<tr><td><strong>${esc(f.label)}</strong></td><td style="max-width:260px;white-space:pre-line;overflow-wrap:anywhere">${esc(f.intended)}</td>
            <td style="max-width:260px;white-space:pre-line;overflow-wrap:anywhere">${f.error ? `<span class="error-text">${esc(f.error)}</span>` : esc(f.actual)}</td>
            <td>${f.match ? chip([f.error ? "Skipped" : "Match", f.error ? "plain" : "ok"]) : chip(["Differs", "bad"])}</td></tr>`).join("")}</tbody></table></div>` : ""}
        ${j.crq ? `<div class="notice">Captured <strong class="mono">${esc(j.crq)}</strong>${j.change_id ? " and recorded in the register." : ""}</div>` : ""}
        ${r.record_error ? `<div class="error">${esc(r.record_error)}</div>` : ""}
        ${(s.screenshots || []).length ? `<div class="chips">${s.screenshots.map(n => `<a class="chip plain" href="${API}/smartit/jobs/${j.id}/screenshots/${encodeURIComponent(n)}" target="_blank" rel="noopener">${esc(n)}</a>`).join("")}</div>` : ""}
      </div>`;
      const stop = $("#stop");
      if (stop) stop.addEventListener("click", async () => { stop.disabled = true; await call(`/smartit/jobs/${j.id}/stop`, "POST").catch(() => {}); follow(j.id); });
      if (active) poller = setTimeout(() => follow(jobId), 2000);
      else if (j.change_id) setTimeout(() => { if (location.hash.includes(`/project/${p.id}`)) route(); }, 2500);
    }
  }

  function historyTab(box, data) {
    const all = ENVS.flatMap(e => (data.envs[e].changes || []).map(c => ({...c, env: e}))).reverse();
    box.innerHTML = `<section class="card"><h2>Change history</h2>${all.length ? `<div class="table-box"><table>
      <thead><tr><th>Env</th><th>Change</th><th>Window</th><th>Status</th><th>Recorded</th><th>Notes</th></tr></thead>
      <tbody>${all.map(c => `<tr><td>${envBadge(c.env)}</td><td>${crqLink(c)}</td><td>${esc(windowText(c))}</td><td>${statusChip(c.status)}</td><td class="muted">${day(c.raised_at)}</td><td class="muted" style="white-space:pre-line">${esc(c.notes)}</td></tr>`).join("")}</tbody></table></div>`
      : '<p class="muted">No changes recorded yet.</p>'}</section>`;
  }

  // ------------------------------------------------------------------ changes register

  async function changesPage(params) {
    const mode = params.get("view") === "project" ? "project" : "env";
    const status = params.get("status") || "", q = params.get("q") || "";
    const data = await call(`/changes?status=${encodeURIComponent(status)}&q=${encodeURIComponent(q)}`);
    const rows = data.changes;
    const link = changes => "#/changes?" + new URLSearchParams({view: mode, status, q, ...changes}).toString();
    const statusSelect = c => `<select data-change="${c.id}" aria-label="Status of ${esc(c.crq)}" style="min-height:32px;width:auto">${Object.entries(STATUS).map(([k, v]) => `<option value="${k}"${k === c.status ? " selected" : ""}>${v[0]}</option>`).join("")}</select>`;
    const table = list => `<div class="table-box"><table><thead><tr><th>Change</th><th>Project</th><th>Summary</th><th>Scheduled</th><th>Status</th><th>Recorded</th></tr></thead>
      <tbody>${list.map(c => `<tr><td>${crqLink(c)}</td>
        <td><a href="#/project/${c.project_id}?env=${c.env}">${esc(c.project_name)}</a><br><small class="muted">${esc(c.project_code)}${c.use_case ? " · " + esc(c.use_case) : ""}</small></td>
        <td style="max-width:420px">${esc(c.summary)}</td><td>${esc(windowText(c))}</td><td>${statusSelect(c)}</td><td class="muted">${day(c.raised_at)}</td></tr>`).join("")}</tbody></table></div>`;

    let body;
    if (mode === "env") {
      body = ENVS.map(e => {
        const list = rows.filter(c => c.env === e);
        const open = list.filter(c => ["pending_approval", "scheduled", "implemented"].includes(c.status)).length;
        return `<section class="env env-${e} env-box" aria-label="${ENV_LABEL[e]} changes"><header>${envBadge(e)}
          <div><h2>${ENV_TITLE[e]}</h2><span class="meta">${list.length ? (open ? `${open} open · ${list.length - open} closed or cancelled` : "None open") : "Nothing recorded"}</span></div>
          <span class="count">${list.length} change${list.length === 1 ? "" : "s"}</span></header>
          ${list.length ? table(list) : `<p class="none">No ${ENV_LABEL[e]} changes${status || q ? " match" : " recorded yet"}.</p>`}</section>`;
      }).join("");
    } else {
      const projects = [...new Map(rows.map(c => [c.project_id, c])).values()];
      body = projects.length ? projects.map(p => `<section class="card"><div class="card-head"><div><h2><a href="#/project/${p.project_id}">${esc(p.project_name)}</a></h2><p>${esc(p.project_code)}${p.use_case ? " · " + esc(p.use_case) : ""}</p></div></div>
        <div class="pipeline">${ENVS.map(e => { const list = rows.filter(c => c.project_id === p.project_id && c.env === e); const last = list[0];
          return `<div class="env env-${e} stage-card" style="cursor:default">${envBadge(e)}${last ? `${crqLink(last)}<small class="muted">${esc(windowText(last))}</small>${statusChip(last.status)}${list.length > 1 ? `<small class="muted">+${list.length - 1} earlier</small>` : ""}` : '<small class="muted">Not raised</small>'}</div>`; }).join("")}</div></section>`).join("")
        : `<div class="empty">No changes${status || q ? " match" : " recorded yet"}.</div>`;
    }

    view.innerHTML = `
      <div class="head"><div><h1>Changes</h1><p>Every change number recorded, with its Smart IT link and schedule.</p></div>
        <div class="actions"><a class="button" href="${API}/changes.csv">Export CSV</a></div></div>
      <div class="actions">
        <div class="tabs" role="tablist" style="border:0">
          <a role="tab" href="${link({view: "env"})}" aria-selected="${mode === "env"}">By environment</a>
          <a role="tab" href="${link({view: "project"})}" aria-selected="${mode === "project"}">By project</a></div>
        <label class="field" style="flex-direction:row;align-items:center">Status <select id="status-filter" style="width:auto"><option value="">All</option>${Object.entries(STATUS).map(([k, v]) => `<option value="${k}"${k === status ? " selected" : ""}>${v[0]}</option>`).join("")}</select></label>
        <form id="search" style="margin-left:auto"><input type="search" name="q" value="${esc(q)}" placeholder="Change number, project or summary" aria-label="Search changes" style="width:300px"></form>
      </div>
      <div id="register-error"></div>
      ${body}`;
    $("#status-filter").addEventListener("change", e => { location.hash = link({status: e.target.value}); });
    $("#search").addEventListener("submit", e => { e.preventDefault(); location.hash = link({q: new FormData(e.target).get("q")}); });
    view.querySelectorAll("[data-change]").forEach(sel => {
      const before = sel.value;
      sel.addEventListener("change", async () => {
        try { await call(`/changes/${sel.dataset.change}`, "PUT", {status: sel.value}); route(); }
        catch (error) { sel.value = before; showError($("#register-error"), error); }
      });
    });
  }

  // ------------------------------------------------------------------ patterns and rules

  async function patternsPage(params) {
    const [cat, sets] = await Promise.all([getCatalog(true), call("/rule-sets")]);
    const tab = ["aws", "azure", "onprem"].includes(params.get("tab")) ? params.get("tab") : "aws";
    const setNames = Object.fromEntries(sets.rule_sets.map(s => [s.id, s.name]));
    const statusKind = {approved: "ok", proposed: "warn", draft: "plain"};
    const DETAIL = [["reference", "Reference (Jira / request ID)"], ["change_owner", "Change owner / implementer"]];
    function changeDetailsFields(u) {
      const d = u.change_details || {};
      return `<fieldset class="change-details"><legend>Change details <small style="font-weight:400" class="muted">every project on ${esc(u.code)} uses these</small></legend>
        <div class="form-grid">${DETAIL.map(([k, label]) => `<label class="field">${label}<input type="text" name="cd_${k}" value="${esc(d[k] || "")}"></label>`).join("")}
          <label class="field wide">Business justification<textarea name="cd_justification" rows="3">${esc(d.justification || "")}</textarea></label></div></fieldset>`;
    }

    // One project for the whole page (every use case); its cloud accounts are the application accounts.
    const mine = await call("/projects").then(r => r.projects).catch(() => []);
    const pid = params.has("project") ? params.get("project") : (() => { try { return localStorage.getItem("bmc-link-project") || ""; } catch (e) { return ""; } })();
    const chosen = mine.some(p => String(p.id) === String(pid)) ? pid : "";
    try { localStorage.setItem("bmc-link-project", chosen); } catch (e) { /* optional */ }
    // A UC's details can be folded away; the choice is remembered per UC.
    const folded = code => { try { return localStorage.getItem(`bmc-fold-${code}`) === "1"; } catch (e) { return false; } };
    const fold = (code, title, html) => html ? `<details class="uc-fold" data-fold="${esc(code)}" style="margin-top:12px"${folded(code) ? "" : " open"}><summary class="link-button" style="text-decoration:none;font-weight:600">${esc(title)}</summary>${html}</details>` : "";
    let ingressBlock = "";  // UC-2 details, filled by sharedLinksHtml and shown inside the UC-2 card
    // UC-5: the EKS egress sheet's values per environment for the tech assets the project uses.
    async function eksHtml() {
      if (!chosen) return `<p class="muted" style="margin:10px 0 0;font-size:13px">Pick a project at the top to see its UC-5 details here.</p>`;
      const d = await call(`/eks-egress?project_id=${encodeURIComponent(chosen)}`);
      if (!d.envs.length) return `<p class="muted" style="margin:10px 0 0;font-size:13px">This project has no AWS account set for any environment.</p>`;
      const c = v => v ? `<span class="mono copy" data-copy="${esc(v)}" title="Click to copy">${esc(v)}</span>` : `<span class="muted">-</span>`;
      const icon = e => ` <a class="icon-link" href="${API}/eks-egress/export?project_id=${encodeURIComponent(chosen)}&env=${e}" download title="Export ${esc(d.env_labels[e])} to Excel" aria-label="Export ${esc(d.env_labels[e])} to Excel"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v3h16v-3"/></svg></a>`;
      const head = `<thead><tr><th></th>${d.envs.map(e => `<th>${esc(d.env_labels[e])}${icon(e)}</th>`).join("")}</tr></thead>`;
      const row = (label, f) => `<tr><th scope="row">${label}</th>${d.envs.map(e => `<td>${f(d.values[e])}</td>`).join("")}</tr>`;
      const n = Math.max(...d.envs.map(e => d.values[e].blocks.length), 0);
      const per = [...Array(n).keys()].map(i => {
        const at = e => d.values[e].blocks[i];
        const first = d.values[d.envs.find(e => at(e))].blocks[i];
        return `<tr class="group"><th colspan="${d.envs.length + 1}">Tech asset ${esc(first.asset_id)}${first.name ? ` · ${esc(first.name)}` : ""}</th></tr>`
          + row("Assetuuid", v => v.blocks[i] ? c(v.blocks[i].assetuuid) : c(""))
          + row("Eks Cluster Name", v => v.blocks[i] ? c(v.blocks[i].cluster) : c(""))
          + row("Mastercard endpoint ports", v => v.blocks[i] && v.blocks[i].daus.length ? v.blocks[i].daus.map(x => c(x.uuid) + ` <small class="muted">443${Object.entries(x.services || {}).map(([k, p]) => `, ${k === "DCaaS" ? "DCaaS attestation" : k}: ${p || "-"}`).join("")}</small>`).join("<br>") : c(""))
          + row("vpcEndpoints / s3GatewayEndpoint / dynamoDbGatewayEndpoint", v => v.blocks[i] && v.blocks[i].daus.length ? v.blocks[i].daus.map(x => c(x.uuid) + ` <small class="muted">${["vpcEndpoints", "s3GatewayEndpoint", "dynamoDbGatewayEndpoint"].map(f => x.flags[f] ? "TRUE" : "FALSE").join(" / ")}</small>`).join("<br>") : c(""))
          + row("Deployable assets (dauuid)", v => v.blocks[i] && v.blocks[i].daus.length ? v.blocks[i].daus.map(x => c(x.uuid) + (x.name ? ` <small class="muted">${esc(x.name)}</small>` : "")).join("<br>") : c(""));
      }).join("");
      const notes = [...new Set(d.envs.flatMap(e => d.values[e].notes))];
      return `<div class="svc-box" style="margin-top:10px"><h3>Details for ${esc(d.project.code)} · ${d.scope.all ? "all tech assets" : `${d.scope.assets.length} tech asset(s) picked`}</h3>
        <div class="table-box"><table class="found shared-link">${head}<tbody>
        ${row("Hosting env", v => c(v.hosting))}${row("Application env", v => c(v.app_env))}${row("Region", v => c(v.region))}${row("Account ID", v => c(v.account_id))}${per}</tbody></table></div>
        ${notes.length ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${notes.map(esc).join(" · ")}</p>` : ""}</div>`;
    }
    // UC-10: user authenticated access, the firewall review form per environment.
    async function uaaHtml() {
      if (!chosen) return `<p class="muted" style="margin:10px 0 0;font-size:13px">Pick a project at the top to see its UC-10 details here.</p>`;
      const d = await call(`/uaa?project_id=${encodeURIComponent(chosen)}`);
      if (!d.envs.length) return `<p class="muted" style="margin:10px 0 0;font-size:13px">This project has no environment set up yet.</p>`;
      const c = v => v ? String(v).split("\n").map(x => `<span class="mono copy" data-copy="${esc(x)}" title="Click to copy">${esc(x)}</span>`).join("<br>") : `<span class="muted">-</span>`;
      const icon = e => ` <a class="icon-link" href="${API}/uaa/export?project_id=${encodeURIComponent(chosen)}&env=${e}" download title="Export ${esc(d.env_labels[e])} to Excel" aria-label="Export ${esc(d.env_labels[e])} to Excel"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v3h16v-3"/></svg></a>`;
      const row = (label, f) => `<tr><th scope="row">${label}</th>${d.envs.map(e => `<td>${c(Array.isArray(d.values[e][f]) ? d.values[e][f].join("\n") : d.values[e][f])}</td>`).join("")}</tr>`;
      const notes = [...new Set(d.envs.flatMap(e => d.values[e].notes))];
      return `<div class="svc-box" style="margin-top:10px"><h3>Details for ${esc(d.project.code)} · Firewall access request form <button type="button" class="uaa-refresh" title="Run nslookup on every .sep record now" style="margin-left:8px">Refresh IPs</button></h3><div class="table-box"><table class="found shared-link">
        <thead><tr><th></th>${d.envs.map(e => `<th>${esc(d.env_labels[e])}${icon(e)}</th>`).join("")}</tr></thead><tbody>
        ${row("AD User Group Name", "ad_group")}${row("Destination Name", "destination")}${row("Destination IP (nslookup)", "ips")}${row("Destination Port", "port")}${row("Protocol", "protocol")}${row("Notes", "notes_text")}</tbody></table></div>
        <p class="muted" style="margin:6px 0 0;font-size:13px">The firewall access request form is raised for every project and carries Connectivity Additions, User Authenticated Access (this), Connectivity Decom / Removals and the Egress section. The export has all of them; only User Authenticated Access and Egress are filled in for now.</p>
        ${notes.length ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${notes.map(esc).join(" · ")}</p>` : ""}</div>`;
    }
    const uaaBlock = tab === "aws" ? await uaaHtml().catch(e => `<p class="error">${esc(e.message)}</p>`) : "";
    // UC-7: the Databricks connectivity sheet's values per environment.
    async function dbxHtml() {
      if (!chosen) return `<p class="muted" style="margin:10px 0 0;font-size:13px">Pick a project at the top to see its UC-7 details here.</p>`;
      const d = await call(`/dbx?project_id=${encodeURIComponent(chosen)}`);
      if (!d.envs.length) return `<p class="muted" style="margin:10px 0 0;font-size:13px">This project has no AWS account set for any environment.</p>`;
      const c = v => v ? String(v).split("\n").map(x => `<span class="mono copy" data-copy="${esc(x)}" title="Click to copy">${esc(x)}</span>`).join("<br>") : `<span class="muted">-</span>`;
      const icon = e => ` <a class="icon-link" href="${API}/dbx/export?project_id=${encodeURIComponent(chosen)}&env=${e}" download title="Export ${esc(d.env_labels[e])} to Excel" aria-label="Export ${esc(d.env_labels[e])} to Excel"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v3h16v-3"/></svg></a>`;
      const row = (label, f) => `<tr><th scope="row">${label}</th>${d.envs.map(e => `<td>${c(d.values[e][f])}</td>`).join("")}</tr>`;
      const notes = [...new Set(d.envs.flatMap(e => d.values[e].notes))];
      return `<div class="svc-box" style="margin-top:10px"><h3>Details for ${esc(d.project.code)}</h3><div class="table-box"><table class="found shared-link">
        <thead><tr><th></th>${d.envs.map(e => `<th>${esc(d.env_labels[e])}${icon(e)}</th>`).join("")}</tr></thead><tbody>
        <tr class="group"><th colspan="${d.envs.length + 1}">Source</th></tr>${row("AWS account no", "account_id")}${row("VPC id (env)", "vpc_id")}${row("Region", "region")}
        <tr class="group"><th colspan="${d.envs.length + 1}">Destination</th></tr>${row("Databricks Account - SaaS", "dbx_account")}${row("DNS record name/URL", "url")}${row("Ports", "port")}${row("VPC endpoint service name", "service")}</tbody></table></div>
        ${notes.length ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${notes.map(esc).join(" · ")}</p>` : ""}</div>`;
    }
    const dbxBlock = tab === "aws" ? await dbxHtml().catch(e => `<p class="error">${esc(e.message)}</p>`) : "";
    const eksBlock = tab === "aws" ? await eksHtml().catch(e => `<p class="error">${esc(e.message)}</p>`) : "";
    const linksHtml = tab === "aws" ? await sharedLinksHtml().catch(e => `<p class="error">${esc(e.message)}</p>`) : "";
    const cards = tab === "onprem"
      ? cat.zones.flatMap(s => s.zones.map(z => `<article class="card pattern"><span class="code">${esc(s.label)}</span><h3>${esc(z)}</h3>
          <p>On-prem zone. Use cases that reach on-prem pick it as source or destination.</p>
          <div class="chips">${cat.use_cases.filter(u => u.reaches_onprem).map(u => `<span class="chip plain">${esc(u.code)}</span>`).join("")}</div></article>`)).join("")
      : cat.use_cases.filter(u => u.platform === tab).map(u => `<article class="card pattern${(u.code === "UC-3" && linksHtml) || (u.code === "UC-2" && ingressBlock) || (u.code === "UC-5" && eksBlock) || (u.code === "UC-7" && dbxBlock) || (u.code === "UC-10" && uaaBlock) ? " wide" : ""}" id="uc-${esc(u.code)}">
          <div class="card-head"><span class="code">${esc(u.code)}</span>${chip([u.status[0].toUpperCase() + u.status.slice(1), statusKind[u.status]])}</div>
          <h3>${esc(u.name)}</h3><p>${esc(u.description)}</p>
          ${u.also_involves ? `<small class="muted">Also involves: ${esc(u.also_involves)}</small>` : ""}
          <div class="chips">${u.rule_sets.length ? u.rule_sets.map(s => `<span class="chip">${esc(setNames[s] || s)}</span>`).join("") : '<span class="muted">No rule sets</span>'}${u.reaches_onprem ? '<span class="chip plain">Reaches on-prem</span>' : ""}</div>
          <details><summary class="link-button" style="text-decoration:none">Change template</summary>
            <form class="form use-case-form" data-code="${esc(u.code)}" style="margin-top:10px">
              <label class="field">Summary<input type="text" name="cd_summary" value="${esc((u.change_details || {}).summary || "")}" placeholder="Used as the change record's Summary"></label>
              <label class="field">Description<textarea name="cd_description" rows="4" placeholder="Used as the change record's Description">${esc((u.change_details || {}).description || "")}</textarea></label>
              <div class="form-message"></div><button type="submit" class="button primary small" style="align-self:flex-start">Save change template</button>
            </form>
</details>${u.code === "UC-3" ? fold("UC-3", "VPC to VPC connectivity · SPM and SAS", linksHtml) : ""}${u.code === "UC-10" ? fold("UC-10", "Firewall access request form · user authenticated access", uaaBlock) : ""}${u.code === "UC-7" ? fold("UC-7", "Databricks connectivity · source VPC and workspace", dbxBlock) : ""}${u.code === "UC-5" ? fold("UC-5", "EKS egress · tech assets, cluster and deployable assets", eksBlock) : ""}${u.code === "UC-2" ? fold("UC-2", "Ingress details · centralized NLB / PrivateLink", ingressBlock) : ""}</article>`).join("");

    const ruleForm = (r, setId) => `<form class="rule-form" data-rule="${r ? esc(r.id) : ""}" data-set="${esc(setId)}">
      <label class="field">Rule<input type="text" name="text" value="${esc(r ? r.text : "")}" required></label>
      <label class="field">Type<select name="type">${Object.entries(RULE_TYPE).map(([k, v]) => `<option value="${k}"${r && r.type === k ? " selected" : ""}>${v}</option>`).join("")}</select></label>
      <label class="field">Checked at<select name="checked_at">${Object.entries(CHECKED_AT).map(([k, v]) => `<option value="${k}"${r && r.checked_at === k ? " selected" : ""}>${v}</option>`).join("")}</select></label>
      <label class="field">If broken<select name="severity"><option value="block"${r && r.severity === "block" ? " selected" : ""}>Block</option><option value="warn"${r && r.severity === "warn" ? " selected" : ""}>Warn</option></select></label>
      <label class="field wide">Format or example<input type="text" name="example" class="mono" value="${esc(r ? r.example : "")}"></label>
      <div class="actions wide"><button type="submit" class="button small primary">${r ? "Save rule" : "Add rule"}</button>${r ? `<button type="button" class="button small danger" data-delete-rule="${esc(r.id)}">Delete</button>` : ""}<span class="form-message"></span></div>
    </form>`;

    // AWS -> Shared services -> SPM and SAS: the project's source and each shared service's destination, per environment.
    async function sharedLinksHtml() {
      const data = await call(`/shared-links${chosen ? `?project_id=${encodeURIComponent(chosen)}` : ""}`);
      const picked = data.services.filter(x => x.picked);
      const shown = chosen && picked.length ? picked : data.services;
      const cell = values => { const v = [...new Set(values.filter(Boolean).map(String))]; return v.length ? v.map(x => `<span class="mono copy" data-copy="${esc(x)}" title="Click to copy">${esc(x)}</span>`).join("<br>") : `<span class="muted">—</span>`; };
      // One container per shared service (SPM, SAS), each with the project's Source and that service's Destination.
      // With a project chosen only its environments are shown; each environment has an export icon (.xlsx).
      const envs = chosen ? data.envs.filter(e => shown.some(svc => svc.envs[e].source && svc.envs[e].source.account_id)) : data.envs;
      const cols = envs.length ? envs : data.envs;
      const exportIcon = e => chosen ? ` <a class="icon-link" href="${API}/shared-links/export?project_id=${encodeURIComponent(chosen)}&env=${e}" download title="Export ${esc(data.env_labels[e])} to Excel" aria-label="Export ${esc(data.env_labels[e])} to Excel"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v3h16v-3"/></svg></a>` : "";
      const container = svc => {
        const rows = (title, items) => `<tr class="group"><th colspan="${cols.length + 1}">${title}</th></tr>` + items.map(([label, fn]) =>
          `<tr><th scope="row">${label}</th>${cols.map(e => `<td>${fn(svc.envs[e])}</td>`).join("")}</tr>`).join("");
        const named = (x, f) => f === "account_id" && x && x.account_name ? `<br><small class="muted">${esc(x.account_name)}</small>` : "";  // the account's name under its number
        const src = f => d => d.source ? cell([d.source[f]]) + named(d.source, f) : `<span class="muted">pick a project</span>`;
        const dest = f => d => cell([d.destination[f]]) + named(d.destination, f);
        const eps = f => d => cell((d.destination.endpoints || []).flatMap(x => f === "dns_name" ? String(x[f] || "").split(/,\s*/) : [Array.isArray(x[f]) ? x[f].join(", ") : x[f]]));
        // A safe bet when the names do not say which VPC is which: pick one of the account's VPCs for an environment.
        const pick = d => { const o = d.destination.vpc_options || []; return o.length ? `<select class="vpc-pin" data-service="${esc(svc.key)}" data-env="${d.destination.env}" aria-label="VPC for ${esc(svc.key)} ${esc(data.env_labels[d.destination.env])}"><option value="">Auto (from names)</option>${o.map(v => `<option value="${esc(v.vpc_id)}"${v.vpc_id === d.destination.pinned ? " selected" : ""}>${esc(v.vpc_id)}${v.name ? ` · ${esc(v.name)}` : ""}${v.has_service ? "" : " · no endpoint service"}</option>`).join("")}</select>` : `<span class="muted">—</span>`; };
        const notes = cols.map(e => svc.envs[e].destination.note || (svc.envs[e].source && svc.envs[e].source.note)).filter(Boolean);
        return `<div class="svc-box"><h3>${esc(svc.key)}${svc.picked ? ` <span class="chip ok">picked by the project</span>` : ""}</h3>
          <div class="table-box"><table class="found shared-link"><thead><tr><th></th>${cols.map(e => `<th>${esc(data.env_labels[e])}${exportIcon(e)}</th>`).join("")}</tr></thead><tbody>
          ${rows("Source", [["AWS account no", src("account_id")], ["VPC id (env)", src("vpc_id")], ["Region", src("region")]])}
          ${rows("Destination", [["AWS account no", dest("account_id")], ["VPC id (env)", eps("vpc_id")], ["DNS name / URL", eps("dns_name")],
            ["Destination ports", eps("ports")], ["VPC endpoint service name", eps("endpoint_service_name")], ["Use VPC", pick]])}</tbody></table></div>
          ${notes.length ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${[...new Set(notes)].map(esc).join(" · ")}</p>` : ""}</div>`;
      };
      // UC-2: the same values the UC-2 sheet carries, per environment of the chosen project.
      let ingressHtml = `<p class="muted" style="margin:10px 0 0;font-size:13px">Pick a project under AWS › Shared services to see its UC-2 details here.</p>`;
      if (chosen) {
        const ing = await call(`/ingress?project_id=${encodeURIComponent(chosen)}`).catch(() => null);
        if (ing && ing.envs.length) {
          const icell = v => v ? String(v).split(/\n|,\s*/).filter(Boolean).map(x => `<span class="mono copy" data-copy="${esc(x)}" title="Click to copy">${esc(x)}</span>`).join("<br>") : `<span class="muted">-</span>`;
          const irows = (title, items) => `<tr class="group"><th colspan="${ing.envs.length + 1}">${title}</th></tr>` + items.map(([label, f]) =>
            `<tr><th scope="row">${label}</th>${ing.envs.map(e => `<td>${icell(ing.values[e][f])}</td>`).join("")}</tr>`).join("");
          const useRow = e => { const v = ing.values[e], o = v.central_options || []; return o.length ? `<select class="vpc-pin" data-service="UC-2 central" data-env="${e}" aria-label="Use centralized VPC for ${esc(ing.env_labels[e])}"><option value="">Auto</option>${o.map(x => `<option value="${esc(x.vpc_id)}"${x.vpc_id === v.central_pin ? " selected" : ""}>${esc(x.vpc_id)}${x.name ? ` · ${esc(x.name)}` : ""}</option>`).join("")}</select>` : `<span class="muted">-</span>`; };
          const inotes = [...new Set(ing.envs.flatMap(e => ing.values[e].notes))];
          ingressHtml = `<div class="svc-box" id="uc2-details" style="margin-top:10px"><h3>Details for ${esc(ing.project.code)}</h3>
            <div class="table-box"><table class="found shared-link"><thead><tr><th></th>${ing.envs.map(e => `<th>${esc(ing.env_labels[e])}${exportIcon(e).replace("/shared-links/export", "/ingress/export")}</th>`).join("")}</tr></thead><tbody>
            ${irows("Source - Centralized VPC", [["AWS account no", "central_account"], ["VPC id (env)", "central_vpc"]])}<tr><th scope="row">Use VPC</th>${ing.envs.map(e => `<td>${useRow(e)}</td>`).join("")}</tr>
            ${irows("Application VPC", [["AWS account no", "app_account"], ["VPC id (env)", "app_vpc"], ["DnsName - SEP URL", "dns"], ["NLB DNS name", "nlb"], ["VPC endpoint service ID", "service_id"], ["ServiceDestinationPort", "port"]])}</tbody></table></div>
            ${inotes.length ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${inotes.map(esc).join(" · ")}</p>` : ""}</div>`;
        }
      }
      ingressBlock = ingressHtml;
      return `<div id="shared-links" style="margin-top:16px;border-top:1px solid var(--line-soft);padding-top:12px"><div class="card-head"><div><h2>AWS › Shared services › SPM and SAS</h2>
        <p class="muted" style="margin:2px 0 0">Each shared service shows the project's source (account, VPC, region) and its own destination, each in its account in AWS Inventory (Dev and Stage in its nonp account, MTF and Prod in its prod account); its VPC, DNS name, port and VPC endpoint service name are read from the inventory.${chosen && picked.length ? " Showing the shared services this project picked." : ""}</p></div></div>
        ${chosen && data.services.length && !picked.length ? `<p class="notice">This project has not picked SPM or SAS under “Shared services involved”; both are shown.</p>` : ""}
        ${shown.map(container).join("")}
</div>`;
    }

    view.innerHTML = `
      <div class="head"><div><h1>Patterns &amp; rules</h1><p>Approved patterns decide what a project needs. Rule sets decide what must be true before a change is raised.</p></div>
        <label class="field" style="min-width:300px">Project (its cloud accounts are the application accounts)<select id="link-project"><option value="">No project</option>${mine.map(p => `<option value="${p.id}"${String(p.id) === String(chosen) ? " selected" : ""}>${esc(p.code)} · ${esc(p.name)}</option>`).join("")}</select></label></div>
      <section class="card"><div class="card-head"><h2>Approved patterns</h2></div>
        <label class="field" style="margin:0 0 10px"><span class="visually-hidden">Search approved patterns</span>
          <input type="search" id="pattern-search" placeholder="Search all approved patterns: code, name, description, rule set, on-prem zone…" autocomplete="off"></label>
        <div id="pattern-results" hidden></div>
        <div id="pattern-body"><nav class="tabs" role="tablist">${[["aws", "AWS"], ["azure", "Azure"], ["onprem", "On-prem"]].map(([id, label]) => {
          const n = id === "onprem" ? cat.zones.reduce((t, s) => t + s.zones.length, 0) : cat.use_cases.filter(u => u.platform === id).length;
          return `<a role="tab" href="#/patterns?tab=${id}" aria-selected="${tab === id}">${label} · ${n}</a>`; }).join("")}</nav>
        <div class="grid">${cards}</div></div></section>`;

    view.querySelectorAll("details.uc-fold").forEach(d => d.addEventListener("toggle", () => { try { localStorage.setItem(`bmc-fold-${d.dataset.fold}`, d.open ? "0" : "1"); } catch (e) { /* optional */ } }));
    const links = $("#shared-links");
    if (links) links.addEventListener("change", async event => {
      const sel = event.target.closest("select.vpc-pin");
      if (!sel) return;
      sel.disabled = true;
      try { await call("/shared-links/pin", "PUT", { service: sel.dataset.service, env: sel.dataset.env, vpc_id: sel.value }); route(); }
      catch (e) { sel.disabled = false; alert(e.message); }
    });
    // The export icons fetch the file themselves: a failure shows its reason instead of saving an error page as a file.
    const onExport = async event => {
      const dl = event.target.closest("a.icon-link[download]");
      if (!dl) return;
      event.preventDefault();
      if (dl.dataset.busy) return;
      dl.dataset.busy = "1"; dl.style.opacity = ".5";
      try {
        const res = await fetch(dl.href);
        const type = res.headers.get("content-type") || "";
        if (!res.ok || !type.includes("spreadsheetml")) {
          let why = `HTTP ${res.status}`;
          try { const body = await res.json(); why = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail || body); } catch (e) { /* not JSON */ }
          throw new Error(why);
        }
        const name = ((res.headers.get("content-disposition") || "").match(/filename="?([^";]+)"?/) || [])[1] || "connectivity.xlsx";
        const url = URL.createObjectURL(await res.blob());
        const a = document.createElement("a");
        a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
      } catch (e) { alert(`Could not export: ${e.message}`); }
      delete dl.dataset.busy; dl.style.opacity = "";
    };
    const uaaBox = $("#uc-UC-10");
    if (uaaBox) uaaBox.addEventListener("click", async event => {
      const btn = event.target.closest("button.uaa-refresh");
      if (!btn) return;
      btn.disabled = true; btn.textContent = "Resolving...";
      try { await call(`/uaa/refresh?project_id=${encodeURIComponent(chosen)}`, "POST"); route(); }
      catch (e) { btn.disabled = false; btn.textContent = "Refresh IPs"; alert(e.message); }
    });
    for (const box of [links, $("#uc-UC-2"), $("#uc-UC-5"), $("#uc-UC-7"), $("#uc-UC-10")]) if (box) box.addEventListener("click", onExport);
    if (links) links.addEventListener("click", async event => {
      const el = event.target.closest("[data-copy]");
      if (!el || el.dataset.busy) return;
      const text = el.dataset.copy;
      try { await navigator.clipboard.writeText(text); }
      catch (e) { const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select(); try { document.execCommand("copy"); } catch (x) { /* nothing to do */ } t.remove(); }
      el.dataset.busy = "1"; el.textContent = "Copied"; el.classList.add("copied");
      setTimeout(() => { el.textContent = text; el.classList.remove("copied"); delete el.dataset.busy; }, 1000);
    });

    const search = $("#pattern-search"), results = $("#pattern-results"), body = $("#pattern-body");
    if (search) {
      const PLATFORM = {aws: "AWS", azure: "Azure", onprem: "On-prem"};
      const items = [
        ...cat.use_cases.map(u => ({tab: u.platform, anchor: `uc-${u.code}`, code: u.code, title: u.name, text: [u.code, u.name, u.description, u.also_involves, u.status,
          ...(u.rule_sets || []).map(r => setNames[r] || r), u.reaches_onprem ? "reaches on-prem" : ""].join(" "), body: u.description})),
        ...cat.zones.flatMap(z => z.zones.map(n => ({tab: "onprem", anchor: "", code: z.label, title: n, text: `${z.label} ${n} on-prem zone`, body: "On-prem zone."})))];
      const run = () => {
        const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
        results.hidden = !words.length; body.hidden = !!words.length;
        if (!words.length) return;
        const hits = items.filter(i => words.every(w => i.text.toLowerCase().includes(w)));
        results.innerHTML = `<p class="muted" style="margin:0 0 8px">${hits.length} of ${items.length} patterns</p><div class="grid">${hits.map(i =>
          `<a class="card pattern" href="#/patterns?tab=${i.tab}" data-anchor="${esc(i.anchor)}" style="text-decoration:none;color:inherit"><div class="card-head"><span class="code">${esc(i.code)}</span><span class="chip plain">${PLATFORM[i.tab] || esc(i.tab)}</span></div>
            <h3>${esc(i.title)}</h3><p>${esc(i.body || "")}</p></a>`).join("")}</div>`;
        results.querySelectorAll("a[data-anchor]").forEach(a => a.addEventListener("click", () => {
          const id = a.dataset.anchor; search.value = ""; run(); if (id) setTimeout(() => { const el = document.getElementById(id); if (el) el.scrollIntoView({block: "start"}); }, 250); }));
      };
      search.addEventListener("input", run);
    }

    const linkSelect = $("#link-project");
    if (linkSelect) linkSelect.addEventListener("change", () => { window.keepScroll = window.scrollY; location.hash = `#/patterns?tab=${tab}&project=${encodeURIComponent(linkSelect.value)}`; });
    view.querySelectorAll(".use-case-form").forEach(form => form.addEventListener("submit", async event => {
      event.preventDefault();
      const fd = new FormData(form);
      const u = cat.use_cases.find(x => x.code === form.dataset.code);
      const body = {name: u.name, description: u.description, also_involves: u.also_involves, status: u.status,
        rule_sets: u.rule_sets, reaches_onprem: !!u.reaches_onprem,
        change_details: {...(u.change_details || {}), summary: String(fd.get("cd_summary") || ""), description: String(fd.get("cd_description") || "")}};

      try { await call(`/use-cases/${encodeURIComponent(form.dataset.code)}`, "PUT", body); route(); }
      catch (error) { showError(form.querySelector(".form-message"), error); }
    }));
    view.querySelectorAll(".use-case-extras").forEach(form => form.addEventListener("submit", async event => {
      event.preventDefault();
      const fd = new FormData(form);
      const steps = String(fd.get("steps") || "").split("\n").map(l => l.trim()).filter(Boolean).map(l => {
        const [name, ...team] = l.split("|"); return {name: name.trim(), team: team.join("|").trim()}; });
      let map = {};
      try { map = String(fd.get("excel_map") || "").trim() ? JSON.parse(fd.get("excel_map")) : {}; }
      catch { showError(form.querySelector(".form-message"), new Error("The cell map is not valid JSON.")); return; }
      try { await call(`/use-cases/${encodeURIComponent(form.dataset.code)}/extras`, "PUT", {steps, excel_map: map}); route(); }
      catch (error) { showError(form.querySelector(".form-message"), error); }
    }));
    view.querySelectorAll("[data-template]").forEach(input => input.addEventListener("change", async () => {
      const file = input.files[0];
      if (!file) return;
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      try { await call(`/use-cases/${encodeURIComponent(input.dataset.template)}/template`, "POST", {filename: file.name, content_base64: btoa(binary)}); route(); }
      catch (error) { showError(input.closest("form").querySelector(".form-message"), error); }
    }));
    view.querySelectorAll("[data-remove-template]").forEach(b => b.addEventListener("click", async () => {
      await call(`/use-cases/${encodeURIComponent(b.dataset.removeTemplate)}/template`, "DELETE"); route();
    }));
    view.querySelectorAll(".rule-form").forEach(form => form.addEventListener("submit", async event => {
      event.preventDefault();
      const fd = new FormData(form);
      const body = Object.fromEntries(fd.entries());
      try {
        if (form.dataset.rule) await call(`/rules/${encodeURIComponent(form.dataset.rule)}`, "PUT", body);
        else await call(`/rule-sets/${encodeURIComponent(form.dataset.set)}/rules`, "POST", body);
        route();
      } catch (error) { showError(form.querySelector(".form-message"), error); }
    }));
    view.querySelectorAll("[data-delete-rule]").forEach(b => b.addEventListener("click", async () => {
      try { await call(`/rules/${encodeURIComponent(b.dataset.deleteRule)}`, "DELETE"); route(); }
      catch (error) { showError($("#rules-error"), error); }
    }));
  }

  // ------------------------------------------------------------------ connections

  async function connectionsPage() {
    const [overview, onprem, cat, smart, services] = await Promise.all([call("/overview"), call("/inventory/onprem"), getCatalog(true), call("/smartit/status"),
      fetch("/api/onprem-inventory/services", {cache: "no-store"}).then(r => r.ok ? r.json() : {services: []}).catch(() => ({services: []}))]);
    const s = overview.settings;
    const aws = overview.aws;
    const fresh = age => age == null ? chip(["Never synced", "bad"]) : age > s.block_days ? chip([`${age} days old`, "bad"]) : age > s.warn_days ? chip([`${age} days old`, "warn"]) : chip([age === 0 ? "Today" : `${age} days old`, "ok"]);
    view.innerHTML = `
      <div class="head"><div><h1>Connections</h1><p>Where project details come from. Each inventory's database is the source of truth; BMC Helix reads it live.</p></div></div>
      <div class="grid">
        <section class="card"><div class="card-head"><h2>AWS Inventory</h2>${aws.ready ? chip(["Connected", "ok"]) : chip(["Not found", "bad"])}</div>
          <p class="muted" style="margin:0">OWL module. Accounts, regions and VPCs for the project form and the readiness checks.</p>
          <dl class="dl"><dt>Accounts</dt><dd>${aws.accounts}</dd><dt>Last sync</dt><dd>${aws.last_sync ? esc(aws.last_sync) : "—"}</dd><dt>Freshness</dt><dd>${fresh(aws.age_days)}</dd>
            <dt>Database</dt><dd class="mono">${esc(aws.path || "—")}</dd></dl>
          <div class="actions"><a class="button" href="../aws-inventory/#/sync">Sync in AWS Inventory</a></div></section>
        <section class="card"><div class="card-head"><h2>Azure Inventory</h2>${chip(["Planned", "plain"])}</div>
          <p class="muted" style="margin:0">OWL module, to be built like AWS Inventory. Until then, Azure rows on a project are entered by hand.</p></section>
        <section class="card"><div class="card-head"><h2>On-prem services</h2>${services.services.length ? chip([`${services.services.length} service${services.services.length === 1 ? "" : "s"}`, "ok"]) : chip(["No services", "warn"])}</div>
          <p class="muted" style="margin:0">OWL module. On-prem services (DAS, AKMS, API Gateway, …) from versioned JSON uploads; the source of truth for their FQDNs, IPs, ports and firewall targets.</p>
          ${services.services.length ? `<dl class="dl">${services.services.map(x => `<dt>${esc(x.slug)}</dt><dd>${esc(x.name)}<br><small class="muted">${esc(x.location || "No location")} · v${x.version}</small></dd>`).join("")}</dl>` : ""}
          <div class="actions"><a class="button" href="../shared-services/">Open On-prem services</a></div></section>
      </div>
      <section class="card"><h2>Zone ranges</h2><p class="muted" style="margin:0">Data centre CIDRs, firewall zones, DNS forwarders and load balancers per zone. Service details belong in Shared Services.</p>
        <form id="upload" class="form-grid" style="align-items:end">
          <label class="field">Type<select name="kind">${onprem.kinds.map(k => `<option value="${esc(k.id)}">${esc(k.label)} (needs ${esc(k.fields.join(", "))})</option>`).join("")}</select></label>
          <label class="field">JSON file<input type="file" name="file" accept=".json,application/json" required></label>
          <button type="submit" class="button primary">Upload</button>
        </form>
        <div id="upload-message"></div>
        ${onprem.files.length ? `<div class="table-box"><table><thead><tr><th>Type</th><th>File</th><th>Records</th><th>Uploaded</th><th>Freshness</th></tr></thead>
          <tbody>${onprem.files.map(f => `<tr><td>${esc(f.label)}</td><td class="mono">${esc(f.filename)}</td><td>${f.records}</td><td>${day(f.uploaded_at)}</td><td>${fresh(f.age_days)}</td></tr>`).join("")}</tbody></table></div>`
          : '<p class="muted">No files uploaded yet. A new upload of a type replaces the previous one.</p>'}
        <details><summary class="link-button" style="text-decoration:none">Example file</summary><pre class="hint mono" style="white-space:pre-wrap">[
  {"site": "US Central", "zone": "EZ1", "cidr": "10.0.0.0/16", "name": "Example range"},
  {"site": "US Traditional", "zone": "DMZ-1", "cidr": "10.1.0.0/16"}
]</pre></details>
      </section>
      <section class="card" id="smartit"><div class="card-head"><div><h2>Smart IT automation</h2>
          <p>How BMC Helix fills the Smart IT form. It never clicks Save. Record the real form once with <code>playwright codegen</code> and update the field map from it.</p></div>
          ${smart.playwright ? chip(["Playwright installed", "ok"]) : chip(["Playwright not installed", "warn"])}</div>
        ${smart.playwright ? "" : '<div class="hint">In the owl folder run <code>backend/.venv/bin/pip install playwright</code>, then restart OWL. It drives your installed Chrome or Edge; no browser download is needed.</div>'}
        <form id="smartit-form" class="form">
          <div class="form-grid">
            <label class="field wide">Create change address<input type="url" name="smartit_create_url" value="${esc(s.smartit_create_url)}"></label>
            <label class="field">Browser<select name="browser_channel">${[["chrome", "Google Chrome"], ["msedge", "Microsoft Edge"], ["chromium", "Playwright Chromium (testing)"]].map(([k, v]) => `<option value="${k}"${k === s.browser_channel ? " selected" : ""}>${v}</option>`).join("")}</select></label>
            <label class="field">Wait for you to save (minutes)<input type="number" name="crq_wait_minutes" min="1" max="120" value="${s.crq_wait_minutes}"></label>
            <label class="field">Smart IT date format<input type="text" name="smartit_date_format" class="mono" value="${esc(s.smartit_date_format)}"><small>Python strftime, e.g. %m/%d/%Y %I:%M %p → 12/09/2026 10:00 AM</small></label>
          </div>
          <label class="field">Field map (JSON, filled in order)<textarea name="field_map" rows="18" class="mono" spellcheck="false">${esc(JSON.stringify(s.field_map, null, 2))}</textarea>
            <small>Each field: <code>key</code>, <code>label</code>, <code>kind</code> (${esc(cat.field_kinds.join(", "))}), <code>locator</code> (one of label, placeholder, css, ng_model, role+name; optional nth),
            <code>value</code> with placeholders, <code>readback</code> (exact, contains, none), <code>optional</code>. Dropdowns and typeaheads may set <code>option_css</code>.</small></label>
          <div class="actions"><button type="submit" class="button primary">Save automation settings</button><button type="button" class="button" id="reset-map">Reset field map to default</button><span id="smartit-message"></span></div>
        </form>
        <details><summary class="link-button" style="text-decoration:none">Placeholders (${Object.keys(cat.placeholders).length})</summary>
          <div class="table-box"><table><tbody>${Object.entries(cat.placeholders).map(([k, v]) => `<tr><td class="mono">{${esc(k)}}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table></div></details>
      </section>
      <section class="card"><h2>Settings</h2>
        <form id="settings" class="form-grid">
          <label class="field">Smart IT address<input type="url" name="smartit_url" value="${esc(s.smartit_url)}"></label>
          <label class="field">Summary word limit<input type="number" name="summary_words" min="10" max="500" value="${s.summary_words}"></label>
          <label class="field">Warn when inventory is older than (days)<input type="number" name="warn_days" min="1" max="365" value="${s.warn_days}"></label>
          <label class="field">Block raising when older than (days)<input type="number" name="block_days" min="1" max="365" value="${s.block_days}"></label>
          <div class="actions wide"><button type="submit" class="button primary">Save settings</button><span id="settings-message"></span></div>
        </form></section>`;

    $("#upload").addEventListener("submit", async event => {
      event.preventDefault();
      const form = event.target, message = $("#upload-message");
      const file = form.file.files[0];
      if (!file) return;
      try {
        let content;
        try { content = JSON.parse(await file.text()); } catch { throw new Error(`${file.name} is not valid JSON.`); }
        const result = await call("/inventory/onprem", "POST", {kind: form.kind.value, filename: file.name, content});
        message.innerHTML = `<div class="notice">${esc(file.name)}: ${result.records} records saved.</div>`;
        setTimeout(route, 900);
      } catch (error) { showError(message, error); }
    });
    $("#smartit-form").addEventListener("submit", async event => {
      event.preventDefault();
      const fd = new FormData(event.target);
      try {
        let fieldMap;
        try { fieldMap = JSON.parse(fd.get("field_map")); } catch { throw new Error("The field map is not valid JSON."); }
        await call("/settings/smartit", "PUT", {smartit_create_url: fd.get("smartit_create_url"), browser_channel: fd.get("browser_channel"),
          crq_wait_minutes: +fd.get("crq_wait_minutes"), smartit_date_format: fd.get("smartit_date_format"), field_map: fieldMap});
        catalog = null;
        $("#smartit-message").innerHTML = '<span class="chip ok">Saved</span>';
      } catch (error) { showError($("#smartit-message"), error); }
    });
    $("#reset-map").addEventListener("click", async () => { await call("/settings/smartit/reset-field-map", "POST"); catalog = null; route(); });
    $("#settings").addEventListener("submit", async event => {
      event.preventDefault();
      const fd = new FormData(event.target);
      try {
        await call("/settings", "PUT", {smartit_url: fd.get("smartit_url"), summary_words: +fd.get("summary_words"), warn_days: +fd.get("warn_days"), block_days: +fd.get("block_days")});
        catalog = null;
        $("#settings-message").innerHTML = '<span class="chip ok">Saved</span>';
      } catch (error) { showError($("#settings-message"), error); }
    });
  }

  // ------------------------------------------------------------------ router

  async function railStatus() {
    try {
      const o = await call("/overview");
      const age = o.aws.age_days;
      $("#rail-status").textContent = o.aws.ready ? `AWS Inventory: ${age == null ? "never synced" : age === 0 ? "synced today" : `${age}d old`}` : "AWS Inventory not found";
    } catch { $("#rail-status").textContent = ""; }
  }

  async function route() {
    stopPolling();
    const [path, query = ""] = location.hash.replace(/^#/, "").split("?");
    const params = new URLSearchParams(query);
    const parts = path.split("/").filter(Boolean);
    let nav = "projects";
    if (parts[0] === "new") nav = "new";
    else if (["changes", "patterns", "connections"].includes(parts[0])) nav = parts[0];
    document.querySelectorAll(".rail a[data-nav]").forEach(link => {
      if (link.dataset.nav === nav) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    try {
      if (parts[0] === "new") await formPage(null);
      else if (parts[0] === "project" && parts[2] === "edit") await formPage(+parts[1]);
      else if (parts[0] === "project") await projectPage(+parts[1], params);
      else if (parts[0] === "changes") await changesPage(params);
      else if (parts[0] === "patterns") await patternsPage(params);
      else if (parts[0] === "connections") await connectionsPage();
      else await projectsPage();
      document.title = "BMC Helix";
    } catch (error) { failed(error); }
  }

  // A change made inside a page (the project picked on Patterns & rules) re-renders it where it was, not at the top.
  window.addEventListener("hashchange", () => {
    const keep = window.keepScroll; window.keepScroll = null;
    const done = route(); view.focus({preventScroll: true});
    if (keep == null) window.scrollTo(0, 0); else done.then(() => window.scrollTo(0, keep));
  });
  route();
  railStatus();
})();

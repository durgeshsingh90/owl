"use strict";
// AWS Inventory: reads what scripts/aws_inventory.py downloaded (its inventory.db) through
// /api/aws-inventory. Pages are hash routes: #/ accounts & sync, #/search?q=…, #/changes[?account=],
// #/changes/run?run=…, #/compare[/<report>[/<tab>]], #/subnets, #/resource/<id>, #/accounts[/<profile>],
// #/sync, #/projects[/<report>[/<tab>]], #/settings.
(() => {
  const $ = selector => document.querySelector(selector);
  const view = $("#view");
  const API = "/api/aws-inventory";

  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const number = value => Number(value || 0).toLocaleString();
  const plural = (count, word, many) => `${number(count)} ${count === 1 ? word : many || word + "s"}`;
  const duration = seconds => {
    if (seconds == null) return "—";
    const s = Math.round(seconds);
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
    return `${Math.floor(s / 3600)}h ${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}m`;
  };
  const clock = seconds => {
    const s = Math.max(0, Math.round(seconds || 0));
    return [Math.floor(s / 3600), Math.floor(s % 3600 / 60), s % 60].map(n => String(n).padStart(2, "0")).join(":");
  };
  const bytes = value => {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let n = Number(value || 0), i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return `${n >= 10 || i === 0 ? Math.round(n) : n.toFixed(1)} ${units[i]}`;
  };
  // A run id (20261103T041200Z) or an ISO time, as "Nov 3 04:12".
  // When AWS created a resource: the date, with the year. Empty when AWS gives none (VPCs, subnets, security groups, hosted zones).
  const createdOn = value => {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString(undefined, {year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
  };
  const when = value => {
    if (!value) return "never";
    const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})/.exec(value);
    const date = m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5])) : new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString(undefined, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
  };

  async function get(path) {
    const response = await fetch(API + path, {cache: "no-store"});
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || `${response.status} ${response.statusText}`);
    }
    return response.json();
  }

  // A change: POST/PUT/DELETE with a JSON body; the backend's message on failure.
  async function send(path, method = "POST", body = undefined) {
    const response = await fetch(API + path, {method, headers: {"Content-Type": "application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `${response.status} ${response.statusText}`);
    return data;
  }

  // The sync page polls while a sync runs; any other page stops it.
  let timer = null;
  const stopPolling = () => { clearTimeout(timer); timer = null; };

  function notReady(data) {
    return `<div class="empty"><strong>${esc(data.message)}</strong>
      <span>Inventory folder: <code>${esc(data.folder)}</code></span>
      <span>From the owl folder: <code>python scripts/aws_inventory.py</code></span></div>`;
  }

  function failed(error) {
    view.innerHTML = `<div class="error" role="alert">Could not load this page: ${esc(error.message)}. Check that OWL's backend is running.</div>`;
  }

  const statusChip = status => {
    const kind = {ok: "ok", timeout: "bad", error: "bad", "never synced": "plain"}[status] || "warn";
    const text = {ok: "OK", timeout: "Timeout", error: "Failed", "never synced": "Never synced"}[status] || status || "?";
    return `<span class="chip ${kind}">${esc(text)}</span>`;
  };
  const changeText = c => c && (c.added || c.modified || c.removed) ? `+${c.added || 0} ~${c.modified || 0} −${c.removed || 0}` : "—";

  // ------------------------------------------------------------------ shared: environments, times, top search

  const ENV_LABEL = {dev: "Dev", stage: "Stage", mtf: "MTF", prod: "Prod"};
  // A number per account family (1, 2, 3 …) and a letter per environment inside a family with several (1a, 1b …).
  const ENV_ORDER = ["dev", "test", "stage", "nonprod", "mtf", "prod"];
  const envRank = a => { const i = ENV_ORDER.indexOf(a.env); return i < 0 ? 99 : i; };
  function accountIds(rows) {
    const fam = new Map();
    rows.forEach(a => fam.set(a.family || a.profile, [...(fam.get(a.family || a.profile) || []), a]));
    const ids = {};
    [...fam.keys()].sort((x, y) => x.localeCompare(y)).forEach((k, i) => {
      const list = fam.get(k).sort((x, y) => envRank(x) - envRank(y) || x.profile.localeCompare(y.profile));
      list.forEach((a, j) => { ids[a.profile] = list.length > 1 ? `${i + 1}${String.fromCharCode(97 + j % 26)}` : String(i + 1); });
    });
    return ids;
  }
  const envPill = env => `<span class="env env-${esc(env || "none")}">${esc(ENV_LABEL[env] || "No env")}</span>`;
  const isProd = env => env === "prod";
  // "2 h ago" from an ISO time or a run id.
  const ago = value => {
    if (!value) return "";
    const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?/.exec(value);
    const t = m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)) : Date.parse(value);
    if (Number.isNaN(t)) return "";
    const s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 90) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    const d = Math.round(s / 86400);
    return d === 1 ? "yesterday" : `${d} days ago`;
  };
  const longDuration = seconds => {
    if (seconds == null) return "—";
    const s = Math.round(seconds);
    if (s < 60) return `${s} s`;
    if (s < 3600) return `${Math.floor(s / 60)} m ${String(s % 60).padStart(2, "0")} s`;
    return `${Math.floor(s / 3600)} h ${String(Math.floor(s % 3600 / 60)).padStart(2, "0")} m`;
  };
  const SEARCH_ICON = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>`;
  const topSearch = () => `<form class="top-search" role="search" data-top-search>
      <label>${SEARCH_ICON}<span class="sr">Search all AWS data</span>
        <input name="q" type="search" placeholder="Search IPs, CIDRs, IDs, names, tags, DNS…" autocomplete="off"><kbd>/</kbd></label></form>`;
  function wireTopSearch() {
    const form = view.querySelector("[data-top-search]");
    if (!form) return;
    form.addEventListener("submit", event => {
      event.preventDefault();
      const q = form.q.value.trim();
      if (q) location.hash = `#/search?${new URLSearchParams({q})}`;
    });
  }
  document.addEventListener("keydown", event => {
    if (event.key !== "/" || /input|textarea|select/i.test(document.activeElement?.tagName || "")) return;
    const box = view.querySelector("[data-top-search] input, #search-q");
    if (box) { event.preventDefault(); box.focus(); }
  });
  const message = (box, text, bad) => {
    if (!box) return;
    box.hidden = false;
    box.className = bad ? "error" : "notice";
    box.textContent = text;
  };

  // ------------------------------------------------------------------ accounts & sync (home)

  let homeFilter = "all";

  async function homePage() {
    const data = await get("/home");
    if (location.hash.replace(/^#\/?/, "") !== "") return;  // left the page while it loaded
    const t = data.totals, rows = data.accounts, enabled = rows.filter(a => a.enabled);
    const timeAll = t.seconds_recent_runs ?? t.seconds_each_summed;
    const timeNote = t.seconds_recent_runs != null ? "Average of the last full runs" : t.accounts_timed ? `Sum of ${plural(t.accounts_timed, "account")}' averages` : "Not timed yet: sync once";
    const login = data.login, sync = data.sync;
    const loginRunning = login.running;
    const shown = rows.filter(a => homeFilter === "all" || (homeFilter === "shared" ? a.is_shared : (homeFilter === "prod") === a.prod));
    const status = a => {
      if (a.syncing) return `<span class="state run"><i></i>Syncing${a.syncing.total ? ` · ${Math.floor(Math.min(1, a.syncing.done / a.syncing.total) * 100)}%` : ""}</span>`;
      if (!a.enabled) return `<span class="state off"><i></i>Left out</span>`;
      if (a.status === "never synced") return `<span class="state off"><i></i>Never synced</span>`;
      if (a.status !== "ok") return `<span class="state bad"><i></i>${esc({timeout: "Sign-in timed out", error: "Sign-in failed", expired: "Session expired"}[a.status] || a.status)}</span>`;
      const errors = a.no_permission ? `<br><small class="muted">${number(a.no_permission)} no permission</small>` : "";
      return `<span class="state ok"><i></i>Synced</span>${errors}`;
    };
    const timeLeft = sec => { const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60); return h ? `${h}h ${m}m` : `${m}m`; };
    const loginCell = a => {
      if (a.login && a.login.status === "logging in" && a.signed_in !== true) return `<span class="state run"><i></i>Logging in…</span>`;
      const ses = a.session || {};
      // The sign-in table (a live check) is the truth for everyone: this column, the side bar and the sync steps.
      if (a.signed_in === true) return `<span class="state ok" title="Checked ${esc(when(a.signin_checked * 1000))}"><i></i>Signed in</span>${a.expires_at ? ` <small class="muted" title="${a.signed_at ? `Signed in ${esc(when(a.signed_at * 1000))}` : ""}">· <b class="left" data-end="${a.expires_at}">${left(a.expires_at)}</b> left</small>` : ""}`;
      if (a.signed_in === false && !(a.login && a.login.status === "failed")) return `<span class="state warn" title="Checked ${esc(when(a.signin_checked * 1000))}"><i></i>Not signed in</span>`;
      // The last login of this profile failed: say so and why, even if the shared SSO session is still alive.
      if (a.login && a.login.status === "failed" && a.login.message) return `<span class="state bad"><i></i>Login failed</span><br><small class="muted">${a.login.at ? `[${esc(when(a.login.at))}] ` : ""}${esc(a.login.message)}</small>`;
      if (ses.state === "expired") return `<span class="state warn" title="The sign-in ended ${esc(when(ses.expires_at))}"><i></i>Expired</span>`;
      if (ses.state === "valid") return `<span class="state ${ses.seconds_left < 1800 ? "warn" : "ok"}" title="Valid until ${esc(when(ses.expires_at))}"><i></i>Signed in · ${esc(timeLeft(ses.seconds_left))} left</span>`;
      if (a.login && a.login.status === "failed") return `<span class="state bad" title="${esc(a.login.message || "")}"><i></i>Login failed</span>`;
      if (a.needs_login) return `<span class="state warn"><i></i>Needs login</span>`;
      if (a.login && a.login.status === "ok") return `<span class="state ok"><i></i>Logged in ${esc(when(a.login.at).split(", ").pop())}</span>`;
      return a.status === "ok" ? `<span class="state ok"><i></i>Signed in</span>` : `<span class="muted">—</span>`;
    };
    const IDS = accountIds(rows);
    const cardHtml = a => {
          const ch = a.changes || {}, added = ch.added || 0, modified = ch.modified || 0, removed = ch.removed || 0;
          const types = a.top_types || [], more = (a.type_count || 0) - types.length;
          const syncingNow = a.syncing && a.syncing.total;
          const nice = t => String(t).replace(/^AWS::/, "").replace(/::/g, " · ");
          return `<article class="acct-card${a.enabled ? "" : " off"}">
          <header class="ac-head">
            <div class="ac-title"><a class="acct" href="#/accounts/${encodeURIComponent(a.profile)}"><strong><span class="acct-id">${esc(IDS[a.profile] || "")}</span> ${esc(a.name || a.alias || a.profile)}</strong>
              <span class="mono muted">${esc(a.name || a.alias ? `${a.profile} · ` : "")}${esc(a.account_id || "number read on first login")}</span></a></div>
            <div class="ac-tags">${a.is_shared ? `<span class="chip plain">shared</span>` : ""}${a.enabled ? "" : `<span class="chip plain">left out</span>`}
              <label class="env-select env-${esc(a.env || "none")}"><span class="sr">Environment of ${esc(a.profile)}</span><select data-env="${esc(a.profile)}" data-name="${esc(a.name || "")}">
              ${a.env ? "" : `<option value="">No env</option>`}${Object.entries(ENV_LABEL).map(([k, v]) => `<option value="${k}"${a.env === k ? " selected" : ""}>${v}</option>`).join("")}</select></label></div>
          </header>
          <div class="ac-state"><span>${loginCell(a)}</span><span class="sync-tick ${a.last_sync ? "yes" : "no"}" title="${a.last_sync ? `Last synced ${esc(when(a.last_sync))}` : "Never synced"}">${a.last_sync ? "✓ Synced" : "✗ Not synced"}</span><span>${status(a)}</span>
            ${a.new ? `<a class="new-tag" href="#/changes?account=${encodeURIComponent(a.account_id)}">New ${number(a.new)}</a>` : ""}</div>
          <dl class="ac-stats">
            <div><dt>Resources</dt><dd class="num">${number(a.resources)}</dd><small>${a.type_count ? plural(a.type_count, "type") : "none yet"}</small></div>
            <div><dt>Regions</dt><dd class="num">${number(a.regions_with_resources || (a.regions || []).length)}</dd><small title="${esc((a.regions || []).join(", "))}">${esc((a.regions || []).slice(0, 2).join(", ") || "—")}${(a.regions || []).length > 2 ? ` +${(a.regions || []).length - 2}` : ""}</small></div>
            <div><dt>Last sync</dt><dd class="num small">${esc(when(a.last_sync))}</dd><small>${esc(ago(a.last_sync))}${a.last_seconds ? ` · took ${esc(longDuration(a.last_seconds))}` : ""}</small></div>
            <div><dt>Avg sync</dt><dd class="num">${esc(longDuration(a.average_seconds))}</dd><small title="${number(a.commands_full_sweep)} on a full sweep">${number(a.commands)} commands</small></div>
            <div><dt>Last changes</dt><dd class="num">${added || modified || removed ? `<span class="up">+${number(added)}</span> <span>~${number(modified)}</span> <span class="down">−${number(removed)}</span>` : "—"}</dd><small>${added || modified || removed ? "in the last sync" : "nothing changed"}</small></div>
            <div><dt>No permission</dt><dd class="num${a.no_permission ? " warn-text" : ""}">${number(a.no_permission)}</dd><small>${a.no_permission ? (a.retry ? "retry flagged" : "types skipped") : "all allowed"}</small></div>
          </dl>
          ${types.length ? `<div class="ac-types">${types.map(t => `<span class="chip plain" title="${esc(t.type)}">${esc(nice(t.type))} <b>${number(t.count)}</b></span>`).join("")}${more > 0 ? `<span class="muted">+${number(more)} more types</span>` : ""}</div>` : ""}
          ${syncingNow ? `<div class="ac-progress" title="Commands run"><span style="width:${Math.min(100, Math.round(100 * a.syncing.done / a.syncing.total))}%"></span></div><small class="muted">Syncing now · ${number(a.syncing.done)} / ${number(a.syncing.total)} commands</small>` : ""}
          <footer class="ac-foot"><a class="button small" href="#/accounts/${encodeURIComponent(a.profile)}">Details</a>
            <button class="button small primary" type="button" data-sync="${esc(a.profile)}"${sync.running ? " disabled" : ""}>Sync</button></footer>
        </article>`; ; };
    const groups = new Map();
    shown.forEach(a => groups.set(a.family || a.profile, [...(groups.get(a.family || a.profile) || []), a]));
    const multi = [...groups.entries()].filter(([, l]) => l.length > 1).sort((x, y) => x[0].localeCompare(y[0]));
    const singles = [...groups.values()].filter(l => l.length === 1).map(l => l[0]).sort((x, y) => (x.name || x.profile).localeCompare(y.name || y.profile));
    const groupsHtml = () => multi.map(([family, list]) => {
      list.sort((x, y) => envRank(x) - envRank(y) || (x.profile).localeCompare(y.profile));
      const total = list.reduce((n, a) => n + (a.resources || 0), 0);
      return `<section class="acct-family"><div class="family-head"><h3>${esc(family)}</h3><span class="muted">${plural(list.length, "environment")} · ${number(total)} resources</span>
        <span class="family-envs">${list.map(a => `<span class="env-pill env-${esc(a.env || "none")}">${esc(ENV_LABEL[a.env] || a.env || "No env")}</span>`).join("")}</span></div>
        <div class="acct-grid">${list.map(cardHtml).join("")}</div></section>`;
    }).join("") + (singles.length ? `<section class="acct-family"><div class="family-head"><h3>Single accounts</h3><span class="muted">${plural(singles.length, "account")} with no other environment</span></div><div class="acct-grid">${singles.map(cardHtml).join("")}</div></section>` : "");
    view.innerHTML = `
      ${topSearch()}
      <header class="head"><div><h1>Accounts</h1>
        <p>Every AWS account you maintain. Nothing syncs on its own: press Sync when you want fresh data.</p></div>
        <div class="actions">
          <button class="button" type="button" id="login-all"${loginRunning ? " disabled" : ""}>${LOCK_ICON}${loginRunning ? "Logging in…" : `Log in to all ${number(enabled.length)}`}</button>
          <button class="button" type="button" id="add-toggle">Add account</button>
          ${sync.running ? `<a class="button primary" href="#/sync">Syncing${sync.accounts ? ` ${number(sync.accounts.done)}/${number(sync.accounts.total)}` : ""} · view progress</a>`
            : `<button class="button primary" type="button" id="sync-all"${enabled.length ? "" : " disabled"}>Sync all ${number(enabled.length)}${timeAll ? ` · about ${esc(roughly(timeAll))}` : ""}</button>`}
        </div></header>
      <p id="home-message" class="notice" hidden></p>
      ${data.ready === false ? `<div class="notice">${esc(data.message || "No inventory database yet.")} Sync once to fill it.</div>` : ""}
      <section class="tiles" aria-label="Totals">
        <div class="tile"><span>Accounts</span><strong class="num">${number(t.accounts)}</strong><small>${number(t.prod)} prod · ${number(t.nonprod)} non-prod${t.accounts - t.enabled ? ` · ${number(t.accounts - t.enabled)} left out` : ""}</small></div>
        <div class="tile"><span>Commands per full sync</span><strong class="num">${number(t.commands)}</strong><small>${enabled.length ? `${number(Math.round(t.commands / enabled.length))} per account, list commands in every region` : "no accounts yet"}</small></div>
        <div class="tile"><span>Time to sync all</span><strong class="num">${esc(longDuration(timeAll))}</strong><small>${esc(timeNote)}</small></div>
        <a class="tile link" href="#/changes"><span>New changes</span><strong class="num${t.new ? " accent" : ""}">${number(t.new)}</strong><small>${t.new ? `from the last sync, in ${plural(t.new_accounts, "account")} · see Changes` : "nothing new in the last sync"}</small></a>
      </section>
      ${syncStrip(sync)}
      ${loginStrip(data)}
      <section class="card" id="add-card" ${rows.length ? "hidden" : ""}>
        <div><h2>Add an AWS account</h2><p class="muted" style="margin:4px 0 0">Give the account number or its name (mc-secureaccess-prod, or just mc-secureaccess). It is looked up in your AWS config file, and every environment of it (dev, stage, prod, work …) is added; accounts not signed in yet are signed in, then synced.</p></div>
        <p style="margin:8px 0"><button class="button small" type="button" id="sso-list">List every account my SSO sign-in can reach</button> <span class="muted" id="sso-note"></span></p>
        <div id="sso-result"></div>
        <form id="lookup-form" class="form-grid three">
          <label class="wide">Account number or name<input name="q" required placeholder="123456789012 or mc-secureaccess-prod" autocomplete="off" class="mono"></label>
          <div class="wide" id="lookup-result" aria-live="polite"></div>
          <div class="actions wide"><button class="button primary" type="submit" id="lookup-add" disabled>Add, sign in and sync</button><button class="button" type="button" id="add-cancel">Cancel</button></div>
        </form>
        <p id="lookup-error" class="error" hidden></p>
      </section>
      <section class="card flush">
        <div class="card-head pad"><h2>All accounts</h2>
          <div class="segmented" role="group" aria-label="Show">${[["all", `All ${number(rows.length)}`], ["prod", `Prod ${number(t.prod)}`], ["nonprod", `Non-prod ${number(t.nonprod)}`], ["shared", `Shared ${number(rows.filter(a => a.is_shared).length)}`]].map(([k, l]) =>
            `<button type="button" data-filter="${k}" aria-pressed="${homeFilter === k}">${l}</button>`).join("")}</div></div>
        ${rows.length ? groupsHtml() : `<div class="empty"><strong>No accounts yet.</strong><span>Add the AWS CLI profile of each account you maintain.</span></div>`}
      </section>`;
    wireTopSearch();
    const box = $("#home-message");
    view.querySelectorAll("[data-filter]").forEach(b => b.addEventListener("click", () => { homeFilter = b.dataset.filter; homePage().catch(failed); }));
    const card = $("#add-card");
    const ssoButton = $("#sso-list");
    if (ssoButton) ssoButton.addEventListener("click", async () => {
      const out = $("#sso-result"), note = $("#sso-note");
      ssoButton.disabled = true; note.textContent = "Asking AWS…"; out.innerHTML = "";
      try {
        const r = await get("/sso/accounts");
        note.textContent = `${plural(r.total, "account")} found`;
        out.innerHTML = `<div class="table-box" style="max-height:340px;overflow:auto"><table><thead><tr><th>Account</th><th>Number</th><th>Profile in your AWS config</th><th></th></tr></thead><tbody>
          ${r.accounts.map(a => `<tr><td>${esc(a.name)}</td><td class="mono">${esc(a.account_id)}</td>
            <td class="mono">${a.profiles.length ? esc(a.profiles.join(", ")) : `<span class="muted">none</span>`}</td>
            <td class="right">${a.in_inventory ? `<span class="chip ok">In inventory</span>` : a.profiles.length ? `<button class="button small" type="button" data-sso-add="${esc(a.profiles[0])}">Add</button>` : `<span class="muted">needs a profile</span>`}</td></tr>`).join("")}</tbody></table></div>`;
        out.querySelectorAll("[data-sso-add]").forEach(b => b.addEventListener("click", async () => {
          b.disabled = true;
          try { await send("/accounts", "POST", {profile: b.dataset.ssoAdd, name: "", env: "", regions: []}); b.replaceWith(Object.assign(document.createElement("span"), {className: "chip ok", textContent: "Added"})); }
          catch (e) { b.disabled = false; note.textContent = e.message; }
        }));
      } catch (e) { note.textContent = e.message; }
      ssoButton.disabled = false;
    });
    const lookup = $("#lookup-form"), found = $("#lookup-result"), addButton = $("#lookup-add");
    let looked = null, lookTimer = null;
    const showFound = r => {
      looked = r;
      if (!r.query) { found.innerHTML = ""; addButton.disabled = true; return; }
      if (!r.config_found) { found.innerHTML = `<p class="error">There is no AWS config file at <code class="mono">${esc(r.config)}</code>.</p>`; addButton.disabled = true; return; }
      if (!r.found) { found.innerHTML = `<p class="muted">Nothing in <code class="mono">${esc(r.config)}</code> matches “${esc(r.query)}”.</p>`; addButton.disabled = true; return; }
      const todo = r.members.filter(m => !m.in_inventory).length;
      found.innerHTML = `<div class="found-box"><p><strong>${esc(r.base)}</strong> · ${plural(r.members.length, "environment")} found</p>
        <table class="found"><tbody>${r.members.map(m => `<tr class="${m.profile === r.matched ? "match" : ""}"><td class="mono">${esc(m.profile)}</td>
          <td><span class="env-pill env-${esc(m.env || "none")}">${esc(m.env_word || "—")}</span></td>
          <td class="mono">${esc(m.account_id || "number read on first login")}</td>
          <td>${m.in_inventory ? `<span class="chip ok">Already added</span>` : `<span class="chip warn">Will be added</span>`}</td></tr>`).join("")}</tbody></table></div>`;
      addButton.disabled = !todo;
      addButton.textContent = todo ? `Add, sign in and sync ${plural(todo, "account")}` : "All of them are added";
    };
    const look = async () => {
      const q = lookup.q.value.trim();
      if (!q) { showFound({query: ""}); return; }
      try { const r = await get(`/config/resolve?q=${encodeURIComponent(q)}`); if (lookup.q.value.trim() === q) showFound(r); }
      catch (e) { found.innerHTML = `<p class="error">${esc(e.message)}</p>`; addButton.disabled = true; }
    };
    lookup.q.addEventListener("input", () => { clearTimeout(lookTimer); lookTimer = setTimeout(look, 300); });
    lookup.addEventListener("submit", async event => {
      event.preventDefault();
      const error = $("#lookup-error");
      error.hidden = true;
      busy(addButton, "Adding…");
      try {
        const r = await send("/accounts/lookup", "POST", {q: lookup.q.value.trim(), regions: []});
        if (r.added.length) {
          const out = await signIn(r.added, t => { addButton.textContent = t; });
          if (out.failed.length) r.failed.push({profile: out.failed.join(", "), error: out.message || "login did not succeed"});
          if (out.ok.length) { await send("/sync", "POST", {profiles: out.ok}); location.hash = "#/sync"; return; }
        }
        await homePage();
        message($("#home-message"), `Added ${plural(r.added.length, "account")}${r.added.length ? ": " + r.added.join(", ") : ""}.${r.failed.length ? " Not completed: " + r.failed.map(x => `${x.profile} (${x.error})`).join("; ") + "." : " Press Sync to download them."}`, Boolean(r.failed.length));
      } catch (e) {
        error.textContent = e.message;
        error.hidden = false;
        idleButton(addButton);
      }
    });
    $("#add-toggle").addEventListener("click", () => { card.hidden = !card.hidden; if (!card.hidden) lookup.q.focus(); });
    $("#add-cancel").addEventListener("click", () => { card.hidden = true; });
    view.querySelectorAll("[data-env]").forEach(select => select.addEventListener("change", async () => {
      try {
        await send(`/accounts/${encodeURIComponent(select.dataset.env)}/meta`, "PUT", {name: select.dataset.name, env: select.value});
        await homePage();
      } catch (e) { message(box, e.message, true); }
    }));
    // The steps of Sync, shown as they happen: checking → logging in → logged in → syncing.
    const steps = (rows, head, note) => {
      let box = $("#signin");
      if (!box) { box = document.createElement("section"); box.id = "signin"; box.className = "card"; box.setAttribute("aria-live", "polite"); $("#home-message").after(box); }
      const icon = t => t.startsWith("Signed in") || t.startsWith("Logged in") ? "ok" : /^(Could not|Not signed)/.test(t) ? "bad" : "";
      box.innerHTML = `<h2>${esc(head)}</h2><table class="found"><tbody>${Object.entries(rows).map(([p, t]) =>
        `<tr><td class="mono">${esc(p)}</td><td><span class="chip ${icon(t) === "ok" ? "ok" : icon(t) === "bad" ? "warn" : "plain"}">${esc(t)}</span></td></tr>`).join("")}</tbody></table>
        ${note ? `<p class="muted mono" style="margin:8px 0 0;overflow-wrap:anywhere">${esc(note)}</p>` : ""}`;
    };
    // Checks every profile first; only the ones that are not signed in are logged in; resolves when that is over.
    const signIn = async (profiles, say) => {
      const rows = Object.fromEntries(profiles.map(p => [p, "Checking…"]));
      steps(rows, "Checking who is signed in", "");
      say("Checking…");
      const first = await send("/login/check", "POST", {profiles}), have = first.profiles;
      profiles.forEach(p => { rows[p] = have[p] ? "Signed in already" : `Needs login${first.errors[p] ? " · " + first.errors[p] : ""}`; });
      const todo = profiles.filter(p => !have[p]);
      let message = "";
      if (todo.length) {
        todo.forEach(p => { rows[p] = "Logging in… approve it in your browser"; });
        steps(rows, `Logging in ${plural(todo.length, "account")}`, "");
        say("Logging in…");
        await send("/login", "POST", {profiles: todo});
        let status;
        do {
          await new Promise(res => setTimeout(res, 2000));
          status = await get("/login");
          // each account's own state, from the sign-in table: the ones that got in are done, not waiting for the rest
          todo.forEach(p => {
            const v = (status.profiles || {})[p] || {};
            rows[p] = v.status === "ok" ? "Logged in" : v.status === "failed" ? `Could not log in · ${v.message || ""}` : "Logging in… approve it in your browser";
          });
          steps(rows, `Logging in ${plural(todo.length, "account")}`, (status.log || []).slice(-1)[0] || "");
        } while (status.running);
        message = status.message || "";
        // The browser approval can land after the script gave up, so the session itself decides, not the script's exit.
        const after = await send("/login/check", "POST", {profiles: todo}), now = after.profiles;
        todo.forEach(p => { rows[p] = now[p] ? "Logged in" : `Could not log in · ${after.errors[p] || ""}`; });
        if (todo.some(p => !now[p])) message = [message, ...(status.log || []).slice(-3)].filter(Boolean).join(" · ");
      }
      const ok = profiles.filter(p => rows[p].startsWith("Signed in") || rows[p].startsWith("Logged in"));
      steps(rows, ok.length ? "Starting the sync" : "Nothing could be signed in", message);
      return {ok, failed: profiles.filter(p => !ok.includes(p)), message};
    };
    const startSync = async (profiles, button) => {
      busy(button, "Starting…");
      try {
        // The other environments of the saved accounts (mc-networking-nonp next to mc-networking-prod) are added from ~/.aws/config first.
        let names = profiles.length ? profiles : enabled.map(a => a.profile);
        const found = await send("/accounts/discover", "POST", {});
        if (found.added.length && !profiles.length) names = (await get("/home")).accounts.filter(a => a.enabled).map(a => a.profile);
        const out = await signIn(names, t => { button.textContent = t; });
        if (!out.ok.length) throw new Error(`Could not sign in${out.message ? ": " + out.message : ""}.`);
        button.textContent = "Syncing…";
        await send("/sync", "POST", {profiles: out.ok.length === enabled.length && !profiles.length ? [] : out.ok});
        location.hash = "#/sync";
      } catch (e) {
        message(box, e.message, true);
        idleButton(button);
      }
    };
    const all = $("#sync-all");
    if (all) all.addEventListener("click", () => startSync([], all));
    view.querySelectorAll("[data-sync]").forEach(b => b.addEventListener("click", () => startSync([b.dataset.sync], b)));
    wireLogin(data, box);
    if (sync.running || loginRunning) {
      timer = setTimeout(() => { if (location.hash.replace(/^#\/?/, "") === "") homePage().catch(failed); }, 3000);
    }
  }

  const LOCK_ICON = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"></rect><path d="M8 11V8a4 4 0 0 1 8 0v3"></path></svg>`;
  const roughly = seconds => seconds < 90 ? `${Math.round(seconds)} s` : seconds < 5400 ? `${Math.round(seconds / 60)} min` : `${(seconds / 3600).toFixed(1)} h`;

  // While a sync runs: how many list commands ran of the total, the resources saved, accounts done, ETA.
  function syncStrip(sync) {
    if (!sync.running) return "";
    const L = sync.list || {}, S = sync.save || {}, A = sync.accounts || {};
    const share = L.total ? Math.min(1, (L.done || 0) / L.total) : 0;
    return `<section class="card sync-strip">
      <div class="card-head"><h2>Syncing</h2><a href="#/sync">Progress and output ›</a></div>
      <div class="sync-numbers">
        <div><span>Commands run</span><strong class="num">${number(L.done)} <small>/ ${number(L.total)}</small></strong></div>
        <div><span>Resources saved</span><strong class="num">${number(S.done)} <small>/ ${S.estimated ? "~" : ""}${number(S.total)}</small></strong></div>
        <div><span>Accounts done</span><strong class="num">${number(A.done)} <small>/ ${number(A.total)}</small></strong></div>
        <div><span>Time left</span><strong class="num">${sync.phase === "sync" && sync.eta != null ? esc(longDuration(sync.eta)) : "—"}</strong></div>
      </div>
      <div class="bar" role="progressbar" aria-label="Commands run" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(share * 100)}"><span style="width:${(share * 100).toFixed(1)}%"></span></div>
      <small class="muted">${esc(PHASES[sync.phase] || sync.phase || "")} · ${Math.floor(share * 100)}% of the list commands</small>
    </section>`;
  }

  function loginStrip(data) {
    const login = data.login, need = data.totals.needs_login;
    if (login.running) {
      return `<section class="strip run">${LOCK_ICON}<div><strong>The AWS login is running</strong> in its own command prompt window titled “OWL - AWS login” (check the taskbar); your browser opens for each account to sign in with SSO. This page updates when it ends.</div><button class="button small" type="button" id="login-stop">Stop</button></section>`;
    }
    if (login.state === "failed" || login.state === "ended" || login.state === "stopped") {
      return `<section class="strip">${LOCK_ICON}<div><strong>The last Log in to all did not finish cleanly</strong> (${esc(when(login.finished))})${login.message ? `: ${esc(login.message)}` : "."}</div><button class="button small" type="button" data-login-again>Try again</button> <button class="button small" type="button" id="login-dismiss">Dismiss</button></section>`;
    }
    if (need.length) {
      return `<section class="strip">${LOCK_ICON}<div><strong>${plural(need.length, "account needs", "accounts need")} a login</strong> before ${need.length === 1 ? "it" : "they"} can sync: ${esc(need.join(", "))}.</div><button class="button small" type="button" data-login-again>Log in to all</button></section>`;
    }
    return "";
  }

  function wireLogin(data, box) {
    const start = async button => {
      busy(button, "Starting…");
      try {
        await send("/login", "POST", {});
        await homePage();
      } catch (e) {
        message(box, e.message, true);
        idleButton(button);
      }
    };
    $("#login-all").addEventListener("click", event => start(event.currentTarget));
    const stop = $("#login-stop");
    if (stop) stop.addEventListener("click", async () => {
      busy(stop, "Stopping…");
      try { await send("/login/stop", "POST", {}); await homePage(); }
      catch (e) { message(box, e.message, true); idleButton(stop); }
    });
    const dismiss = $("#login-dismiss");
    if (dismiss) dismiss.addEventListener("click", async () => {
      busy(dismiss, "…");
      try { await send("/login/dismiss", "POST", {}); await homePage(); }
      catch (e) { message(box, e.message, true); idleButton(dismiss); }
    });
    view.querySelectorAll("[data-login-again]").forEach(b => b.addEventListener("click", () => start(b)));
  }

  // The rail's "N new" next to Changes, and the last full sync at its foot.
  async function railStatus() {
    try {
      const feed = await get("/changes/feed?runs=1&per_run=1");
      const badge = $("#rail-new");
      if (badge) { badge.hidden = !feed.new; badge.textContent = `${number(feed.new)} new`; }
      const last = $("#rail-last"), run = feed.last_run;
      if (last && run) last.innerHTML = `Last sync<br><strong>${esc(when(run.finished || run.run))}</strong>${run.seconds ? ` · ${esc(longDuration(run.seconds))}` : ""}`;
    } catch { /* the rail stays as it is */ }
  }

  // ------------------------------------------------------------------ search

  let filterCache = null;

  function highlight(text, terms) {
    let html = esc(text);
    for (const term of terms) {
      if (!term) continue;
      const pattern = new RegExp(esc(term).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
      html = html.replace(pattern, match => `<mark>${match}</mark>`);
    }
    return html;
  }

  // ------------------------------------------------------------------ search, with a best match

  const KIND_ICON = {"Network interfaces": "ENI", Instances: "EC2", "Security groups": "SG", Subnets: "NET", "DNS records": "DNS",
    "Load balancers": "LB", "VPC endpoints": "VPCE", VPCs: "VPC", IAM: "IAM", Other: "•"};
  const WHY_TEXT = {"Exact IP": "Exact private IP", "Exact ID": "Exact resource ID", "Exact name": "Exact name", "Exact value": "Exact value",
    "IP in CIDR": "The IP falls in this CIDR", Contains: "Contains what you typed"};

  async function searchPage(params) {
    const q = params.get("q") || "", account = params.get("account") || "", scope = params.get("scope") || "", kind = params.get("kind") || "";
    filterCache = filterCache || await get("/filters");
    const accountsList = filterCache.ready ? filterCache.accounts : [];
    const pick = account ? `a:${account}` : scope ? `s:${scope}` : "";
    view.innerHTML = `
      <form class="search-hero" role="search" id="search-form">
        <label class="search-box">${SEARCH_ICON}<span class="sr">Search all AWS data</span>
          <input id="search-q" name="q" type="search" value="${esc(q)}" placeholder="10.20.14.37, sg-0a1…, api.example.sep, payments-api" autocomplete="off"></label>
        <button class="button primary" type="submit">Search</button>
        <span class="muted" id="search-count"></span>
      </form>
      <div id="search-results">${q ? `<p class="muted">Searching…</p>` : `<div class="empty"><strong>Search everything the inventory holds.</strong>
        <span>IPs, CIDRs, IDs, ARNs, names, tags, DNS names and their answers. An exact IP or ID comes first as the best match.</span></div>`}</div>`;
    const form = $("#search-form");
    form.addEventListener("submit", event => {
      event.preventDefault();
      const next = new URLSearchParams(params);
      next.set("q", form.q.value.trim());
      next.delete("kind");
      location.hash = `#/search?${next}`;
    });
    if (!q) { $("#search-q").focus(); return; }
    const data = await get(`/search/best?${new URLSearchParams({q, account, scope, limit: "200"})}`);
    if (!data.ready) { $("#search-results").innerHTML = notReady(data); return; }
    const terms = q.split(/\s+/).filter(Boolean);
    const link = (key, value) => { const next = new URLSearchParams(params); value ? next.set(key, value) : next.delete(key); return `#/search?${next}`; };
    const hits = kind ? data.hits.filter(h => h.kind === kind) : data.hits;
    const best = data.best;
    $("#search-count").textContent = `${plural(data.total, "result")}`;
    const others = best ? hits.filter(h => h.id !== best.id) : hits;
    const option = (value, label) => `<option value="${esc(value)}"${value === pick ? " selected" : ""}>${esc(label)}</option>`;
    $("#search-results").innerHTML = `
      <div class="toolbar">
        <div class="chips-row">${[["", "All", data.total], ...data.kinds.map(([k, n]) => [k, k, n])].map(([k, label, n]) =>
          `<a class="pill" href="${link("kind", k)}"${k === kind ? ` aria-current="true"` : ""}>${esc(label)} <span>${number(n)}</span></a>`).join("")}</div>
        <label class="select-label">Accounts <select id="scope">${option("", `All ${accountsList.length}`)}${option("s:prod", "Prod only")}${option("s:nonprod", "Non-prod only")}
          ${accountsList.map(a => option(`a:${a.account_id}`, `${a.profile || a.account_id} (${a.account_id})`)).join("")}</select></label>
      </div>
      ${!data.total ? `<div class="empty"><strong>Nothing found for “${esc(q)}”.</strong><span>Search matches any part of a value; try fewer or shorter words, or all accounts.</span></div>` : ""}
      ${best && (!kind || best.kind === kind) ? bestCard(best, q, data.is_ip) : ""}
      ${others.length ? `<section class="stack"><h2 class="section-title">Other matches</h2><div class="card flush list">
        ${others.slice(0, 150).map(h => {
          const where = h.where.find(w => terms.some(t => w.toLowerCase().includes(t.toLowerCase()))) || h.where[0] || "";
          const [field, ...rest] = where.split(" = ");
          return `<a class="result" href="#/resource/${h.id}">
            <span class="kind-icon">${esc(KIND_ICON[h.kind] || "•")}</span>
            <span class="result-main"><strong>${esc(h.name || h.resource_id)}</strong> <span class="mono muted">${esc(h.name ? h.resource_id : "")}</span>
              <small>${esc(h.type)}${createdOn(h.created) ? ` · created ${esc(createdOn(h.created))}` : ""}${field ? ` · matched in <span class="mono">${esc(field)}</span>${rest.length ? `: <span class="mono">${highlight(rest.join(" = "), terms)}</span>` : ""}` : ""}</small></span>
            ${envPill(h.env)}
            <span class="result-acct">${esc(h.profile || h.account_id)}<small class="muted">${esc(h.region)}</small></span>
            <span class="result-why">${esc(h.why)}</span></a>`;
        }).join("")}</div>${others.length > 150 ? `<p class="muted">Showing 150 of ${number(others.length)}; narrow it by kind or account.</p>` : ""}</section>` : ""}`;
    $("#scope").addEventListener("change", event => {
      const next = new URLSearchParams(params);
      next.delete("account"); next.delete("scope");
      const [k, v] = event.target.value.split(":");
      if (k === "a") next.set("account", v);
      if (k === "s") next.set("scope", v);
      location.hash = `#/search?${next}`;
    });
    const copy = $("#best-copy");
    if (copy) copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(copy.dataset.copy); copy.innerHTML = `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg> Copied`; }
      catch { copy.textContent = "Copy failed"; }
      setTimeout(() => { copy.textContent = copy.dataset.label; }, 1000);
    });
  }

  function bestCard(b, q, isIp) {
    const terms = [q];
    const fact = (label, value) => `<div class="fact"><span>${esc(label)}</span><strong>${value}</strong></div>`;
    const res = (x, withCidr = true) => x ? `${x.id ? `<a href="#/resource/${x.id}">${esc(x.name || x.resource_id)}</a>` : esc(x.name || x.resource_id)}${withCidr && x.cidr ? ` <span class="mono muted">${esc(x.cidr)}</span>` : ""}` : `<span class="muted">—</span>`;
    const ips = b.private_ips.length ? b.private_ips.map(ip => `<span class="mono">${highlight(ip, terms)}</span>`).join(", ") : "";
    const copyText = isIp ? q : b.resource_id;
    const refs = b.references || {};
    return `<section class="card best">
      <div class="best-head"><span class="best-tag">Best match</span><span class="muted">${esc(WHY_TEXT[b.why] || b.why)} · ${esc(b.kind)}</span></div>
      <div class="best-title">
        <div><p class="muted" style="margin:0">${esc(b.type)}</p>
          <h2>${esc(b.name || b.resource_id)} ${b.name ? `<span class="mono muted">${esc(b.resource_id)}</span>` : ""}</h2>
          <p class="best-where">${envPill(b.env)} <span>${esc(b.profile || "")}</span> <span class="mono muted">${esc(b.account_id)}</span> <span class="muted">· ${esc(b.region)}</span></p></div>
        <div class="actions"><button class="button" type="button" id="best-copy" data-copy="${esc(copyText)}" data-label="Copy ${isIp ? "IP" : "ID"}">Copy ${isIp ? "IP" : "ID"}</button>
          <a class="button" href="#/resource/${b.id}">Open</a>
          ${b.subnet ? `<a class="button primary" href="#/subnets?${new URLSearchParams({account: b.account_id, vpc: (b.vpc || {}).resource_id || "", ip: isIp ? q : (b.private_ips[0] || "")})}">Show in subnet map</a>` : ""}</div>
      </div>
      <div class="facts">
        ${createdOn(b.created) ? fact("Created in AWS", esc(createdOn(b.created))) : ""}
        ${ips ? fact(b.private_ips.length > 1 ? "Private IPs" : "Private IP", ips) : ""}
        ${fact("Subnet", res(b.subnet))}
        ${fact("VPC", res(b.vpc))}
        ${b.attached ? fact("Attached to", `<span class="mono">${esc(b.attached)}</span>`) : ""}
      </div>
      ${isIp && (refs.rules || refs.dns) ? `<p style="margin:0">Also referenced by ${refs.rules ? `<strong>${plural(refs.rules, "firewall rule")}</strong> (security groups and network ACLs)` : ""}${refs.rules && refs.dns ? " and " : ""}${refs.dns ? `<strong>${plural(refs.dns, "DNS record")}</strong>` : ""}, in the matches below.</p>` : ""}
    </section>`;
  }

  // ------------------------------------------------------------------ changes feed

  const ACTION = {added: ["Added", "ok"], removed: ["Removed", "bad"], modified: ["Changed", "warn"]};

  async function changesPage(params) {
    const account = params.get("account") || "", all = params.get("show") === "all";
    const data = await get(`/changes/feed?${new URLSearchParams({account, only_new: all ? "false" : "true", days: "30"})}`);
    if (!data.ready) { view.innerHTML = `${topSearch()}<header class="head"><div><h1>Changes</h1></div></header>${notReady(data)}`; wireTopSearch(); return; }
    const link = changes => { const next = new URLSearchParams(params); for (const [k, v] of Object.entries(changes)) v ? next.set(k, v) : next.delete(k); return `#/changes?${next}`; };
    const total = data.accounts.reduce((n, a) => n + a.new, 0);
    const chosen = data.accounts.find(a => a.account_id === account);
    view.innerHTML = `
      ${topSearch()}
      <header class="head"><div><h1>Changes</h1><p>What each sync found added, removed or changed, with the date and time it was seen.</p></div>
        <div class="actions">
          <div class="segmented" role="group" aria-label="Show"><a href="${link({show: ""})}" aria-pressed="${!all}">New only · ${number(chosen ? chosen.new : total)}</a><a href="${link({show: "all"})}" aria-pressed="${all}">All · last 30 days</a></div>
          <button class="button" type="button" id="seen"${(chosen ? chosen.new : total) ? "" : " disabled"}>${chosen ? `Mark ${esc(chosen.name || chosen.profile)} as seen` : "Mark all as seen"}</button>
        </div></header>
      <div class="split">
        <aside class="card account-list" aria-label="Accounts you maintain">
          <p class="list-title">Accounts you maintain</p>
          <a href="${link({account: ""})}" class="acct-row"${!account ? ` aria-current="true"` : ""}><i class="dot all"></i><span><strong>All accounts</strong><small>${plural(data.accounts.length, "account")}</small></span>${total ? `<span class="new-tag">New ${number(total)}</span>` : `<span class="up">Up to date</span>`}</a>
          ${data.accounts.map(a => `<a href="${link({account: a.account_id || ""})}" class="acct-row"${a.account_id === account ? ` aria-current="true"` : ""}>
            <i class="dot env-${esc(a.env || "none")}"></i><span><strong>${esc(a.name || a.profile)}</strong><small>${esc(ENV_LABEL[a.env] || "No env")} · synced ${esc(a.last_sync ? ago(a.last_sync) : "never")}</small></span>
            ${a.new ? `<span class="new-tag">New ${number(a.new)}</span>` : `<span class="up">Up to date</span>`}</a>`).join("")}
        </aside>
        <div class="stack" id="feed">${data.groups.length ? data.groups.map((g, gi) => `
          <section class="card flush run">
            <div class="run-head"><strong>${esc(when(g.finished || g.run))}</strong><span class="muted">${esc(g.profile || g.account_id)}${g.seconds ? ` · sync took ${esc(longDuration(g.seconds))}` : ""}</span>
              <span class="grow"></span><span class="count ok">+${number(g.added)}</span><span class="count bad">−${number(g.removed)}</span><span class="count warn">~${number(g.modified)}</span>
              ${g.new ? `<span class="new-tag">New</span>` : ""}</div>
            ${g.items.map((c, i) => `<div class="change-row">
              <span class="action ${ACTION[c.action][1]}">${ACTION[c.action][0]}</span>
              <div class="grow"><div>${c.pk ? `<a href="#/resource/${c.pk}"><strong>${esc(c.name || c.resource_id)}</strong></a>` : `<strong>${esc(c.name || c.resource_id)}</strong>`} <span class="mono muted">${esc(c.name ? c.resource_id : "")}</span></div>
                <small class="muted">${esc(c.type)} · ${esc(c.region)}</small>
                ${c.action === "modified" ? `<div><button class="link-button" type="button" data-diff="${gi}:${i}" aria-expanded="false">What changed</button><div class="diff-box" id="diff-${gi}-${i}" hidden></div></div>` : ""}</div>
              <span class="muted num">${esc(when(g.run).split(", ").pop())}</span></div>`).join("")}
            ${g.n > g.items.length ? `<div class="change-row"><a href="#/changes/run?${new URLSearchParams({run: g.run, account: g.account_id})}">All ${number(g.n)} changes of this sync</a></div>` : ""}
          </section>`).join("")
          : `<div class="empty"><strong>${all ? "No changes in the last 30 days." : "Nothing new."}</strong><span>${all ? "Syncs that find nothing new leave nothing here." : `New changes show here after the next sync. <a href="${link({show: "all"})}">See the last 30 days</a>.`}</span></div>`}
        </div>
      </div>`;
    wireTopSearch();
    $("#seen").addEventListener("click", async event => {
      busy(event.currentTarget, "Marking…");
      await send("/changes/seen", "POST", {account});
      await changesPage(params);
      railStatus();
    });
    view.querySelectorAll("[data-diff]").forEach(button => button.addEventListener("click", async () => {
      const [gi, i] = button.dataset.diff.split(":").map(Number), g = data.groups[gi], c = g.items[i];
      const box = $(`#diff-${gi}-${i}`), open = box.hidden;
      box.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
      if (!open || box.dataset.loaded) return;
      box.innerHTML = `<span class="muted">Loading…</span>`;
      try {
        const d = await get(`/changes/diff?${new URLSearchParams({run: g.run, account: g.account_id, region: c.region, type: c.type, id: c.resource_id})}`);
        const value = v => v === undefined ? "—" : esc(typeof v === "string" ? v : JSON.stringify(v));
        box.innerHTML = d.diff.length ? d.diff.map(x => `<div class="diff-line"><span class="mono muted">${esc(x.path)}</span>
          ${x.op !== "added" ? `<span class="was mono">${value(x.old)}</span>` : ""}${x.op === "changed" ? " → " : ""}${x.op !== "removed" ? `<span class="now mono">${value(x.new)}</span>` : ""}</div>`).join("")
          : `<span class="muted">No field changes were recorded for it.</span>`;
        box.dataset.loaded = "1";
      } catch (e) { box.innerHTML = `<span class="muted">${esc(e.message)}</span>`; }
    }));
  }

  // ------------------------------------------------------------------ subnets & IPs

  const CATEGORY = {ec2: "EC2 / ENI", lb: "Load balancer", endpoint: "VPC endpoint", compute: "Lambda / EKS", nat: "NAT gateway", data: "Database / storage", tgw: "Transit gateway"};

  async function subnetsPage(params) {
    const data = await get(`/subnets?${new URLSearchParams({account: params.get("account") || "", vpc: params.get("vpc") || ""})}`);
    if (!data.ready) { view.innerHTML = `${topSearch()}<header class="head"><div><h1>Subnets &amp; IPs</h1></div></header>${notReady(data)}`; wireTopSearch(); return; }
    const ip = params.get("ip") || "";
    const vpc = data.vpcs.find(v => v.id === data.vpc);
    const used = {};
    data.subnets.forEach(s => s.ips.forEach(x => { used[x.category] = (used[x.category] || 0) + 1; }));
    view.innerHTML = `
      ${topSearch()}
      <header class="head"><div><h1>Subnets &amp; IPs</h1><p>Every IP the inventory knows, placed in the subnet it falls into. From the network interfaces, which everything in a VPC has.</p></div>
        ${data.accounts.length ? `<div class="actions">
          <label class="select-label">Account <select id="pick-account">${data.accounts.map(a => `<option value="${esc(a.account_id)}"${a.account_id === data.account.account_id ? " selected" : ""}>${esc(a.name || a.profile)} (${esc(a.account_id)})</option>`).join("")}</select></label>
          <label class="select-label">VPC <select id="pick-vpc">${data.vpcs.map(v => `<option value="${esc(v.id)}"${v.id === data.vpc ? " selected" : ""}>${esc(v.name || v.id)} · ${esc(v.cidr || "")} · ${plural(v.subnets, "subnet")}</option>`).join("")}</select></label>
        </div>` : ""}</header>
      <form class="card lookup" id="lookup">
        <label class="lookup-box"><span>Which subnet is this IP in?</span><input name="ip" class="mono" value="${esc(ip)}" placeholder="10.20.15.88" autocomplete="off"></label>
        <button class="button" type="submit">Find</button><div id="lookup-result" class="grow"></div>
      </form>
      ${!data.accounts.length ? `<div class="empty"><strong>No subnets in the inventory yet.</strong><span>Sync an account that has VPCs; subnets and network interfaces are listed on every sync.</span></div>` : `
      <div class="legend">${Object.entries(CATEGORY).filter(([k]) => used[k]).map(([k, label]) => `<span><i class="cat-${k}"></i>${esc(label)} ${number(used[k])}</span>`).join("")}
        <span class="grow"></span><span class="muted">${esc(vpc ? `${vpc.name || vpc.id} ${vpc.cidr || ""}` : "")} · ${plural(data.subnets.length, "subnet")} · ${plural(data.ips, "IP")} known</span></div>
      <div class="subnet-grid">${data.subnets.map(s => {
        const share = s.usable ? Math.min(1, s.used / s.usable) : 0;
        return `<section class="card subnet" id="subnet-${esc(s.id)}">
          <div class="card-head"><div><h2>${esc(s.name)}</h2><small class="muted"><span class="mono" style="color:var(--text)">${esc(s.cidr)}</span> · ${esc(s.az || s.region)} · ${esc(s.kind)}</small></div>
            <div class="right"><strong class="num" style="font-size:16px">${number(s.used)}</strong> <small class="muted">/ ${number(s.usable)} IPs</small></div></div>
          <div class="bar thin" role="progressbar" aria-label="${esc(s.name)} IPs used" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(share * 100)}"><span style="width:${Math.max(share ? 2 : 0, share * 100).toFixed(1)}%"></span></div>
          <div class="ip-chips">${s.ips.map(x => `<a class="ip-chip${x.ip === ip ? " found" : ""}" href="#/resource/${x.id}" title="${esc(CATEGORY[x.category] || x.category)}: ${esc(x.what)}"><i class="cat-${esc(x.category)}"></i><span class="mono">${esc(x.ip)}</span><span class="muted">${esc(x.what)}</span></a>`).join("")
            || `<span class="muted">No known IPs${s.used ? `; AWS says ${number(s.used)} are in use (by things not synced)` : ""}.</span>`}</div>
        </section>`;
      }).join("")}</div>`}`;
    wireTopSearch();
    const go = changes => { const next = new URLSearchParams(params); for (const [k, v] of Object.entries(changes)) v ? next.set(k, v) : next.delete(k); location.hash = `#/subnets?${next}`; };
    const acct = $("#pick-account"), vpcPick = $("#pick-vpc");
    if (acct) acct.addEventListener("change", () => go({account: acct.value, vpc: ""}));
    if (vpcPick) vpcPick.addEventListener("change", () => go({vpc: vpcPick.value}));
    const lookup = async value => {
      const box = $("#lookup-result");
      if (!value) { box.innerHTML = ""; return; }
      try {
        const r = await get(`/subnets/lookup?${new URLSearchParams({ip: value})}`);
        box.innerHTML = r.matches.length ? r.matches.map(m => `<div><span class="state ok"><i></i>In ${esc(m.name || m.subnet)}</span> <span class="mono muted">${esc(m.cidr)}</span>
            · ${esc(m.profile || m.account_id)} ${envPill(m.env)} · ${esc(m.az || m.region)} ·
            ${m.used_by.length ? m.used_by.map(u => `<a href="#/resource/${u.id}">${esc(u.what)}</a>`).join(", ") : `<span class="muted">not used by anything yet</span>`}
            ${m.account_id !== data.account.account_id || m.vpc !== data.vpc ? ` · <a href="#/subnets?${new URLSearchParams({account: m.account_id, vpc: m.vpc, ip: value})}">show it</a>` : ""}</div>`).join("")
          : `<span class="state warn"><i></i>Not in any subnet the inventory knows</span>`;
      } catch (e) { box.innerHTML = `<span class="error-text">${esc(e.message)}</span>`; }
    };
    $("#lookup").addEventListener("submit", event => { event.preventDefault(); const v = event.target.ip.value.trim(); if (v !== ip) go({ip: v}); else lookup(v); });
    if (ip) {
      lookup(ip);
      const hit = view.querySelector(".ip-chip.found");
      if (hit) setTimeout(() => hit.scrollIntoView({block: "center"}), 50);
    }
  }

  // ------------------------------------------------------------------ resource

  async function resource(id, tab) {
    const data = await get(`/resources/${encodeURIComponent(id)}`);
    if (!data.ready) {
      view.innerHTML = notReady(data);
      return;
    }
    const r = data.resource, d = data.data || {};
    const rules = data.rules.length ? data.rules : [];
    const network = d._network || {};
    const tabs = [
      ["rules", `Rules${rules.length ? ` (${rules.length})` : ""}`, rules.length || network.inbound || network.subnets],
      ["links", `Uses and used by (${data.uses.length + data.used_by.length})`, true],
      ["dns", `DNS records (${data.dns.length})`, data.dns.length],
      ["json", "Full JSON", true],
      ["history", `History (${data.history.length})`, true],
    ].filter(t => t[2]);
    const current = tabs.some(t => t[0] === tab) ? tab : tabs[0][0];
    const ruleTable = (title, rows) => `
      <section class="card"><h2>${esc(title)}</h2>${rows.length ? `<div class="table-box"><table>
        <thead><tr>${rows[0].rule_number != null ? "<th>Rule</th><th>Action</th>" : ""}<th>Protocol</th><th>Ports</th><th>From / to</th><th>Note</th></tr></thead>
        <tbody>${rows.map(x => `<tr>${rows[0].rule_number != null ? `<td class="num">${esc(x.rule_number)}</td><td>${x.action === "deny" ? `<span class="chip bad">deny</span>` : `<span class="chip ok">allow</span>`}</td>` : ""}
          <td>${esc(x.protocol)}</td><td class="num">${esc(x.ports)}</td><td class="mono">${esc(x.peer || x.security_group || "")}</td><td class="muted">${esc(x.description || x.peer_type || "")}</td></tr>`).join("")}</tbody>
      </table></div>` : `<p class="muted" style="margin:0">None.</p>`}</section>`;
    const effective = (title, rows) => rows && rows.length ? ruleTable(title, rows.map(x => ({...x, description: `via ${x.security_group}`}))) : "";
    let body = "";
    if (current === "rules") {
      body = rules.length
        ? `<div class="grid">${ruleTable("Inbound", rules.filter(x => x.direction === "inbound"))}${ruleTable("Outbound", rules.filter(x => x.direction === "outbound"))}</div>`
        : `<div class="grid">${effective("Inbound (its security groups)", network.inbound)}${effective("Outbound (its security groups)", network.outbound)}</div>`;
      if (network.subnets && network.subnets.length) {
        body += `<section class="card"><h2>Subnets, network ACLs and routes</h2>${network.subnets.map(s => `
          <div class="link-row" style="flex-direction:column;align-items:flex-start">
            <strong>${esc(s.id)} <span class="muted">${esc(s.cidr || "")}</span></strong>
            <span class="muted">Network ACL ${esc((s.network_acl || {}).id || "unknown")} · route table ${esc((s.route_table || {}).id || "unknown")}</span>
            <span class="mono">${((s.route_table || {}).routes || []).map(rt => esc(`${rt.DestinationCidrBlock || rt.DestinationPrefixListId || "?"} → ${rt.GatewayId || rt.NatGatewayId || rt.TransitGatewayId || rt.VpcEndpointId || rt.VpcPeeringConnectionId || rt.NetworkInterfaceId || "?"}`)).join("<br>")}</span>
          </div>`).join("")}</section>`;
      }
    } else if (current === "links") {
      const row = x => `<${x.pk ? `a class="link-row" href="#/resource/${x.pk}"` : `div class="link-row"`}>
        <span class="chip">${esc(x.type || x.kind)}</span><strong>${esc(x.name || x.target_id || x.resource_id)}</strong>
        <span class="muted mono">${esc(x.target_id || x.resource_id || "")}</span></${x.pk ? "a" : "div"}>`;
      body = `<div class="grid">
        <section class="card"><h2>Uses (${data.uses.length})</h2>${data.uses.map(row).join("") || `<p class="muted" style="margin:0">No security groups, subnets or VPC recorded.</p>`}</section>
        <section class="card"><h2>Used by (${data.used_by.length})</h2>${data.used_by.map(row).join("") || `<p class="muted" style="margin:0">Nothing in this account points to it.</p>`}</section>
      </div>`;
    } else if (current === "dns") {
      body = `<section class="card"><div class="table-box"><table>
        <thead><tr><th>Name</th><th>Type</th><th>Value or alias</th><th>nslookup</th><th>Answers</th></tr></thead>
        <tbody>${data.dns.map(x => `<tr><td class="mono">${esc(String(x.name || "").replace(/\\052/g, "*"))}</td><td>${esc(x.type)}</td>
          <td class="mono">${esc(x.alias_target || x.record_values.join(", "))}</td>
          <td>${x.lookup_status ? `<span class="chip ${x.lookup_status === "ok" ? "ok" : "warn"}">${esc(x.lookup_status)}</span>` : "—"}</td>
          <td class="mono">${esc(x.lookup_addresses.join(", "))}</td></tr>`).join("")}</tbody></table></div></section>`;
    } else if (current === "json") {
      body = `<pre class="json">${esc(JSON.stringify(d, null, 2))}</pre>`;
    } else {
      body = `<section class="card"><h2>History</h2>${data.history.map(h => `
        <div class="link-row"><span class="chip ${h.action === "added" ? "ok" : h.action === "removed" ? "bad" : ""}">${esc(h.action)}</span>
          <strong class="num">${esc(when(h.run))}</strong><span class="muted mono">${esc(h.run)}</span></div>`).join("")
        || `<p class="muted" style="margin:0">No change recorded since it was first seen.</p>`}</section>`;
    }
    view.innerHTML = `
      <a href="javascript:history.back()" style="font-size:13px;font-weight:600">← Back</a>
      <header class="head">
        <div style="display:flex;flex-direction:column;gap:8px">
          <span class="chip" style="align-self:flex-start">${esc(r.type)}</span>
          <h1>${esc(r.name || r.resource_id)}</h1>
          <p class="mono" style="margin:0">${esc(r.resource_id)}${r.vpc_id ? ` · ${esc(r.vpc_id)}` : ""}</p>
          <p style="margin:0">${esc(r.profile || r.account_id)} (${esc(r.account_id)}) · ${esc(r.region)} · changed ${esc(when(r.last_changed))} · last seen ${esc(when(r.last_seen))}</p>
        </div>
        <div class="actions">
          <button class="button" type="button" id="copy-id">Copy ID</button>
          <button class="button" type="button" id="download-json">Download JSON</button>
        </div>
      </header>
      <div class="tabs" role="tablist" aria-label="Resource views">${tabs.map(([key, label]) =>
        `<button type="button" role="tab" aria-selected="${key === current}" data-tab="${key}">${esc(label)}</button>`).join("")}</div>
      ${body}`;
    view.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => {
      location.hash = `#/resource/${id}/${button.dataset.tab}`;
    }));
    $("#copy-id").addEventListener("click", async event => {
      try {
        await navigator.clipboard.writeText(r.resource_id);
        event.target.textContent = "Copied";
      } catch {
        event.target.textContent = "Copy failed";
      }
      setTimeout(() => { event.target.textContent = "Copy ID"; }, 1500);
    });
    $("#download-json").addEventListener("click", () => {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], {type: "application/json"}));
      link.download = `${r.type.replace("/", "-")}-${String(r.resource_id).replace(/[^\w.-]+/g, "_")}.json`;
      link.click();
      URL.revokeObjectURL(link.href);
    });
  }

  // ------------------------------------------------------------------ accounts & permissions

  const ACCOUNT_VIEWS = {
    all: ["All", () => true],
    "not-ready": ["Not ready", a => a.status !== "ok" && a.enabled],
    denied: ["No permission", a => a.no_permission > 0],
    retry: ["Retry flagged", a => a.retry],
    off: ["Left out", a => !a.enabled],
  };

  async function accounts(params) {
    const data = await get("/overview");
    if (!data.ready) {
      view.innerHTML = `<header class="head"><div><h1>Accounts &amp; permissions</h1></div></header>${notReady(data)}`;
      return;
    }
    const shown = ACCOUNT_VIEWS[params.get("show")] ? params.get("show") : "all";
    const rows = data.accounts.filter(ACCOUNT_VIEWS[shown][1]);
    const t = data.totals;
    view.innerHTML = `
      ${topSearch()}
      <header class="head"><div><h1>Accounts &amp; permissions</h1>
        <p>Every saved account: its regions, sign-in, speed and what it has no permission for. Open one to flag its permissions for a retry.</p></div>
        <div class="actions"><a class="button primary" href="#/sync">Sync</a></div></header>
      <section class="tiles" aria-label="Totals">
        <div class="tile"><span>Saved accounts</span><strong class="num">${number(t.accounts)}</strong><small>${number(data.accounts.filter(a => !a.enabled).length)} left out of the syncs</small></div>
        <div class="tile"><span>Signed in</span><strong class="num">${number(t.ready)}</strong><small>${number(data.accounts.filter(ACCOUNT_VIEWS["not-ready"][1]).length)} not ready or never synced</small></div>
        <div class="tile"><span>No permission</span><strong class="num">${number(t.no_permission)}</strong><small>types or detail calls in ${plural(t.no_permission_accounts, "account")}</small></div>
        <div class="tile"><span>Flagged for a retry</span><strong class="num">${number(data.accounts.filter(a => a.retry).length)}</strong><small>tried again on the next sync</small></div>
      </section>
      <section class="card">
        <div class="card-head">
          <div class="pills" role="group" aria-label="Show">${Object.entries(ACCOUNT_VIEWS).map(([key, [label, test]]) =>
            `<a class="pill" href="#/accounts${key === "all" ? "" : `?show=${key}`}"${key === shown ? ` aria-current="true"` : ""}>${esc(label)} <span class="num">${number(data.accounts.filter(test).length)}</span></a>`).join("")}</div>
          <label class="filter"><span class="sr">Filter accounts</span><input id="account-filter" type="search" placeholder="Filter by name or number"></label>
        </div>
        ${rows.length ? `<div class="table-box"><table>
          <thead><tr><th>Profile</th><th>Account</th><th>Regions</th><th>Sign-in</th><th>Last sync</th><th>Average</th><th>Resources</th><th>No permission</th></tr></thead>
          <tbody id="account-rows">${rows.map(a => `
            <tr data-text="${esc(`${a.account_id} ${a.profile} ${a.alias || ""}`.toLowerCase())}">
              <td><a href="#/accounts/${encodeURIComponent(a.profile)}"><strong>${esc(a.profile)}</strong></a>${a.enabled ? "" : ` <span class="chip plain">left out</span>`}${a.retry ? ` <span class="chip warn">retry flagged</span>` : ""}</td>
              <td class="num">${esc(a.account_id || "?")}</td>
              <td class="muted">${esc(Array.isArray(a.regions) ? a.regions.join(", ") : a.regions)}</td>
              <td>${statusChip(a.status)}</td>
              <td class="muted num">${esc(when(a.last_sync))}</td>
              <td class="num">${duration(a.average_seconds)}</td>
              <td class="num">${number(a.resources)}</td>
              <td class="num">${a.no_permission ? `<span class="chip warn">${number(a.no_permission)}</span>` : "—"}</td>
            </tr>`).join("")}</tbody></table></div>`
          : `<p class="muted" style="margin:0">No account is ${esc(ACCOUNT_VIEWS[shown][0].toLowerCase())}.</p>`}
      </section>`;
    wireTopSearch();
    $("#account-filter").addEventListener("input", event => {
      const text = event.target.value.trim().toLowerCase();
      document.querySelectorAll("#account-rows tr").forEach(row => { row.hidden = Boolean(text) && !row.dataset.text.includes(text); });
    });
  }

  async function accountPage(name) {
    const [a, home] = await Promise.all([get(`/accounts/${encodeURIComponent(name)}`), get("/home").catch(() => ({accounts: []}))]);
    const m = home.accounts.find(x => x.profile === a.profile) || {};
    const regions = Array.isArray(a.regions) ? a.regions.join(", ") : a.regions;
    const resources = a.by_region.reduce((sum, r) => sum + r.count, 0);
    const retryText = !a.retry ? "" : a.retry.includes("*") ? "everything it had no permission for" : a.retry.join(", ");
    const cov = a.coverage;
    const missed = cov ? Object.entries(cov.missed_types || {}) : [];
    view.innerHTML = `
      ${topSearch()}
      <a href="#/" class="back">‹ Accounts</a>
      <header class="head">
        <div style="display:flex;flex-direction:column;gap:8px">
          <h1>${esc(m.name || a.profile)} ${envPill(m.env)}</h1>
          <p style="margin:0"><span class="num">${esc(a.account_id || "account number not known yet")}</span>${a.alias ? ` · ${esc(a.alias)}` : ""} · ${esc(regions)}
            ${a.synced ? statusChip(a.connectivity || "ok") : statusChip("never synced")}${a.enabled ? "" : ` <span class="chip plain">left out of the syncs</span>`}</p>
        </div>
        <div class="actions">
          <a class="button primary" href="#/sync?profile=${encodeURIComponent(a.profile)}">Sync this account</a>
          ${a.account_id ? `<a class="button" href="#/search?account=${encodeURIComponent(a.account_id)}">Search it</a>` : ""}
          <button class="button" type="button" id="toggle-enabled">${a.enabled ? "Leave out of syncs" : "Sync it again"}</button>
        </div>
      </header>
      <p id="account-message" class="notice" hidden></p>
      <section class="card">
        <div class="card-head"><h2>Name and environment</h2><span class="muted">The environment says whether it counts as prod or non-prod here and in Prod vs non-prod.</span></div>
        <form class="form-grid three" id="meta-form">
          <label>Display name <small class="muted">optional</small><input name="name" value="${esc(m.name || "")}" placeholder="${esc(a.profile)}"></label>
          <label>Environment<select name="env"><option value="">From the profile name${m.env && !m.env_set ? ` (${esc(ENV_LABEL[m.env])})` : ""}</option>${Object.entries(ENV_LABEL).map(([k, v]) => `<option value="${k}"${m.env_set && m.env === k ? " selected" : ""}>${v}</option>`).join("")}</select></label>
          <div class="actions" style="align-self:end"><button class="button" type="submit">Save</button></div>
        </form>
        <details><summary class="link-button" style="text-decoration:none">Remove this account</summary>
          <p class="muted" style="margin:8px 0">Forgets the profile (<code class="mono">aws_inventory.py remove</code>): it is no longer synced. What was downloaded stays in the inventory.</p>
          <div class="actions"><label class="filter"><span class="sr">Type the profile name to confirm</span><input id="remove-confirm" placeholder="Type ${esc(a.profile)}"></label><button class="button danger" type="button" id="remove-account">Remove</button></div></details>
      </section>
      <section class="tiles" aria-label="Totals">
        <div class="tile"><span>Resources</span><strong class="num">${number(resources)}</strong><small>in ${plural(a.by_region.length, "region")}</small></div>
        <div class="tile"><span>Last sync</span><strong class="num">${esc(when(a.last_sync))}</strong><small>took ${duration(a.last_seconds)}${a.last_full_sweep ? ` · full sweep ${esc(when(a.last_full_sweep))}` : ""}</small></div>
        <div class="tile"><span>Average</span><strong class="num">${duration(a.average_seconds)}</strong><small>over the last ${plural(a.durations.length, "sync")}</small></div>
        <div class="tile"><span>No permission</span><strong class="num">${number(a.no_permission.length)}</strong><small>${a.retry ? "flagged for a retry" : "skipped on each sync"}</small></div>
      </section>
      <section class="card">
        <div class="card-head"><h2>No permission</h2>
          <div class="actions">${a.retry ? `<button class="button" type="button" id="clear-retry">Clear the retry flag</button>` : ""}
            ${a.no_permission.length ? `<button class="button" type="button" id="retry-chosen" disabled>Retry the chosen ones</button><button class="button primary" type="button" id="retry-all">Retry all on the next sync</button>` : ""}</div></div>
        ${a.retry ? `<div class="issue"><span class="chip warn">retry flagged</span><div><strong>The next sync tries ${esc(retryText)} again.</strong><small>What is still denied is remembered again; the flag clears itself after that sync.</small></div></div>` : ""}
        ${a.no_permission.length ? `<p class="muted" style="margin:0;font-size:13px">Syncs skip these, so a missing permission costs no time. Got the permission? Flag them and the next sync tries them again.</p>
          <div class="table-box"><table>
          <thead><tr><th><span class="sr">Choose</span></th><th>Type</th><th title="— means the list command itself">Detail call</th><th>Regions</th><th>Error</th><th>Last tried</th></tr></thead>
          <tbody>${a.no_permission.map(d => `<tr>
            <td><input type="checkbox" class="pick-type" value="${esc(d.type)}" aria-label="Retry ${esc(d.type)}"></td>
            <td class="mono">${esc(d.type)}</td><td class="mono">${esc(d.detail || "—")}</td>
            <td class="muted">${esc(d.regions.join(", "))}</td><td class="mono muted">${esc(d.error || "")}</td><td class="muted num">${esc(when(d.last_run))}</td></tr>`).join("")}</tbody>
          </table></div>` : `<p class="muted" style="margin:0">${a.synced ? "Nothing: this account had permission for every type and detail call." : "Not synced yet."}</p>`}
      </section>
      <div class="grid">
        <section class="card"><h2>Coverage</h2>
          ${!cov ? `<p class="muted" style="margin:0">Not checked yet.</p>`
            : !cov.checked ? `<p class="muted" style="margin:0">Not checked: no access to the Tagging API or AWS Config in this account.</p>`
            : missed.length ? `<p style="margin:0">AWS lists <strong>${number(cov.missed)}</strong> resource(s) the inventory lacks:</p>
                ${missed.map(([type, m]) => `<div class="link-row"><span class="chip warn">${number(m.count)}</span><span class="mono">${esc(type)}</span></div>`).join("")}`
            : `<p style="margin:0"><span class="chip ok">Complete</span> Everything AWS lists for this account is in the inventory.</p>`}
          ${cov && (cov.suggested_commands || []).length ? `<p class="muted" style="margin:0;font-size:13px">Not in aws_commands.json yet: ${esc(cov.suggested_commands.join(", "))}</p>` : ""}
        </section>
        <section class="card"><h2>Resources by region</h2>
          ${a.by_region.map(r => `<div class="link-row"><strong>${esc(r.region)}</strong><span class="muted num" style="margin-left:auto">${number(r.count)}</span></div>`).join("") || `<p class="muted" style="margin:0">None yet.</p>`}
          ${a.by_type.length ? `<h2 style="margin-top:6px">Most common types</h2>${a.by_type.slice(0, 8).map(r => `<div class="link-row"><span class="mono">${esc(r.type)}</span><span class="muted num" style="margin-left:auto">${number(r.count)}</span></div>`).join("")}` : ""}
        </section>
      </div>
      <section class="card"><div class="card-head"><h2>Recent changes</h2>${a.account_id ? `<a href="#/changes?account=${encodeURIComponent(a.account_id)}">All changes in this account</a>` : ""}</div>
        ${a.changes.map(changeRow).join("") || `<p class="muted" style="margin:0">No changes recorded yet.</p>`}</section>`;

    const message = (text, bad) => {
      const box = $("#account-message");
      box.hidden = false;
      box.className = bad ? "error" : "notice";
      box.textContent = text;
    };
    const act = async (button, work) => {
      button.disabled = true;
      try {
        const result = await work();
        await accountPage(name);
        if (result && result.message) message(result.message);
      } catch (error) {
        message(error.message, true);
        button.disabled = false;
      }
    };
    wireTopSearch();
    $("#meta-form").addEventListener("submit", event => {
      event.preventDefault();
      act(event.target.querySelector("button"), () => send(`/accounts/${encodeURIComponent(a.profile)}/meta`, "PUT",
        {name: event.target.name.value.trim(), env: event.target.env.value}).then(() => ({message: "Saved."})));
    });
    $("#remove-account").addEventListener("click", async event => {
      event.target.disabled = true;
      try {
        await send(`/accounts/${encodeURIComponent(a.profile)}?confirm=${encodeURIComponent($("#remove-confirm").value.trim())}`, "DELETE");
        location.hash = "#/";
      } catch (e) {
        message($("#account-message"), e.message, true);
        event.target.disabled = false;
      }
    });
    $("#toggle-enabled").addEventListener("click", event => act(event.target, () => send(`/accounts/${encodeURIComponent(a.profile)}/enabled`, "PUT", {enabled: !a.enabled})
      .then(() => ({message: a.enabled ? "Left out: the syncs skip this account until you sync it again. It stays saved." : "This account is in the syncs again."}))));
    const all = $("#retry-all"), chosen = $("#retry-chosen"), clear = $("#clear-retry");
    if (all) all.addEventListener("click", () => act(all, () => send(`/accounts/${encodeURIComponent(a.profile)}/retry`, "POST", {types: []})));
    if (clear) clear.addEventListener("click", () => act(clear, () => send(`/accounts/${encodeURIComponent(a.profile)}/retry`, "DELETE")));
    if (chosen) {
      const picks = () => [...new Set([...view.querySelectorAll(".pick-type:checked")].map(box => box.value))];
      view.querySelectorAll(".pick-type").forEach(box => box.addEventListener("change", () => {
        chosen.disabled = !picks().length;
        chosen.textContent = picks().length ? `Retry ${plural(picks().length, "type")}` : "Retry the chosen ones";
      }));
      chosen.addEventListener("click", () => act(chosen, () => send(`/accounts/${encodeURIComponent(a.profile)}/retry`, "POST", {types: picks()})));
    }
  }

  // ------------------------------------------------------------------ changes

  const actionChip = action => `<span class="chip ${action === "added" ? "ok" : action === "removed" ? "bad" : ""}">${esc(action)}</span>`;
  const changeRow = c => `
    <${c.pk ? `a class="link-row" href="#/resource/${c.pk}"` : `div class="link-row"`}>
      ${actionChip(c.action)}<strong>${esc(c.name || c.resource_id)}</strong>
      <span class="muted">${esc(c.type)} · ${esc(c.region)}${c.profile ? ` · ${esc(c.profile)}` : ""} · ${esc(when(c.run))}</span>
    </${c.pk ? "a" : "div"}>`;

  async function changesRun(params) {
    const data = await get(`/changes?${params}`);
    if (!data.ready) {
      view.innerHTML = `<header class="head"><div><h1>Changes</h1></div></header>${notReady(data)}`;
      return;
    }
    const link = changesFor => {
      const next = new URLSearchParams(params);
      for (const [key, value] of Object.entries(changesFor)) value ? next.set(key, value) : next.delete(key);
      if (!("offset" in changesFor)) next.delete("offset");
      return `#/changes/run?${next}`;
    };
    const run = data.runs.find(r => r.run === data.run) || {};
    const counts = data.counts, all = (counts.added || 0) + (counts.modified || 0) + (counts.removed || 0);
    const action = params.get("action") || "";
    view.innerHTML = `
      <a href="#/changes" class="back">‹ Changes</a><header class="head"><div><h1>One sync's changes</h1>
        <p>What each sync added, modified or removed. Open a modified one to see the fields that changed.</p></div></header>
      ${!data.runs.length ? `<div class="empty"><strong>No changes recorded yet.</strong><span>The first sync adds everything; later syncs show what changed.</span></div>` : `
      <form class="card search-form" id="changes-form">
        <div class="narrow">
          <label>Sync <select name="run">${data.runs.map(r => `<option value="${esc(r.run)}"${r.run === data.run ? " selected" : ""}>${esc(when(r.run))}${r.added != null ? ` · +${number(r.added)} ~${number(r.modified)} −${number(r.removed)}` : ""}${r.stopped ? " · stopped" : ""}</option>`).join("")}</select></label>
          <label>Account <select name="account"><option value="">All accounts</option>${data.accounts.map(a => `<option value="${esc(a.account_id)}"${a.account_id === params.get("account") ? " selected" : ""}>${esc(a.profile || a.account_id)} (${number(a.count)})</option>`).join("")}
            ${params.get("account") && !data.accounts.some(a => a.account_id === params.get("account")) ? `<option value="${esc(params.get("account"))}" selected>${esc(params.get("account"))} (0)</option>` : ""}</select></label>
          <label class="filter"><span class="sr">Filter by id, name or type</span><input name="q" type="search" value="${esc(params.get("q") || "")}" placeholder="id, name or type"></label>
          <input type="hidden" name="action" value="${esc(action)}">
        </div>
      </form>
      <section class="tiles" aria-label="This sync">
        <div class="tile"><span>Sync</span><strong class="num">${esc(when(data.run))}</strong><small>${run.seconds != null ? `${run.stopped ? "stopped" : "took"} ${clock(run.seconds)} · ${plural(run.accounts || 0, "account")}` : esc(data.run)}</small></div>
        ${[["added", "Added", "ok"], ["modified", "Modified", ""], ["removed", "Removed", "bad"]].map(([key, label]) =>
          `<div class="tile"><span>${label}</span><strong class="num">${number(counts[key])}</strong><small>${params.get("account") || params.get("q") ? "matching the filter" : "in every account"}</small></div>`).join("")}
      </section>
      <section class="card">
        <div class="card-head">
          <div class="pills" role="group" aria-label="Action">${[["", "All", all], ["added", "Added", counts.added], ["modified", "Modified", counts.modified], ["removed", "Removed", counts.removed]].map(([key, label, n]) =>
            `<a class="pill" href="${link({action: key})}"${key === action ? ` aria-current="true"` : ""}>${label} <span class="num">${number(n)}</span></a>`).join("")}</div>
          <span class="muted num">${data.total ? `${number(data.offset + 1)}–${number(data.offset + data.changes.length)} of ${number(data.total)}` : ""}</span>
        </div>
        ${data.changes.length ? `<div class="table-box"><table>
          <thead><tr><th>Change</th><th>Resource</th><th>Type</th><th>Account</th><th>Region</th><th><span class="sr">Fields</span></th></tr></thead>
          <tbody>${data.changes.map((c, i) => `<tr>
            <td>${actionChip(c.action)}</td>
            <td>${c.pk ? `<a href="#/resource/${c.pk}"><strong>${esc(c.name || c.resource_id)}</strong></a>` : `<strong>${esc(c.name || c.resource_id)}</strong>`}${c.name && c.name !== c.resource_id ? `<br><span class="mono muted">${esc(c.resource_id)}</span>` : ""}</td>
            <td class="mono">${esc(c.type)}</td><td>${esc(c.profile || c.account_id)}</td><td class="muted">${esc(c.region)}</td>
            <td>${c.action === "modified" ? `<button class="link-button" type="button" data-diff="${i}" aria-expanded="false">What changed</button>` : ""}</td>
          </tr><tr class="diff-row" id="diff-${i}" hidden><td colspan="6"></td></tr>`).join("")}</tbody></table></div>
          <div class="actions">${data.offset ? `<a class="button" href="${link({offset: String(Math.max(0, data.offset - data.limit))})}">Previous</a>` : ""}
            ${data.offset + data.changes.length < data.total ? `<a class="button" href="${link({offset: String(data.offset + data.limit)})}">Next ${number(Math.min(data.limit, data.total - data.offset - data.changes.length))}</a>` : ""}</div>`
          : `<p class="muted" style="margin:0">No ${action || "changes"} ${params.get("account") || params.get("q") ? "matching the filter " : ""}in this sync.</p>`}
      </section>`}`;
    const form = $("#changes-form");
    if (!form) return;
    form.addEventListener("submit", event => {
      event.preventDefault();
      const next = new URLSearchParams();
      for (const [key, value] of new FormData(form)) if (String(value).trim()) next.set(key, String(value).trim());
      location.hash = `#/changes/run?${next}`;
    });
    form.querySelectorAll("select").forEach(select => select.addEventListener("change", () => form.requestSubmit()));
    view.querySelectorAll("[data-diff]").forEach(button => button.addEventListener("click", async () => {
      const row = $(`#diff-${button.dataset.diff}`), c = data.changes[+button.dataset.diff];
      const open = row.hidden;
      row.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
      if (!open || row.dataset.loaded) return;
      const cell = row.firstElementChild;
      cell.innerHTML = `<span class="muted">Loading…</span>`;
      try {
        const d = await get(`/changes/diff?${new URLSearchParams({run: data.run, account: c.account_id, region: c.region, type: c.type, id: c.resource_id})}`);
        const value = v => v === undefined ? "—" : esc(JSON.stringify(v));
        cell.innerHTML = d.diff.length ? `<table class="diff"><thead><tr><th>Field</th><th>Before</th><th>After</th></tr></thead><tbody>${d.diff.map(x =>
          `<tr><td class="mono">${esc(x.path)} <span class="chip ${x.op === "added" ? "ok" : x.op === "removed" ? "bad" : "plain"}">${esc(x.op)}</span></td>
            <td class="mono was">${value(x.old)}</td><td class="mono now">${value(x.new)}</td></tr>`).join("")}</tbody></table>`
          : `<span class="muted">No field changes were recorded for it.</span>`;
        row.dataset.loaded = "1";
      } catch (error) {
        cell.innerHTML = `<span class="muted">${esc(error.message)}</span>`;
      }
    }));
  }

  // ------------------------------------------------------------------ sync

  const PHASES = {"sign-in": "Checking sign-in", sync: "Listing and saving", database: "Writing the database",
    done: "Done", stopped: "Stopped", failed: "Failed", ended: "Ended"};

  function bar(label, done, total, note) {
    const share = total ? Math.min(1, done / total) : 0;
    return `<div class="bar-row">
      <div class="bar-label"><strong>${esc(label)}</strong><span class="muted num">${note}</span></div>
      <div class="bar" role="progressbar" aria-label="${esc(label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(share * 100)}"><span style="width:${(share * 100).toFixed(1)}%"></span></div>
    </div>`;
  }

  function running(data) {
    const s = data.status, stopping = s.stopping || s.phase === "stopping" || !!s.stop_requested;
    const elapsed = s.elapsed != null && s.phase === "sync" ? s.elapsed : (Date.now() - Date.parse(s.started || s.updated || Date.now())) / 1000;
    const L = s.list || {}, S = s.save || {}, D = s.database || null, A = s.accounts || {}, W = s.workers || {};
    const eta = v => v == null ? "estimating" : clock(v);
    const pct = (done, total) => total ? `${Math.floor(Math.min(1, done / total) * 100)}%` : "0%";
    return `
      <header class="head"><div><h1>Sync</h1>
        <p><span class="chip ${stopping ? "warn" : ""}">${stopping ? "Stopping" : esc(PHASES[s.phase] || s.phase)}</span>
          ${s.phase === "sign-in" ? ` Checking that ${plural(A.total || 0, "account")} can sign in, all at once.` : ""}
          ${s.follow_up ? " Downloading the types AWS lists that aws_commands.json lacked (just added)." : ""}
          ${stopping ? " Finished accounts are kept; accounts in progress stop now and keep their finished regions. If it does not stop within a minute, Quit at once ends it." : ""}</p></div>
        <div class="actions"><button class="button ${stopping ? "danger" : ""}" type="button" id="stop-sync">${stopping ? "Quit at once" : "Stop"}</button></div></header>
      <section class="card bars">
        ${bar("Commands run", L.done || 0, L.total || 0, `${number(L.done)}/${number(L.total)} ${pct(L.done, L.total)} · ETA ${L.total ? eta(L.eta) : "—"}`)}
        ${bar("Save", S.done || 0, S.total || 0, `${number(S.done)}/${S.estimated ? "~" : ""}${number(S.total)} ${pct(S.done, S.total)} · ETA ${S.total ? eta(S.eta) : "—"}`)}
        ${D || s.phase === "database" ? bar("Database", (D || {}).done || 0, (D || {}).total || 0, `${number((D || {}).done)}/${number((D || {}).total)} · accounts ${number((D || {}).accounts_done)}/${number((D || {}).accounts)} · ETA ${eta((D || {}).eta)}`) : ""}
      </section>
      <section class="tiles" aria-label="Progress">
        <div class="tile"><span>Elapsed</span><strong class="num">${clock(elapsed)}</strong><small>started ${esc(when(s.started))}</small></div>
        <div class="tile"><span>Total ETA</span><strong class="num">${s.phase === "sync" ? eta(s.eta) : "—"}</strong><small>from the last commands' pace</small></div>
        <div class="tile"><span>Accounts finished</span><strong class="num">${number(A.done)} / ${number(A.total)}</strong><small>${number(A.running)} syncing at the same time${A.total - A.done - A.running > 0 ? `, ${number(A.total - A.done - A.running)} waiting` : ""}</small></div>
        <div class="tile"><span>AWS workers</span><strong class="num">${W.limit ? `${number(W.active)} / ${number(W.limit)}` : "—"}</strong><small>more when the PC is free, fewer when busy</small></div>
      </section>
      ${nowRunning(s.current || [], W)}
      ${output(data)}`;
  }

  // The accounts syncing in parallel, each with its own share of the list commands and resources.
  function nowRunning(current, W) {
    if (!current.length) return "";
    const rows = current.map(c => typeof c === "string" ? {profile: c} : c);
    return `<section class="card">
      <div class="card-head"><h2>${plural(rows.length, "account")} syncing at the same time</h2>
        <span class="muted">in parallel, sharing the ${W.limit ? number(W.limit) + " " : ""}AWS workers; the bars above add them all up</span></div>
      <div class="table-box"><table><thead><tr><th>Account</th><th>Commands run</th><th>Resources saved</th><th>Running for</th></tr></thead><tbody>
        ${rows.map(c => `<tr>
          <td><a href="#/accounts/${encodeURIComponent(c.profile)}"><strong>${esc(c.profile)}</strong></a></td>
          <td>${c.total ? `<div class="mini-bar" role="progressbar" aria-label="${esc(c.profile)} list commands" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(Math.min(1, c.done / c.total) * 100)}"><span style="width:${(Math.min(1, c.done / c.total) * 100).toFixed(1)}%"></span></div>
            <span class="num">${number(c.done)}/${number(c.total)}</span>` : "—"}</td>
          <td class="num">${c.found != null ? `${number(c.saved)} of ${number(c.found)} found` : "—"}</td>
          <td class="num">${c.seconds != null ? clock(c.seconds) : "—"}${c.usual ? ` <span class="muted">usually ${clock(c.usual)}</span>` : ""}</td>
        </tr>`).join("")}
      </tbody></table></div></section>`;
  }

  function output(data) {
    if (!data.started_here) {
      return data.running ? `<p class="muted">Started in a terminal (process ${esc(data.status.pid)}); its output is there. Stop works here too.</p>` : "";
    }
    return `<section class="card"><h2>Output</h2><pre class="json log" id="sync-log" style="max-height:70vh;overflow:auto">${esc(data.log.join("\n")) || "Starting…"}</pre></section>`;
  }

  function idle(data, params) {
    const s = data.status || {};
    const preset = params.getAll("profile").filter(p => data.accounts.some(a => a.profile === p));
    const enabled = data.accounts.filter(a => a.enabled);
    const ended = ["done", "stopped", "failed", "ended"].includes(s.phase);
    return `
      <header class="head"><div><h1>Sync</h1>
        <p>Downloads what is new or changed in the saved accounts, then writes the database. The same as <code class="mono">python scripts/aws_inventory.py</code> in a terminal.</p></div></header>
      ${ended ? `<section class="card"><div class="card-head"><h2>Last sync</h2><span class="chip ${s.phase === "done" ? "ok" : s.phase === "stopped" ? "warn" : "bad"}">${esc(PHASES[s.phase])}</span></div>
        ${(s.earlier || []).map(e => `<p style="margin:0">${esc(e.message || "")}${e.run ? ` <a href="#/changes/run?run=${encodeURIComponent(e.run)}">Its changes</a>` : ""}</p>`).join("")}
        ${s.follow_up ? `<p class="muted" style="margin:0;font-size:13px">Then the types AWS lists that aws_commands.json lacked were added and downloaded:</p>` : ""}
        <p style="margin:0">${s.finished ? `<span class="mono muted">[${esc(when(s.finished))}]</span> ` : ""}${esc(s.message || (s.phase === "done" ? "Finished." : ""))}</p>
        <p class="muted" style="margin:0;font-size:13px">${s.finished ? `Ended ${esc(when(s.finished))}` : ""}${(s.not_ready || []).length ? ` · could not sign in: ${esc(s.not_ready.join(", "))}` : ""}${s.phase === "stopped" ? " · the database is caught up on the next sync" : ""}</p>
        ${s.run && s.phase !== "failed" ? `<div class="actions"><a class="button" href="#/changes/run?run=${encodeURIComponent(s.run)}">See its changes</a><a class="button" href="#/">Accounts</a></div>` : ""}
      </section>` : ""}
      ${data.log && data.log.length ? `<section class="card"><div class="card-head"><h2>Console output of the last sync</h2></div><pre class="json log" style="max-height:60vh;overflow:auto">${esc(data.log.join("\n"))}</pre></section>` : ""}
      ${!data.accounts.length ? `<div class="empty"><strong>No saved accounts yet.</strong><span>Add them once in a terminal; it asks for the account numbers and regions:</span><code>python scripts/aws_inventory.py</code></div>` : `
      <form class="card" id="sync-form">
        <h2>Start a sync</h2>
        <fieldset class="choice"><legend class="sr">Which accounts</legend>
          <label><input type="radio" name="which" value="all"${preset.length ? "" : " checked"}> All ${plural(enabled.length, "account")}${enabled.length < data.accounts.length ? ` <span class="muted">(${number(data.accounts.length - enabled.length)} left out)</span>` : ""}</label>
          <label><input type="radio" name="which" value="some"${preset.length ? " checked" : ""}> Only the ones I choose</label>
        </fieldset>
        <div id="pick" ${preset.length ? "" : "hidden"}>
          <div class="card-head"><label class="filter"><span class="sr">Filter accounts</span><input id="pick-filter" type="search" placeholder="Filter by name or number"></label>
            <span class="muted" id="pick-count"></span></div>
          <div class="pick-list">${data.accounts.map(a => `<label data-text="${esc(`${a.profile} ${a.account_id || ""}`.toLowerCase())}">
            <input type="checkbox" name="profile" value="${esc(a.profile)}"${preset.includes(a.profile) ? " checked" : ""}>
            <span><strong>${esc(a.profile)}</strong> <span class="muted num">${esc(a.account_id || "")}</span>${a.enabled ? "" : ` <span class="chip plain">left out</span>`}${a.retry ? ` <span class="chip warn">retry flagged</span>` : ""}</span>
            <span class="muted num" style="margin-left:auto">${duration(a.average_seconds)}</span></label>`).join("")}</div>
        </div>
        <fieldset class="choice"><legend class="sr">Options</legend>
          <label><input type="checkbox" name="full"> Repeat every detail call, also for unchanged resources <span class="muted">(slower)</span></label>
          <label><input type="checkbox" name="sweep"> List every type, also those empty before <span class="muted">(the weekly full sweep, now; no-permission ones wait for a retry flag)</span></label>
        </fieldset>
        <p class="muted" style="margin:0;font-size:13px">Accounts that cannot sign in are skipped and shown at the end. Types AWS lists that aws_commands.json lacks are added and downloaded, as in the terminal with --yes.</p>
        <p id="sync-error" class="error" hidden></p>
        <div class="actions"><button class="button primary" type="submit" id="start-sync">Start sync</button>
          <span class="muted" id="sync-estimate" style="align-self:center"></span></div>
      </form>`}
      <section class="card flush" id="sync-history"><div class="card-head pad"><h2>Sync history</h2><span class="muted">newest first</span></div><p class="muted pad" style="margin:0">Loading…</p></section>`;
  }

  // Every past sync: when, how it ended, the accounts that synced (and what changed), the ones that did not, and why.
  async function showHistory() {
    const box = $("#sync-history");
    if (!box) return;
    try {
      const {history} = await get("/sync/history");
      const state = h => h.phase === "failed" ? ["bad", "Failed"] : h.phase === "ended" ? ["bad", "Ended early"] : h.stopped || h.phase === "stopped" ? ["warn", "Stopped"] : ["ok", "Done"];
      box.innerHTML = `<div class="card-head pad"><h2>Sync history</h2><span class="muted">${plural(history.length, "sync")}, newest first</span></div>` + (history.length ? history.map(h => {
        const [cls, label] = state(h), t = h.totals || {}, bad = h.accounts.filter(a => a.error || a.errors.length);
        return `<details class="pad" style="border-top:1px solid var(--line, #e5e5e5)"><summary style="cursor:pointer;padding:8px 0">
          <span class="chip ${cls}">${label}</span> <strong class="num">${esc(when(h.finished || h.started))}</strong>
          <span class="muted"> · ${plural(h.accounts.length, "account")} synced${h.not_ready.length ? `, ${h.not_ready.length} could not sign in` : ""}${bad.length ? `, ${bad.length} with errors` : ""}${h.seconds != null ? ` · ${esc(clock(h.seconds))}` : ""}${t.resources != null ? ` · ${number(t.resources)} resources, +${number(t.added)} ~${number(t.modified)} −${number(t.removed)}` : ""}</span></summary>
          ${h.message ? `<p style="margin:4px 0"><span class="mono muted">[${esc(when(h.finished))}]</span> ${esc(h.message)}</p>` : ""}
          ${h.not_ready.length ? `<p class="error" style="margin:4px 0">${h.not_ready.map(n => `<span class="mono">[${esc(when(n.at || h.finished))}]</span> ${esc(n.profile)}${n.error ? `: ${esc(n.error)}` : ""}`).join("<br>")}</p>` : ""}
          ${h.accounts.length ? `<div class="table-box"><table><thead><tr><th>Account</th><th>Resources</th><th>Added</th><th>Modified</th><th>Removed</th><th>Took</th><th>Result</th></tr></thead><tbody>
            ${h.accounts.map(a => `<tr><td><a href="#/accounts/${encodeURIComponent(a.profile)}">${esc(a.profile)}</a><br><span class="mono muted">${esc(a.account_id || "")}</span></td>
              <td class="num">${a.resources != null ? number(a.resources) : "—"}</td><td class="num">${number(a.added)}</td><td class="num">${number(a.modified)}</td><td class="num">${number(a.removed)}</td>
              <td class="num">${a.seconds != null ? esc(clock(a.seconds)) : "—"}</td>
              <td>${a.error ? `<span class="error"><span class="mono">[${esc(when(h.finished))}]</span> ${esc(a.error)}</span>` : a.stopped ? "Stopped" : a.errors.length ? `<span class="error"><span class="mono">[${esc(when(h.finished))}]</span> ${esc(a.errors.join(" · "))}</span>` : "Synced"}${a.no_permission ? `<br><small class="muted">${plural(a.no_permission, "type")} without permission</small>` : ""}${a.timeout ? `<br><small class="muted">${plural(a.timeout, "type")} timed out</small>` : ""}</td></tr>`).join("")}
            </tbody></table></div>` : ""}</details>`;
      }).join("") : `<p class="muted pad" style="margin:0">No sync has run yet.</p>`);
    } catch (error) {
      box.innerHTML = `<div class="card-head pad"><h2>Sync history</h2></div><p class="error pad">${esc(error.message)}</p>`;
    }
  }

  async function syncPage(params) {
    const data = await get("/sync");
    if (!location.hash.startsWith("#/sync")) return;  // left the page while it loaded
    if (!data.running) {
      view.innerHTML = idle(data, params);
      wireStart(data);
      showHistory();
      return;
    }
    view.innerHTML = running(data);
    $("#stop-sync").addEventListener("click", async event => {
      const now = event.target.textContent === "Quit at once";
      if (!confirm(now ? "Quit at once? This ends the sync and its aws commands. Finished accounts are kept; accounts in progress are not finished and the database is not written for this run; the next sync catches up."
                       : "Stop the sync? Finished accounts are kept; accounts in progress keep the regions they finished.")) return;
      event.target.disabled = true;
      try {
        await send("/sync/stop", "POST", {force: now});
        stopPolling();
        syncPage(params).catch(failed);
      } catch (error) {
        alert(error.message);
      }
    });
    const log = $("#sync-log");
    if (log) log.scrollTop = log.scrollHeight;
    timer = setTimeout(() => {
      if (location.hash.startsWith("#/sync")) syncPage(params).catch(failed);
    }, 2000);
  }

  function wireStart(data) {
    const form = $("#sync-form");
    if (!form) return;
    const pick = $("#pick"), boxes = [...form.querySelectorAll("[name=profile]")];
    const chosen = () => form.which.value === "all" ? data.accounts.filter(a => a.enabled) : data.accounts.filter(a => boxes.some(b => b.checked && b.value === a.profile));
    const update = () => {
      pick.hidden = form.which.value === "all";
      const list = chosen();
      $("#pick-count").textContent = `${plural(boxes.filter(b => b.checked).length, "account")} chosen`;
      const known = list.filter(a => a.average_seconds);
      const total = known.reduce((sum, a) => sum + a.average_seconds, 0);
      $("#sync-estimate").textContent = !list.length ? "Choose at least one account."
        : `${plural(list.length, "account")}${known.length ? ` · about ${duration(total / known.length)} each on average, several at once` : ""}`;
      $("#start-sync").disabled = !list.length;
    };
    form.addEventListener("change", update);
    $("#pick-filter").addEventListener("input", event => {
      const text = event.target.value.trim().toLowerCase();
      form.querySelectorAll(".pick-list label").forEach(row => { row.hidden = Boolean(text) && !row.dataset.text.includes(text); });
    });
    update();
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = $("#start-sync"), error = $("#sync-error");
      button.disabled = true;
      error.hidden = true;
      try {
        await send("/sync", "POST", {profiles: form.which.value === "all" ? [] : chosen().map(a => a.profile),
          full: form.full.checked, sweep: form.sweep.checked});
        if (location.hash === "#/sync") await syncPage(new URLSearchParams());
        else location.hash = "#/sync";
      } catch (e) {
        error.textContent = e.message;
        error.hidden = false;
        button.disabled = false;
      }
    });
  }

  // ------------------------------------------------------------------ shared bits

  const verdictChip = v => v ? `<span class="chip ${v === "PASS" ? "ok" : v === "FAIL" ? "bad" : "warn"}">${esc(v)}</span>` : "";
  const words = text => String(text || "").split(/[\s,]+/).map(w => w.trim()).filter(Boolean);
  const findLink = (id, account) => `#/search?${new URLSearchParams({q: id, ...(account ? {account} : {})})}`;
  const download = (name, text, type = "application/json") => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], {type}));
    link.download = name;
    link.click();
    URL.revokeObjectURL(link.href);
  };
  // Tabs inside a report page: #/<page>/<name>/<tab>.
  const tabBar = (base, tabs, current) => `<div class="tabs" role="tablist">${tabs.map(([key, label]) =>
    `<a role="tab" href="${base}/${key}" aria-selected="${key === current}">${esc(label)}</a>`).join("")}</div>`;
  const busy = (button, text) => { button.disabled = true; button.dataset.text = button.textContent; button.textContent = text; };
  const idleButton = button => { button.disabled = false; button.textContent = button.dataset.text || button.textContent; };

  // ------------------------------------------------------------------ prod vs non-prod

  // The profile that differs from this one only by its environment words: nonp -> prod.
  function twin(profile, accounts, envWords) {
    const strip = name => name.toLowerCase().split(/[-_.]/).filter(part => !envWords.includes(part)).join("-");
    const base = strip(profile);
    return accounts.find(a => a.profile && a.profile !== profile && strip(a.profile) === base);
  }

  async function comparePage() {
    const [data, home] = await Promise.all([get("/compare"), get("/home").catch(() => ({accounts: []}))]);
    if (!data.ready) { view.innerHTML = `${topSearch()}<header class="head"><div><h1>Prod vs non-prod</h1></div></header>${notReady(data)}`; wireTopSearch(); return; }
    const env = Object.fromEntries(home.accounts.map(a => [a.account_id, a.env]));
    const accounts = data.accounts.map(a => ({...a, env: env[a.account_id] || ""}));
    const nonprod = accounts.filter(a => !isProd(a.env)), prod = accounts.filter(a => isProd(a.env));
    const option = a => `<option value="${esc(a.profile || a.account_id)}">${esc(a.profile || a.account_id)} · ${esc(a.account_id)}</option>`;
    const group = (label, list) => list.length ? `<optgroup label="${esc(label)}">${list.map(option).join("")}</optgroup>` : "";
    view.innerHTML = `
      ${topSearch()}
      <header class="head"><div><h1>Prod vs non-prod</h1>
        <p>Is the same resource in both? Names are compared with the environment part ignored, so only real gaps show.</p></div></header>
      ${accounts.length < 2 ? `<div class="empty"><strong>Needs two synced accounts.</strong><span>Sync a non-prod and a prod account first.</span></div>` : `
      <form class="card" id="compare-form">
        <div class="compare-row">
          <label>Non-prod account<select name="source">${group("Non-prod", nonprod)}${group("Prod", prod)}</select></label>
          <span class="vs">vs</span>
          <label>Prod account<select name="target">${group("Prod", prod)}${group("Non-prod", nonprod)}</select></label>
          <button class="button primary" type="submit" id="run-compare">Compare</button>
        </div>
        <div class="ignored"><strong>Ignored in names:</strong> ${data.env_words.map(w => `<span class="chip plain mono">${esc(w)}</span>`).join(" ")}
          <span class="muted">so payments-stage-api-sg and payments-prod-api-sg count as the same resource. Change the list in Settings › Compare.</span></div>
        <p class="muted" id="pair-note" style="margin:0;font-size:13px"></p>
        <p id="compare-error" class="error" hidden></p>
      </form>`}
      <section class="card"><h2>Past compares</h2>
        ${data.reports.length ? `<div class="table-box"><table>
          <thead><tr><th>Non-prod → prod</th><th>When</th><th>Only in non-prod</th><th>Only in prod</th><th>Different</th><th>Not compared</th><th>Matched</th></tr></thead>
          <tbody>${data.reports.map(r => `<tr>
            <td><a href="#/compare/${encodeURIComponent(r.name)}"><strong>${esc(r.source.profile)}</strong> → <strong>${esc(r.target.profile)}</strong></a>${r.since ? `<br><span class="muted">changed since ${esc(r.since)}</span>` : ""}</td>
            <td class="muted num">${esc(when(r.compared_at))}</td>
            <td>${r.missing ? `<span class="chip bad">${number(r.missing)}</span>` : "0"}</td>
            <td>${r.extra ? `<span class="chip warn">${number(r.extra)}</span>` : "0"}</td>
            <td>${r.different ? `<span class="chip warn">${number(r.different)}</span>` : "0"}</td>
            <td>${r.not_compared ? `<span class="chip plain">${number(r.not_compared)}</span>` : "0"}</td>
            <td class="num">${number(r.same)} / ${number(r.pairs)}</td></tr>`).join("")}</tbody></table></div>`
          : `<p class="muted" style="margin:0">None yet.</p>`}
      </section>`;
    wireTopSearch();
    const form = $("#compare-form");
    if (!form) return;
    const of = value => accounts.find(a => (a.profile || a.account_id) === value);
    const note = () => {
      const s = of(form.source.value), t = of(form.target.value);
      const pair = s && t && data.pairs.find(p => p.source === s.account_id && p.target === t.account_id);
      $("#pair-note").textContent = `Uses the data from the last sync of both accounts: ${s.profile} ${s.last_sync ? `synced ${when(s.last_sync)}` : "never synced"}, ${t.profile} ${t.last_sync ? `synced ${when(t.last_sync)}` : "never synced"}.`
        + (pair ? ` This pair's environment words: ${pair.words[0].join(", ")} → ${pair.words[1].join(", ")}.` : "");
    };
    form.source.addEventListener("change", () => {
      const match = twin(form.source.value, accounts, data.env_words);
      if (match) form.target.value = match.profile;
      note();
    });
    form.target.addEventListener("change", note);
    const last = data.reports[0];
    if (last && of(last.source.profile) && of(last.target.profile)) {
      form.source.value = last.source.profile;
      form.target.value = last.target.profile;
      note();
    } else {
      form.source.dispatchEvent(new Event("change"));
    }
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = $("#run-compare"), error = $("#compare-error");
      error.hidden = true;
      if (form.source.value === form.target.value) {
        error.textContent = "Choose two different accounts.";
        error.hidden = false;
        return;
      }
      busy(button, "Comparing…");
      try {
        const result = await send("/compare", "POST", {source: form.source.value, target: form.target.value});
        location.hash = `#/compare/${encodeURIComponent(result.name)}`;
      } catch (e) {
        error.textContent = e.message;
        error.hidden = false;
        idleButton(button);
      }
    });
  }

  const IPISH = /(?:\d{1,3}\.){3}\d{1,3}(?:\/\d{1,2})?/;
  const ipChanges = list => list.flatMap(d => d.changes.filter(c => !c.path.startsWith("_") && (IPISH.test(JSON.stringify(c)) || /cidr|ip/i.test(c.path)))
    .map(c => ({d, c})));

  function changeLines(changes) {
    const value = v => esc(typeof v === "string" ? v : JSON.stringify(v));
    return `<table class="diff"><thead><tr><th>Field</th><th>Non-prod</th><th>Prod</th></tr></thead><tbody>${changes.map(c => "only_in_source" in c
      ? `<tr><td class="mono">${esc(c.path)}</td><td class="mono was">${c.only_in_source.map(value).join("<br>") || "—"}</td><td class="mono now">${c.only_in_target.map(value).join("<br>") || "—"}</td></tr>`
      : `<tr><td class="mono">${esc(c.path)}</td><td class="mono was">${value(c.source)}</td><td class="mono now">${value(c.target)}</td></tr>`).join("")}</tbody></table>`;
  }

  async function compareReport(name, tab) {
    const {report: r} = await get(`/compare/reports/${encodeURIComponent(name)}`);
    const s = r.source, t = r.target;
    const counts = await get(`/counts?${new URLSearchParams({accounts: `${s.account},${t.account}`})}`).then(d => d.counts).catch(() => ({}));
    const ips = ipChanges(r.different).map(x => ({...x, expected: false})).concat(ipChanges(r.expected).map(x => ({...x, expected: true})));
    const tabs = [["resources", "Resources"], ["ips", `IPs and CIDRs (${ips.length})`], ["missing", `Only in non-prod (${r.missing.length})`],
      ["extra", `Only in prod (${r.extra.length})`], ["different", `Different (${r.different.length})`], ["not-compared", `Not compared (${r.not_compared.length})`]];
    const current = tabs.some(x => x[0] === tab) ? tab : "resources";
    let body;
    if (current === "resources") {
      const types = new Set([...Object.keys(counts[s.account] || {}), ...Object.keys(counts[t.account] || {}),
        ...r.missing.map(m => m.type), ...r.extra.map(m => m.type), ...r.different.map(m => m.type)]);
      const by = (list, type) => list.filter(m => m.type === type);
      const names = list => list.length ? `${list.slice(0, 3).map(m => esc(m.name)).join(", ")}${list.length > 3 ? `, +${number(list.length - 3)}` : ""}` : `<span class="muted">—</span>`;
      const rows = [...types].sort().map(type => ({type, np: (counts[s.account] || {})[type] || 0, p: (counts[t.account] || {})[type] || 0,
        missing: by(r.missing, type), extra: by(r.extra, type), different: by(r.different, type), expected: by(r.expected, type)}))
        .filter(x => x.np || x.p);
      body = rows.length ? `<div class="table-box"><table><thead><tr><th>Resource type</th><th class="right">Non-prod</th><th class="right">Prod</th><th>Only in non-prod</th><th>Only in prod</th><th>Different</th></tr></thead>
        <tbody>${rows.map(x => `<tr data-text="${esc(x.type)}"><td class="mono"><strong>${esc(x.type)}</strong></td><td class="right num">${number(x.np)}</td><td class="right num">${number(x.p)}</td>
          <td class="bad-text">${names(x.missing)}</td><td class="warn-text">${names(x.extra)}</td>
          <td>${x.different.length ? plural(x.different.length, "resource") : ""}${x.different.length && x.expected.length ? " · " : ""}${x.expected.length ? `<span class="muted">${number(x.expected.length)} expected</span>` : ""}${!x.different.length && !x.expected.length ? `<span class="muted">—</span>` : ""}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">No resources in either account.</p>`;
    } else if (current === "ips") {
      // A rule or other object shows as its IPs and CIDRs (and port), not as JSON.
      const one = x => {
        if (x == null) return "";
        if (typeof x !== "object") return esc(x);
        const found = [...new Set(JSON.stringify(x).match(new RegExp(IPISH.source, "g")) || [])];
        const port = x.ports ?? x.FromPort;
        return found.length ? esc(found.join(", ")) + (port != null && port !== -1 ? ` <span class="muted">port ${esc(port)}</span>` : "") : esc(JSON.stringify(x));
      };
      const value = v => v == null ? "—" : Array.isArray(v) ? v.map(one).filter(Boolean).join("<br>") || "—" : one(v);
      body = ips.length ? `<div class="table-box"><table><thead><tr><th>Paired resource</th><th>Field</th><th>Non-prod</th><th>Prod</th><th></th></tr></thead>
        <tbody>${ips.map(({d, c, expected}) => `<tr data-text="${esc(`${d.type} ${d.name} ${c.path}`.toLowerCase())}"><td style="min-width:220px"><strong>${esc(d.name)}</strong><br><small class="muted">${esc(d.type)} · ${esc(d.region)}</small></td>
          <td class="mono muted">${esc(c.path)}</td><td class="mono">${value("only_in_source" in c ? c.only_in_source : c.source)}</td><td class="mono">${value("only_in_target" in c ? c.only_in_target : c.target)}</td>
          <td>${expected ? `<span class="chip plain">Expected</span>` : `<span class="chip warn">Different</span>`}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">No IP or CIDR differences in what was paired.</p>`;
    } else if (current === "missing" || current === "extra") {
      const rows = current === "missing" ? r.missing : r.extra;
      const [id, account] = current === "missing" ? ["source_id", s.account] : ["target_id", t.account];
      body = rows.length ? `<div class="table-box"><table><thead><tr><th>Type</th><th>Name</th><th>Region</th><th>Id</th></tr></thead>
        <tbody>${rows.map(m => `<tr data-text="${esc(`${m.type} ${m.name} ${m[id]}`.toLowerCase())}"><td class="mono">${esc(m.type)}</td><td><strong>${esc(m.name)}</strong></td><td class="muted">${esc(m.region)}</td>
          <td class="mono"><a href="${findLink(m[id], account)}">${esc(m[id])}</a></td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">${current === "missing" ? "Nothing missing: everything in non-prod is in prod too." : "Nothing in prod that non-prod lacks."}</p>`;
    } else if (current === "different") {
      body = r.different.length ? r.different.map(d => `<details class="change" data-text="${esc(`${d.type} ${d.name}`.toLowerCase())}">
          <summary><span class="chip">${esc(d.type)}</span><strong>${esc(d.name)}</strong><span class="muted">${esc(d.region)} · ${plural(d.changes.length, "field")}</span></summary>
          <p class="muted mono" style="margin:0 0 8px"><a href="${findLink(d.source_id, s.account)}">${esc(d.source_id)}</a> → <a href="${findLink(d.target_id, t.account)}">${esc(d.target_id)}</a></p>
          ${changeLines(d.changes)}</details>`).join("") : `<p class="muted" style="margin:0">No differences in what was paired.</p>`;
    } else {
      body = r.not_compared.length ? `<div class="table-box"><table><thead><tr><th>Type</th><th>Region</th><th>Why</th><th>Non-prod</th><th>Prod</th></tr></thead>
        <tbody>${r.not_compared.map(n => `<tr data-text="${esc(`${n.type} ${n.name || ""} ${n.why}`.toLowerCase())}"><td class="mono">${esc(n.type)}${n.name ? `<br><strong>${esc(n.name)}</strong>` : ""}</td><td class="muted">${esc(n.region)}</td>
          <td>${esc(n.why)}</td><td class="num">${n.source ?? ""}</td><td class="num">${n.target ?? ""}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">Everything was compared.</p>`;
    }
    const found = side => Object.entries(side.found_words || {});
    view.innerHTML = `
      ${topSearch()}
      <a href="#/compare" class="back">‹ Prod vs non-prod</a>
      <header class="head">
        <div><h1>${esc(s.profile)} <span class="muted">vs</span> ${esc(t.profile)}</h1>
          <p>${esc(s.account)} synced ${esc(when(s.synced))} · ${esc(t.account)} synced ${esc(when(t.synced))} · compared ${esc(when(r.compared_at))}${r.since ? ` · only what changed in non-prod since ${esc(r.since)}` : ""}</p></div>
        <div class="actions"><button class="button" type="button" id="download-report">Download report</button></div>
      </header>
      <section class="tiles five" aria-label="Totals">
        <a class="tile link" href="#/compare/${encodeURIComponent(name)}/missing"><span>Only in non-prod</span><strong class="num bad-text">${number(r.missing.length)}</strong><small>not built in prod yet</small></a>
        <a class="tile link" href="#/compare/${encodeURIComponent(name)}/extra"><span>Only in prod</span><strong class="num warn-text">${number(r.extra.length)}</strong><small>extra in prod</small></a>
        <a class="tile link" href="#/compare/${encodeURIComponent(name)}/different"><span>Configured differently</span><strong class="num">${number(r.different.length)}</strong><small>paired, fields differ</small></a>
        <a class="tile link" href="#/compare/${encodeURIComponent(name)}/ips"><span>IP and CIDR differences</span><strong class="num">${number(ips.length)}</strong><small>${number(ips.filter(x => x.expected).length)} expected</small></a>
        <div class="tile"><span>Matched</span><strong class="num ok-text">${number(r.same)}</strong><small>of ${number(r.pairs)} paired</small></div>
      </section>
      ${r.blind_spots.length ? `<details class="card"><summary><strong>${plural(r.blind_spots.length, "blind spot")}</strong> <span class="muted">what this compare cannot see</span></summary>
        <ul style="margin:10px 0 0;padding-left:20px;display:flex;flex-direction:column;gap:4px">${r.blind_spots.map(b => `<li>${esc(b)}</li>`).join("")}</ul></details>` : ""}
      ${tabBar(`#/compare/${encodeURIComponent(name)}`, tabs, current)}
      <section class="card">
        <label class="filter"><span class="sr">Filter</span><input id="report-filter" type="search" placeholder="Filter by type or name"></label>
        ${body}
      </section>
      <details class="card">
        <summary><strong>Environment words ignored in names</strong> <span class="muted">${esc(s.env_words.join(", ") || "none")} → ${esc(t.env_words.join(", ") || "none")}</span></summary>
        <form class="form-grid" id="words-form" style="margin-top:12px">
          ${[[s, "env_source"], [t, "env_target"]].map(([side, key]) => `<div class="words">
            <label>${esc(side.profile)} <input name="${key}" value="${esc(side.env_words.join(", "))}"></label>
            <div class="chips">${found(side).map(([w, f]) => `<span class="chip ${side.env_words.includes(w) ? "" : "warn"}" title="e.g. ${esc(f.example)}">${esc(w)} · ${number(f.count)}${side.env_words.includes(w) ? "" : " · not ignored"}</span>`).join("") || `<span class="muted">no environment words found in its names</span>`}</div>
          </div>`).join("")}
          <div class="actions"><button class="button" type="submit" id="compare-again">Compare again with these words</button></div>
        </form>
        <p class="muted" style="margin:0;font-size:13px">Found automatically from the names. A word marked “not ignored” is in some names but was not read as an environment word; those names show as only in one side.</p>
        <p id="compare-error" class="error" hidden></p>
      </details>`;
    wireTopSearch();
    $("#download-report").addEventListener("click", () => download(name, JSON.stringify(r, null, 2)));
    const filter = $("#report-filter");
    if (filter) filter.addEventListener("input", () => {
      const text = filter.value.trim().toLowerCase();
      view.querySelectorAll("[data-text]").forEach(row => { row.hidden = Boolean(text) && !row.dataset.text.includes(text); });
    });
    $("#words-form").addEventListener("submit", async event => {
      event.preventDefault();
      const form = event.target, button = $("#compare-again"), error = $("#compare-error");
      busy(button, "Comparing…");
      try {
        const result = await send("/compare", "POST", {source: s.account, target: t.account, since: r.since || "",
          env_source: words(form.env_source.value), env_target: words(form.env_target.value)});
        location.hash = `#/compare/${encodeURIComponent(result.name)}`;
      } catch (e) {
        error.textContent = e.message;
        error.hidden = false;
        idleButton(button);
      }
    });
  }

  // ------------------------------------------------------------------ projects

  async function projectsPage() {
    const data = await get("/projects");
    if (!data.ready) {
      view.innerHTML = `<header class="head"><div><h1>Projects</h1></div></header>${notReady(data)}`;
      return;
    }
    const shared = new Set([...(data.last.shared || []), ...data.shared_accounts]);
    view.innerHTML = `
      <header class="head"><div><h1>Projects</h1>
        <p>Everything a project uses: its accounts (by keyword), what the shared-services accounts run for it, its EKS clusters, how traffic gets in and out hop by hop, and how its DNS is answered. It reads the database and makes no AWS calls.</p></div></header>
      <form class="card" id="project-form">
        <h2>Map a project</h2>
        <div class="form-grid">
          <label>Keywords <small class="muted">in account names, tags or resource names</small><input name="keywords" required value="${esc((data.last.keywords || []).join(" "))}" placeholder="e.g. stablecoin security"></label>
          <label>Name for the report <small class="muted">optional: the first keyword</small><input name="name" placeholder="e.g. stablecoin"></label>
        </div>
        <div><strong style="font-size:13px">Shared-services accounts</strong> <span class="muted" style="font-size:13px">Transit Gateway, egress, DNS. None ticked: aws_project.json's, the ones used last time and those named ${esc(data.shared_words.join(", "))}.</span>
          <div class="pick-list" style="max-height:220px">${data.accounts.map(a => `<label><input type="checkbox" name="shared" value="${esc(a.account_id)}"${shared.has(a.account_id) || shared.has(a.profile) ? " checked" : ""}>
            <span><strong>${esc(a.profile || a.account_id)}</strong> <span class="muted num">${esc(a.account_id)}</span></span></label>`).join("")}</div></div>
        <p id="project-error" class="error" hidden></p>
        <div class="actions"><button class="button primary" type="submit" id="run-project">Map the project</button></div>
      </form>
      <section class="card"><h2>Past projects</h2>
        ${data.reports.length ? `<div class="table-box"><table>
          <thead><tr><th>Project</th><th>When</th><th>Accounts</th><th>EKS</th><th>Paths</th><th>Open</th></tr></thead>
          <tbody>${data.reports.map(r => `<tr>
            <td><a href="#/projects/${encodeURIComponent(r.name)}"><strong>${esc(r.project)}</strong></a><br><span class="muted">${esc(r.keywords.join(", "))}</span></td>
            <td class="muted num">${esc(when(r.generated))}</td>
            <td>${esc(r.applications.join(", "))}${r.shared.length ? `<br><span class="muted">shared: ${esc(r.shared.join(", "))}</span>` : ""}</td>
            <td class="num">${number(r.eks)}</td>
            <td>${verdictChip("PASS").replace("PASS", `${number(r.pass)} pass`)} ${r.fail ? verdictChip("FAIL").replace("FAIL", `${number(r.fail)} fail`) : ""} ${r.unknown ? verdictChip("UNKNOWN").replace("UNKNOWN", `${number(r.unknown)} unknown`) : ""}</td>
            <td class="num">${number(r.open)}</td></tr>`).join("")}</tbody></table></div>`
          : `<p class="muted" style="margin:0">None yet.</p>`}
      </section>`;
    const form = $("#project-form");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const button = $("#run-project"), error = $("#project-error");
      error.hidden = true;
      busy(button, "Mapping…");
      try {
        const result = await send("/projects", "POST", {keywords: words(form.keywords.value), name: form.name.value.trim(),
          shared: [...form.querySelectorAll("[name=shared]:checked")].map(box => box.value)});
        location.hash = `#/projects/${encodeURIComponent(result.name)}`;
      } catch (e) {
        error.textContent = e.message;
        error.hidden = false;
        idleButton(button);
      }
    });
  }

  const hopList = hops => `<ol class="hops">${hops.map(h => `<li>${verdictChip(h.verdict)}<div><strong>${esc(h.hop)}</strong><span class="muted mono">${esc(h.evidence)}</span></div></li>`).join("")}</ol>`;

  function pathCard(p) {
    const title = p.entry ? `${p.path} · ${p.entry}` : `${p.path} · ${p.from}`;
    return `<details class="change" data-text="${esc(`${p.path} ${p.entry || ""} ${p.from} ${p.exit || ""}`.toLowerCase())}"${p.verdict === "FAIL" ? " open" : ""}>
      <summary>${verdictChip(p.verdict)}<strong>${esc(title)}</strong><span class="muted">port ${esc(p.port)}${p.target_group ? ` · target group ${esc(p.target_group)}` : ""}${p.exit ? ` · out through ${esc(p.exit)}` : ""}${p.to ? ` · to ${esc(p.to)}` : ""}</span></summary>
      ${(p.reaches || []).length ? `<p style="margin:0 0 8px">Reaches: ${esc(p.reaches.join(", "))}</p>` : ""}
      ${hopList(p.hops || [])}
      ${(p.targets || []).map(t => `<div class="target"><p style="margin:8px 0">${verdictChip(t.verdict)} <strong>to ${esc(t.target)}</strong> <span class="muted">${esc(t.owner || "")}</span></p>${hopList(t.hops)}</div>`).join("")}
    </details>`;
  }

  async function projectReport(name, tab) {
    const data = await get(`/projects/reports/${encodeURIComponent(name)}`);
    const r = data.report, apps = r.accounts.application, shared = r.accounts.shared;
    const fails = r.paths.filter(p => p.verdict === "FAIL").length;
    const tabs = [["overview", "Overview"], ["diagram", "Diagram"], ["paths", `Paths (${r.paths.length})`],
      ["dns", `DNS (${r.dns.names.length})`], ["entry-exit", `Entry and exit (${r.entry_points.length + r.exit_points.length})`],
      ["open", `What's open (${r.open.length})`], ["shared", `Shared resources (${r.shared_resources.length})`]];
    const current = tabs.some(x => x[0] === tab) ? tab : "overview";
    const sev = {high: "bad", medium: "warn", low: "plain"};
    let body = "";
    if (current === "overview") {
      body = `
        <div class="grid">
          <section class="card"><h2>Application accounts</h2>${apps.map(a => `<a class="link-row" href="#/accounts/${encodeURIComponent(a.profile || a.account)}"><strong>${esc(a.profile || a.account)}</strong><span class="muted num">${esc(a.account)} · synced ${esc(when(a.synced))}</span></a>`).join("")}
            <h2 style="margin-top:6px">Shared-services accounts</h2>${shared.map(a => `<a class="link-row" href="#/projects/${encodeURIComponent(name)}/shared"><strong>${esc(a.profile || a.account)}</strong><span class="muted">${number(a.resources_for_project)} resources for this project</span></a>`).join("") || `<p class="muted" style="margin:0">None: Transit Gateway, egress and Resolver paths stop at the project accounts.</p>`}</section>
          <section class="card"><h2>EKS clusters</h2>${r.eks.map(c => `<div class="link-row" style="flex-direction:column;align-items:flex-start">
              <span><span class="chip">${esc(c.env || "?")}</span> <strong>${esc(c.name)}</strong> <span class="muted">${esc(c.account)} · ${esc(c.region)} · Kubernetes ${esc(c.version || "?")}</span></span>
              <span>API ${c.endpoint_public ? `<span class="chip ${(c.public_access_cidrs || ["0.0.0.0/0"]).includes("0.0.0.0/0") ? "bad" : "warn"}">public ${esc((c.public_access_cidrs || ["0.0.0.0/0"]).join(", "))}</span>` : `<span class="chip ok">private only</span>`}
                · ${plural(c.nodegroups.length, "node group")} · ${plural(c.nodes.length, "node")} · ${plural(c.subnets.length, "subnet")}</span>
              ${c.nodegroups.map(g => `<span class="muted mono">${esc(g.name)}: ${esc((g.instance_types || []).join(", "))} ${g.scaling ? `${g.scaling.minSize}–${g.scaling.maxSize} (${g.scaling.desiredSize} now)` : ""}</span>`).join("")}
            </div>`).join("") || `<p class="muted" style="margin:0">No EKS cluster in the application accounts.</p>`}</section>
        </div>
        ${r.blind_spots.length ? `<section class="card"><h2>Blind spots</h2>${r.blind_spots.map(b => `<div class="issue"><span class="chip warn">blind spot</span><div><strong>${esc(b)}</strong></div></div>`).join("")}</section>` : ""}
        <section class="card"><div class="card-head"><h2>Paths that fail</h2><a href="#/projects/${encodeURIComponent(name)}/paths">All ${number(r.paths.length)} paths</a></div>
          ${r.paths.filter(p => p.verdict === "FAIL").map(pathCard).join("") || `<p class="muted" style="margin:0">No path fails.</p>`}</section>`;
    } else if (current === "diagram") {
      body = `<section class="card">
        <div class="card-head"><p class="muted" style="margin:0">Accounts hold VPCs, VPCs hold subnets. Lines are paths (green pass, red fail, amber unknown), routes and DNS (dotted). Click a box to see its links.</p>
          <div class="actions"><label class="check"><input type="checkbox" id="show-dns" checked> DNS</label><label class="check"><input type="checkbox" id="show-subnets" checked> Subnets</label>
            <button class="button" type="button" id="download-tad">TAD JSON</button><button class="button" type="button" id="download-mmd"${data.mermaid ? "" : " disabled"}>Mermaid</button></div></div>
        <div class="tad-wrap"><div class="tad" id="tad"></div></div>
        <div id="tad-detail" class="tad-detail" hidden></div>
      </section>`;
    } else if (current === "paths") {
      body = `<section class="card"><label class="filter"><span class="sr">Filter</span><input id="report-filter" type="search" placeholder="Filter paths"></label>
        ${r.paths.map(pathCard).join("") || `<p class="muted" style="margin:0">No paths: no load balancer or EKS cluster in the project.</p>`}</section>
        ${r.vpc_endpoints.length ? `<section class="card"><h2>VPC endpoints the clusters use</h2><div class="table-box"><table><thead><tr><th></th><th>Service</th><th>Endpoint</th><th>Cluster</th><th>Evidence</th></tr></thead>
          <tbody>${r.vpc_endpoints.map(e => `<tr><td>${verdictChip(e.verdict)}</td><td class="mono">${esc(e.service)} <span class="muted">${esc(e.type)}</span></td><td class="mono">${esc(e.endpoint)}</td><td>${esc(e.cluster)}</td><td class="muted mono">${esc(e.evidence)}</td></tr>`).join("")}</tbody></table></div></section>` : ""}`;
    } else if (current === "dns") {
      body = `${r.dns.vpcs.map(v => `<section class="card">
          <div class="card-head"><h2>${esc(v.name)} <span class="muted mono" style="font-weight:400">${esc(v.vpc)} · ${esc(v.account)}</span></h2>
            <span>${v.dns_support === false ? `<span class="chip bad">DNS off</span>` : `<span class="chip ok">DNS on</span>`} <span class="muted">servers ${esc(v.dhcp_dns_servers.join(", "))}</span></span></div>
          <p class="muted" style="margin:0;font-size:13px">A name is answered by the first of these that matches it, in this order:</p>
          ${v.resolution_order.map((o, i) => `<details class="change"${o.verdict === "FAIL" ? " open" : ""}><summary><span class="num muted">${i + 1}</span>${verdictChip(o.verdict)}<strong class="mono">${esc(o.domain)}</strong><span class="muted">${esc(o.answered_by)}</span></summary>
            ${(o.checks || []).length ? hopList(o.checks) : `<p class="muted" style="margin:0">Nothing to check.</p>`}</details>`).join("")}
        </section>`).join("")}
        ${r.dns.inbound_endpoints.length ? `<section class="card"><h2>Inbound endpoints</h2><p class="muted" style="margin:0;font-size:13px">Where other networks send queries for these names.</p>${r.dns.inbound_endpoints.map(e => `<div class="link-row"><strong>${esc(e.name || e.endpoint)}</strong><span class="mono">${esc(e.ips.join(", "))}</span><span class="muted">allows from ${esc(e.allowed_from.join(", "))} · ${esc(e.account)}</span></div>`).join("")}</section>` : ""}
        <section class="card"><h2>The project's records</h2>${r.dns.names.length ? `<div class="table-box"><table><thead><tr><th>Name</th><th>Type</th><th>Lands on</th><th>nslookup</th><th>Note</th></tr></thead>
          <tbody>${r.dns.names.map(n => `<tr><td class="mono">${esc(n.name)}<br><span class="muted">${n.private ? "private" : "public"} zone ${esc(n.zone)}</span></td><td>${esc(n.type)}</td><td>${esc(n.target || "—")}</td>
            <td>${n.nslookup ? `<span class="chip ${n.nslookup === "ok" ? "ok" : "warn"}">${esc(n.nslookup)}</span>` : "—"}${(n.answers || []).map(a => `<br><span class="mono">${esc(a.ip)}</span> <span class="muted">${esc(a.owner || "unknown owner")}</span>`).join("")}</td>
            <td>${n.note ? `<span class="chip warn">${esc(n.note)}</span>` : ""}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted" style="margin:0">No records in the project's zones.</p>`}</section>`;
    } else if (current === "entry-exit") {
      const table = (rows, cols) => rows.length ? `<div class="table-box"><table><thead><tr><th></th>${cols.map(c => `<th>${c[0]}</th>`).join("")}</tr></thead>
        <tbody>${rows.map(x => `<tr><td>${verdictChip(x.verdict)}</td>${cols.map(c => `<td>${esc(c[1](x))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : `<p class="muted" style="margin:0">None.</p>`;
      body = `<section class="card"><h2>Entry points: how traffic gets in</h2>${table(r.entry_points, [["Kind", x => x.kind], ["Name", x => x.name + (x.port ? ` :${x.port}` : "")], ["Reaches", x => (x.reaches || []).join(", ")], ["Account", x => `${x.account} · ${x.region}`]])}</section>
        <section class="card"><h2>Exit points: how traffic gets out</h2>${table(r.exit_points, [["Kind", x => x.kind], ["Through", x => x.through], ["From", x => x.from], ["Account", x => `${x.account} · ${x.region}`]])}</section>`;
    } else if (current === "open") {
      body = `<section class="card">${r.open.length ? `<div class="table-box"><table><thead><tr><th>Severity</th><th>What</th><th>Where</th><th>Detail</th><th>Account</th></tr></thead>
        <tbody>${r.open.map(o => `<tr><td><span class="chip ${sev[o.severity] || "warn"}">${esc(o.severity)}</span></td><td>${esc(o.kind)}</td><td class="mono"><a href="${findLink(o.where.split(" ")[0], o.account)}">${esc(o.where)}</a></td><td class="mono">${esc(o.detail)}</td><td class="muted">${esc(o.account)}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">Nothing open to the internet found.</p>`}</section>`;
    } else {
      body = `<section class="card"><p class="muted" style="margin:0;font-size:13px">What the shared-services accounts run for this project, and why each one was picked.</p>
        ${r.shared_resources.length > 8 ? `<label class="filter"><span class="sr">Filter</span><input id="report-filter" type="search" placeholder="Filter by type, id or reason"></label>` : ""}
        ${r.shared_resources.length ? `<div class="table-box"><table><thead><tr><th>Type</th><th>Resource</th><th>Why</th><th>Account</th></tr></thead>
        <tbody>${r.shared_resources.map(x => `<tr data-text="${esc(`${x.type} ${x.id} ${x.name || ""} ${x.why}`.toLowerCase())}"><td class="mono">${esc(x.type)}</td>
          <td>${x.pk ? `<a href="#/resource/${x.pk}"><strong>${esc(x.name || x.id)}</strong></a>` : `<strong>${esc(x.name || x.id)}</strong>`}${x.name && x.name !== x.id ? `<br><span class="mono muted">${esc(x.id)}</span>` : ""}</td>
          <td>${esc(x.why)}</td><td class="muted">${esc(x.account)} · ${esc(x.region)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted" style="margin:0">None.</p>`}</section>`;
    }
    view.innerHTML = `
      <a href="#/projects" style="font-size:13px;font-weight:600">← Projects</a>
      <header class="head">
        <div><h1>${esc(r.project)}</h1><p>Keywords ${esc(r.keywords.join(", "))} · mapped ${esc(when(r.generated))} · ${plural(apps.length, "application account")}, ${plural(shared.length, "shared account")}</p></div>
        <div class="actions"><button class="button" type="button" id="download-report">Download report</button></div>
      </header>
      <section class="tiles" aria-label="Totals">
        <div class="tile"><span>Paths checked</span><strong class="num">${number(r.paths.length)}</strong><small>${number(r.paths.filter(p => p.verdict === "PASS").length)} pass · ${number(fails)} fail · ${number(r.paths.filter(p => p.verdict === "UNKNOWN").length)} unknown</small></div>
        <div class="tile"><span>EKS clusters</span><strong class="num">${number(r.eks.length)}</strong><small>${number(r.eks.filter(c => c.endpoint_public).length)} with a public API</small></div>
        <div class="tile"><span>Entry / exit points</span><strong class="num">${number(r.entry_points.length)} / ${number(r.exit_points.length)}</strong><small>how traffic gets in and out</small></div>
        <div class="tile"><span>What's open</span><strong class="num">${number(r.open.length)}</strong><small>${number(r.open.filter(o => o.severity === "high").length)} high</small></div>
      </section>
      ${tabBar(`#/projects/${encodeURIComponent(name)}`, tabs, current)}
      ${body}`;
    $("#download-report").addEventListener("click", () => download(name, JSON.stringify(r, null, 2)));
    const filter = $("#report-filter");
    if (filter) filter.addEventListener("input", () => {
      const text = filter.value.trim().toLowerCase();
      view.querySelectorAll("[data-text]").forEach(row => { row.hidden = Boolean(text) && !row.dataset.text.includes(text); });
    });
    if (current === "diagram") {
      $("#download-tad").addEventListener("click", () => download(name.replace(/\.json$/, ".tad.json"), JSON.stringify(data.tad, null, 2)));
      $("#download-mmd").addEventListener("click", () => download(name.replace(/\.json$/, ".mmd"), data.mermaid, "text/plain"));
      diagram(data.tad, $("#tad"), $("#tad-detail"));
    }
  }

  // The TAD model as nested boxes (account > VPC > subnet) with its edges drawn over them.
  const TAD_ICON = {internet: "◎", account: "▣", vpc: "⬚", subnet: "▢", internet_gateway: "IGW", nat_gateway: "NAT", transit_gateway: "TGW",
    load_balancer: "LB", eks_cluster: "EKS", network: "NET", exit: "OUT", resolver_rule: "DNS", hosted_zone: "ZONE", dns_name: "REC"};
  const DNS_KINDS = new Set(["resolver_rule", "hosted_zone", "dns_name"]);

  function diagram(model, box, detail) {
    const byId = new Map(model.nodes.map(n => [n.id, n]));
    const children = new Map();
    for (const n of model.nodes) {
      const parent = n.parent && byId.has(n.parent) ? n.parent : null;
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(n);
    }
    const idOf = new Map(model.nodes.map((n, i) => [n.id, `tad-${i}`]));
    const containers = new Set(["account", "vpc", "subnet"]);
    const render = n => {
      const kids = children.get(n.id) || [];
      const extra = n.kind === "account" ? `<span class="chip ${n.role === "shared" ? "plain" : ""}">${esc(n.role || "")}</span>`
        : n.kind === "subnet" ? `<span class="chip ${n.public ? "warn" : "plain"}">${n.public ? "public" : "private"}</span>`
        : n.kind === "eks_cluster" ? `<span class="chip ${n.endpoint === "public" ? "warn" : "ok"}">API ${esc(n.endpoint)}</span>` : "";
      if (containers.has(n.kind)) {
        const inner = kids.filter(k => k.kind === "subnet"), others = kids.filter(k => k.kind !== "subnet");
        return `<div class="tad-box tad-${n.kind}" id="${idOf.get(n.id)}" data-node="${esc(n.id)}" data-kind="${n.kind}">
          <div class="tad-title"><span class="tad-icon">${TAD_ICON[n.kind]}</span><span>${esc(n.label)}</span>${extra}</div>
          ${others.length ? `<div class="tad-items">${others.map(render).join("")}</div>` : ""}
          ${inner.length ? `<div class="tad-subnets">${inner.map(render).join("")}</div>` : ""}
        </div>`;
      }
      return `<button type="button" class="tad-node tad-${n.kind}" id="${idOf.get(n.id)}" data-node="${esc(n.id)}" data-kind="${n.kind}">
        <span class="tad-icon">${TAD_ICON[n.kind] || "•"}</span><span>${esc(n.label)}</span>${extra}</button>`;
    };
    const top = children.get(null) || [];
    const outside = top.filter(n => !containers.has(n.kind) && !DNS_KINDS.has(n.kind));
    const accounts = top.filter(n => containers.has(n.kind));
    const dns = top.filter(n => DNS_KINDS.has(n.kind));
    box.innerHTML = `<svg class="tad-lines" aria-hidden="true"><defs>${["pass", "fail", "unknown", "plain"].map(k =>
        `<marker id="arrow-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" class="tad-arrow-${k}"/></marker>`).join("")}</defs></svg>
      <div class="tad-col tad-outside">${outside.map(render).join("")}</div>
      <div class="tad-col tad-accounts">${accounts.map(render).join("")}</div>
      <div class="tad-col tad-dns">${dns.map(render).join("")}</div>`;
    const svg = box.querySelector("svg");
    let selected = null;
    const draw = () => {
      const area = box.getBoundingClientRect();
      svg.setAttribute("width", box.scrollWidth);
      svg.setAttribute("height", box.scrollHeight);
      const showDns = $("#show-dns").checked;
      box.querySelectorAll(".tad-dns").forEach(el => { el.hidden = !showDns; });
      box.querySelectorAll(".tad-subnets").forEach(el => { el.classList.toggle("folded", !$("#show-subnets").checked); });
      const visible = el => el && el.offsetParent !== null && !el.closest(".folded, [hidden]");
      // A node inside a folded subnet list is drawn at its VPC.
      const anchor = id => {
        let el = document.getElementById(idOf.get(id));
        while (el && !visible(el)) el = el.parentElement && el.parentElement.closest("[data-node]");
        return el;
      };
      const rect = el => {
        const r = el.getBoundingClientRect();
        return {l: r.left - area.left, r: r.right - area.left, t: r.top - area.top, b: r.bottom - area.top,
          x: r.left - area.left + r.width / 2, y: r.top - area.top + r.height / 2};
      };
      // From the sides of the two boxes that face each other; nested boxes go out to the right and back.
      const route = (a, b) => {
        const pull = (d, min) => Math.max(min, Math.abs(d) / 2);
        if (a.r <= b.l) { const k = pull(b.l - a.r, 30); return [a.r, a.y, b.l, b.y, a.r + k, a.y, b.l - k, b.y]; }
        if (b.r <= a.l) { const k = pull(a.l - b.r, 30); return [a.l, a.y, b.r, b.y, a.l - k, a.y, b.r + k, b.y]; }
        if (a.b <= b.t) { const k = pull(b.t - a.b, 24); return [a.x, a.b, b.x, b.t, a.x, a.b + k, b.x, b.t - k]; }
        if (b.b <= a.t) { const k = pull(a.t - b.b, 24); return [a.x, a.t, b.x, b.b, a.x, a.t - k, b.x, b.b + k]; }
        const out = Math.max(a.r, b.r) + 36;
        return [a.r, a.y, b.r, b.y, out, a.y, out, b.y];
      };
      let lines = "";
      for (const e of model.edges) {
        if (!showDns && (e.kind === "dns" || e.kind === "alias")) continue;
        const a = anchor(e.from), b = anchor(e.to);
        if (!a || !b || a === b) continue;
        const ra = rect(a), rb = rect(b);
        const [p1x, p1y, p2x, p2y, c1x, c1y, c2x, c2y] = route(ra, rb);
        const c = `C${c1x} ${c1y} ${c2x} ${c2y}`;
        const kind = e.verdict ? e.verdict.toLowerCase() : "plain";
        const lit = selected && (e.from === selected || e.to === selected);
        const dim = selected && !lit;
        lines += `<path d="M${p1x} ${p1y} ${c} ${p2x} ${p2y}" class="tad-line tad-${kind}${e.kind === "dns" || e.kind === "alias" ? " tad-dotted" : ""}${lit ? " lit" : ""}${dim ? " dim" : ""}" marker-end="url(#arrow-${kind})"><title>${esc(`${e.kind}${e.label ? ` ${e.label}` : ""}${e.verdict ? ` ${e.verdict}` : ""}`)}</title></path>`;
        if (e.label && lit) {
          lines += `<text x="${(p1x + p2x) / 2}" y="${(p1y + p2y) / 2 - 4}" class="tad-label">${esc(e.label)}</text>`;
        }
      }
      svg.querySelectorAll("path.tad-line, text").forEach(el => el.remove());
      svg.insertAdjacentHTML("beforeend", lines);
    };
    box.addEventListener("click", event => {
      const el = event.target.closest("[data-node]");
      if (!el) return;
      event.stopPropagation();
      const id = el.dataset.node, n = byId.get(id);
      selected = selected === id ? null : id;
      box.querySelectorAll(".selected").forEach(x => x.classList.remove("selected"));
      if (selected) el.classList.add("selected");
      const links = model.edges.filter(e => e.from === id || e.to === id);
      detail.hidden = !selected;
      detail.innerHTML = selected ? `<div class="card-head"><h2>${esc(n.label)}</h2><span class="chip plain">${esc(n.kind.replace(/_/g, " "))}</span></div>
        <p class="mono muted" style="margin:0">${esc(n.id)}</p>
        ${links.map(e => `<div class="link-row">${verdictChip(e.verdict)}<span class="chip plain">${esc(e.kind)}</span><span>${e.from === id ? "to" : "from"} <strong>${esc((byId.get(e.from === id ? e.to : e.from) || {}).label || (e.from === id ? e.to : e.from))}</strong></span><span class="muted">${esc(e.label || "")}</span></div>`).join("") || `<p class="muted" style="margin:0">No lines to or from it.</p>`}
        ${/^(vpc|subnet|sg|igw|nat|tgw|vpce)-/.test(n.id) || n.id.startsWith("arn:") ? `<a href="${findLink(n.id)}">Find it in the inventory</a>` : ""}` : "";
      draw();
    });
    ["show-dns", "show-subnets"].forEach(id => $(`#${id}`).addEventListener("change", draw));
    const observer = new ResizeObserver(draw);
    observer.observe(box);
    draw();
  }

  // ------------------------------------------------------------------ settings

  const SETTING_GROUPS = [
    ["Accounts and regions", [
      ["regions", "Regions for new accounts", "list", "Comma separated, or all. Each saved account keeps its own regions."],
      ["global_region", "Region for global services", "text", "IAM, Route 53, CloudFront are read through this region."]]],
    ["Speed", [
      ["max_parallel_calls", "AWS commands at once", "auto", "auto: 2 per CPU core, more when the PC is free and fewer when it is busy."],
      ["account_workers", "Accounts at once", "auto", "auto: at least 4, more while the AWS workers have room."],
      ["region_workers", "Regions at once per account", "number"],
      ["type_workers", "Types at once per region", "number"],
      ["detail_workers", "Detail calls at once per type", "number"]]],
    ["Timeouts", [
      ["connect_timeout", "Connect timeout (seconds)", "number"],
      ["read_timeout", "Read timeout (seconds)", "number"],
      ["call_timeout", "Longest one command may take (seconds)", "number"],
      ["timeout_retries", "Tries again after a timeout", "number", "Then it is saved as a timeout."]]],
    ["Daily runs", [
      ["smart_skip", "Skip what was empty or denied before", "bool", "Daily runs skip types that were empty or had no permission; the weekly sweep lists everything."],
      ["full_sweep_days", "Full sweep every (days)", "number"],
      ["detail_refresh_hours", "Repeat detail calls for unchanged resources after (hours)", "number"]]],
    ["DNS lookups", [
      ["dns_lookup", "nslookup Route 53 records", "bool", "Every IP an answer returns is saved and searchable."],
      ["dns_match", "Only names matching", "text", "A regex, e.g. \\.sep\\.?$ for .sep only. Empty: every name."],
      ["dns_workers", "Lookups at once", "number"],
      ["dns_timeout", "Lookup timeout (seconds)", "number"]]],
    ["Types AWS lists that aws_commands.json lacks", [
      ["add_commands", "At the end of a sync", "choice:ask=Ask (in a terminal; the app adds them)|yes=Add and download them|no=Only report them"]]],
    ["Output", [
      ["write_db", "Write the database at the end of a sync", "bool", "Search, compare and projects read it."],
      ["keep_history", "Keep old versions of changed resources", "bool"],
      ["logs", "Log lines and run.log", "bool", "Off: only the progress bars and a summary."],
      ["status_seconds", "Progress lines every (seconds) when not in a terminal", "number"],
      ["eta_window", "ETA from the last this many commands", "number"]]],
    ["AWS CLI", [
      ["aws_cli", "AWS CLI command", "text", "aws, or a full path."],
      ["verify_ssl", "Verify SSL", "bool", "Off adds --no-verify-ssl to every command, as your network needs."]]],
  ];

  async function settingsPage() {
    const [data, login] = await Promise.all([get("/settings"), get("/login").catch(() => ({settings: {}}))]);
    const st = data.settings, db = data.database;
    const field = ([key, label, kind, help]) => {
      const value = st[key];
      let input;
      if (kind === "bool") input = `<input type="checkbox" name="${key}"${value ? " checked" : ""}>`;
      else if (kind.startsWith("choice:")) input = `<select name="${key}">${kind.slice(7).split("|").map(o => { const [v, t] = o.split("="); return `<option value="${v}"${v === value ? " selected" : ""}>${esc(t)}</option>`; }).join("")}</select>`;
      else if (kind === "list") input = `<input name="${key}" value="${esc(Array.isArray(value) ? value.join(", ") : value)}">`;
      else if (kind === "auto") input = `<input name="${key}" value="${esc(value)}" placeholder="auto or a number">`;
      else input = `<input name="${key}" value="${esc(value)}"${kind === "number" ? ` inputmode="numeric"` : ""}>`;
      return `<label class="${kind === "bool" ? "setting check" : "setting"}" data-kind="${kind}">${kind === "bool" ? input : ""}<span><strong>${esc(label)}</strong>${help ? `<small class="muted">${esc(help)}</small>` : ""}</span>${kind === "bool" ? "" : input}</label>`;
    };
    view.innerHTML = `
      <header class="head"><div><h1>Settings</h1>
        <p>The inventory script's settings, saved in aws_accounts.json through <code class="mono">aws_inventory.py config</code>; a terminal run uses them too.</p></div></header>
      <div class="grid">
        <section class="card"><h2>Database</h2>
          ${db.exists ? `<p style="margin:0"><strong>${bytes(db.bytes)}</strong> · ${plural(db.accounts, "account")} · ${number(db.resources)} resources · search ${esc(db.search || "?")}</p>` : `<p class="muted" style="margin:0">Not written yet.</p>`}
          <p class="mono muted" style="margin:0;overflow-wrap:anywhere">${esc(db.path)}</p>
          <p class="muted" style="margin:0;font-size:13px">A sync writes it at its end. A stopped sync, or one with the database off, leaves it behind; this catches it up.</p>
          <p id="db-message" class="notice" hidden></p>
          <div class="actions"><button class="button" type="button" id="update-db">Bring it up to date</button></div>
        </section>
        <section class="card"><h2>Files</h2>
          <p style="margin:0">Inventory folder: <strong>${bytes(data.folder_bytes)}</strong></p>
          <p class="mono muted" style="margin:0;overflow-wrap:anywhere">${esc(data.folder)}</p>
          ${Object.entries(data.files).map(([name, path]) => `<div class="link-row"><strong class="mono">${esc(name)}</strong><span class="muted mono" style="overflow-wrap:anywhere">${esc(path)}</span></div>`).join("")}
        </section>
      </div>
      <section class="card"><h2>Log in to all</h2>
        <p class="muted" style="margin:0">Built in: OWL logs in to every account it maintains, the way your aws_login.py does. For each one it finds the profile in your AWS config file, clears old credentials from the environment and checks the session with <code class="mono">aws sts get-caller-identity --profile …</code>. Only if that fails does it run <code class="mono">aws sso login --profile …</code> and check again (all with <code class="mono">--no-verify-ssl</code>). It runs in the background with no extra window; your browser opens for each SSO sign-in that is needed.</p>
        <p id="login-last" class="muted" role="status" style="margin:0">${login.state ? `Last run ${esc(when(login.finished || login.started))}: ${esc(login.state)}${login.message ? ` · ${esc(login.message)}` : ""}` : "Not run yet."}</p>
      </section>
      <form class="settings" id="settings-form">
        ${SETTING_GROUPS.map(([title, fields]) => `<section class="card"><h2>${esc(title)}</h2>${fields.map(field).join("")}</section>`).join("")}
        <div class="save-bar"><span id="settings-message" class="muted" role="status"></span><button class="button primary" type="submit" id="save-settings" disabled>Save changes</button></div>
      </form>
      <div class="grid">
        <section class="card"><h2>Resource types</h2>
          <p style="margin:0"><strong>${number(data.commands.types)}</strong> types in aws_commands.json, across ${plural(Object.keys(data.commands.services).length, "service")}. Types AWS lists that it lacks are added at the end of a sync.</p>
          <div class="chips">${Object.entries(data.commands.services).map(([sv, n]) => `<span class="chip plain">${esc(sv)} ${number(n)}</span>`).join("")}</div>
        </section>
        <section class="card"><h2>Compare and projects</h2>
          <p style="margin:0">Environment words compare looks for: <span class="muted">${esc(data.compare.env_words.join(", "))}</span></p>
          <p style="margin:0">Shared-services accounts: <span class="muted">${esc(data.project.shared_accounts.join(", ") || "none listed")}; also any account named ${esc(data.project.shared_words.join(", "))}</span></p>
          <p class="muted" style="margin:0;font-size:13px">Change these in aws_compare.json and aws_project.json.</p>
        </section>
      </div>`;
    const form = $("#settings-form"), save = $("#save-settings"), message = $("#settings-message");
    const read = el => {
      const kind = el.closest("[data-kind]").dataset.kind;
      if (kind === "bool") return el.checked;
      if (kind === "list") return el.value.trim().toLowerCase() === "all" ? "all" : words(el.value);
      if (kind === "number") return Number(el.value);
      if (kind === "auto") return el.value.trim() === "auto" ? "auto" : Number(el.value);
      return el.value;
    };
    const changed = () => {
      const out = {};
      form.querySelectorAll("[name]").forEach(el => {
        const value = read(el);
        if (JSON.stringify(value) !== JSON.stringify(st[el.name])) out[el.name] = value;
      });
      return out;
    };
    const check = () => {
      const c = changed(), bad = Object.entries(c).filter(([, v]) => typeof v === "number" && (!Number.isFinite(v) || v < 0));
      save.disabled = !Object.keys(c).length || bad.length > 0;
      message.textContent = bad.length ? `Not a number: ${bad.map(([k]) => k).join(", ")}` : Object.keys(c).length ? `${plural(Object.keys(c).length, "change")} not saved` : "";
      message.className = bad.length ? "error-text" : "muted";
    };
    form.addEventListener("input", check);
    form.addEventListener("change", check);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const c = changed();
      busy(save, "Saving…");
      try {
        await send("/settings", "PUT", {values: c});
        await settingsPage();
        $("#settings-message").textContent = `Saved ${plural(Object.keys(c).length, "change")}.`;
      } catch (e) {
        message.textContent = e.message;
        message.className = "error-text";
        idleButton(save);
      }
    });
    $("#update-db").addEventListener("click", async event => {
      const button = event.target, box = $("#db-message");
      busy(button, "Updating…");
      try {
        const result = await send("/database/update", "POST");
        box.className = "notice";
        box.textContent = result.message;
      } catch (e) {
        box.className = "error";
        box.textContent = e.message;
      }
      box.hidden = false;
      idleButton(button);
    });
  }

  // ------------------------------------------------------------------ routing

  // Shared services: the AWS accounts marked as shared, a family of them (mc-spm-edge-site-nonp and -prod) being one service.
  // BMC Helix projects pick these as their shared services.
  async function sharedPage() {
    const data = await get("/home");
    const rows = data.accounts;
    const families = new Map();
    rows.filter(a => a.is_shared).forEach(a => families.set(a.family, [...(families.get(a.family) || []), a]));
    const others = rows.filter(a => !a.is_shared).sort((a, b) => a.profile.localeCompare(b.profile));
    const envRank2 = a => { const i = ENV_ORDER.indexOf(a.env); return i < 0 ? 99 : i; };
    const ids = accountIds(rows);
    const envName = a => /[-_.]work$/i.test(a.profile) ? "Work (dev)" : (ENV_LABEL[a.env] || a.env || "—");  // -work is the dev environment
    view.innerHTML = `<header class="head"><div><h1>Shared services</h1>
        <p>AWS accounts that other accounts use: Secure Access (SAS), SPM Edge, Transit Gateway, DNS. Mark an account as shared and it is listed here; accounts with the same name apart from <span class="mono">-nonp</span> / <span class="mono">-prod</span> form one service. BMC Helix projects pick these.</p></div>
        <span id="shared-msg" class="muted" role="status"></span>
        ${others.length ? `<button class="button primary" type="button" id="share-all">Mark all ${others.length} as shared</button>` : ""}</header>
      ${families.size ? [...families.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([family, list]) => {
        // One box per shared service with all its environments side by side: dev, work, nonp, stage, mtf, prod.
        list.sort((x, y) => envRank2(x) - envRank2(y) || x.profile.localeCompare(y.profile));
        const num = (accountIds(rows)[list[0].profile] || "").replace(/[a-z]$/, "");
        return `<section class="shared-family"><div class="family-head"><span class="acct-id big">${esc(num)}</span><h2>${esc(family)}</h2>
          <span class="muted">${plural(list.length, "environment")}</span>
          <span class="family-envs">${list.map(a => `<span class="env-pill env-${esc(a.env || "none")}">${esc(envName(a))}</span>`).join("")}</span></div>
          <div class="env-cards">${list.map(a => `<article class="env-card env-${esc(a.env || "none")}">
            <header><span class="acct-id">${esc(ids[a.profile] || "")}</span><span class="env-pill env-${esc(a.env || "none")}">${esc(envName(a))}</span>
              ${a.last_sync ? `<span class="sync-tick yes" title="Last synced ${esc(when(a.last_sync))}">✓ Synced</span>` : `<span class="sync-tick no">✗ Not synced</span>`}</header>
            <a class="acct" href="#/accounts/${encodeURIComponent(a.profile)}"><strong>${esc(a.name || a.alias || a.profile)}</strong></a>
            <span class="mono muted">${esc(a.profile)}</span>
            <span class="mono">${esc(a.account_id || "number not known yet")}</span>
            <small class="muted">${a.last_sync ? `Last sync ${esc(when(a.last_sync))}` : "Never synced"}${a.status ? ` · ${esc(a.status)}` : ""}</small>
            <button class="button small" type="button" data-unshare="${esc(a.profile)}">Not shared</button></article>`).join("")}</div></section>`; }).join("")
        : `<div class="empty"><strong>No shared accounts yet.</strong><span>Mark an account below.</span></div>`}
      <section class="card"><h2>Mark an account as shared</h2>
        ${others.length ? `<form id="share-form" class="form-row" style="align-items:flex-end"><label class="field" style="flex:1">Account<select name="profile">${others.map(a => `<option value="${esc(a.profile)}">${esc(a.name || a.alias || a.profile)}${a.account_id ? ` · ${esc(a.account_id)}` : ""}</option>`).join("")}</select></label>
          <button class="button primary" type="submit">Mark as shared</button></form>` : `<p class="muted" style="margin:0">No other accounts to mark. Add accounts in Accounts & sync first.</p>`}</section>`;
    const msg = $("#shared-msg");
    const flag = async (profile, shared) => {
      try { await send(`/accounts/${encodeURIComponent(profile)}/shared`, "PUT", {shared}); await sharedPage(); }
      catch (e) { msg.className = "error"; msg.textContent = e.message; }
    };
    view.querySelectorAll("[data-unshare]").forEach(b => b.addEventListener("click", () => flag(b.dataset.unshare, false)));
    const all = $("#share-all");
    if (all) all.addEventListener("click", async () => {
      try { await send("/accounts/shared-all", "POST", {}); await sharedPage(); }
      catch (e) { msg.className = "error"; msg.textContent = e.message; }
    });
    const form = $("#share-form");
    if (form) form.addEventListener("submit", event => { event.preventDefault(); flag(form.profile.value, true); });
  }

  async function route() {
    const [path, query] = (location.hash.replace(/^#/, "") || "/").split("?");
    const parts = path.split("/").filter(Boolean);
    const page = parts[0] || "home";
    const nav = page === "accounts" ? (parts[1] ? "home" : "accounts-list") : ({resource: "search", sync: "home"}[page] || page);
    document.querySelectorAll("[data-nav]").forEach(link => {
      if (link.dataset.nav === nav) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    document.title = "AWS Inventory";
    stopPolling();
    const params = new URLSearchParams(query || "");
    try {
      if (page === "home") await homePage();
      else if (page === "search") await searchPage(params);
      else if (page === "resource" && parts[1]) await resource(parts[1], parts[2]);
      else if (page === "accounts" && parts[1]) await accountPage(decodeURIComponent(parts[1]));
      else if (page === "accounts") await accounts(params);
      else if (page === "changes" && parts[1] === "run") await changesRun(params);
      else if (page === "changes") await changesPage(params);
      else if (page === "sync") await syncPage(params);
      else if (page === "compare" && parts[1]) await compareReport(decodeURIComponent(parts[1]), parts[2]);
      else if (page === "compare") await comparePage();
      else if (page === "subnets") await subnetsPage(params);
      else if (page === "projects" && parts[1]) await projectReport(decodeURIComponent(parts[1]), parts[2]);
      else if (page === "projects") await projectsPage();
      else if (page === "shared") await sharedPage();
      else if (page === "settings") await settingsPage();
      else await homePage();
    } catch (error) {
      failed(error);
    }
    view.focus({preventScroll: true});
    if (!params.get("ip")) window.scrollTo(0, 0);
  }

  // ------------------------------------------------------------------ right side bar: every account and its sign-in
  // Each Sign in button starts that account's own login process, so several run at the same time.
  const signins = document.getElementById("signins");
  let signinRows = [], signinTimer = null, signinChecked = 0;

  const pad = n => String(n).padStart(2, "0");
  function left(end) {
    const t = Math.max(0, Math.floor(end - Date.now() / 1000));
    return `${pad(Math.floor(t / 3600))}:${pad(Math.floor(t % 3600 / 60))}:${pad(t % 60)}`;
  }
  const hms = at => { const d = new Date(at * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
  // every timer on the page ticks each second, from the end time the server knows
  setInterval(() => {
    document.querySelectorAll(".left[data-end]").forEach(el => {
      const end = Number(el.dataset.end), t = end - Date.now() / 1000;
      el.textContent = left(end);
      el.classList.toggle("soon", t < 900);
      el.classList.toggle("over", t <= 0);
    });
    const top = document.getElementById("tb-left");
    if (top) { const ends = signinRows.filter(a => a.signed_in === true && a.expires_at).map(a => a.expires_at); if (ends.length) top.textContent = left(Math.min(...ends)); }
  }, 1000);

  function signinHtml() {
    const rows = signinRows, ids = accountIds(rows), ok = rows.filter(a => a.signed_in === true).length, running = rows.filter(a => a.task && a.task.state === "running").length;
    return `<div class="si-head"><h2>Accounts</h2><button class="button small" type="button" id="si-refresh">Check all</button></div>
      <p class="si-sum">${rows.length ? `${ok} of ${rows.length} signed in${running ? ` · ${running} signing in` : ""}` : "No accounts yet."}</p>
      ${rows.map(a => {
        const t = a.task || {}, busy = t.state === "running";
        const state = busy ? ["run", "Signing in…"] : a.signed_in === true ? ["ok", "Signed in"] : a.signed_in === false ? ["bad", "Not signed in"] : ["", "Checking…"];
        const err = !busy && (t.state === "failed" || t.state === "ended") && t.message ? `[${when(t.finished)}] ${t.message}` : (!busy && a.signed_in === false && a.error ? `[${when(a.checked * 1000)}] ${a.error}` : "");
        return `<div class="si-row"><div class="si-main"><span class="si-name" title="${esc(a.profile)}"><span class="acct-id">${esc(ids[a.profile] || "")}</span> ${esc(a.name)}</span>
          <span class="si-num mono">${esc(a.account_id || "number not known yet")}</span>
          <span class="si-state ${state[0]}"><i></i>${state[1]}</span>${a.signed_in === true && a.expires_at ? `<span class="si-time" title="Signed in ${esc(when(a.signed_at * 1000))}">Time left <b class="left" data-end="${a.expires_at}">${left(a.expires_at)}</b>${a.signed_at ? ` · in at ${esc(hms(a.signed_at))}` : ""}</span>` : ""}<span class="si-tick ${a.last_sync ? "yes" : "no"}" title="${a.last_sync ? `Last synced ${esc(when(a.last_sync))}` : "Never synced"}">${a.last_sync ? "✓ Synced" : "✗ Not synced"}${a.last_sync ? ` · ${esc(ago(a.last_sync))}` : ""}</span>${a.sync ? `<span class="si-sync ${a.sync.state}">${a.sync.state === "syncing" ? `Syncing now · ${number(a.sync.done)}/${number(a.sync.total)} commands` : a.sync.state === "done" ? "Synced in this run" : "Waiting to sync"}</span>` : ""}${err ? `<span class="si-err">${esc(err)}</span>` : ""}</div>
          <div class="si-buttons"><button class="button small${a.signed_in === true ? "" : " primary"}" type="button" data-signin="${esc(a.profile)}"${busy ? " disabled" : ""}>${busy ? "…" : "Log in"}</button>
            <button class="button small" type="button" data-signsync="${esc(a.profile)}"${a.sync && a.sync.state === "syncing" ? " disabled" : ""}>Sync</button></div></div>`;
      }).join("")}`;
  }

  async function signinLoad(check) {
    try {
      signinRows = (await get(`/login/accounts${check ? "?check=true" : ""}`)).accounts;
      if (check) signinChecked = Date.now();
    } catch (e) { return; }
    signins.innerHTML = signinHtml();
    const top = $("#topbar"), inN = signinRows.filter(a => a.signed_in === true).length, outN = signinRows.filter(a => a.signed_in === false).length;
    const goingN = signinRows.filter(a => a.task && a.task.state === "running").length;
    const timed = signinRows.filter(a => a.signed_in === true && a.expires_at).sort((x, y) => x.expires_at - y.expires_at);
    const soonest = timed.length ? timed[0].expires_at : 0, soonestName = timed.length ? timed[0].name : "";
    top.hidden = !signinRows.length;
    top.innerHTML = `<span class="tb tb-ok"><i></i>${inN} signed in${soonest ? ` <span class="tb-left" title="Time until the first session ends (${esc(soonestName)})">· first ends in <b id="tb-left">${left(soonest)}</b></span>` : ""}</span><span class="tb-sep">·</span><span class="tb tb-bad"><i></i>${outN} not signed in</span>${goingN ? `<span class="tb-sep">·</span><span class="tb tb-run"><i></i>${goingN} signing in</span>` : ""}`;
    $("#si-refresh").addEventListener("click", () => { signinChecked = 0; signinLoad(true); });
    signins.querySelectorAll("[data-signin]").forEach(b => b.addEventListener("click", async () => {
      b.disabled = true;
      try { await send(`/login/accounts/${encodeURIComponent(b.dataset.signin)}`, "POST", {}); } catch (e) { alert(e.message); }
      signinLoad(false);
    }));
    signins.querySelectorAll("[data-signsync]").forEach(b => b.addEventListener("click", async () => {
      const row = signinRows.find(a => a.profile === b.dataset.signsync);
      b.disabled = true;
      try {
        if (!row || row.signed_in !== true) throw new Error("Log in to this account first.");
        await send("/sync", "POST", {profiles: [b.dataset.signsync]});
        location.hash = "#/sync";
      } catch (e) { alert(e.message); }
      signinLoad(false);
    }));
    clearTimeout(signinTimer);
    const busy = signinRows.some(a => (a.task && a.task.state === "running") || (a.sync && a.sync.state === "syncing"));
    const unknown = signinRows.some(a => a.signed_in === null && !(a.task && a.task.state === "running"));
    // while something signs in: look every 3 s; when one ends it is checked at once; otherwise a check every minute
    signinTimer = setTimeout(() => signinLoad(!busy && (unknown || Date.now() - signinChecked > 60000)), busy ? 3000 : unknown ? 500 : 20000);
  }

  signinLoad(false).then(() => signinLoad(true));

  window.addEventListener("hashchange", () => { route(); railStatus(); });
  route();
  railStatus();
})();

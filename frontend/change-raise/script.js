"use strict";
// Change Raise: the form, templates and runs. The backend validates and runs Playwright; this
// page only collects the change and shows what the run is doing.
(() => {
  const API = "/api/change-raise";
  const DRAFT = "owl-change-raise-draft";
  const FINAL = new Set(["done", "failed", "stopped", "ended"]);
  const $ = selector => document.querySelector(selector);
  const form = $("#change");
  let meta = null;
  let shownRun = null;   // the run in the panel
  let pollTimer = null;

  // ------------------------------------------------------------------ helpers

  const escape = text => String(text ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

  async function api(path, options = {}) {
    const response = await fetch(API + path, {
      ...options,
      headers: options.body ? {"Content-Type": "application/json"} : {},
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data.detail;
      const error = new Error(typeof detail === "string" ? detail : detail?.message || `Request failed (${response.status}).`);
      error.fields = Array.isArray(detail?.errors) ? detail.errors : Array.isArray(detail) ? detail.map(e => ({field: (e.loc || []).slice(-1)[0], message: e.msg})) : [];
      throw error;
    }
    return data;
  }

  function toast(text) {
    const box = $("#toast");
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { box.hidden = true; }, 3000);
  }

  const when = iso => iso ? new Date(iso).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";

  // --------------------------------------------------------------------- form

  function fillOptions() {
    for (const select of form.querySelectorAll("select[data-options]")) {
      const values = meta.options[select.dataset.options];
      select.innerHTML = `<option value="">—</option>` + values.map(v => `<option>${escape(v)}</option>`).join("");
    }
  }

  function extraRow(item = {label: "", kind: "text", value: ""}) {
    const row = document.createElement("div");
    row.className = "extra-row";
    row.innerHTML = `
      <input data-extra="label" placeholder="Label in Smart IT" maxlength="200" aria-label="Field label">
      <select data-extra="kind" aria-label="Field kind">${meta.options.kinds.map(k => `<option>${k}</option>`).join("")}</select>
      <input data-extra="value" placeholder="Value" aria-label="Field value">
      <button type="button" class="quiet" title="Remove this field" aria-label="Remove field">✕</button>`;
    row.querySelector('[data-extra="label"]').value = item.label || "";
    row.querySelector('[data-extra="kind"]').value = item.kind || "text";
    row.querySelector('[data-extra="value"]').value = item.value ?? "";
    row.querySelector("button").onclick = () => { row.remove(); changed(); };
    $("#extra").appendChild(row);
  }

  function collect() {
    const value = name => form.elements[name].value.trim();
    const request = {};
    for (const name of ["template", "summary", "notes", "change_class", "impact", "urgency", "risk_level", "reason",
      "service", "coordinator_group", "coordinator", "manager_group", "manager",
      "implementation_plan", "test_plan", "backout_plan"]) request[name] = value(name);
    request.cis = value("cis").split("\n").map(s => s.trim()).filter(Boolean);
    request.scheduled_start = value("scheduled_start") || null;
    request.scheduled_end = value("scheduled_end") || null;
    request.extra = [...document.querySelectorAll(".extra-row")].map(row => ({
      label: row.querySelector('[data-extra="label"]').value.trim(),
      kind: row.querySelector('[data-extra="kind"]').value,
      value: row.querySelector('[data-extra="value"]').value,
    })).filter(item => item.label || item.value);
    return request;
  }

  function load(request) {
    form.reset();
    $("#extra").innerHTML = "";
    for (const [name, value] of Object.entries(request || {})) {
      if (name === "extra") (value || []).forEach(extraRow);
      else if (name === "cis") form.elements.cis.value = (value || []).join("\n");
      else if (form.elements[name]) form.elements[name].value = (value ?? "").toString().slice(0, name.startsWith("scheduled_") ? 16 : undefined);
    }
    changed();
  }

  function clearErrors() {
    form.querySelectorAll(".invalid").forEach(el => el.classList.remove("invalid"));
    form.querySelectorAll(".field-error").forEach(el => el.remove());
  }

  function showErrors(fields) {
    clearErrors();
    for (const {field, message} of fields || []) {
      const name = String(field || "").split(".")[0];
      const input = form.elements[name];
      const label = input?.closest?.("label");
      const target = label || (name === "extra" ? $("#extra") : null);
      if (!target) continue;
      target.classList.add("invalid");
      const note = document.createElement("span");
      note.className = "field-error";
      note.textContent = message;
      target.appendChild(note);
    }
    form.querySelector(".invalid")?.scrollIntoView({block: "center", behavior: "smooth"});
  }

  function markUnmapped() {
    form.querySelectorAll(".unmapped-tag").forEach(el => el.remove());
    if (!meta?.field_map?.ok) return;
    const mapped = new Set(meta.field_map.mapped);
    for (const el of form.querySelectorAll("[name]")) {
      if (mapped.has(el.name) || !el.closest("label")) continue;
      const tag = document.createElement("span");
      tag.className = "unmapped-tag";
      tag.textContent = "not in the field map: leave empty";
      el.closest("label").insertBefore(tag, el);
    }
  }

  function changed() {
    const summary = form.elements.summary.value.length;
    $("#summary-count").textContent = `${summary}/100`;
    const start = form.elements.scheduled_start.value, end = form.elements.scheduled_end.value;
    let text = "";
    if (start && end) {
      const minutes = Math.round((new Date(end) - new Date(start)) / 60000);
      text = minutes <= 0 ? "The end must be after the start." : `Window: ${Math.floor(minutes / 60)} h ${minutes % 60} min.`;
      if (new Date(start) < new Date()) text += " The start is in the past.";
    }
    $("#duration").textContent = text;
    try { localStorage.setItem(DRAFT, JSON.stringify(collect())); } catch { /* Storage may be unavailable. */ }
  }

  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  $("#add-extra").onclick = () => { extraRow(); changed(); };
  $("#clear").onclick = () => {
    if (!confirm("Clear the whole form?")) return;
    load({change_class: "Normal", impact: "4-Minor/Localized", urgency: "4-Low"});
    clearErrors();
  };

  $("#validate").onclick = async () => {
    try {
      const result = await api("/validate", {method: "POST", body: {request: collect()}});
      const fields = [...result.errors, ...result.unmapped.map(f => ({field: f, message: "Not in the field map: clear it, or map it in Settings."}))];
      showErrors(fields);
      $("#form-status").textContent = result.ok ? "Ready to run." : `${fields.length} thing${fields.length === 1 ? "" : "s"} to fix.`;
    } catch (error) { toast(error.message); }
  };

  // ---------------------------------------------------------------- templates

  let templates = [];

  async function loadTemplates() {
    templates = (await api("/templates")).templates;
    const list = $("#templates");
    if (!templates.length) {
      list.innerHTML = `<li class="muted">None yet. Fill the form and choose “Save as template…”.</li>`;
      return;
    }
    list.innerHTML = templates.map(t => `
      <li><span class="grow"><span class="name" title="${escape(t.name)}">${escape(t.name)}</span>
        <span class="sub">${escape(t.payload.summary || t.payload.template || "")} · used ${t.uses}×</span></span>
        <button type="button" data-load="${t.id}" title="Fill the form from this template">Use</button>
        <button type="button" data-update="${t.id}" title="Replace this template with the current form">Update</button>
        <button type="button" class="quiet danger" data-delete="${t.id}" title="Delete this template" aria-label="Delete">✕</button></li>`).join("");
  }

  // A template keeps the reusable parts, never the schedule: each change needs its own window.
  const templatePayload = () => {
    const request = collect();
    delete request.scheduled_start;
    delete request.scheduled_end;
    return Object.fromEntries(Object.entries(request).filter(([, v]) => v !== "" && !(Array.isArray(v) && !v.length)));
  };

  $("#templates").onclick = async event => {
    const button = event.target.closest("button");
    if (!button) return;
    try {
      if (button.dataset.load) {
        const t = templates.find(x => x.id === +button.dataset.load);
        const keep = {scheduled_start: form.elements.scheduled_start.value, scheduled_end: form.elements.scheduled_end.value};
        load({change_class: "", impact: "", urgency: "", ...t.payload, ...keep});
        clearErrors();
        api(`/templates/${t.id}/used`, {method: "POST"}).then(loadTemplates).catch(() => {});
        toast(`Loaded “${t.name}”. Set the schedule and check the summary.`);
      } else if (button.dataset.update) {
        const t = templates.find(x => x.id === +button.dataset.update);
        if (!confirm(`Replace “${t.name}” with the current form (without its schedule)?`)) return;
        await api(`/templates/${t.id}`, {method: "PUT", body: {name: t.name, payload: templatePayload()}});
        await loadTemplates();
        toast("Template updated.");
      } else if (button.dataset.delete) {
        const t = templates.find(x => x.id === +button.dataset.delete);
        if (!confirm(`Delete the template “${t.name}”?`)) return;
        await api(`/templates/${t.id}`, {method: "DELETE"});
        await loadTemplates();
      }
    } catch (error) { toast(error.message); }
  };

  $("#save-template").onclick = async () => {
    const name = prompt("Template name (the schedule is not saved in templates):", form.elements.template.value || "");
    if (!name?.trim()) return;
    try {
      await api("/templates", {method: "POST", body: {name: name.trim(), payload: templatePayload()}});
      await loadTemplates();
      toast("Template saved.");
    } catch (error) { toast(error.message); }
  };

  // --------------------------------------------------------------------- runs

  const mode = () => form.ownerDocument.querySelector('input[name="mode"]:checked').value;

  $("#run").onclick = async () => {
    if (mode() === "save" && !meta.field_map.verified &&
        !confirm("The field map has not been verified against Smart IT yet. Fill only is safer until it is. Save a draft anyway?")) return;
    clearErrors();
    $("#run").disabled = true;
    try {
      const state = await api("/runs", {method: "POST", body: {request: collect(), mode: mode()}});
      showRun(state);
      poll(state.id);
      loadHistory();
    } catch (error) {
      showErrors(error.fields);
      toast(error.message);
      $("#run").disabled = false;
    }
  };

  $("#stop").onclick = async () => {
    if (!shownRun) return;
    const force = shownRun.stop_requested && confirm("It is already stopping (between fields). Quit at once, closing the browser?");
    try { showRun(await api(`/runs/${shownRun.id}/stop`, {method: "POST", body: {force}})); }
    catch (error) { toast(error.message); }
  };

  const icon = {done: "✓", failed: "✕", running: "▸", pending: "·"};
  const phaseName = {starting: "Starting", opening: "Opening", "sign-in": "Sign in", filling: "Filling", saving: "Saving",
    review: "Check in browser", done: "Done", failed: "Failed", stopped: "Stopped", ended: "Ended"};

  function showRun(state) {
    shownRun = state;
    const box = $("#run-state");
    box.hidden = false;
    const steps = state.steps || [];
    const done = steps.filter(s => s.state === "done").length;
    const files = name => `${API}/runs/${state.id}/files/${encodeURIComponent(name)}`;
    box.innerHTML = `
      <div><span class="phase ${escape(state.phase)}">${escape(phaseName[state.phase] || state.phase)}</span>
        <span class="muted small-text"> ${state.mode === "save" ? "Fill and save" : "Fill only"} · ${escape(when(state.started))}</span></div>
      <p class="run-message">${escape(state.message)}</p>
      ${state.crq ? `<div class="crq">${escape(state.crq)} <button type="button" class="small" id="copy-crq">Copy</button></div>` : ""}
      ${steps.length ? `<div class="bar"><i style="width:${Math.round(done * 100 / steps.length)}%"></i></div>
        <ul class="steps">${steps.map(s => `<li class="${s.state}"><span>${icon[s.state] || "·"}</span><span>${escape(s.title)}</span>
          ${s.detail ? `<span class="detail">${escape(s.detail)}</span>` : ""}</li>`).join("")}</ul>` : ""}
      ${(state.screenshots || []).length ? `<div class="shots">${state.screenshots.map(n => `<a href="${files(n)}" target="_blank" title="${escape(n)}"><img loading="lazy" src="${files(n)}" alt="${escape(n)}"></a>`).join("")}</div>` : ""}
      ${state.trace ? `<p class="small-text"><a href="${files("trace.zip")}">Download trace</a> · open with <code>python -m playwright show-trace trace.zip</code></p>` : ""}
      ${state.request && !state.running ? `<button type="button" class="small" id="reload-run">Load this change into the form</button>` : ""}
      ${(state.log || []).length ? `<details><summary>Runner output</summary><pre class="log">${escape(state.log.join("\n"))}</pre></details>` : ""}`;
    $("#copy-crq")?.addEventListener("click", () => navigator.clipboard.writeText(state.crq).then(() => toast("Copied.")));
    $("#reload-run")?.addEventListener("click", () => { load(state.request); toast("Loaded. Check the schedule before running again."); });
    const running = state.running;
    $("#stop").hidden = !running;
    $("#stop").textContent = state.stop_requested ? "Quit now" : "Stop";
    $("#run").disabled = running || !meta.playwright;
    document.querySelectorAll("#history li").forEach(li => li.classList.toggle("current", li.dataset.id === state.id));
  }

  function poll(id) {
    clearTimeout(pollTimer);
    const tick = async () => {
      try {
        const state = await api(`/runs/${id}`);
        if (shownRun?.id === id || !shownRun) showRun(state);
        if (!state.running && FINAL.has(state.phase)) {
          loadHistory();
          if (state.crq) toast(`Saved as ${state.crq}.`);
          return;
        }
      } catch { /* the backend restarting: try again */ }
      pollTimer = setTimeout(tick, 1000);
    };
    tick();
  }

  async function loadHistory() {
    const {runs} = await api("/runs?limit=30");
    const list = $("#history");
    if (!runs.length) { list.innerHTML = `<li class="muted">No runs yet.</li>`; return runs; }
    list.innerHTML = runs.map(r => `
      <li data-id="${r.id}" class="${shownRun?.id === r.id ? "current" : ""}"><span class="grow">
        <span class="name" title="${escape(r.summary)}">${escape(r.summary || "(no summary)")}</span>
        <span class="sub"><span class="phase ${escape(r.phase)}">${escape(phaseName[r.phase] || r.phase)}</span> ${escape(r.crq || "")} · ${escape(when(r.started))}</span></span>
        <button type="button" data-show="${r.id}">Show</button>
        ${r.running ? "" : `<button type="button" class="quiet danger" data-remove="${r.id}" title="Delete this run, its screenshots and trace" aria-label="Delete">✕</button>`}</li>`).join("");
    return runs;
  }

  $("#history").onclick = async event => {
    const button = event.target.closest("button");
    if (!button) return;
    try {
      if (button.dataset.show) {
        const state = await api(`/runs/${button.dataset.show}`);
        showRun(state);
        if (state.running) poll(state.id);
      } else if (button.dataset.remove) {
        if (!confirm("Delete this run with its screenshots and trace?")) return;
        await api(`/runs/${button.dataset.remove}`, {method: "DELETE"});
        if (shownRun?.id === button.dataset.remove) { shownRun = null; $("#run-state").hidden = true; }
        loadHistory();
      }
    } catch (error) { toast(error.message); }
  };

  // ----------------------------------------------------------------- settings

  const dialog = $("#settings");
  const settingsForm = dialog.querySelector("form");

  $("#open-settings").onclick = async () => {
    const s = meta.settings;
    for (const [key, value] of Object.entries(s)) {
      const el = settingsForm.elements[key];
      if (!el) continue;
      if (el.type === "checkbox") el.checked = value; else el.value = value;
    }
    const fields = await api("/fields");
    $("#fields").value = fields.text;
    showFieldsState(fields.edited);
    $("#settings-status").textContent = $("#fields-status").textContent = "";
    dialog.showModal();
  };

  function showFieldsState(edited) {
    const tag = $("#fields-state");
    const verified = meta.field_map.verified;
    tag.textContent = `${edited ? "your copy" : "OWL's default"} · ${verified ? "verified" : "not verified"}`;
    tag.className = "tag " + (verified ? "ok" : "warn");
  }

  $("#save-settings").onclick = async () => {
    const body = {};
    for (const key of Object.keys(meta.settings)) {
      const el = settingsForm.elements[key];
      body[key] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value;
    }
    try {
      meta.settings = await api("/settings", {method: "PUT", body});
      $("#settings-status").textContent = "Saved.";
    } catch (error) {
      $("#settings-status").textContent = error.fields?.length ? error.fields.map(f => `${f.field}: ${f.message}`).join("; ") : error.message;
    }
  };

  $("#save-fields").onclick = async () => {
    try {
      const result = await api("/fields", {method: "PUT", body: {text: $("#fields").value}});
      await refreshMeta();
      showFieldsState(result.edited);
      $("#fields-status").textContent = "Saved. The next run uses it.";
    } catch (error) {
      $("#fields-status").textContent = error.fields?.length
        ? error.fields.map(f => `${f.field}: ${f.message}`).join("; ") : error.message;
    }
  };

  $("#reset-fields").onclick = async () => {
    if (!confirm("Discard your field map and use OWL's default?")) return;
    const result = await api("/fields", {method: "DELETE"});
    $("#fields").value = result.text;
    await refreshMeta();
    showFieldsState(false);
    $("#fields-status").textContent = "Back to OWL's default.";
  };

  // --------------------------------------------------------------------- start

  async function refreshMeta() {
    meta = await api("/meta");
    const banner = $("#banner");
    banner.className = "banner";
    if (!meta.playwright) {
      banner.classList.add("error");
      banner.innerHTML = "Playwright is not installed for OWL's backend. Run <code>backend/.venv/bin/python -m pip install playwright</code>, then restart OWL.";
    } else if (!meta.field_map.ok) {
      banner.classList.add("error");
      banner.textContent = "Your field map is not valid; runs are refused until it is fixed in Settings. " + meta.field_map.error;
    } else if (!meta.field_map.verified) {
      banner.textContent = "The Smart IT field map has not been verified against the real form yet. Use Fill only and check every field; "
        + "adjust the map in Settings and set \"verified\": true once all fields fill correctly.";
    }
    banner.hidden = meta.playwright && meta.field_map.ok && meta.field_map.verified;
    $("#run").disabled = !meta.playwright || !!meta.running;
    markUnmapped();
  }

  async function start() {
    await refreshMeta();
    fillOptions();
    let draft = null;
    try { draft = JSON.parse(localStorage.getItem(DRAFT)); } catch { /* none */ }
    load(draft || {change_class: "Normal", impact: "4-Minor/Localized", urgency: "4-Low"});
    markUnmapped();
    await loadTemplates();
    const runs = await loadHistory();
    const active = meta.running || runs[0]?.id;
    if (active) {
      const state = await api(`/runs/${active}`);
      showRun(state);
      if (state.running) poll(active);
    }
  }

  start().catch(error => {
    const banner = $("#banner");
    banner.hidden = false;
    banner.className = "banner error";
    banner.textContent = `Could not reach OWL's backend: ${error.message}`;
  });
})();

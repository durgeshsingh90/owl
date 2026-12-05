# 02 — Screens

Design canvas: https://claude.ai/artifact/X7p1Ae1naM9oSTAnwEiHW8 (open in Play mode to click through).
Look: Apple-like — light grey background (#F5F5F7), white cards (radius 16), Inter / system font,
one blue accent (#0071E3). Status is never colour-only: always a word (Done, Raised, Blocked…).
In OWL, reuse OWL's shell/navigation; the sidebar in the mockups is a placeholder.

Navigation: Projects · New project · Changes · Patterns & rules · Connections · Settings.

---

## 1. Projects (`Main`)
- List of projects: name, project ID, owner; use case (pattern) + cloud; one status chip per env
  (`Done` closed · `Raised` CRQ open · `Ready` checks pass · `Blocked` gate/checks failing · `Not started`);
  next step; last updated.
- Filters: All / Preparation / Changes in flight / Completed; search.
- Sidebar widget: connection health (AWS Inventory synced, Azure Inventory planned, on-prem files stale).

## 2. New project (`NewProject`) — step 1 of 4
Sections (in order):
1. **Program & product** — program name, product name, product type (list TBD), product ID, product UUID.
2. **Tech assets** (repeatable rows) — asset ID, name, owner name, UUID, TAT (technical asset tag);
   add/remove rows.
3. **Scope** — environments involved (Dev/Stage/MTF/Prod), clouds involved (AWS/Azure/On-prem),
   on-prem zones involved (grouped: US Traditional → DMZ-1, DMZ-4; US Central → EZ1, EZ2, EZ3), shared services
   involved (chips: DNS, Firewall, Transit Gateway, Direct Connect/ExpressRoute, Load balancer,
   Certificates/PKI, Key management, Logging/SIEM, + Other). Lists TBD by owner.
4. **Cloud account details** — one row per (env × cloud in scope): account/subscription ID, account
   name, region, VPC/VNet, source (`AWS Inventory` / `Manual`). Pick an account → rest auto-fills.
   "Refresh from inventory" button.
5. **Change details** — project name, approved pattern (use case), reference (Jira/request ID),
   change owner, **Summary with live word counter, limit 80 words** (red when over), **Description**
   (env-specific values inserted per change), business justification.
- Actions: Cancel · Save draft · Save and run discovery.

## 3. Discovery (`Discovery`) — step 2
- Env tabs with counts (e.g. "Dev · 2 failing").
- Check groups: AWS account (inventory), This laptop (local commands), Change prerequisites (rules).
- Each check: status (Passed / Failed / Needs input, icon + word), name, observed value, action
  (Details / Fix / Output / Confirm).
- Side panel: selected command output (command, exit code, timestamp), explanation, actions
  "Mark as expected" / "Use as post-check". Env summary counts.
- Failed checks block that env's change until fixed or marked expected (reason recorded).

## 4. Plan (`Plan`) — step 3
- **What needs to be done**: work items (from use case steps + discovery) with owner team and per-env
  state: Needed / Exists / Not needed.
- **Change sequence**: four cards Dev → Stage → MTF → Prod: class, window, item count, Excel file
  name, gate text, state (Ready / Waiting), action.
- **Outside the change records**: checklist (partner confirmation, firewall request, CAB approval).
- "Lock plan and start Dev" freezes items/dates (unlockable until a change is raised).

## 5. Raise change per environment (`EnvRun`) — step 4
- Env strip: current env + why later envs are locked.
- **Smart IT fields** table: field, source (pattern template / plan / inventory / project), intended
  value, check result (✓ Match / ✕ Differs + what Smart IT shows).
- **Automation run** steps: checks passed → Excel generated → form filled → read-back N of M match →
  user reviews and clicks Save → CRQ captured. Mismatch panel: Re-fill field / Re-check all.
- **Evidence**: Excel (sha256), screenshots, Playwright trace, field comparison report.
- **Change record** card: "CRQ — waiting" until captured.

## 6. Changes register (`Changes`)
- Header actions: Refresh status from Smart IT · Export CSV.
- Counters: scheduled next 7 days, pending approval, implemented-not-closed, closed.
- Views: **By environment** (default) and **By project** (env columns Dev/Stage/MTF/Prod per project).
- By environment: four separate containers in order Dev → Stage → MTF → Prod, each with its own colour
  (Dev blue, Stage teal, MTF purple, Prod red), an env badge, counts (open vs closed/cancelled) and its
  own table; empty envs show "No <env> changes raised yet". Colour is never the only cue — the env name
  is always shown.
- Table columns: Change (CRQ number, links to Smart IT), Project + use case, Summary,
  Scheduled (date + window), Status, Raised date.
- Statuses: Pending approval, Scheduled, Implemented, Closed, Cancelled (+ Failed, Draft as needed).
- Filters: env, status, scheduled range, search (CRQ / project / summary).
- Cancelled changes stay in history; a project can have several CRQs for one env over time.

## 7. Patterns & rules (`Patterns`)
- **Approved patterns** with tabs AWS / Azure / On-prem. Card: code, status (Approved / Proposed /
  Draft / Missing), name, description, also involves, steps, Excel template, default class, rule-set chips,
  "Open pattern" (detail screen not designed yet).
- **Audit readiness**: expandable rule sets; each rule row = ID, rule text (+ format example),
  type (Required / Format / Check / Prerequisite / Process step), checked at (Discovery / Excel /
  Before raise / After change), if broken (Block / Warn). "+ Add rule", "+ New rule set".

## 8. Connections (`Connections`)
- Source cards: **AWS Inventory** (OWL module, connected, last sync, Sync now, Open in OWL),
  **Azure Inventory** (OWL module, planned), **On-prem Inventory** (JSON upload).
- On-prem files: upload area; table of file, type, records, uploaded date, schema result, freshness,
  Replace / View.
- Freshness rules: warn after N days (default 7), block raising after N days (default 30), re-read
  inventory right before filling Smart IT.
- "What each source fills" mapping.

## Not designed yet
Pattern detail (steps, Excel column mapping, Smart IT field template, rules) · Settings
(Smart IT URL, browser channel, coordinator group, defaults) · Rule editor.

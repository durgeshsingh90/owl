# BMC Helix (OWL app)

Prepare BMC Smart IT change records for approved patterns, Dev → Stage → MTF → Prod, fill Smart IT
automatically, and track every change number raised. Open it from OWL Home, or
http://127.0.0.1:8771/bmc-helix/.

## Setup (once)
```bash
backend/.venv/bin/pip install -r backend/requirements.txt   # adds openpyxl and playwright
python3 dev.py restart
```
Playwright drives your installed Chrome (or Edge): no `playwright install` download is needed.

## What is built

| Area | What it does |
|---|---|
| Projects / New project | Program, product, tech assets (owner, UUID, TAT), scope (envs, clouds, on-prem zones, shared services), accounts from AWS Inventory, summary (word limit), description |
| Readiness (per env) | Missing details, account reused across envs, account/VPC not in inventory, stale inventory, previous env not closed, duplicate open change, discovery failures, window planned, prerequisites |
| Discovery (per env) | DNS / port / traceroute from the machine OWL runs on, plus account, region and VPC against AWS Inventory. Failures can be marked expected with a reason |
| Plan | Work items from the use case's steps, Needed / Exists / Not needed per env, window and change class per env, prerequisites outside the change, lock/unlock |
| Raise change | Excel (template + cell map, or default workbook; read back; sha256), then **Open Smart IT and fill**: fills the form from the field map, reads every field back, shows the comparison and screenshots, waits for you to Save, captures the CRQ and records it. **Never clicks Save.** Manual recording is still there |
| Changes register | By environment (coloured containers) or by project; status per change; CSV export |
| Patterns & rules | Use cases (status, rule sets, steps, Excel template + cell map) and rule sets, all editable |
| Shared services | A project picks shared services from **On-prem Inventory** (DAS, AKMS, …); their zone is ticked, readiness checks the service has data for each environment and its zone is in scope; values go into `{onprem_services}`, the description and the Excel |
| Connections | AWS Inventory and On-prem Inventory status, zone range uploads, settings, **Smart IT automation**: create URL, browser, wait time, date format, field map |

## Code
`backend/app/api/bmc_helix.py` (API) · `backend/app/bmchelix/` (store, catalog, readiness, inventory,
discovery, excel, context placeholders, smartit jobs) · `scripts/bmchelix_smartit.py` (Playwright worker) ·
`frontend/bmc-helix/` · `backend/tests/test_bmc_helix.py`.

Data: `backend/data/bmc-helix.db` and `backend/data/bmc-helix/` (Excel, templates, Smart IT jobs with
screenshots, the browser profile that keeps the Smart IT SSO session). AWS details are read live from the
AWS Inventory database.

## To refine (placeholders today)
1. **Smart IT field map** (Connections › Smart IT automation): labels/locators are guesses. Record the
   real form once: `playwright codegen --channel chrome "<create URL>"`, fill a dummy change without
   saving, and copy the locators into the map. Check the **date format** too.
2. **Use case steps** and **Excel templates + cell maps** (Patterns & rules › Edit).
3. **Rule texts** (marked Draft), product types, shared services.
4. Not built: status refresh from Smart IT, Azure Inventory (planned OWL module), automatic evaluation of
   rule-set rules (shown as "rules to confirm").

Specs from the design phase: `CLAUDE.md` and `docs/` in this folder; screens:
https://claude.ai/artifact/X7p1Ae1naM9oSTAnwEiHW8

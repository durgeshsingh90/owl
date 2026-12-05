# 05 — Integrations

## Inventories
| Source | How | Status |
|---|---|---|
| AWS Inventory | Existing OWL module — read through OWL's internal service/data layer, not exported files | Built (in OWL) |
| Azure Inventory | Future OWL module, same shape as AWS | Planned; until then Azure account rows are manual |
| On-prem Inventory | User uploads JSON files per type (DC CIDRs, firewall zones, DNS forwarders, load balancers…) | To build |

- Put all three behind **one inventory interface** with a normalised shape, so Azure plugs in later
  without touching discovery/rules.
- On-prem JSON: validate against a JSON Schema per file type before use; a new upload of the same type
  replaces the old one (keep history).
- Freshness: warn > 7 days, block raising > 30 days (configurable). Re-read inventory just before
  filling Smart IT. Pin snapshot id/version on each ChangeRecord.

## Local commands (from the laptop)
DNS lookup, port test, route trace (e.g. `nslookup`, `Test-NetConnection`, `tracert` on Windows).
Run with timeouts, capture command, exit code, stdout/stderr, timestamp. Only allow-listed commands.

## BMC Smart IT

### Findings (4 Dec 2026)
- Smart IT URL: `https://mastercard-smartit.onbmc.com/smartit/app/#/create/changePV`
- AR REST API host `https://mastercard-restapi.onbmc.com` is reachable (returned **401** to an
  unauthenticated request) — API exists.
- The owner's login is **SSO-only**: no AR password, no access-key/token page → cannot call
  `/api/jwt/login`. API use would need a service/integration account from the ITSM team.
- **Decision: Playwright UI automation** for now. Keep a `Submitter` interface so an API submitter can
  replace it if a service account is granted later.
- Corporate TLS inspection: non-browser HTTP clients need the corporate root CA
  (`REQUESTS_CA_BUNDLE` / `SSL_CERT_FILE` for Python, `NODE_EXTRA_CA_CERTS` for Node, `pip --cert`).
- `tools/feasibility_test.py` was run on the office laptop: the automated Chrome reached the
  Create Change screen after SSO (conditional access did not block it).

### Automation design
- Browser: installed Chrome/Edge via `launch_persistent_context(user_data_dir, channel="chrome")`,
  headed. User completes SSO/MFA; session reused afterwards.
- Field map is **config** (per form, not per pattern): logical field → locator strategy
  (label / placeholder / role / css / ng-model) + kind (text, textarea, select, dropdown, typeahead,
  date, checkbox, attachment) + read-back mode (exact / contains). Smart IT is AngularJS — `ng-model`
  attributes are good stable selectors. Strict locators (ambiguous match = error).
- Build the field map from a **recorded walkthrough**:
  `playwright codegen --channel chrome --user-data-dir <profile> <changePV URL>` — fill a dummy change,
  do NOT save, send the generated code. (Still to do.)
- Flow: fill each field → wait for typeahead/dropdown settle → read back → after all fields, read back
  all again → screenshot + trace → user clicks Save → detect new `CRQ\d+` (baseline before save,
  watch all tabs) → store CRQ + URL + evidence.
- Status refresh for the Changes register: open each CRQ with the SSO session and read status/schedule
  (read-only), or use Smart IT's own XHR endpoints if approved by the ITSM team.
- Prod: same manual Save; never automatic.

### Smart IT field template (draft)
Summary `[ENV] <project summary>` · Class · Service/CI · Impact/Urgency (per env rule) · Coordinator
group · Planned start/end · Description · Implementation / Backout / Test plans · Attachment (Excel).

## Excel attachment
- One template per use case (versioned). Fill cells from project + inventory + plan; write to a new file
  named `<PROJECT>_<ENV>_v<n>.xlsx`; reopen and verify cell values; store sha256; attach that exact file.

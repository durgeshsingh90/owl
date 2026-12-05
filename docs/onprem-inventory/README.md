# On-prem Inventory (OWL app)

On-prem service details (FQDNs, IPs, ports, F5s, SEP, NAT IPs, firewall targets, DNS entries) from uploaded
JSON, one file per service. First services: DCaaS Attestation Service (DAS) and Application Key Management
Service (AKMS), both in US Traditional › DMZ-4. Open http://127.0.0.1:8771/onprem-inventory/.

- **Source of truth**: the latest version of each service. BMC Helix reads it live.
- **Upload**: the file needs `application` (its `(ABC)` suffix becomes the service id, e.g. `das`) and an
  `environments` object; any other shape inside is accepted. The preview lists every value **added**,
  **removed** or **changed** (by path, e.g. `environments.mtf.ksc.app_ip`) before saving. Lists of plain values
  are compared as sets, so reordering is not a change. An identical file is not saved again.
- **Versions**: every saved upload keeps an exact JSON copy in `backend/data/onprem-inventory/<service>/`
  (Git-ignored), downloadable from the History tab with its differences.
- **Per environment**: `environments.<env>` plus any top-level section keyed by environment
  (`firewall_targets.mtf`, `dns_entries.mtf_ksc`). A key that is itself an environment (`stage_int`) stays separate.
- **Location**: each service has an on-prem site and zone (set on JSON & settings). BMC Helix ticks the zone when a
  project picks the service and checks it in readiness.

Code: `backend/app/onprem/` (store, diff), `backend/app/api/onprem_inventory.py`, `frontend/onprem-inventory/`,
`backend/tests/test_onprem_inventory.py`. Database: `backend/data/onprem-inventory.db` (`OWL_ONPREM_DB_PATH`).

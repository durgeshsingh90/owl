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

## Upload, history and copying (Dec 2026)
- **One upload page** (`#/upload`) takes one file or many at once (choose or drop). Each file is matched to its service by
  its `application` name: new service, identical (nothing saved), or changed (every added, removed and changed value shown).
  Files that can't be read, or two files for one service, are left out; the rest can be saved together.
  API: `POST /preview-batch`, `POST /upload-batch` (`{files: [{filename, text}], note}`); nothing is saved if any chosen file fails.
- **History**: every upload is a version with its upload date, file name, note, a copy of the exact file, and its changes.
  Service page › History shows them all newest first; All services shows the latest uploads across services.
  API: `GET /services/{slug}/history`, `GET /recent?limit=`.
- **Rail** lists every shared service, grouped by site. **Copy buttons** on every value, every list (All), each
  environment's IPs, the service id and the JSON.

## Shared Services (Dec 2026)
The app is now **Shared Services** (`/shared-services/`; the old `/onprem-inventory/` link redirects). It keeps
on-prem and AWS shared services the same way: versioned JSON uploads, diffs, history, copy buttons, BMC Helix.
- Each service has a platform: **On-prem** (site and zones) or **AWS** (account number and region; the account's
  name comes from AWS Inventory). Change it on the service's JSON & settings tab.
- A new file is AWS when the upload says so (New services are: AWS) or the JSON says `"platform": "aws"` /
  `"cloud": "aws"` or names an AWS account (`aws_account`, `account_id`: 12 digits) or region (`region`: us-east-1).
  A re-upload never moves a service.
- BMC Helix lists both, grouped On-prem / AWS; ticking an AWS one ticks the project's AWS cloud.
- The API path (`/api/onprem-inventory`), the database and the copies folder keep their names, so nothing moved.
- **Location**: the service page shows it under the name with **Change location** (or **Assign location** when it
  has none; the editor then opens by itself). On-prem: site and zones; AWS: account and region.
- **PDFs** (TADs and the like): attach them on a service's page, or drop them with the JSONs on the upload page; a PDF
  whose name matches a JSON's `source_file` (case, spaces and a browser's " (5)" ignored) goes to that service, others
  are chosen from a list. They open in a new tab (`GET /documents/{id}`, inline; `?download=true` to save). Kept under
  `data/onprem-inventory/<slug>/documents/`; removing one takes it off the page and leaves the file. The same file twice
  is kept once. API: `GET|POST /services/{slug}/documents` (POST body is the PDF), `DELETE /documents/{id}`,
  `POST /documents/match`.
- **Rail**: On-prem / AWS / Location not set fold open and shut (remembered in the browser), each with its sites or
  accounts inside. Its search box finds services by any value (name, id, location, PDF name, any JSON value) and shows
  what matched: `GET /search?q=`.
- An AWS service can live in **several accounts** (mc-secureaccess-nonp and mc-secureaccess-prod): one row per account,
  each with its region (`places` in the API; `account`/`region` stay the first one). The rail lists it under each account.
- Copy buttons show a tick and "Copied" for a second.
- A service page has two tabs: **Details** (every environment on one page, each in its own coloured block with its
  per-environment sections such as firewall targets and DNS, a bar to jump between them, and Copy N IPs per block)
  and **JSON & settings** (current JSON, version history, delete). Variants such as stage_int sit after their environment.

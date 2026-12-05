# AWS Inventory: UI redesign (development notes)

Design canvas: https://claude.ai/artifact/Wz66h11fAS4L2xUkM9yCRQ (artboards 1–5 plus these notes).
Status: **built (Dec 2026).** Screens approved and developed; backend additions in `backend/app/api/aws_inventory_home.py`,
the login runner in `scripts/aws_login_all.py`, tests in `backend/tests/test_aws_inventory_home.py`.

## Ground rules

- **The backend's way of fetching AWS data does not change.** `scripts/aws_inventory.py` (sync), `aws_db.py`,
  `aws_compare.py` and `aws_commands.json` keep working exactly as now; it uses the long method on purpose
  because of account restrictions. This is a UI redesign.
- **Reuse the existing API** in `backend/app/api/aws_inventory.py` (`/api/aws-inventory/...`). Add endpoints only
  where listed under "New backend" below, and keep them thin wrappers around the existing scripts and files.
- Accounts are AWS CLI **profiles** in `aws_accounts.json` (`aws_inventory.py add|remove|enable|disable|list`).
  The account ID is found from the profile, as today.
- Nothing syncs on its own. Sync runs only when a Sync button is pressed.
- Rail: the app name only ("AWS Inventory") with the OWL logo; browser tab title is the app name; no "OWL" text.
  Remove the old "Related" style links. Keep Projects and Settings reachable (rail, below the five screens).
- Keep current behaviour that works: stop sync (Ctrl+C semantics), retry permissions, enable/disable account,
  compare reports, projects, settings, database update.

## 1 · Accounts & sync (`#/`)

What it shows:
- Search box at the top of every screen (goes to Search).
- Buttons: **Log in to all N**, **Add account**, **Sync all N · about X min**.
- Tiles: accounts (prod / non-prod split), commands per full sync (and per account), time to sync all
  (average of recent runs), new changes (links to Changes).
- Login strip when any account needs a login.
- Add account form: AWS CLI profile (required), display name (optional), environment (Dev/Stage/MTF/Prod),
  regions. Saving runs the existing add (connectivity check reads the account ID).
- Table, one row per maintained account: name + account ID, environment pill, login state, last sync (time and
  "2 h ago"), status (synced / N commands failed / syncing with %), commands count, average sync time,
  **New N** tag (unseen changes, links to Changes filtered to that account), per-row **Sync**.
- Total row: commands, total average time, new changes. Filter: All / Prod / Non-prod.

Backend it uses:
- `GET /overview` (accounts rows: status, last_sync, average_seconds, resources; last run totals).
- `GET /sync`, `POST /sync` (body `Start`: pass the one profile for per-row Sync, all for Sync all), `POST /sync/stop`.
- `GET /accounts/{name}` (durations, average and last seconds), `PUT /accounts/{name}/enabled`.
- Sync time: `avg_seconds` per account from `aws_accounts.json`; total = sum of enabled accounts' averages
  (label "sequential estimate"; if the sync runs accounts in parallel, use the run's measured `seconds` average instead).
- Commands count per account: from `aws_commands.json` `resources` × the account's regions (global types once),
  minus types the account is skipped for (denied/empty) as the last run reported. Show the number the next sync will run.

New backend:
- `POST /accounts` `{profile, name?, env, regions?}` → `aws_inventory.py add <profile> [--regions ...]`; store
  `name` and `env` in OWL's own settings for this app (not in the script's files) unless the script already keeps them.
- `DELETE /accounts/{name}` → `aws_inventory.py remove <profile>` (confirm in UI).
- **Log in to all**: `POST /login` runs the user's `aws_login.py` (path set once in Settings; it lives on the
  laptop, outside the repo) for every maintained (enabled) profile, one after another. Imports it as a module if it
  exposes a function, otherwise runs it as a subprocess. It opens browser tabs for each SSO login; **close every
  tab it opened only at the end**, after the last login succeeded (not after each one). `GET /login` returns progress
  per profile (waiting / logging in / done / failed + message). Never store credentials or tokens in OWL.
- Login state per account (`Logged in hh:mm` / `Needs login`): from the last login result, or a cheap identity check
  if the existing code already has one (the `connectivity` call used by `add`).
- Environment per account (prod vs non-prod) if the scripts don't record it.

## 2 · Search (`#/search?q=`)

- One box searches everything in the database: IPs, CIDRs, IDs, ARNs, names, tags, DNS names and values.
- **Best match** card at the top: the single most likely answer (exact IP of an ENI/instance first, then exact ID,
  exact name, DNS name, then IP-in-CIDR), with its account, environment, region, subnet, VPC, what it is attached
  to, and "also referenced by" counts. Buttons: Copy, Show in subnet map.
- Filter chips by kind with counts; account filter (All / Prod only / Non-prod only / one account).
- Other matches: one row each with type, which field matched (highlighted value), environment, account, region,
  and why it matched (Exact IP, IP in CIDR, Name, Tag…).
- Backend: `GET /search` (`aws_db.search`), `GET /filters`, `GET /resources/{id}` for the best-match details.
  Ranking for best match can be done in the API on the returned hits (new helper, no change to `aws_db.search`
  unless it is needed for IP-in-CIDR matches).

## 3 · Changes (`#/changes`)

- Left: **every maintained account**, with environment, last sync time and a **New N** tag (or "Up to date").
  "All accounts" at the top with the total. Rail shows the total as "N new".
- Right: changes grouped by sync run, newest first: run date and time, account, how long it took, +added −removed
  ~changed, a **New** tag on runs not seen yet. Each item: Added / Removed / Changed, name, ID, type, region, time;
  for Changed, the field with old → new.
- New only / All (last 30 days). **Mark all as seen** (and opening an account marks its items as seen).
- Backend: `GET /changes` (by run, account, action, type, text), `GET /changes/diff` for old → new.
- New backend: "seen" state, e.g. `POST /changes/seen {account?, run?}` storing the last seen run per account in
  OWL's settings; New N = changes in runs after the last seen run.

## 4 · Prod vs non-prod (`#/compare`)

- **Objective: are the same resources in both?** Environment words in names (dev, stage, stg, mtf, nonp, prod …)
  are ignored, so payments-stage-api-sg and payments-prod-api-sg are the same resource. The user does not type the
  words: use `aws_compare.json` `env_words` (and the remembered pair words) automatically; show them as
  "Ignored in names" chips, editable in Settings only.
- Pick the non-prod and the prod account; Compare.
- Tiles: only in non-prod, only in prod, configured differently, IP and CIDR differences, matched.
- Tabs: **Resources** (per type: counts on each side, names only in one side, what differs) and **IPs and CIDRs**
  (paired resource, field, non-prod value, prod value, note such as Expected / Narrower in prod / Missing in prod).
- Backend: `GET /compare`, `POST /compare` (aws_compare.py), `GET /compare/reports/{name}`. The report already has
  missing / extra / different / expected / not compared; IP view = the IP/CIDR fields among `different` and `expected`.

## 5 · Subnets & IPs (`#/subnets`)

- Account and VPC pickers; a box "Which subnet is this IP in?" with the answer (subnet, CIDR, AZ, account,
  and what uses the IP, or "not used by anything yet").
- One card per subnet: name, CIDR, AZ, kind (private/public/transit gateway), IPs used / usable with a bar,
  and every known IP in it as a chip coloured by what owns it (EC2/ENI, load balancer, VPC endpoint, Lambda/EKS…).
- New backend: `GET /subnets?account=&vpc=` built from the database (subnets from `ec2/subnets`, IPs from ENIs
  and other resources' IP fields, placed with `ipaddress`), and `GET /subnets/lookup?ip=`. Read-only; no AWS calls.

## Done means

- Every screen works on the real database, existing endpoints first.
- Tests for each new endpoint (unittest + TestClient, synthetic data, no real account data in git).
- Login and sync never run without a button press; tabs opened by the login close only after the last login.

## As built

- New endpoints (all under `/api/aws-inventory`): `GET /home`, `POST /accounts`, `PUT /accounts/{name}/meta`,
  `DELETE /accounts/{name}?confirm=`, `GET /login`, `PUT /login/settings`, `POST /login`, `GET /changes/feed`,
  `POST /changes/seen`, `GET /search/best`, `GET /subnets`, `GET /subnets/lookup`, `GET /counts`.
- The app's own state (display names, environments, seen changes, login script path) is in the inventory folder,
  `_owl/ui.json`; the last login's progress in `_owl/login.json` (and `login.log`). Both are git-ignored with the inventory.
- First use of Changes: the newest sync of each account counts as new, everything before as seen.
- Log in to all: `scripts/aws_login_all.py --script <aws_login.py> -- <profiles>`. It calls `login_all(profiles)` if the
  script has it, else `login(profile)` (or `login_profile`, `sso_login`, `main`, or the function set in Settings) once per
  profile, else runs `python aws_login.py <profile>`. Anything a login returns that has `.close()` (a browser tab or page)
  is closed after the last login, last opened first; then the script's own `close_tabs()`, `close_all()`, `cleanup()` or
  `close()` runs. One failed login does not stop the others.
- Commands per account: list commands the next sync runs, worked out like `account_plan` in aws_inventory.py from
  `type_status` (no-permission types skipped, empty types wait for the sweep); child types and detail calls are not counted.
- Old pages kept: one sync's change table (`#/changes/run`), live sync progress (`#/sync`), permissions (`#/accounts`),
  the account page (now with name, environment and Remove), resource details, projects, settings (now with Log in to all).

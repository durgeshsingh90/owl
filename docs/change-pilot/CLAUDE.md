# Change Pilot — instructions for Claude Code

Change Pilot is a module inside the **OWL** app. It prepares and raises Mastercard BMC Smart IT change
records for approved connectivity patterns, environment by environment (Dev → Stage → MTF → Prod),
so the owner stops making manual-entry mistakes.

Read these before writing code:

| File | What it covers |
|---|---|
| `docs/01-overview.md` | Problem, goals, non-goals, end-to-end flow |
| `docs/02-screens.md` | Every screen, its fields and behaviour (UI design link inside) |
| `docs/03-data-model.md` | Entities and relationships |
| `docs/04-patterns-and-rules.md` | Use cases (approved patterns) and audit-readiness rule sets |
| `docs/05-integrations.md` | OWL inventories, on-prem JSON, Smart IT automation, network/TLS notes |
| `docs/06-decisions-and-open-questions.md` | What is decided, what is still open |
| `tools/feasibility_test.py` | Playwright SSO + Smart IT form probe (already run successfully) |

UI design (source of truth for layout): https://claude.ai/artifact/X7p1Ae1naM9oSTAnwEiHW8

## Hard rules

1. **Never click Save/Submit in Smart IT.** The tool fills, reads back and compares; the user saves.
   The CRQ number is captured after the user saves.
2. **Read-back every field** after filling it, and again after all fields are filled (later fields can
   reset earlier ones). Any mismatch blocks "ready to save".
3. **No credentials in code, config or logs.** Smart IT login is SSO/MFA done by the user in a headed
   browser with a persistent profile. Never automate passwords or MFA.
4. **Promotion gate:** an environment's change can only be raised after the previous environment's
   change is Closed in Smart IT (Dev → Stage → MTF → Prod).
5. **Duplicate guard:** never raise a second open change for the same project + environment.
6. **Inventory snapshot pinning:** store which inventory sync/version each change was built from.
7. **Data handling:** this runs on a Mastercard laptop against internal systems. Do not send inventory,
   screenshots, traces or change content to any external service. Evidence stays local / in OWL.
8. **Huge-scope changes are out.** Keep the module incremental; do not rewrite OWL.

## Stack

Follow OWL's existing stack, routing, auth and styling (check the OWL repo first). The automation
worker is Python + Playwright (sync or async) using the installed Chrome/Edge (`channel="chrome"` or
`"msedge"`), not bundled Chromium — conditional access may block bundled browsers.

## Build order (suggested)

1. Data model + Patterns & rules (config-driven, no automation yet)
2. New project form fed by AWS Inventory (OWL) + on-prem JSON upload with schema validation
3. Discovery checks + rule engine (Block / Warn)
4. Plan (work items per env, change sequence, gates)
5. Excel generation from per-pattern template + read-back + sha256
6. Smart IT filler (field map from a recorded walkthrough) + read-back report + CRQ capture
7. Changes register + status refresh from Smart IT

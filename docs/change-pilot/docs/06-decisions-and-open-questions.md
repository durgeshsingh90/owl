# 06 — Decisions and open questions

## Decisions
| Date | Decision |
|---|---|
| 2026-12-04 | Automate Smart IT through the UI with Playwright (SSO-only account, no API token). |
| 2026-12-04 | Tool never clicks Save; user saves; CRQ captured afterwards. |
| 2026-12-04 | Run locally on the office laptop using installed Chrome/Edge with a persistent profile. |
| 2026-12-05 | Change Pilot is a module of the OWL app. |
| 2026-12-05 | AWS details come from AWS Inventory (OWL); Azure Inventory (OWL) planned; on-prem via JSON upload. |
| 2026-12-05 | Summary limited to 80 words in the project form. |
| 2026-12-05 | Every raised CRQ is tracked in a Changes register (link, summary, env, schedule, status). |
| 2026-12-05 | On-prem sites/zones: US Traditional (DMZ-1, DMZ-4), US Central (EZ1, EZ2, EZ3). On-prem is modelled as zones used by cloud use cases. |

## Open questions
1. **Summary length vs Smart IT**: Smart IT's Summary field is usually character-limited (often ~100
   chars). If so, use a short title for Summary and put the 80-word text at the top of Description.
2. **UC-6** is missing from the use-case list.
3. Confirm the **Azure use cases** (AZ-1…AZ-9) or replace them.
4. On-prem: do any zones (DMZ-1, DMZ-4, EZ1–EZ3) need their own rules or Excel fields?
5. Lists for **product type** and **shared services**.
6. Real **rule texts** for the four rule sets, and which use cases each applies to.
7. Per use case: steps, Excel template + column mapping, default change class per env.
8. Does **Description** replace **Business justification**, or are both needed?
9. **Smart IT field map**: record the codegen walkthrough (see 05).
10. Status refresh method for the Changes register (UI read vs approved XHR endpoints).
11. TAT and product UUID formats (placeholders used in TG-02 / TG-05).

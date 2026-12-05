# 01 — Overview

## Problem
Approved connectivity patterns (AWS, Azure, on-prem) are delivered through BMC Smart IT change records,
one per environment: **Dev → Stage → MTF → Prod**. Each change carries an Excel attachment with the
AWS/Azure details. Today everything is typed by hand into Smart IT and Excel, which causes small but
costly mistakes (wrong account in the wrong env, wrong dates, mismatched attachment, missing tags).

## Goal
One place to: capture the project once, pull cloud/on-prem details from inventories, check them against
rules, plan which changes are needed in which order, generate the Excel, fill the Smart IT form, verify
it, and track every CRQ raised.

## Non-goals (for now)
- Clicking Save/Submit in Smart IT (always the user).
- Calling the BMC REST API (not available to SSO-only users; see 05).
- Making infrastructure changes in AWS/Azure. Change Pilot prepares and tracks changes only.

## End-to-end flow
1. **Preparation** — create a project: program/product, tech assets, scope (envs, clouds, shared
   services), cloud accounts per env, summary/description.
2. **Discovery** — per environment, read inventories (AWS Inventory in OWL, Azure Inventory in OWL when
   built, on-prem JSON) and run local commands (DNS, port, route) from the laptop; evaluate rules.
3. **Plan** — derive work items per env from the use case + discovery; show the change sequence and
   gates; list prerequisites outside change records (firewall request, CAB).
4. **Raise per environment** — checks → generate Excel → fill Smart IT → read back and compare →
   user saves → CRQ captured with evidence.
5. **Track** — Changes register: all CRQs with link, summary, env, schedule, status; status refreshed
   from Smart IT. Closing an env's change unlocks the next env.

## Users
Single primary user (the owner) initially; designed so other engineers in the team can use it later.

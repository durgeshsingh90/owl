# 03 — Data model (draft)

Names are suggestions; align with OWL conventions. `*` = required.

```
Program 1─* Project
Project
  id*, code (PRJ-xxxx), name*, program_name*, product_name*, product_type*, product_id*, product_uuid*
  use_case_id* → UseCase
  reference (Jira/request), change_owner*, summary* (≤ 80 words), description*, business_justification
  envs_in_scope* [dev|stage|mtf|prod], clouds_in_scope* [aws|azure|onprem], shared_services [..]
  onprem_zones [ {site: us_traditional|us_central, zone: DMZ-1|DMZ-4|EZ1|EZ2|EZ3} ]
  status (draft|preparation|in_flight|completed), plan_locked_at, created_at, updated_at

TechAsset (Project 1─*)
  asset_id*, name*, owner_name*, uuid*, tat*  (TAT format rule TG-02)

CloudAccount (Project 1─*, one per env × cloud)
  env*, cloud*, account_or_subscription_id*, account_name, region*, network_id (VPC/VNet)
  source (aws_inventory|azure_inventory|manual), inventory_snapshot_id

UseCase  (approved pattern)
  code* (UC-1, AZ-1…), platform* (aws|azure|onprem), name*, description, also_involves
  status (approved|proposed|draft), steps [Step], excel_template_id, default_change_class per env,
  smartit_field_template (field → template string), rule_set_ids [..]

RuleSet 1─* Rule
  Rule: id* (TG-01), text*, type* (required|format|check|prerequisite|process_step),
        checked_at* (discovery|excel|before_raise|after_change), severity* (block|warn),
        example, expression (machine-checkable form, e.g. regex / JSON path / function name)

DiscoveryRun (Project × env)
  started_at, finished_at, inventory_snapshot_ids
  CheckResult: rule_id|check_name, status (pass|fail|needs_input|expected), observed_value,
               command, exit_code, output (local), marked_expected_by, reason

WorkItem (Project)
  name, why, team, per_env_state {dev: needed|exists|not_needed, …}

ChangeRecord (Project × env; history kept)
  env*, sequence_no, change_class, window_start*, window_end* (timezone-aware!),
  summary (rendered, prefixed [ENV]), description (rendered), excel_file, excel_sha256,
  crq_number, smartit_url, status (draft|filled|pending_approval|scheduled|implemented|closed|cancelled|failed),
  raised_at, status_refreshed_at, inventory_snapshot_ids, readback_report, evidence_dir

OnPremFile
  type* (dc_cidrs|firewall_zones|dns_forwarders|load_balancers|…), filename, uploaded_at,
  records, schema_valid, errors [..], replaces_id

InventorySnapshot
  source (aws|azure|onprem), synced_at, version/hash
```

Notes
- Change windows: store as timezone-aware; Smart IT may display in a different TZ (a mock mismatch
  in the design shows exactly this risk).
- Keep ChangeRecord history: cancelled CRQs remain; only one *open* CRQ per project+env.
- Gate: `ChangeRecord(env N).status == closed` (confirmed from Smart IT) before env N+1 can be raised.

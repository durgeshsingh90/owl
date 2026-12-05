# 04 — Approved patterns (use cases) and rules

## AWS use cases (from owner)
| Code | Use case | Also involves (draft) | Rule sets (draft link) |
|---|---|---|---|
| UC-1 | AWS account to outside AWS (Mastercard on-prem) — **egress** | On-prem firewall, DNS | Tag formats, Route 53 DNS |
| UC-2 | Outside AWS to AWS account — **ingress** | On-prem firewall | PrivateLink process, Tag formats |
| UC-3 | AWS VPC to VPC connectivity | — | PrivateLink process, Tag formats |
| UC-4 | Connectivity within VPC for dependencies | — | Tag formats |
| UC-5 | EKS fine-grained access policy | — | — |
| UC-6 | **Not defined** (missing from owner's list) | | |
| UC-7 | AWS account to Databricks account / other SaaS | SaaS provider | PrivateLink process, Route 53 DNS |
| UC-8 | Adding AWS to on-prem DNS forwarders | On-prem DNS | Route 53 DNS |
| UC-9 | AWS to Internet connectivity | Internet egress / proxy | Tag formats |

Per use case still to define: steps, Excel template + column mapping, Smart IT field template,
default change class per env, rule sets.

## Azure use cases (proposed, mirrors AWS — owner to confirm)
AZ-1 egress to on-prem · AZ-2 ingress · AZ-3 VNet to VNet · AZ-4 within VNet · AZ-5 AKS fine-grained
access · AZ-7 Databricks/SaaS · AZ-8 on-prem DNS forwarders · AZ-9 Internet. Numbering kept aligned
with AWS (gap at 6).

## On-prem locations
| Site | Zones |
|---|---|
| US Traditional | DMZ-1, DMZ-4 |
| US Central | EZ1, EZ2, EZ3 |

- A project picks the zones involved; cloud use cases that reach on-prem (UC-1, UC-2, UC-8 and Azure
  equivalents) use a zone as source or destination.
- In the design, the Patterns & rules "On-prem" tab lists these zones (not separate use cases).
- On-prem inventory JSON should carry `site` and `zone` on every record so discovery can filter by zone.
- Open: are zone-specific rules needed (e.g. allowed ports/firewall policy per DMZ/EZ)?

## Audit-readiness rule sets
Rule texts below are **starting drafts written during design, not Mastercard standards** — replace
with the real ones.

### PrivateLink connectivity process
- PL-01 Partner confirmed endpoint service name; our account is an allowed principal — Prerequisite · Discovery · Block
- PL-02 Endpoint subnets in ≥ 2 AZs — Check · Discovery · Block
- PL-03 SG allows only required port from approved CIDRs — Check · Before raise · Block
- PL-04 Private DNS enabled or Route 53 record per DNS rules — Check · Before raise · Warn
- PL-05 Connectivity test recorded as post-change evidence — Process step · After change · Warn

### AWS tag formats
- TG-01 Required tags on every new resource: `tat, product-uuid, env, owner, program` — Required · Excel + before raise · Block
- TG-02 `tat` matches a project tech asset (`TAT-[0-9]{4}` placeholder format) — Format · Block
- TG-03 `env` ∈ dev|stage|mtf|prod and equals the change env — Format · Block
- TG-04 Name tag `<product>-<env>-<resource>-<nn>` — Format · Excel · Warn
- TG-05 `product-uuid` equals project product UUID — Format · Block

### Route 53 DNS record format
- DN-01 Name `<service>.<env>.<private-domain>` — Format · Excel · Block
- DN-02 Only in that env's private hosted zone — Check · Before raise · Block
- DN-03 Alias/CNAME to endpoint DNS name, not an IP — Format · Excel · Block
- DN-04 60 ≤ TTL ≤ 300 — Format · Excel · Warn

### AWS read-only access for IDE
- ID-01 SSO read-only permission set; no IAM users/keys — Check · Before raise · Block
- ID-02 Requester ≠ approver — Prerequisite · Before raise · Block
- ID-03 Session ≤ 1h — Format · Excel · Warn
- ID-04 Explicit account IDs, no wildcards — Check · Excel · Block

## Rule engine requirements
- Rules are data (config/DB), not code; each has a machine-checkable `expression` where possible.
- Evaluate at the stage named in `checked_at`; `block` stops progress, `warn` needs acknowledgement.
- A failed check can be "marked expected" with a reason; that override is stored as evidence.

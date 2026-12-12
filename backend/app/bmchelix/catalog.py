"""Starting data: environments, on-prem zones, use cases and audit-readiness rule sets.

Seeded once into the database; after that the database is the source of truth and the
Patterns & rules page edits it. The rule texts are drafts written during design, not
Mastercard standards; they are marked as such until the owner replaces them.
"""

ENVS = ("dev", "stage", "mtf", "prod")
ENV_LABELS = {"dev": "Dev", "stage": "Stage", "mtf": "MTF", "prod": "Prod"}
CLOUDS = ("aws", "azure", "onprem")
CLOUD_LABELS = {"aws": "AWS", "azure": "Azure", "onprem": "On-prem"}

# On-prem sites and their zones.
ZONES = {
    "us_traditional": {"label": "US Traditional", "zones": ["DMZ-1", "DMZ-4"]},
    "us_central": {"label": "US Central", "zones": ["EZ1", "EZ2", "EZ3"]},
}


# Product types are not known yet; the form accepts free text until the owner supplies a list.
PRODUCT_TYPES: list[str] = []

CHANGE_STATUSES = ("pending_approval", "scheduled", "implemented", "closed", "cancelled", "failed")
OPEN_STATUSES = ("pending_approval", "scheduled", "implemented")

# code, platform, name, description, also involves, status, rule sets, reaches on-prem
USE_CASES = [
    ("UC-1", "aws", "Egress: AWS account to Mastercard on-prem",
     "Traffic leaving an AWS account to services outside AWS in Mastercard data centres.",
     "On-prem firewall, DNS", "approved", ["tags", "dns"], True),
    ("UC-2", "aws", "Ingress: outside AWS to AWS account",
     "Traffic from outside AWS, such as on-prem, into a service in an AWS account.",
     "On-prem firewall", "approved", ["privatelink", "tags"], True),
    ("UC-3", "aws", "VPC to VPC connectivity",
     "Connectivity between two AWS VPCs, in the same or different accounts.",
     "", "approved", ["privatelink", "tags"], False),
    ("UC-4", "aws", "Connectivity within a VPC for dependencies",
     "Access between components inside one VPC, such as app to database or cache.",
     "", "approved", ["tags"], False),
    ("UC-5", "aws", "EKS fine-grained access policy",
     "Scoped access to EKS clusters and namespaces for users and workloads.",
     "", "approved", [], False),
    ("UC-7", "aws", "AWS account to Databricks / other SaaS",
     "Private connectivity from an AWS account to Databricks or another SaaS provider.",
     "SaaS provider", "approved", ["privatelink", "dns"], False),
    ("UC-8", "aws", "Add AWS to on-prem DNS forwarders",
     "Make AWS private zones resolvable from on-prem through DNS forwarders.",
     "On-prem DNS", "approved", ["dns"], True),
    ("UC-9", "aws", "AWS to Internet connectivity",
     "Outbound internet access from an AWS account through the approved egress path.",
     "Internet egress / proxy", "approved", ["tags"], False),
    ("UC-10", "aws", "Firewall access request form",
     "Raised for every project: Connectivity Additions, User Authenticated Access (an AD group reaching an AWS API endpoint, a .sep record, on 443/TCP), Connectivity Decom / Removals, and the Egress section.",
     "On-prem firewall", "approved", [], True),
    ("AZ-1", "azure", "Egress: Azure subscription to Mastercard on-prem",
     "Traffic leaving an Azure subscription to services in Mastercard data centres.",
     "On-prem firewall, DNS", "proposed", ["tags"], True),
    ("AZ-2", "azure", "Ingress: outside Azure to Azure subscription",
     "Traffic from on-prem or other networks into a service in an Azure subscription.",
     "On-prem firewall", "proposed", ["tags"], True),
    ("AZ-3", "azure", "VNet to VNet connectivity",
     "Connectivity between two VNets, in the same or different subscriptions.",
     "", "proposed", ["tags"], False),
    ("AZ-4", "azure", "Connectivity within a VNet for dependencies",
     "Access between components inside one VNet, such as app to database.",
     "", "proposed", ["tags"], False),
    ("AZ-5", "azure", "AKS fine-grained access policy",
     "Scoped access to AKS clusters and namespaces for users and workloads.",
     "", "proposed", [], False),
    ("AZ-7", "azure", "Azure to Databricks / other SaaS",
     "Private connectivity from an Azure subscription to Databricks or another SaaS provider.",
     "SaaS provider", "proposed", [], False),
    ("AZ-8", "azure", "Add Azure to on-prem DNS forwarders",
     "Make Azure private DNS zones resolvable from on-prem through DNS forwarders.",
     "On-prem DNS", "proposed", [], True),
    ("AZ-9", "azure", "Azure to Internet connectivity",
     "Outbound internet access from an Azure subscription through the approved egress path.",
     "Internet egress / proxy", "proposed", ["tags"], False),
]

# id, name, kind, rules: (id, text, type, checked_at, severity, example)
RULE_SETS = [
    ("privatelink", "PrivateLink connectivity process", "process", [
        ("PL-01", "Partner confirmed the endpoint service name and our account is an allowed principal",
         "prerequisite", "discovery", "block", ""),
        ("PL-02", "Endpoint subnets are in at least 2 availability zones", "check", "discovery", "block", ""),
        ("PL-03", "Security group allows only the required port from approved CIDRs", "check", "before_raise", "block", ""),
        ("PL-04", "Private DNS enabled, or a Route 53 record created per the DNS rule set", "check", "before_raise", "warn", ""),
        ("PL-05", "Connectivity test recorded as post-change evidence", "process_step", "after_change", "warn", ""),
    ]),
    ("tags", "AWS tag formats", "format", [
        ("TG-01", "Every new resource has the required tags", "required", "before_raise", "block",
         "tat, product-uuid, env, owner, program"),
        ("TG-02", "TAT tag matches a tech asset in the project", "format", "before_raise", "block", "TAT-[0-9]{4}"),
        ("TG-03", "env tag matches the environment of the change", "format", "before_raise", "block",
         "env in dev | stage | mtf | prod"),
        ("TG-04", "Name tag follows the naming format", "format", "excel", "warn", "<product>-<env>-<resource>-<nn>"),
        ("TG-05", "product-uuid tag equals the project product UUID", "format", "before_raise", "block", "^[0-9a-f-]{36}$"),
    ]),
    ("dns", "Route 53 DNS record format", "format", [
        ("DN-01", "Record name follows the environment naming format", "format", "excel", "block",
         "<service>.<env>.<private-domain>"),
        ("DN-02", "Record is created only in the private hosted zone for that environment", "check", "before_raise", "block", ""),
        ("DN-03", "Record type is alias or CNAME to the endpoint DNS name, not an IP", "format", "excel", "block", ""),
        ("DN-04", "TTL within the allowed range", "format", "excel", "warn", "60 <= TTL <= 300"),
    ]),
    ("ide", "AWS read-only access for IDE", "process", [
        ("ID-01", "Access is through SSO with a read-only permission set, no IAM users or keys", "check", "before_raise", "block", ""),
        ("ID-02", "Requester and approver are different people", "prerequisite", "before_raise", "block", ""),
        ("ID-03", "Session duration does not exceed the allowed maximum", "format", "excel", "warn", "session <= 1h"),
        ("ID-04", "Access scope lists account IDs explicitly, no wildcards", "check", "excel", "block", ""),
    ]),
]

RULE_TYPES = ("required", "format", "check", "prerequisite", "process_step")
CHECKED_AT = ("discovery", "excel", "before_raise", "after_change")
SEVERITIES = ("block", "warn")

# On-prem JSON uploads: each kind's required fields (besides site and zone on every record).
ONPREM_KINDS = {
    "dc_cidrs": {"label": "Data centre CIDRs", "fields": ["cidr"]},
    "firewall_zones": {"label": "Firewall zones", "fields": ["name"]},
    "dns_forwarders": {"label": "DNS forwarders", "fields": ["ip"]},
    "load_balancers": {"label": "Load balancers", "fields": ["vip"]},
}

CHANGE_CLASSES = ("Standard", "Normal", "Emergency")

# Starting steps per use case, turned into a project's work items. Drafts: refine on Patterns & rules.
STEPS = {
    "UC-1": [("Security group egress rule to on-prem range", "Cloud engineering"), ("Route via transit gateway / Direct Connect", "Network"),
             ("On-prem firewall rule from AWS range", "Network"), ("DNS resolution for on-prem service", "Cloud engineering"),
             ("Post-change connectivity test", "Change owner")],
    "UC-2": [("Inbound path: load balancer or endpoint service", "Cloud engineering"), ("Security group ingress from on-prem range", "Cloud engineering"),
             ("On-prem firewall rule to AWS range", "Network"), ("Post-change connectivity test", "Change owner")],
    "UC-3": [("Interface endpoint or peering / TGW attachment", "Cloud engineering"), ("Security groups on both sides", "Cloud engineering"),
             ("Route tables", "Cloud engineering"), ("Private DNS record", "Cloud engineering"), ("Post-change connectivity test", "Change owner")],
    "UC-4": [("Security group rule between components", "Cloud engineering"), ("Network ACL check", "Cloud engineering"),
             ("Post-change connectivity test", "Change owner")],
    "UC-5": [("Access entry / RBAC role for the principal", "Platform"), ("Namespace-scoped role binding", "Platform"),
             ("Access test with the new role", "Change owner")],
    "UC-7": [("Interface endpoint to SaaS endpoint service", "Cloud engineering"), ("Security group for the endpoint", "Cloud engineering"),
             ("Private DNS record", "Cloud engineering"), ("SaaS side allow-list of our endpoint", "SaaS provider"),
             ("Post-change connectivity test", "Change owner")],
    "UC-8": [("Route 53 Resolver inbound endpoint", "Cloud engineering"), ("Conditional forwarders on on-prem DNS", "Network"),
             ("Resolution test from on-prem", "Change owner")],
    "UC-10": [("AD group allowed to the AWS API endpoint on the firewall", "Network"), ("Destination .sep record resolves from the user network", "Network"),
              ("Post-change access test with a member of the AD group", "Change owner")],
    "UC-9": [("Route via approved egress / proxy", "Network"), ("Security group egress to proxy", "Cloud engineering"),
             ("Proxy allow-list for destinations", "Security"), ("Post-change connectivity test", "Change owner")],
}

# Smart IT form fields, filled in order. Labels and locators are placeholders until the form is
# recorded (playwright codegen); edit them on Connections › Smart IT automation.
DEFAULT_FIELD_MAP = [
    {"key": "summary", "label": "Summary", "kind": "text", "locator": {"label": "Summary"}, "value": "{summary_env}", "readback": "exact"},
    {"key": "change_class", "label": "Class", "kind": "select", "locator": {"label": "Class"}, "value": "{change_class}", "readback": "exact", "optional": True},
    {"key": "start", "label": "Scheduled start", "kind": "date", "locator": {"label": "Scheduled Start Date"}, "value": "{window_start_smartit}", "readback": "exact", "optional": True},
    {"key": "end", "label": "Scheduled end", "kind": "date", "locator": {"label": "Scheduled End Date"}, "value": "{window_end_smartit}", "readback": "exact", "optional": True},
    {"key": "description", "label": "Notes / description", "kind": "textarea", "locator": {"label": "Notes"}, "value": "{description_env}", "readback": "exact"},
    {"key": "attachment", "label": "Excel attachment", "kind": "attachment", "locator": {"css": "input[type=file]"}, "value": "{excel_path}", "readback": "contains", "optional": True},
]
FIELD_KINDS = ("text", "textarea", "select", "dropdown", "typeahead", "date", "checkbox", "attachment")

DEFAULT_SETTINGS = {
    "smartit_url": "https://mastercard-smartit.onbmc.com/smartit/app/",
    "warn_days": 7,
    "block_days": 30,
    "summary_words": 80,
    "smartit_create_url": "https://mastercard-smartit.onbmc.com/smartit/app/#/create/changePV",
    "browser_channel": "chrome",
    "crq_wait_minutes": 20,
    "smartit_date_format": "%m/%d/%Y %I:%M %p",
    "field_map": DEFAULT_FIELD_MAP,
}

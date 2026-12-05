"""On-prem Inventory: on-prem service details (first: DCaaS Attestation Service), from uploaded JSON.

Each service's latest upload is the source of truth. Every upload is kept as a version with a
JSON copy on disk, and a re-upload is compared path by path with the current version before it
is saved, so nothing is added, changed or lost without being seen.
"""

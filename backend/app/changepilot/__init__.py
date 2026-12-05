"""Change Pilot: prepare, check and track BMC Smart IT change records for approved patterns.

Projects move one approved use case through Dev, Stage, MTF and Prod. Change Pilot keeps its
own SQLite database (data/change-pilot.db, or OWL_CHANGE_PILOT_DB_PATH), reads cloud details
from the AWS Inventory database, takes on-prem details from uploaded JSON files, and records
every change number raised. It never saves anything in Smart IT itself.
"""

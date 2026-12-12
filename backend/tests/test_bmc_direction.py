"""Ingress and egress on-prem scope per project, read by the use case's direction."""
import unittest

from app.bmchelix import direction

ING = {"services": ["api-gw"], "zones": [{"site": "us_central", "zone": "EZ1"}]}
EGR = {"services": ["dns", "api-gw"], "zones": [{"site": "us_traditional", "zone": "DMZ-1"}]}
P = {"ingress": ING, "egress": EGR, "onprem_services": [], "zones": []}


class DirectionTest(unittest.TestCase):
    def test_direction_comes_from_the_use_case_name(self):
        self.assertEqual(direction.of({"name": "Ingress: outside AWS to AWS account"}), "ingress")
        self.assertEqual(direction.of({"name": "Egress: AWS account to Mastercard on-prem"}), "egress")
        self.assertEqual(direction.of({"name": "Add AWS to on-prem DNS forwarders"}), "both")
        self.assertEqual(direction.of(None), "both")

    def test_each_use_case_reads_its_own_list(self):
        self.assertEqual(direction.relevant(P, {"name": "Ingress: x"}), ING)
        self.assertEqual(direction.relevant(P, {"name": "Egress: x"}), EGR)
        both = direction.relevant(P, {"name": "DNS"})
        self.assertEqual(both["services"], ["api-gw", "dns"])
        self.assertEqual(len(both["zones"]), 2)

    def test_old_projects_fall_back_to_their_single_list(self):
        old = {"onprem_services": ["x"], "zones": [{"site": "us_central", "zone": "EZ2"}]}
        self.assertEqual(direction.relevant(old, {"name": "Ingress: x"}), {"services": ["x"], "zones": old["zones"]})

"""NET-7: ``extract_port_mapping`` LLDP branch (switch name -> VMS mgmt_ip)."""

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from data_extractor import VastDataExtractor  # noqa: E402
from vnetmap_lldp_parser import VNetMapLLDPParser  # noqa: E402

_FIXTURE = Path(__file__).parent / "fixtures" / "vnetmap_lldp" / "onyx_show_mapping.txt"


@pytest.fixture(scope="module")
def lldp_result() -> Dict[str, Any]:
    parsed = VNetMapLLDPParser(str(_FIXTURE)).parse()
    assert parsed["switch_names"] == ["ACME-SW-01", "ACME-SW-02"]
    return parsed


def _raw(lldp_result: Dict[str, Any], switches: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "port_mapping_vnetmap": lldp_result,
        "switch_inventory": {"switches": switches},
        "cboxes": [],
        "dboxes": [],
        "cnodes": [],
        "dnodes": [],
        "eboxes": [],
    }


def _extract(lldp_result: Dict[str, Any], switches: List[Dict[str, Any]]) -> Dict[str, Any]:
    section = VastDataExtractor().extract_port_mapping(_raw(lldp_result, switches), use_vnetmap=True)
    assert section.status != "error", section.data
    return section.data


class TestLLDPSwitchResolution:
    def test_resolves_by_name(self, lldp_result):
        switches = [
            {"name": "acme-sw-01", "hostname": "x1", "mgmt_ip": "10.0.0.1"},
            {"name": "ACME-SW-02", "hostname": "x2", "mgmt_ip": "10.0.0.2"},
        ]
        data = _extract(lldp_result, switches)
        assert {e["switch_ip"] for e in data["port_map"]} == {"10.0.0.1", "10.0.0.2"}
        assert data["unregistered_switches"] == []

    def test_resolves_by_hostname(self, lldp_result):
        switches = [
            {"name": "leaf-a", "hostname": "ACME-SW-01", "mgmt_ip": "10.0.0.1"},
            {"name": "leaf-b", "hostname": "acme-sw-02", "mgmt_ip": "10.0.0.2"},
        ]
        data = _extract(lldp_result, switches)
        assert {e["switch_ip"] for e in data["port_map"]} == {"10.0.0.1", "10.0.0.2"}

    def test_resolves_with_domain_stripped(self, lldp_result):
        switches = [
            {"name": "acme-sw-01.example.com", "mgmt_ip": "10.0.0.1"},
            {"hostname": "ACME-SW-02.lab.example.com", "mgmt_ip": "10.0.0.2"},
        ]
        data = _extract(lldp_result, switches)
        assert {e["switch_ip"] for e in data["port_map"]} == {"10.0.0.1", "10.0.0.2"}

    def test_name_match_wins_over_hostname_match(self, lldp_result):
        switches = [
            {"name": "other", "hostname": "ACME-SW-01", "mgmt_ip": "10.0.0.9"},
            {"name": "ACME-SW-01", "hostname": "y", "mgmt_ip": "10.0.0.1"},
        ]
        rows, _ = VastDataExtractor()._resolve_lldp_switch_names(
            [{"switch_name": "ACME-SW-01", "switch_ip": "ACME-SW-01"}], switches
        )
        assert rows[0]["switch_ip"] == "10.0.0.1"

    def test_exact_hostname_beats_short_name_variant(self):
        switches = [
            {"name": "acme-sw-01.lab", "hostname": "x", "mgmt_ip": "10.0.0.9"},
            {"name": "leaf-a", "hostname": "acme-sw-01", "mgmt_ip": "10.0.0.1"},
        ]
        rows, _ = VastDataExtractor()._resolve_lldp_switch_names(
            [{"switch_name": "ACME-SW-01", "switch_ip": "ACME-SW-01"}], switches
        )
        assert rows[0]["switch_ip"] == "10.0.0.1"

    def test_unresolved_becomes_synthetic_switch(self, lldp_result):
        switches = [{"name": "ACME-SW-01", "mgmt_ip": "10.0.0.1"}]
        data = _extract(lldp_result, switches)

        assert data["unregistered_switches"] == [
            {
                "mgmt_ip": "ACME-SW-02",
                "hostname": "ACME-SW-02",
                "name": "ACME-SW-02",
                "discovered_via": "lldp",
                "registered_in_vms": False,
            }
        ]
        assert {e["switch_ip"] for e in data["port_map"]} == {"10.0.0.1", "ACME-SW-02"}
        assert not any(e["switch_designation"].startswith("SW?") for e in data["port_map"])

    def test_no_vms_switches_keeps_names(self, lldp_result):
        data = _extract(lldp_result, [])
        assert sorted(sw["name"] for sw in data["unregistered_switches"]) == ["ACME-SW-01", "ACME-SW-02"]
        assert data["total_connections"] == 8

    def test_parser_rows_not_mutated(self, lldp_result):
        _extract(lldp_result, [{"name": "ACME-SW-01", "mgmt_ip": "10.0.0.1"}])
        assert {r["switch_ip"] for r in lldp_result["topology"]} == {"ACME-SW-01", "ACME-SW-02"}

    def test_ip_names_are_not_domain_stripped(self):
        assert VastDataExtractor._switch_name_variants("10.0.0.1") == ["10.0.0.1"]
        assert VastDataExtractor._switch_name_variants("Sw1.Lab") == ["sw1.lab", "sw1"]
        assert VastDataExtractor._switch_name_variants("") == []


class TestLLDPSectionShape:
    def test_lldp_source_flags(self, lldp_result):
        data = _extract(lldp_result, [])
        assert data["available"] is True
        assert data["data_source"] == "lldp"
        assert data["ipl_connections"] == []
        assert data["isl_discovered"] is False

    def test_vnetmap_source_unchanged(self):
        vnetmap_result = {
            "available": True,
            "topology": [
                {
                    "node_ip": "172.16.1.1",
                    "node_hostname": "cn1",
                    "switch_ip": "10.0.0.1",
                    "port": "swp1",
                    "network": "A",
                    "interface": "ens1",
                    "mac": "aa:bb",
                }
            ],
            "lldp_neighbors": [],
        }
        section = VastDataExtractor().extract_port_mapping(
            _raw(vnetmap_result, [{"name": "sw1", "mgmt_ip": "10.0.0.1"}]), use_vnetmap=True
        )
        assert section.data["data_source"].startswith("vnetmap")
        assert section.data["isl_discovered"] is True
        assert section.data["unregistered_switches"] == []

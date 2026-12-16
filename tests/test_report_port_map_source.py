"""NET-7: report source line, unregistered-switch note, and LLDP switches in the diagram."""

import sys
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from report_builder import VastReportBuilder  # noqa: E402

_UNREGISTERED = {
    "mgmt_ip": "ACME-SW-02",
    "hostname": "ACME-SW-02",
    "name": "ACME-SW-02",
    "discovered_via": "lldp",
    "registered_in_vms": False,
}


def _lldp_port_mapping() -> Dict[str, Any]:
    row = {
        "node_hostname": "acme-cn1",
        "node_ip": "172.16.1.11",
        "switch_ip": "ACME-SW-02",
        "switch_hostname": "ACME-SW-02",
        "port": "Eth1/1/1",
        "interface": "ens1f0",
        "mac": "",
        "network": "A",
    }
    return {
        "available": True,
        "port_map": [row],
        "data_source": "lldp",
        "isl_discovered": False,
        "ipl_connections": [],
        "unregistered_switches": [dict(_UNREGISTERED)],
    }


def _texts(flowables: List[Any]) -> List[str]:
    return [f.getPlainText() for f in flowables if hasattr(f, "getPlainText")]


class TestPortMapSourceNotes:
    def test_lldp_source_and_unregistered_switch(self):
        assert VastReportBuilder._port_map_source_notes(_lldp_port_mapping()) == [
            "Source: LLDP from nodes (vnetmap_lldp.py); switch credentials not used.",
            "Switch not registered in VMS: ACME-SW-02",
        ]

    def test_vnetmap_source(self):
        notes = VastReportBuilder._port_map_source_notes({"data_source": "vnetmap (VAST Network Map Tool)"})
        assert notes == ["Source: vnetmap (VAST Network Map Tool)."]

    @pytest.mark.parametrize("data", [{}, {"data_source": "Unknown"}, {"data_source": ""}])
    def test_unknown_source_has_no_line(self, data):
        assert VastReportBuilder._port_map_source_notes(data) == []


class TestPortMappingSection:
    def test_lldp_section_has_source_note_and_topology_tables(self):
        content = VastReportBuilder()._create_port_mapping_section(_lldp_port_mapping(), switches=[])
        texts = _texts(content)
        assert "Source: LLDP from nodes (vnetmap_lldp.py); switch credentials not used." in texts
        assert "Switch not registered in VMS: ACME-SW-02" in texts
        assert any(t.startswith("Topology Discovery:") for t in texts)

    def test_switch_names_are_escaped(self):
        data = _lldp_port_mapping()
        data["unregistered_switches"] = [{"name": "<sw&1>", "mgmt_ip": "<sw&1>"}]
        texts = _texts(VastReportBuilder()._create_port_mapping_section(data, switches=[]))
        assert "Switch not registered in VMS: <sw&1>" in texts


class TestDiagramSwitches:
    def test_unregistered_switches_reach_the_diagram_only(self, tmp_path):
        builder = VastReportBuilder()
        builder.config.network_diagram["mode"] = "detailed"
        registered = {"name": "ACME-SW-01", "mgmt_ip": "10.0.0.1"}
        data = {
            "sections": {"port_mapping": {"data": _lldp_port_mapping()}},
            "hardware_inventory": {"switches": [registered], "cboxes": {}, "dboxes": {}},
        }
        gen = MagicMock()
        gen.generate.return_value = []
        with patch("network_diagram_v2.create_rack_centric_diagram_generator", return_value=gen), patch.object(
            builder, "_resolve_diagrams_dir", return_value=tmp_path
        ), patch("network_diagram.NetworkDiagramGenerator", side_effect=RuntimeError("skip compact")):
            content = builder._create_logical_network_diagram(data)

        switches = gen.generate.call_args.kwargs["hardware_data"]["switches"]
        assert switches == [registered, _UNREGISTERED]
        assert data["hardware_inventory"]["switches"] == [registered]
        assert "Switch not registered in VMS: ACME-SW-02" in _texts(content)

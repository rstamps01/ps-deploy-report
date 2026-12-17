"""NET-7: port-map source select posts vnetmap_source; config template carries the defaults."""

import re
import sys
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

REPORTER = ROOT / "frontend" / "templates" / "reporter.html"
ADVANCED_CONFIG = ROOT / "frontend" / "templates" / "advanced_config.html"
TEMPLATE = ROOT / "config" / "config.yaml.template"


def _function_body(source: str, name: str) -> str:
    start = re.search(rf"(?:async )?function {name}\(", source).start()
    nxt = re.compile(r"\n(?:async )?function ").search(source, start + 1)
    return source[start : nxt.start() if nxt else len(source)]


class TestReporterPage:
    def test_select_offers_three_sources(self):
        source = REPORTER.read_text()
        select = source[source.index('<select id="rptVnetmapSource"') :]
        select = select[: select.index("</select>")]
        assert re.findall(r'<option value="(\w+)"', select) == ["auto", "vnetmap", "lldp"]

    def test_generate_posts_source_and_enables_port_map_without_switch_password(self):
        body = _function_body(REPORTER.read_text(), "runReporterGenerate")
        assert "vnetmap_source: vnetmapSource" in body
        assert "var vnetmapSource = (sourceEl && runVnetmap) ? sourceEl.value : 'auto';" in body
        assert "creds.node_password && (creds.switch_password || (runVnetmap && vnetmapSource !== 'vnetmap'))" in body

    def test_test_suite_posts_source_and_hides_lldp_checkbox(self):
        source = REPORTER.read_text()
        start = _function_body(source, "startOneShot")
        assert start.count("vnetmap_source: oneShotVnetmapSource") == 2
        assert "selectedOps.indexOf('vnetmap') !== -1) ? osSourceEl.value : 'auto'" in start
        checklist = _function_body(source, "populateOneShotChecklist")
        assert "if (wf.id === 'vnetmap_lldp') return;" in checklist
        assert 'id="oneShotVnetmapSource"' in checklist

    def test_advanced_config_has_both_defaults(self):
        source = ADVANCED_CONFIG.read_text()
        assert 'data-key="advanced_operations.reporter_defaults.vnetmap_source"' in source
        assert 'data-key="advanced_operations.defaults.vnetmap_source"' in source

    def test_advanced_ops_checklist_defaults_lldp_off(self):
        source = (ROOT / "frontend" / "templates" / "advanced_ops.html").read_text()
        assert "CFG_DEFAULTS[wf.id] : wf.id !== 'vnetmap_lldp';" in source

    def test_advanced_ops_one_shot_sends_the_configured_source(self):
        source = (ROOT / "frontend" / "templates" / "advanced_ops.html").read_text()
        assert source.count("vnetmap_source: CFG_DEFAULTS.vnetmap_source || 'auto'") == 2


class TestConfigTemplate:
    def test_defaults_are_auto(self):
        adv = yaml.safe_load(TEMPLATE.read_text())["advanced_operations"]
        assert adv["reporter_defaults"]["vnetmap_source"] == "auto"
        assert adv["defaults"]["vnetmap_source"] == "auto"


class TestBackendPlumbing:
    def test_generate_form_passes_vnetmap_source(self):
        from app import create_flask_app

        app = create_flask_app()
        with patch("app.threading.Thread") as mock_thread:
            resp = app.test_client().post(
                "/generate", data={"cluster_ip": "10.0.0.1", "run_vnetmap": "1", "vnetmap_source": "lldp"}
            )
        assert resp.status_code == 200
        params = mock_thread.call_args.kwargs["args"][1]
        assert params["vnetmap_source"] == "lldp"
        assert params["run_vnetmap"] is True

    def test_generate_form_defaults_to_auto(self):
        from app import create_flask_app

        app = create_flask_app()
        with patch("app.threading.Thread") as mock_thread:
            app.test_client().post("/generate", data={"cluster_ip": "10.0.0.1"})
        assert mock_thread.call_args.kwargs["args"][1]["vnetmap_source"] == "auto"

    def test_oneshot_credentials_carry_source(self):
        from app import _extract_oneshot_credentials

        assert _extract_oneshot_credentials({"vnetmap_source": " lldp "})["vnetmap_source"] == "lldp"
        assert _extract_oneshot_credentials({})["vnetmap_source"] == "auto"
        assert _extract_oneshot_credentials({"vnetmap_source": None})["vnetmap_source"] == "auto"

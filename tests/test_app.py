"""
Tests for the Flask web UI application (src/app.py).

Covers every route: dashboard, generate, config, reports, SSE stream,
and helper functions — all without a real cluster or browser.
"""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from app import (
    create_flask_app,
    _list_reports,
    _read_config,
    _write_config,
    APP_VERSION,
    evaluate_auto_shutdown,
    _any_job_running,
    _teleport_api_remote_host,
    _DOC_REGISTRY,
    _rewrite_doc_links_in_html,
)


class TestTeleportApiRemoteHost(unittest.TestCase):
    """_teleport_api_remote_host resolves the API forward target for Teleport."""

    def test_routable_vip_is_forwarded_directly(self):
        self.assertEqual(_teleport_api_remote_host("10.84.214.5"), "10.84.214.5")

    def test_loopback_falls_back_to_node_loopback(self):
        self.assertEqual(_teleport_api_remote_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(_teleport_api_remote_host("127.0.0.2"), "127.0.0.1")

    def test_blank_and_localhost_fall_back(self):
        self.assertEqual(_teleport_api_remote_host(""), "127.0.0.1")
        self.assertEqual(_teleport_api_remote_host("localhost"), "127.0.0.1")
        self.assertEqual(_teleport_api_remote_host("  "), "127.0.0.1")


class TestFlaskAppFactory(unittest.TestCase):
    """Verify the Flask app is constructed correctly."""

    def test_create_app_returns_flask_instance(self):
        app = create_flask_app()
        self.assertEqual(app.name, "app")

    def test_app_has_secret_key(self):
        app = create_flask_app()
        self.assertIsNotNone(app.secret_key)

    def test_app_config_defaults(self):
        app = create_flask_app()
        self.assertIn("DEFAULT_OUTPUT_DIR", app.config)
        self.assertIn("CONFIG_PATH", app.config)
        self.assertFalse(app.config["JOB_RUNNING"])
        self.assertIsNone(app.config["JOB_RESULT"])

    def test_custom_config_passed_through(self):
        app = create_flask_app(config={"api": {"timeout": 99}})
        self.assertEqual(app.config["REPORT_CONFIG"]["api"]["timeout"], 99)


class TestDashboardRoute(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_dashboard_returns_200(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)

    def test_dashboard_contains_version(self):
        resp = self.client.get("/")
        self.assertIn(APP_VERSION.encode(), resp.data)

    def test_dashboard_contains_nav_links(self):
        resp = self.client.get("/")
        self.assertIn(b"Dashboard", resp.data)
        self.assertIn(b"Reporter", resp.data)
        self.assertIn(b"Results", resp.data)
        self.assertIn(b"Library", resp.data)
        self.assertIn(b"Docs", resp.data)

    def test_dashboard_quick_start_content(self):
        resp = self.client.get("/")
        self.assertIn(b"Quick Start", resp.data)
        self.assertIn(b"Before You Begin", resp.data)
        self.assertIn(b"vast_dayone_checklist_v1", resp.data)
        self.assertIn(b"Day-one checklist", resp.data)
        self.assertIn(b"Update Deployment Tools", resp.data)
        self.assertIn(b"Connection Settings", resp.data)
        self.assertIn(b"Run Report or Test Suite", resp.data)
        self.assertIn(b"Review", resp.data)
        self.assertIn(b"field-procedure", resp.data)

    def test_dashboard_status_api(self):
        resp = self.client.get("/api/dashboard/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("job_status", data)
        self.assertIn("job_active", data)
        self.assertIn("tools_cached", data)
        self.assertIn("tools_total", data)
        self.assertIn("profiles_count", data)
        self.assertIn("total_reports", data)
        self.assertFalse(data["job_active"])


class TestGenerateRoutes(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_generate_form_returns_200(self):
        resp = self.client.get("/generate")
        self.assertEqual(resp.status_code, 200)

    def test_generate_form_contains_cluster_field(self):
        resp = self.client.get("/generate")
        self.assertIn(b"cluster_ip", resp.data)

    def test_generate_post_missing_ip_returns_400(self):
        resp = self.client.post("/generate", data={"cluster_ip": ""})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)

    def test_generate_post_with_ip_starts_job(self):
        resp = self.client.post(
            "/generate",
            data={
                "cluster_ip": "10.0.0.1",
                "auth_method": "password",
                "username": "support",
                "password": "test",
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "started")

    def test_generate_post_rejects_concurrent_job(self):
        self.app.config["JOB_RUNNING"] = True
        resp = self.client.post("/generate", data={"cluster_ip": "10.0.0.1"})
        self.assertEqual(resp.status_code, 409)

    def test_generate_status_returns_json(self):
        resp = self.client.get("/generate/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("running", body)
        self.assertIn("result", body)

    def test_generate_status_reflects_job_result(self):
        self.app.config["JOB_RESULT"] = {"success": True, "pdf": "test.pdf"}
        resp = self.client.get("/generate/status")
        body = json.loads(resp.data)
        self.assertTrue(body["result"]["success"])


class TestGenerateAutofillCandidates(unittest.TestCase):
    """RM-13: the Reporter tile must thread ``use_default_creds`` through
    ``/generate`` so ``_run_report_job`` can expand the single UI
    ``switch_password`` into the full candidate list (UI -> config ->
    env -> built-in VAST/Cumulus defaults).  Without this, ``vnetmap``
    silently auth-fails on any switch using a different published
    default than the one typed in Connection Settings.
    """

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def _post_with(self, use_default_creds: bool):
        """POST to /generate with a captured-params thread patch; return
        the ``params`` dict handed to ``_run_report_job``."""
        captured = {}

        class _FakeThread:
            def __init__(self, target=None, args=(), **_kwargs):
                captured["target"] = target
                captured["args"] = args

            def start(self):
                captured["started"] = True

        form = {
            "cluster_ip": "10.0.0.1",
            "auth_method": "password",
            "username": "support",
            "password": "test",
            "switch_user": "cumulus",
            "switch_password": "UIpw!",
        }
        if use_default_creds:
            form["use_default_creds"] = "on"

        with patch("app.threading.Thread", _FakeThread):
            resp = self.client.post("/generate", data=form)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(captured.get("started"))
        _, params = captured["args"]
        return params

    def test_use_default_creds_on_flag_reaches_params(self):
        params = self._post_with(use_default_creds=True)
        self.assertTrue(params["use_default_creds"])
        self.assertEqual(params["switch_password"], "UIpw!")

    def test_use_default_creds_off_flag_reaches_params(self):
        params = self._post_with(use_default_creds=False)
        self.assertFalse(params["use_default_creds"])


class TestRM15SwitchPreProbe(unittest.TestCase):
    """RM-15: before ``_run_report_job`` hands off to ``VnetmapWorkflow``
    it must pre-probe switches using the resolved candidate list and
    build a ``switch_password_by_ip`` map — mirroring what
    ``OneShotRunner._validate_switch_ssh`` does for the Test Suite
    tile.  Without this map, ``VnetmapWorkflow`` falls back to the
    legacy single-``-p`` candidate sweep which cannot succeed on
    heterogeneous fleets (e.g. two leaves on ``Vastdata1!`` plus a
    spare on ``VastData1!``).

    These tests exercise the extracted helper
    ``_preprobe_switch_passwords_for_job`` directly so the contract is
    testable in isolation.  Call-site integration (feeding the map
    into ``vnetmap_creds["switch_password_by_ip"]`` and
    ``switch_ssh_config["password_by_ip"]``) is a trivial 2-line hand-off
    reviewed by eye.
    """

    def setUp(self):
        from app import _preprobe_switch_passwords_for_job  # noqa: F401 — import probe

        self._probe_helper_import_ok = True

    def _make_api_handler(self, switch_ips):
        """Build a MagicMock that quacks like ``VastAPIHandler`` for the
        purposes of the pre-probe (only ``get_switches_detail`` is
        consumed).  Returns a list of dicts with ``mgmt_ip`` fields
        matching how the real ``/api/switches/`` endpoint shapes its
        payload."""
        handler = MagicMock()
        handler.get_switches_detail.return_value = [{"mgmt_ip": ip} for ip in switch_ips]
        return handler

    def test_skipped_when_no_vnetmap_no_health_check(self):
        # Neither workflow needs per-switch credentials, so skip the
        # probe entirely — zero SSH round-trips, zero API calls.
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1", "10.0.0.2"])
        with patch("utils.switch_ssh_probe.build_switch_password_by_ip") as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={"switch_user": "cumulus"},
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=False,
                has_health_switch=False,
            )
        self.assertEqual(result, {})
        mock_build.assert_not_called()
        handler.get_switches_detail.assert_not_called()

    def test_probes_with_single_candidate(self):
        # A single candidate now engages the probe (changed from the earlier
        # ``< 2`` short-circuit).  Even on a homogeneous fleet this validates
        # the operator's Switch Password against every switch *before*
        # vnetmap runs, lets ``vnetmap.py --multiple-passwords`` target each
        # switch with its verified password, and — critically — surfaces a
        # clear credential error in the operator log when the switch rejects
        # the password, instead of vnetmap later failing with the opaque
        # "Unable to determine suitable switch API".
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1", "10.0.0.2"])
        fake_map = {"10.0.0.1": "only-one-pw", "10.0.0.2": "only-one-pw"}
        with patch(
            "utils.switch_ssh_probe.build_switch_password_by_ip",
            return_value=fake_map,
        ) as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={"switch_user": "cumulus"},
                switch_password_candidates=["only-one-pw"],
                has_vnetmap=True,
                has_health_switch=True,
            )
        self.assertEqual(result, fake_map)
        mock_build.assert_called_once()
        self.assertEqual(list(mock_build.call_args.kwargs["candidates"]), ["only-one-pw"])

    def test_skipped_when_empty_candidates(self):
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1"])
        with patch("utils.switch_ssh_probe.build_switch_password_by_ip") as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={"switch_user": "cumulus"},
                switch_password_candidates=[],
                has_vnetmap=True,
                has_health_switch=True,
            )
        self.assertEqual(result, {})
        mock_build.assert_not_called()

    def test_skipped_when_no_switches_found(self):
        # InfiniBand cluster or a VMS that hasn't registered its
        # switches yet — ``get_switches_detail`` returns ``[]``.  The
        # probe must short-circuit (not hang or error) and return an
        # empty map so the downstream workflow's Fast-path guard stays
        # deselected.
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler([])
        with patch("utils.switch_ssh_probe.build_switch_password_by_ip") as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={"switch_user": "cumulus"},
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=True,
                has_health_switch=True,
            )
        self.assertEqual(result, {})
        mock_build.assert_not_called()

    def test_probes_and_returns_map_when_vnetmap_and_candidates(self):
        # Happy path: Reporter tile has Autofill on with >=2 candidates
        # and vnetmap is selected.  The probe must run and return a
        # per-switch map.  Verify also that the proxy-jump kwargs
        # (cluster IP as bastion + node user/password) are forwarded.
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1", "10.0.0.2"])
        fake_map = {"10.0.0.1": "Vastdata1!", "10.0.0.2": "VastData1!"}

        with patch(
            "utils.switch_ssh_probe.build_switch_password_by_ip",
            return_value=fake_map,
        ) as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={
                    "cluster_ip": "10.0.0.254",
                    "switch_user": "cumulus",
                    "node_user": "vastdata",
                    "node_password": "node-pw",
                    "proxy_jump": True,
                },
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=True,
                has_health_switch=False,
            )

        self.assertEqual(result, fake_map)
        mock_build.assert_called_once()
        call_kwargs = mock_build.call_args.kwargs
        # The probe MUST see both switch IPs + both candidates.
        self.assertEqual(list(call_kwargs["switch_ips"]), ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(call_kwargs["switch_user"], "cumulus")
        self.assertEqual(
            list(call_kwargs["candidates"]),
            ["Vastdata1!", "VastData1!"],
        )
        # Proxy-jump wiring: cluster IP is the bastion when proxy_jump is enabled.
        self.assertEqual(call_kwargs.get("jump_host"), "10.0.0.254")
        self.assertEqual(call_kwargs.get("jump_user"), "vastdata")
        self.assertEqual(call_kwargs.get("jump_password"), "node-pw")

    def test_probes_when_only_health_switch_active(self):
        # vnetmap off but health-check Tier-3 wants switches —
        # HealthChecker benefits from the map too (it can skip its
        # in-process RM-13 probe when a pre-resolved map is supplied).
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1"])
        fake_map = {"10.0.0.1": "Vastdata1!"}

        with patch(
            "utils.switch_ssh_probe.build_switch_password_by_ip",
            return_value=fake_map,
        ) as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={
                    "cluster_ip": "10.0.0.254",
                    "switch_user": "cumulus",
                    "node_user": "vastdata",
                    "node_password": "node-pw",
                    "proxy_jump": True,
                },
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=False,
                has_health_switch=True,
            )

        self.assertEqual(result, fake_map)
        mock_build.assert_called_once()

    def test_proxy_jump_disabled_forwards_no_jump_host(self):
        # When proxy_jump is explicitly False, the probe runs direct
        # and the jump_host kwarg must NOT be populated — otherwise
        # operators on the same L2 domain as the switches would see a
        # bastion hop they don't need (and that may not even be
        # reachable).
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.0.0.1"])
        with patch(
            "utils.switch_ssh_probe.build_switch_password_by_ip",
            return_value={"10.0.0.1": "Vastdata1!"},
        ) as mock_build:
            _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={
                    "cluster_ip": "10.0.0.254",
                    "switch_user": "cumulus",
                    "node_user": "vastdata",
                    "node_password": "node-pw",
                    "proxy_jump": False,
                },
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=True,
                has_health_switch=False,
            )

        call_kwargs = mock_build.call_args.kwargs
        self.assertNotIn("jump_host", call_kwargs)

    def test_teleport_mode_jumps_through_forwarded_local_ssh_endpoint(self):
        # Teleport mode: the real cluster mgmt IP and the switches are NOT
        # reachable from the operator's machine — the only path to the
        # switches is a proxy-jump through the CNode whose sshd is forwarded
        # to 127.0.0.1:<ssh_port>.  If the probe jumped through ``cluster_ip``
        # (the legacy path) every probe would fail, leaving the map empty and
        # forcing vnetmap onto its single-``-p`` sweep — exactly the PDX02
        # "Unable to determine suitable switch API" failure.
        from app import _preprobe_switch_passwords_for_job

        handler = self._make_api_handler(["10.84.214.26", "10.84.214.27"])
        fake_map = {"10.84.214.26": "Vastdata1!", "10.84.214.27": "VastData1!"}
        with patch(
            "utils.switch_ssh_probe.build_switch_password_by_ip",
            return_value=fake_map,
        ) as mock_build:
            result = _preprobe_switch_passwords_for_job(
                api_handler=handler,
                params={
                    "cluster_ip": "10.84.214.5",
                    "switch_user": "cumulus",
                    "node_user": "vastdata",
                    "node_password": "node-pw",
                    "proxy_jump": True,
                    # Teleport tunnel set these to the forwarded local endpoint.
                    "ssh_host": "127.0.0.1",
                    "ssh_port": 49585,
                },
                switch_password_candidates=["Vastdata1!", "VastData1!"],
                has_vnetmap=True,
                has_health_switch=False,
            )

        self.assertEqual(result, fake_map)
        call_kwargs = mock_build.call_args.kwargs
        self.assertEqual(call_kwargs.get("jump_host"), "127.0.0.1")
        self.assertEqual(call_kwargs.get("jump_port"), 49585)
        self.assertEqual(call_kwargs.get("jump_user"), "vastdata")
        self.assertEqual(call_kwargs.get("jump_password"), "node-pw")

    def test_api_handler_failure_returns_empty_map(self):
        # /api/switches/ can fail for a host of reasons (VMS still
        # booting, tunnel flap, 401 in the middle of the job).  The
        # pre-probe must never abort the whole report — it swallows
        # the failure, returns an empty map, and the downstream
        # workflows fall back to their legacy paths.
        from app import _preprobe_switch_passwords_for_job

        handler = MagicMock()
        handler.get_switches_detail.side_effect = RuntimeError("VMS unreachable")
        result = _preprobe_switch_passwords_for_job(
            api_handler=handler,
            params={"switch_user": "cumulus", "proxy_jump": False},
            switch_password_candidates=["Vastdata1!", "VastData1!"],
            has_vnetmap=True,
            has_health_switch=True,
        )
        self.assertEqual(result, {})


class TestConfigRoutes(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.config_path = os.path.join(self.tmpdir, "config.yaml")
        self.template_path = os.path.join(self.tmpdir, "template.yaml")
        Path(self.config_path).write_text("api:\n  timeout: 30\n")
        Path(self.template_path).write_text("api:\n  timeout: 60\n")
        self.app.config["CONFIG_PATH"] = self.config_path
        self.app.config["CONFIG_TEMPLATE"] = self.template_path

    def test_config_page_returns_200(self):
        resp = self.client.get("/config")
        self.assertEqual(resp.status_code, 200)

    def test_config_page_shows_content(self):
        resp = self.client.get("/config")
        self.assertIn(b"timeout: 30", resp.data)

    def test_config_save_valid_yaml(self):
        resp = self.client.post("/config", data={"config_text": "api:\n  timeout: 99\n"})
        self.assertEqual(resp.status_code, 200)
        saved = Path(self.config_path).read_text()
        self.assertIn("timeout: 99", saved)

    def test_config_save_invalid_yaml_returns_400(self):
        resp = self.client.post("/config", data={"config_text": "{{bad yaml"})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("Invalid YAML", body["error"])

    def test_config_reset_restores_template(self):
        resp = self.client.post("/config/reset")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("timeout: 60", body["config_text"])
        saved = Path(self.config_path).read_text()
        self.assertIn("timeout: 60", saved)


class TestTeleportEndpoints(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.config_path = os.path.join(self.tmpdir, "config.yaml")
        Path(self.config_path).write_text("teleport:\n  tsh_path: ''\n")
        self.app.config["CONFIG_PATH"] = self.config_path

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_status_installed_via_config(self):
        with patch("utils.teleport_tunnel.discover_tsh", return_value="/usr/local/bin/tsh"):
            Path(self.config_path).write_text("teleport:\n  tsh_path: /usr/local/bin/tsh\n")
            resp = self.client.get("/api/teleport/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertTrue(body["installed"])
        self.assertEqual(body["source"], "config")
        self.assertEqual(body["tsh_path"], "/usr/local/bin/tsh")

    def test_status_installed_via_auto(self):
        # No configured path; auto-discovery finds one.
        def _disc(explicit=None):
            return None if explicit else "/opt/homebrew/bin/tsh"

        with patch("utils.teleport_tunnel.discover_tsh", side_effect=_disc):
            resp = self.client.get("/api/teleport/status")
        body = json.loads(resp.data)
        self.assertTrue(body["installed"])
        self.assertEqual(body["source"], "auto")

    def test_status_not_installed(self):
        with patch("utils.teleport_tunnel.discover_tsh", return_value=None):
            resp = self.client.get("/api/teleport/status")
        body = json.loads(resp.data)
        self.assertFalse(body["installed"])
        self.assertEqual(body["source"], "none")
        self.assertEqual(body["tsh_path"], "")

    def test_discover_found_persists_to_config(self):
        with patch("utils.teleport_tunnel.discover_tsh", return_value="/usr/local/bin/tsh"):
            resp = self.client.post("/api/teleport/discover", json={})
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertTrue(body["installed"])
        self.assertEqual(body["tsh_path"], "/usr/local/bin/tsh")
        saved = Path(self.config_path).read_text()
        self.assertIn("/usr/local/bin/tsh", saved)

    def test_discover_custom_path(self):
        def _disc(explicit=None):
            return "/custom/tsh" if explicit else None

        with patch("utils.teleport_tunnel.discover_tsh", side_effect=_disc):
            resp = self.client.post("/api/teleport/discover", json={"tsh_path": "/custom/tsh"})
        body = json.loads(resp.data)
        self.assertTrue(body["installed"])
        self.assertEqual(body["source"], "custom")
        self.assertEqual(body["tsh_path"], "/custom/tsh")

    def test_discover_not_found_does_not_persist_blank(self):
        Path(self.config_path).write_text("teleport:\n  tsh_path: /existing/tsh\n")
        with patch("utils.teleport_tunnel.discover_tsh", return_value=None):
            resp = self.client.post("/api/teleport/discover", json={})
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertFalse(body["installed"])
        # Existing saved value must remain untouched.
        saved = Path(self.config_path).read_text()
        self.assertIn("/existing/tsh", saved)


class TestReportsRoutes(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["DEFAULT_OUTPUT_DIR"] = self.tmpdir
        self.app.config["OUTPUT_DIRS"] = {self.tmpdir}
        self.pdf_name = "vast_asbuilt_report_test_20260304_120000.pdf"
        self.json_name = "vast_data_test_20260304_120000.json"
        (Path(self.tmpdir) / self.pdf_name).write_bytes(b"%PDF-fake")
        (Path(self.tmpdir) / self.json_name).write_text('{"test": true}')

    def test_reports_page_returns_200(self):
        resp = self.client.get("/reports")
        self.assertEqual(resp.status_code, 200)

    def test_reports_page_lists_files(self):
        resp = self.client.get("/reports")
        self.assertIn(self.pdf_name.encode(), resp.data)
        self.assertIn(self.json_name.encode(), resp.data)

    def test_reports_download(self):
        resp = self.client.get(f"/reports/download/{self.pdf_name}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"%PDF-fake", resp.data)

    def test_reports_view(self):
        resp = self.client.get(f"/reports/view/{self.json_name}")
        self.assertEqual(resp.status_code, 200)

    def test_reports_delete_existing(self):
        resp = self.client.post(f"/reports/delete/{self.pdf_name}")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse((Path(self.tmpdir) / self.pdf_name).exists())

    def test_reports_delete_missing_returns_404(self):
        resp = self.client.post("/reports/delete/nonexistent.pdf")
        self.assertEqual(resp.status_code, 404)


class TestVnetmapStatusEndpoint(unittest.TestCase):
    """GET /api/vnetmap-status must degrade gracefully and never 500.

    Regression guard for the "not all arguments converted during string
    formatting" warning observed in the field: the endpoint is a UI status
    probe and must always return a well-formed 200 JSON body regardless of the
    reports on disk (0, 1, or 2+ for the cluster).
    """

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["DEFAULT_OUTPUT_DIR"] = self.tmpdir
        self.app.config["OUTPUT_DIRS"] = {self.tmpdir}

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_report(self, name: str, cluster_ip: str, counts: Dict[str, int]) -> None:
        payload = {
            "cluster_ip": cluster_ip,
            "cluster_summary": {"name": "VAST-PI-01", "psnt": "VA24129237"},
            "hardware_inventory": {
                "cnodes": [{"mgmt_ip": f"10.0.0.{i}"} for i in range(counts.get("cnode_count", 0))],
                "dnodes": [{"mgmt_ip": f"10.0.1.{i}"} for i in range(counts.get("dnode_count", 0))],
                "switches": [{"mgmt_ip": f"10.0.2.{i}"} for i in range(counts.get("switch_count", 0))],
            },
        }
        (Path(self.tmpdir) / name).write_text(json.dumps(payload))

    def test_requires_cluster_ip(self):
        resp = self.client.get("/api/vnetmap-status")
        self.assertEqual(resp.status_code, 400)

    def test_no_reports_returns_wellformed_200(self):
        resp = self.client.get("/api/vnetmap-status?cluster_ip=10.6.160.5")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        for key in ("exists", "filename", "created_at", "hardware_changed", "change_summary", "recommended"):
            self.assertIn(key, data)
        self.assertFalse(data["exists"])
        self.assertFalse(data["hardware_changed"])

    def test_two_reports_hardware_change_detected(self):
        # Older then newer report for the same cluster IP with differing counts.
        self._write_report("vast_data_a_20260101_120000.json", "10.6.160.5", {"cnode_count": 14})
        self._write_report("vast_data_b_20260102_120000.json", "10.6.160.5", {"cnode_count": 15})
        resp = self.client.get("/api/vnetmap-status?cluster_ip=10.6.160.5")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["hardware_changed"])
        self.assertTrue(any("CNode" in s for s in data["change_summary"]))

    def test_cluster_ip_with_percent_is_safe(self):
        # A stray '%' in the query must not trip string formatting anywhere.
        resp = self.client.get("/api/vnetmap-status?cluster_ip=10.6.160.5%25")
        self.assertEqual(resp.status_code, 200)


class TestLibraryRoutes(unittest.TestCase):
    """TSE-1: Library page and API (GET /library, GET/POST/DELETE /api/library) with mocked _load_library/_save_library."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["LIBRARY_PATH"] = os.path.join(self.tmpdir, "device_library.json")
        self.app.config["USER_IMAGES_DIR"] = os.path.join(self.tmpdir, "images")
        Path(self.app.config["USER_IMAGES_DIR"]).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        import shutil

        if os.path.exists(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    @patch("app._load_library")
    @patch("app._get_builtin_devices")
    def test_library_page_returns_200(self, mock_builtin, mock_load):
        mock_builtin.return_value = {}
        mock_load.return_value = {}
        resp = self.client.get("/library")
        self.assertEqual(resp.status_code, 200)
        mock_load.assert_called_once_with(self.app.config["LIBRARY_PATH"])

    @patch("app._load_library")
    @patch("app._get_builtin_devices")
    def test_api_library_get_returns_merged_list(self, mock_builtin, mock_load):
        mock_builtin.return_value = {"builtin_1": {"type": "cbox", "height_u": 1}}
        mock_load.return_value = {"user_1": {"type": "dbox", "height_u": 2}}
        resp = self.client.get("/api/library")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertIsInstance(data, list)
        keys = [d["key"] for d in data]
        self.assertIn("builtin_1", keys)
        self.assertIn("user_1", keys)

    @patch("app._validate_image")
    @patch("app._save_library")
    @patch("app._load_library")
    def test_api_library_post_adds_entry(self, mock_load, mock_save, mock_validate):
        mock_load.return_value = {}
        mock_validate.return_value = None
        resp = self.client.post(
            "/api/library",
            data={"key": "my_device", "type": "cbox", "height_u": "1", "description": "Test"},
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "added")
        self.assertEqual(body["key"], "my_device")
        mock_save.assert_called_once()
        call_lib = mock_save.call_args[0][1]
        self.assertIn("my_device", call_lib)
        self.assertEqual(call_lib["my_device"]["type"], "cbox")
        self.assertEqual(call_lib["my_device"]["height_u"], 1)

    @patch("app._validate_image")
    @patch("app._save_library")
    @patch("app._load_library")
    def test_api_library_post_missing_key_returns_400(self, mock_load, mock_save, mock_validate):
        mock_load.return_value = {}
        resp = self.client.post("/api/library", data={"type": "cbox"})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        mock_save.assert_not_called()

    @patch("app._save_library")
    @patch("app._load_library")
    def test_api_library_delete_removes_entry(self, mock_load, mock_save):
        mock_load.return_value = {"user_device": {"type": "cbox", "height_u": 1}}
        resp = self.client.delete("/api/library/user_device")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "deleted")
        self.assertEqual(body["key"], "user_device")
        mock_save.assert_called_once()
        call_lib = mock_save.call_args[0][1]
        self.assertNotIn("user_device", call_lib)

    @patch("app._load_library")
    def test_api_library_delete_missing_returns_404(self, mock_load):
        mock_load.return_value = {}
        resp = self.client.delete("/api/library/nonexistent")
        self.assertEqual(resp.status_code, 404)
        body = json.loads(resp.data)
        self.assertIn("error", body)


class TestGenerateCancel(unittest.TestCase):
    """TSE-2: POST /generate/cancel — no job vs job running."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_generate_cancel_no_job_returns_200_no_job(self):
        self.assertFalse(self.app.config["JOB_RUNNING"])
        resp = self.client.post("/generate/cancel")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "no_job")

    def test_generate_cancel_job_running_accepts_cancel(self):
        self.app.config["JOB_RUNNING"] = True
        resp = self.client.post("/generate/cancel")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "cancelled")
        self.assertFalse(self.app.config["JOB_RUNNING"])
        self.assertFalse(self.app.config["JOB_RESULT"]["success"])
        self.assertIn("cancelled", self.app.config["JOB_RESULT"]["error"].lower())


class TestReportsDirsRoutes(unittest.TestCase):
    """TSE-3: GET /reports/dirs and POST /reports/dirs (output-dir behavior)."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["DEFAULT_OUTPUT_DIR"] = self.tmpdir
        self.app.config["OUTPUT_DIRS"] = {self.tmpdir}

    def tearDown(self):
        import shutil

        if os.path.exists(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_reports_dirs_get_returns_current_dir(self):
        resp = self.client.get("/reports/dirs")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["dir"], self.tmpdir)

    def test_reports_dirs_post_valid_path_updates_config(self):
        other_dir = tempfile.mkdtemp()
        try:
            resp = self.client.post(
                "/reports/dirs",
                json={"dir": other_dir},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.data)
            self.assertEqual(body["status"], "updated")
            self.assertEqual(body["dir"], str(Path(other_dir).resolve()))
            self.assertEqual(self.app.config["DEFAULT_OUTPUT_DIR"], str(Path(other_dir).resolve()))
            self.assertIn(str(Path(other_dir).resolve()), self.app.config["OUTPUT_DIRS"])
        finally:
            if os.path.exists(other_dir):
                import shutil

                shutil.rmtree(other_dir, ignore_errors=True)

    def test_reports_dirs_post_empty_dir_returns_400(self):
        resp = self.client.post("/reports/dirs", json={"dir": ""}, content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)

    def test_reports_dirs_post_nonexistent_dir_returns_400(self):
        resp = self.client.post(
            "/reports/dirs",
            json={"dir": "/nonexistent/path/12345"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)


class TestApiDiscover(unittest.TestCase):
    """TSE-4: POST /api/discover — mocked create_vast_api_handler + RackDiagram (read-only: auth + get_racks + get_switch_inventory)."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["CONFIG_PATH"] = os.path.join(self.tmpdir, "config.yaml")
        Path(self.app.config["CONFIG_PATH"]).write_text("api:\n  timeout: 30\n")

    def tearDown(self):
        import shutil

        if os.path.exists(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_api_discover_missing_cluster_ip_returns_400(self):
        resp = self.client.post(
            "/api/discover",
            json={},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        self.assertIn("Cluster IP", body["error"])

    @patch("socket.create_connection")
    @patch("rack_diagram.RackDiagram")
    @patch("api_handler.create_vast_api_handler")
    def test_api_discover_auth_failure_returns_401(self, mock_create_handler, mock_rack_diagram, mock_socket):
        mock_socket.return_value = MagicMock()
        mock_handler = MagicMock()
        mock_handler.authenticate.return_value = False
        mock_create_handler.return_value = mock_handler

        resp = self.client.post(
            "/api/discover",
            json={"cluster_ip": "10.0.0.1", "username": "u", "password": "p"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 401)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        mock_handler.authenticate.assert_called_once()
        mock_handler.get_racks.assert_not_called()
        mock_handler.close.assert_not_called()

    @patch("socket.create_connection")
    @patch("rack_diagram.RackDiagram")
    @patch("api_handler.create_vast_api_handler")
    def test_api_discover_success_returns_racks_and_switches(self, mock_create_handler, mock_rack_diagram, mock_socket):
        mock_socket.return_value = MagicMock()
        mock_handler = MagicMock()
        mock_handler.authenticate.return_value = True
        mock_handler.get_racks.return_value = [
            {"id": 1, "name": "Rack-A", "number_of_units": 42},
            {"id": 2, "name": "Rack-B", "number_of_units": 42},
        ]
        mock_handler.get_switch_inventory.return_value = {
            "switches": [
                {"name": "SW1", "model": "msn3700", "serial": "S1"},
                {"name": "SW2", "model": "arista_7050", "serial": "S2"},
            ],
        }
        mock_create_handler.return_value = mock_handler

        mock_rd_instance = MagicMock()
        mock_rd_instance._get_device_height_units.side_effect = lambda m: 1 if "msn" in m else 2
        mock_rack_diagram.return_value = mock_rd_instance

        resp = self.client.post(
            "/api/discover",
            json={"cluster_ip": "10.0.0.1", "username": "u", "password": "p"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("racks", body)
        self.assertIn("switches", body)
        self.assertEqual(len(body["racks"]), 2)
        self.assertEqual(len(body["switches"]), 2)
        # Each switch carries a stable id, mgmt_ip, and disambiguated display_name.
        for sw in body["switches"]:
            self.assertIn("mgmt_ip", sw)
            self.assertIn("switch_id", sw)
            self.assertIn("display_name", sw)
        mock_handler.get_racks.assert_called_once()
        mock_handler.get_switch_inventory.assert_called_once()
        mock_handler.close.assert_called_once()

    @patch("socket.create_connection")
    @patch("rack_diagram.RackDiagram")
    @patch("api_handler.create_vast_api_handler")
    def test_api_discover_duplicate_named_switches_get_distinct_ids(
        self, mock_create_handler, mock_rack_diagram, mock_socket
    ):
        """Two switches sharing a name remain distinct (by mgmt_ip) with (a)/(b) labels."""
        mock_socket.return_value = MagicMock()
        mock_handler = MagicMock()
        mock_handler.authenticate.return_value = True
        mock_handler.get_racks.return_value = [{"id": 1, "name": "Rack-A", "number_of_units": 42}]
        mock_handler.get_switch_inventory.return_value = {
            "switches": [
                {"name": "Spine-B", "model": "msn3700", "serial": "S1", "mgmt_ip": "10.84.214.29"},
                {"name": "Spine-B", "model": "msn3700", "serial": "S2", "mgmt_ip": "10.84.214.28"},
            ],
        }
        mock_create_handler.return_value = mock_handler

        mock_rd_instance = MagicMock()
        mock_rd_instance._get_device_height_units.side_effect = lambda m: 1
        mock_rack_diagram.return_value = mock_rd_instance

        resp = self.client.post(
            "/api/discover",
            json={"cluster_ip": "10.0.0.1", "username": "u", "password": "p"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        switches = body["switches"]
        self.assertEqual(len(switches), 2)
        ids = {sw["switch_id"] for sw in switches}
        self.assertEqual(ids, {"10.84.214.28", "10.84.214.29"})
        displays = {sw["switch_id"]: sw["display_name"] for sw in switches}
        # (a) goes to the lower mgmt_ip (.28), (b) to .29.
        self.assertEqual(displays["10.84.214.28"], "Spine-B (a)")
        self.assertEqual(displays["10.84.214.29"], "Spine-B (b)")


class TestProfilesRoutes(unittest.TestCase):
    """TSE-6: GET/POST /profiles and DELETE /profiles/<name> with mocked _load_profiles/_save_profiles."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["PROFILES_PATH"] = os.path.join(self.tmpdir, "cluster_profiles.json")

    def tearDown(self):
        import shutil

        if os.path.exists(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    @patch("app._load_profiles")
    def test_profiles_get_returns_200_and_json(self, mock_load):
        mock_load.return_value = {}
        resp = self.client.get("/profiles")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertIsInstance(data, dict)
        mock_load.assert_called_once_with(self.app.config["PROFILES_PATH"])

    @patch("app._load_profiles")
    def test_profiles_get_returns_saved_profiles(self, mock_load):
        mock_load.return_value = {"profile1": {"cluster_ip": "10.0.0.1"}}
        resp = self.client.get("/profiles")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertIn("profile1", data)
        self.assertEqual(data["profile1"]["cluster_ip"], "10.0.0.1")

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_profiles_post_requires_name(self, mock_load, mock_save):
        mock_load.return_value = {}
        resp = self.client.post(
            "/profiles",
            json={"cluster_ip": "10.0.0.1"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        self.assertIn("name", body["error"].lower())
        mock_save.assert_not_called()

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_profiles_post_success(self, mock_load, mock_save):
        mock_load.return_value = {}
        resp = self.client.post(
            "/profiles",
            json={
                "name": "my-cluster",
                "cluster_ip": "10.0.0.5",
                "auth_method": "password",
                "username": "admin",
            },
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body.get("status"), "saved")
        self.assertEqual(body.get("name"), "my-cluster")
        mock_save.assert_called_once()
        call_profiles = mock_save.call_args[0][1]
        self.assertIn("my-cluster", call_profiles)
        self.assertEqual(call_profiles["my-cluster"]["cluster_ip"], "10.0.0.5")

    @patch("app._load_profiles")
    def test_profiles_delete_not_found_returns_404(self, mock_load):
        mock_load.return_value = {}
        resp = self.client.delete("/profiles/nonexistent")
        self.assertEqual(resp.status_code, 404)
        body = json.loads(resp.data)
        self.assertIn("error", body)

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_profiles_delete_success(self, mock_load, mock_save):
        mock_load.return_value = {"to-delete": {"cluster_ip": "10.0.0.1"}}
        resp = self.client.delete("/profiles/to-delete")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body.get("status"), "deleted")
        mock_save.assert_called_once()
        call_profiles = mock_save.call_args[0][1]
        self.assertNotIn("to-delete", call_profiles)


class TestShutdown(unittest.TestCase):
    """TSE-7: POST /shutdown returns 200 and status (shutdown is mocked to avoid process exit)."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    @patch("app.os._exit")
    def test_shutdown_returns_200_and_status(self, mock_os_exit):
        resp = self.client.post("/shutdown")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body.get("status"), "shutting_down")
        mock_os_exit.assert_called_once_with(0)


class TestDocsRoutes(unittest.TestCase):
    """Docs page and doc content; internal .md links are rewritten to /docs#<doc_id>."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_docs_page_returns_200(self):
        resp = self.client.get("/docs")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Documentation", resp.data)

    def test_docs_content_returns_200_for_valid_id(self):
        resp = self.client.get("/docs/content/installation")
        self.assertEqual(resp.status_code, 200)

    def test_docs_content_returns_404_for_invalid_id(self):
        resp = self.client.get("/docs/content/nonexistent-doc-id")
        self.assertEqual(resp.status_code, 404)

    def test_docs_content_rewrites_internal_md_links(self):
        # A raw .md href would 404 in the Docs tab, which serves rendered HTML by
        # registry id rather than by file path.
        resp = self.client.get("/docs/content/update")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'href="/docs#installation"', resp.data)
        self.assertNotIn(b'href="INSTALLATION-GUIDE.md"', resp.data)

    def test_unregistered_md_link_falls_back_to_github(self):
        # README links to repository files that are deliberately not bundled in
        # the app; left alone they render as hrefs that 404 in the Docs tab.
        html = _rewrite_doc_links_in_html('<a href="docs/TODO-ROADMAP.md">Roadmap</a>')
        self.assertIn('href="https://github.com/rstamps01/ps-deploy-report/blob/main/docs/TODO-ROADMAP.md"', html)

    def test_external_links_are_left_alone(self):
        html = _rewrite_doc_links_in_html('<a href="https://example.com/thing.md">x</a>')
        self.assertIn('href="https://example.com/thing.md"', html)

    def test_no_registered_doc_leaves_a_dead_relative_link(self):
        """Rewriting is only useful if it covers every doc, not just the one above."""
        for doc in _DOC_REGISTRY:
            resp = self.client.get(f"/docs/content/{doc['id']}")
            with self.subTest(doc=doc["id"]):
                self.assertEqual(resp.status_code, 200)
                hrefs = re.findall(rb'<a\s+href="([^"]*)"', resp.data)
                relative = [h for h in hrefs if not h.startswith((b"http", b"#", b"/docs#", b"mailto:"))]
                self.assertEqual(relative, [], f"{doc['id']} has unresolvable relative links")


class TestSSEStream(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_stream_logs_returns_event_stream(self):
        resp = self.client.get("/stream/logs")
        self.assertTrue(resp.content_type.startswith("text/event-stream"))


class TestHealthRoutes(unittest.TestCase):

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    def test_health_page_loads(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)

    def test_health_run_missing_ip(self):
        resp = self.client.post("/health/run", data={"cluster_ip": ""})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("message", body)

    def test_health_run_already_running(self):
        self.app.config["HEALTH_JOB_RUNNING"] = True
        resp = self.client.post("/health/run", data={"cluster_ip": "10.0.0.1"})
        self.assertEqual(resp.status_code, 409)

    def test_health_status_no_job(self):
        resp = self.client.get("/health/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertFalse(body["running"])

    def test_health_cancel_no_job(self):
        resp = self.client.post("/health/cancel")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "no_job")

    def test_health_results_no_data(self):
        resp = self.client.get("/health/results")
        self.assertEqual(resp.status_code, 404)


class TestHelperFunctions(unittest.TestCase):

    def test_list_reports_empty_dir(self):
        with tempfile.TemporaryDirectory() as d:
            result = _list_reports([d])
            self.assertEqual(result, [])

    def test_list_reports_nonexistent_dir(self):
        result = _list_reports(["/nonexistent/path"])
        self.assertEqual(result, [])

    def test_list_reports_with_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "vast_asbuilt_report_a.pdf").write_bytes(b"fake")
            (Path(d) / "vast_data_b.json").write_text("{}")
            (Path(d) / "random.txt").write_text("ignored")
            (Path(d) / "other.pdf").write_bytes(b"ignored")
            result = _list_reports([d])
            names = [r["name"] for r in result]
            self.assertIn("vast_asbuilt_report_a.pdf", names)
            self.assertIn("vast_data_b.json", names)
            self.assertNotIn("random.txt", names)
            self.assertNotIn("other.pdf", names)

    def test_list_reports_sorted_newest_first(self):
        with tempfile.TemporaryDirectory() as d:
            old_path = Path(d) / "vast_asbuilt_report_old.pdf"
            new_path = Path(d) / "vast_asbuilt_report_new.pdf"
            old_path.write_bytes(b"old")
            new_path.write_bytes(b"new")
            os.utime(old_path, (1_000_000, 1_000_000))
            result = _list_reports([d])
            self.assertEqual(result[0]["name"], "vast_asbuilt_report_new.pdf")

    def test_read_config_missing_file(self):
        result = _read_config("/does/not/exist.yaml")
        self.assertIn("not found", result)

    def test_read_write_config_roundtrip(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write("original")
            path = f.name
        try:
            _write_config(path, "updated: true\n")
            result = _read_config(path)
            self.assertIn("updated: true", result)
        finally:
            os.unlink(path)


class TestProfileMergeSave(unittest.TestCase):
    """Tests for profile merge-save behavior (POST /profiles)."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()
        self.tmpdir = tempfile.mkdtemp()
        self.app.config["PROFILES_PATH"] = os.path.join(self.tmpdir, "profiles.json")

    def tearDown(self):
        import shutil

        if os.path.exists(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_save_preserves_existing_fields(self, mock_load, mock_save):
        mock_load.return_value = {
            "my-cluster": {
                "cluster_ip": "10.0.0.1",
                "auth_method": "password",
                "username": "admin",
                "password": "secret",
                "token": "",
                "output_dir": "/tmp/reports",
                "enable_port_mapping": True,
                "switch_user": "cumulus",
                "switch_password": "sw_pass",
                "node_user": "vastdata",
                "node_password": "nd_pass",
                "vip_pool": "main",
                "switch_placement": "auto",
                "use_default_creds": True,
            }
        }
        resp = self.client.post(
            "/profiles",
            json={"name": "my-cluster", "cluster_ip": "10.0.0.99"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        mock_save.assert_called_once()
        profile = mock_save.call_args[0][1]["my-cluster"]
        self.assertEqual(profile["cluster_ip"], "10.0.0.99")
        self.assertEqual(profile["username"], "admin")
        self.assertEqual(profile["password"], "secret")
        self.assertEqual(profile["switch_user"], "cumulus")
        self.assertEqual(profile["switch_password"], "sw_pass")
        self.assertTrue(profile["enable_port_mapping"])

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_save_normalizes_api_token_to_token(self, mock_load, mock_save):
        mock_load.return_value = {}
        resp = self.client.post(
            "/profiles",
            json={"name": "tok-cluster", "cluster_ip": "10.0.0.5", "api_token": "my_api_token_123"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        mock_save.assert_called_once()
        profile = mock_save.call_args[0][1]["tok-cluster"]
        self.assertEqual(profile["token"], "my_api_token_123")
        self.assertNotIn("api_token", profile)

    @patch("app._save_profiles")
    @patch("app._load_profiles")
    def test_save_applies_defaults_for_new_profile(self, mock_load, mock_save):
        mock_load.return_value = {}
        resp = self.client.post(
            "/profiles",
            json={"name": "new-cluster", "cluster_ip": "10.0.0.10"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        mock_save.assert_called_once()
        profile = mock_save.call_args[0][1]["new-cluster"]
        self.assertEqual(profile["cluster_ip"], "10.0.0.10")
        self.assertEqual(profile["auth_method"], "password")
        self.assertEqual(profile["switch_user"], "cumulus")
        self.assertEqual(profile["node_user"], "vastdata")
        self.assertEqual(profile["vip_pool"], "main")
        self.assertTrue(profile["use_default_creds"])

    def test_save_without_name_returns_error(self):
        resp = self.client.post(
            "/profiles",
            json={"cluster_ip": "10.0.0.1"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        self.assertIn("name", body["error"].lower())


class TestAdvancedOpsRoutes(unittest.TestCase):
    """Tests for Advanced Operations endpoints (/advanced-ops/*)."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    def test_advanced_ops_page_requires_dev_mode(self):
        app = create_flask_app()
        client = app.test_client()
        resp = client.get("/advanced-ops")
        self.assertEqual(resp.status_code, 403)
        body = json.loads(resp.data)
        self.assertIn("Developer Mode required", body["error"])

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_workflows_list_returns_json(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_mgr.get_workflows.return_value = [
            {"id": "vnetmap", "name": "VAST vnetmap", "description": "Test", "step_count": 7, "enabled": True}
        ]
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.get("/advanced-ops/workflows")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("workflows", body)
        self.assertEqual(len(body["workflows"]), 1)
        self.assertEqual(body["workflows"][0]["id"], "vnetmap")

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_start_workflow_missing_id_returns_error(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_mgr.is_running.return_value = False
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.post("/advanced-ops/start", data={})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        self.assertIn("workflow_id", body["error"])

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_run_step_missing_step_id_returns_error(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.post("/advanced-ops/run-step", data={})
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.data)
        self.assertIn("error", body)
        self.assertIn("step_id", body["error"])

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_cancel_when_not_running(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_mgr.cancel.return_value = False
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.post("/advanced-ops/cancel")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "no_workflow")

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_reset_clears_state(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.post("/advanced-ops/reset")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["status"], "reset")
        mock_mgr.reset.assert_called_once()

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_status_returns_json(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_mgr.get_current_state.return_value = None
        mock_mgr.is_running.return_value = False
        mock_get_mgr.return_value = mock_mgr
        resp = self.client.get("/advanced-ops/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("state", body)
        self.assertIn("running", body)
        self.assertFalse(body["running"])


class TestAdvancedOpsToolRoutes(unittest.TestCase):
    """Tests for tool management and bundle routes under /advanced-ops/."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    @patch("tool_manager.ToolManager")
    def test_list_tools_returns_json(self, mock_tm_cls):
        mock_tm = MagicMock()
        mock_tm.get_all_tools_info.return_value = [{"name": "vnetmap.py", "cached": False}]
        mock_tm_cls.return_value = mock_tm
        resp = self.client.get("/advanced-ops/tools")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("tools", body)
        self.assertEqual(len(body["tools"]), 1)

    @patch("advanced_ops.get_advanced_ops_manager")
    @patch("tool_manager.ToolManager")
    def test_update_tools_triggers_download(self, mock_tm_cls, mock_get_mgr):
        mock_get_mgr.return_value = MagicMock()
        mock_tm = MagicMock()
        mock_tm.update_all_tools.return_value = {"updated": 3, "failed": 0}
        mock_tm_cls.return_value = mock_tm
        resp = self.client.post("/advanced-ops/tools/update")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["updated"], 3)
        mock_tm.update_all_tools.assert_called_once()

    @patch("tool_manager.ToolManager")
    def test_api_tools_status_returns_summary(self, mock_tm_cls):
        mock_tm = MagicMock()
        mock_tm.get_tools_status.return_value = {
            "tools": [],
            "total": 4,
            "cached": 0,
            "missing": 4,
            "stale": 0,
            "needs_attention": True,
            "warn_days": 10,
        }
        mock_tm_cls.return_value = mock_tm
        resp = self.client.get("/api/tools/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertTrue(body["needs_attention"])
        self.assertEqual(body["total"], 4)
        self.assertEqual(body["warn_days"], 10)

    @patch("advanced_ops.get_advanced_ops_manager")
    @patch("tool_manager.ToolManager")
    def test_api_tools_update_runs_and_returns_status(self, mock_tm_cls, mock_get_mgr):
        mock_get_mgr.return_value = MagicMock()
        mock_tm = MagicMock()
        mock_tm.update_all_tools.return_value = {"success": True, "updated": 4, "failed": 0, "tools": {}}
        mock_tm.get_tools_status.return_value = {"needs_attention": False, "missing": 0, "stale": 0}
        mock_tm_cls.return_value = mock_tm
        resp = self.client.post("/api/tools/update")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["updated"], 4)
        self.assertIn("status", body)
        self.assertFalse(body["status"]["needs_attention"])
        mock_tm.update_all_tools.assert_called_once()

    @patch("advanced_ops.get_advanced_ops_manager")
    @patch("tool_manager.ToolManager")
    def test_api_tools_update_mirrors_output_to_sse_log(self, mock_tm_cls, mock_get_mgr):
        """Regression: nav 'Update Tools' progress must reach the SSE log queue
        so it shows in the 'Output Results' console (not only Advanced Ops)."""
        import logging

        from utils.logger import enable_sse_logging, get_sse_queue

        # GUI launch calls setup_logging() which sets the root level to INFO;
        # mirror that here so INFO-level tool progress is not filtered out.
        logging.getLogger().setLevel(logging.INFO)
        enable_sse_logging()
        log_queue = get_sse_queue()
        while not log_queue.empty():
            log_queue.get_nowait()

        mock_get_mgr.return_value = MagicMock()

        def make_tm(output_callback=None):
            tm = MagicMock()

            def _update():
                # Simulate ToolManager emitting progress via the callback.
                output_callback("info", "Updating Deployment Tools", None)
                return {"success": True, "updated": 4, "failed": 0, "tools": {}}

            tm.update_all_tools.side_effect = _update
            tm.get_tools_status.return_value = {"needs_attention": False}
            return tm

        mock_tm_cls.side_effect = make_tm

        resp = self.client.post("/api/tools/update")
        self.assertEqual(resp.status_code, 200)

        messages = []
        while not log_queue.empty():
            messages.append(log_queue.get_nowait().get("message", ""))
        self.assertTrue(
            any("Updating Deployment Tools" in m for m in messages),
            "tool update progress should be mirrored to the SSE log queue",
        )

    def test_api_tools_status_not_dev_gated(self):
        """Nav indicator must work on non-developer installs too."""
        app = create_flask_app(config={"DEVELOPER_MODE": False})
        client = app.test_client()
        with patch("tool_manager.ToolManager") as mock_tm_cls:
            mock_tm = MagicMock()
            mock_tm.get_tools_status.return_value = {"needs_attention": False, "total": 4}
            mock_tm_cls.return_value = mock_tm
            resp = client.get("/api/tools/status")
        self.assertEqual(resp.status_code, 200)

    @patch("result_bundler.get_result_bundler")
    def test_bundle_list_empty(self, mock_get_bundler):
        mock_bundler = MagicMock()
        mock_bundler.list_bundles.return_value = []
        mock_get_bundler.return_value = mock_bundler
        resp = self.client.get("/advanced-ops/bundles")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("bundles", body)
        self.assertEqual(body["bundles"], [])

    def test_bundle_download_not_found(self):
        resp = self.client.get("/advanced-ops/bundle/download/nonexistent.zip")
        self.assertEqual(resp.status_code, 404)
        body = json.loads(resp.data)
        self.assertIn("error", body)


class TestOneShotLastBundleRoute(unittest.TestCase):
    """Tests for /advanced-ops/bundle/last (Option A direct-download path)."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()
        # Disable rehydration by default so the test isn't sensitive to
        # whatever happens to live in the real output/bundles dir.
        self.app.config["ONESHOT_LAST_BUNDLE_REHYDRATED"] = True
        self.app.config["ONESHOT_LAST_BUNDLE"] = {}

    def test_missing_cluster_ip_returns_400(self):
        resp = self.client.get("/advanced-ops/bundle/last")
        self.assertEqual(resp.status_code, 400)

    def test_cluster_without_record_returns_404(self):
        resp = self.client.get("/advanced-ops/bundle/last?cluster_ip=10.0.0.1")
        self.assertEqual(resp.status_code, 404)

    def test_returns_recorded_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "demo_bundle.zip"
            zip_path.write_bytes(b"PK\x03\x04")  # minimal zip magic
            self.app.config["ONESHOT_LAST_BUNDLE"] = {
                "10.0.0.1": {
                    "bundle_path": str(zip_path),
                    "run_started_at": "2026-03-21T12:00:00",
                    "completed_at": "2026-03-21T12:30:00",
                    "operation_status": {"vnetmap": "success"},
                }
            }
            resp = self.client.get("/advanced-ops/bundle/last?cluster_ip=10.0.0.1")
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.data)
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["name"], "demo_bundle.zip")
            self.assertEqual(body["run_started_at"], "2026-03-21T12:00:00")
            self.assertEqual(body["operation_status"], {"vnetmap": "success"})

    def test_registry_entry_cleared_when_file_missing(self):
        self.app.config["ONESHOT_LAST_BUNDLE"] = {
            "10.0.0.1": {
                "bundle_path": "/does/not/exist.zip",
                "run_started_at": "2026-03-21T12:00:00",
            }
        }
        resp = self.client.get("/advanced-ops/bundle/last?cluster_ip=10.0.0.1")
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn("10.0.0.1", self.app.config["ONESHOT_LAST_BUNDLE"])


class TestBundleCollectFreshness(unittest.TestCase):
    """/advanced-ops/bundle/collect must thread since + operation_status."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()
        self.app.config["ONESHOT_LAST_BUNDLE_REHYDRATED"] = True
        self.app.config["ONESHOT_LAST_BUNDLE"] = {
            "10.0.0.1": {
                "bundle_path": "/unused.zip",
                "run_started_at": "2026-03-21T12:00:00",
                "operation_status": {"vnetmap": "failed"},
            }
        }

    @patch("result_bundler.get_result_bundler")
    def test_collect_passes_since_and_operation_status(self, mock_get_bundler):
        from datetime import datetime as _dt

        mock_bundler = MagicMock()
        mock_bundler.collect_results.return_value = {"vnetmap": Path("/tmp/v.json")}
        mock_bundler.cluster_key = None
        mock_get_bundler.return_value = mock_bundler
        resp = self.client.post(
            "/advanced-ops/bundle/collect",
            json={"cluster_ip": "10.0.0.1", "cluster_name": "c", "cluster_version": "v"},
        )
        self.assertEqual(resp.status_code, 200)
        _, kwargs = mock_bundler.collect_results.call_args
        self.assertEqual(kwargs["cluster_ip"], "10.0.0.1")
        self.assertEqual(kwargs["since"], _dt.fromisoformat("2026-03-21T12:00:00"))
        self.assertEqual(kwargs["operation_status"], {"vnetmap": "failed"})

    @patch("result_bundler.get_result_bundler")
    def test_collect_without_registered_cluster_passes_no_since(self, mock_get_bundler):
        mock_bundler = MagicMock()
        mock_bundler.collect_results.return_value = {}
        mock_bundler.cluster_key = None
        mock_get_bundler.return_value = mock_bundler
        resp = self.client.post(
            "/advanced-ops/bundle/collect",
            json={"cluster_ip": "10.0.0.9", "cluster_name": "c", "cluster_version": "v"},
        )
        self.assertEqual(resp.status_code, 200)
        _, kwargs = mock_bundler.collect_results.call_args
        self.assertIsNone(kwargs["since"])
        self.assertIsNone(kwargs["operation_status"])


class TestOneShotLastBundleRehydration(unittest.TestCase):
    """Cold-start rehydration must scan output/bundles and only pick one-shot zips."""

    def test_rehydrates_from_one_shot_manifest(self):
        import shutil
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            bundles_dir = data_dir / "output" / "bundles"
            bundles_dir.mkdir(parents=True)

            oneshot_zip = bundles_dir / "validation_bundle_oneshot.zip"
            with zipfile.ZipFile(oneshot_zip, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "run_started_at": "2026-03-21T12:00:00",
                            "created": "2026-03-21T12:30:00",
                            "metadata": {"cluster_ip": "10.0.0.1"},
                            "operation_status": {"vnetmap": "success"},
                        }
                    ),
                )

            rebuild_zip = bundles_dir / "validation_bundle_rebuild.zip"
            with zipfile.ZipFile(rebuild_zip, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "run_started_at": None,
                            "metadata": {"cluster_ip": "10.0.0.1"},
                        }
                    ),
                )
            # Make the rebuild zip newer so a naive implementation would
            # pick it first — the filter must reject it.
            shutil.copystat(oneshot_zip, rebuild_zip)
            os.utime(rebuild_zip, None)

            app = create_flask_app(config={"DEVELOPER_MODE": True})
            client = app.test_client()

            with patch("app.get_data_dir", return_value=data_dir):
                resp = client.get("/advanced-ops/bundle/last?cluster_ip=10.0.0.1")
                self.assertEqual(resp.status_code, 200)
                body = json.loads(resp.data)
                self.assertEqual(Path(body["bundle_path"]).name, "validation_bundle_oneshot.zip")
                self.assertEqual(body["run_started_at"], "2026-03-21T12:00:00")

    def test_rehydration_skips_bundles_without_run_started_at(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            bundles_dir = data_dir / "output" / "bundles"
            bundles_dir.mkdir(parents=True)
            bundle = bundles_dir / "ambiguous.zip"
            with zipfile.ZipFile(bundle, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps({"metadata": {"cluster_ip": "10.0.0.1"}}),
                )

            app = create_flask_app(config={"DEVELOPER_MODE": True})
            client = app.test_client()
            with patch("app.get_data_dir", return_value=data_dir):
                resp = client.get("/advanced-ops/bundle/last?cluster_ip=10.0.0.1")
            self.assertEqual(resp.status_code, 404)


class TestOneShotLastBundleBackgroundThreadUpdate(unittest.TestCase):
    """Regression test for the 2026-03-21 stale-download bug.

    Symptom (from `import/logs/output-results-0518.txt`):

        12:18:14  Bundle created: validation_bundle_..._20260421_051813.zip
        12:18:26  Downloading last one-shot bundle: ..._20260421_050004.zip

    i.e. the Download button served the *previous* day's bundle even
    though the new one-shot run had just finished.  Root cause:
    ``_record_last_oneshot_bundle`` accesses ``current_app.config`` but
    was invoked from a bare ``threading.Thread`` with no Flask
    application context pushed.  That raised
    ``RuntimeError: Working outside of application context`` which the
    outer ``except Exception: pass`` silently swallowed, so the
    ``ONESHOT_LAST_BUNDLE`` registry was never refreshed and the
    Download button kept serving whatever the cold-start rehydration
    had captured at startup.

    These tests lock in both halves of the fix:

    1. The helper *does* require an app context (regression guard — if
       someone ever removes ``current_app`` from it, this test still
       passes; if the helper regresses to a stateless form, we'll know
       because the no-context call would no longer raise).
    2. Wrapping the call in ``app.app_context()`` makes it succeed and
       updates the registry even from a background thread that never
       saw a request.
    """

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.app.config["ONESHOT_LAST_BUNDLE_REHYDRATED"] = True
        self.app.config["ONESHOT_LAST_BUNDLE"] = {}

    def _fake_runner(self, bundle_path: Path):
        """Minimal runner stub matching the surface ``_record_last_oneshot_bundle`` uses."""
        runner = MagicMock()
        runner.get_state.return_value = {
            "status": "completed",
            "bundle_path": str(bundle_path),
            "started_at": "2026-04-21T05:06:29",
            "completed_at": "2026-04-21T05:18:13",
            "operation_results": {"vnetmap": "success", "support_tools": "success"},
        }
        return runner

    def test_helper_requires_app_context(self):
        """Without an app context, current_app resolution must fail.

        This is the precondition that the background-thread call site
        must satisfy by wrapping the call in ``app.app_context()``.
        """
        import threading

        from app import _record_last_oneshot_bundle

        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "validation_bundle_selab-var-202_20260421_051813.zip"
            zip_path.write_bytes(b"PK\x03\x04")
            runner = self._fake_runner(zip_path)
            credentials = {"cluster_ip": "10.143.11.202"}

            captured: dict = {}

            def _call_from_thread():
                try:
                    _record_last_oneshot_bundle(runner, credentials, {})
                except Exception as exc:  # noqa: BLE001
                    captured["exc"] = exc

            t = threading.Thread(target=_call_from_thread)
            t.start()
            t.join(timeout=5)

            self.assertIn(
                "exc", captured, "Helper must raise without an app context — fix must push one at the call site"
            )
            self.assertIn("application context", str(captured["exc"]).lower())

    def test_background_thread_updates_registry_with_app_context(self):
        """The fix: wrapping the helper in ``app.app_context()`` lets a
        background thread register the newly created bundle, which is
        what /advanced-ops/bundle/last then returns to the Download button.
        """
        import threading

        from app import _record_last_oneshot_bundle

        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "validation_bundle_selab-var-202_20260421_051813.zip"
            zip_path.write_bytes(b"PK\x03\x04")
            runner = self._fake_runner(zip_path)
            credentials = {"cluster_ip": "10.143.11.202"}

            # Simulate a stale cold-start rehydration entry — this is what
            # the user saw: registry already pointed at an older bundle.
            stale_zip = Path(tmp) / "validation_bundle_selab-var-202_20260421_050004.zip"
            stale_zip.write_bytes(b"PK\x03\x04")
            self.app.config["ONESHOT_LAST_BUNDLE"] = {
                "10.143.11.202": {
                    "bundle_path": str(stale_zip),
                    "run_started_at": "2026-04-21T05:00:00",
                    "completed_at": "2026-04-21T05:00:04",
                    "operation_status": {},
                }
            }

            def _run():
                # This mirrors the _run closure in advanced_ops_oneshot_start.
                with self.app.app_context():
                    _record_last_oneshot_bundle(runner, credentials, {})

            t = threading.Thread(target=_run)
            t.start()
            t.join(timeout=5)
            self.assertFalse(t.is_alive(), "Background thread must complete")

            record = self.app.config["ONESHOT_LAST_BUNDLE"].get("10.143.11.202")
            self.assertIsNotNone(record, "Registry must be updated after run_all() completes")
            self.assertEqual(
                Path(record["bundle_path"]).name,
                "validation_bundle_selab-var-202_20260421_051813.zip",
                "Registry must point to the *new* bundle, not the stale cold-start entry",
            )
            self.assertEqual(record["run_started_at"], "2026-04-21T05:06:29")
            self.assertEqual(record["completed_at"], "2026-04-21T05:18:13")

            # And the Download button's endpoint now serves that new bundle.
            client = self.app.test_client()
            resp = client.get("/advanced-ops/bundle/last?cluster_ip=10.143.11.202")
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.data)
            self.assertEqual(body["name"], "validation_bundle_selab-var-202_20260421_051813.zip")

    def test_helper_noop_on_incomplete_run(self):
        """If the runner never reached ``completed`` the registry must stay untouched."""
        from app import _record_last_oneshot_bundle

        runner = MagicMock()
        runner.get_state.return_value = {"status": "failed", "bundle_path": None}

        with self.app.app_context():
            _record_last_oneshot_bundle(runner, {"cluster_ip": "10.0.0.1"}, {})

        self.assertEqual(self.app.config["ONESHOT_LAST_BUNDLE"], {})

    def test_helper_noop_when_bundle_file_missing(self):
        """Registry must never point at a nonexistent zip — the download
        endpoint already has a self-healing 404 path, but we prefer to
        never record a broken entry in the first place."""
        from app import _record_last_oneshot_bundle

        runner = MagicMock()
        runner.get_state.return_value = {
            "status": "completed",
            "bundle_path": "/tmp/definitely/does/not/exist.zip",
            "started_at": "2026-04-21T05:06:29",
            "completed_at": "2026-04-21T05:18:13",
            "operation_results": {},
        }

        with self.app.app_context():
            _record_last_oneshot_bundle(runner, {"cluster_ip": "10.0.0.1"}, {})

        self.assertEqual(self.app.config["ONESHOT_LAST_BUNDLE"], {})


class TestStateSnapshotRoute(unittest.TestCase):
    """Tests for /advanced-ops/state-snapshot endpoint."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    @patch("advanced_ops.get_advanced_ops_manager")
    def test_state_snapshot_returns_json(self, mock_get_mgr):
        mock_mgr = MagicMock()
        mock_mgr._output_buffer = []
        mock_mgr.is_running.return_value = False
        mock_mgr.current_workflow_id = None
        mock_mgr.get_state.return_value = None
        mock_get_mgr.return_value = mock_mgr
        self.app.config["ONESHOT_RUNNING"] = False
        self.app.config["ONESHOT_RUNNER"] = None
        self.app.config["ONESHOT_RESULT"] = None
        resp = self.client.get("/advanced-ops/state-snapshot")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertIn("oneshot", body)
        self.assertIn("workflow", body)
        self.assertIn("output_count", body)
        self.assertFalse(body["oneshot"]["running"])
        self.assertFalse(body["workflow"]["running"])


class TestLogCapacityRoutes(unittest.TestCase):
    """Tests for /advanced-ops/logs/* endpoints."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    @patch("utils.ops_log_manager.OpsLogManager")
    def test_capacity_returns_stats(self, mock_cls):
        mock_inst = MagicMock()
        mock_inst.check_capacity.return_value = {
            "total_bytes": 500,
            "file_count": 2,
            "max_bytes": 1073741824,
            "over_limit": False,
            "usage_percent": 0.0,
        }
        mock_cls.return_value = mock_inst
        resp = self.client.get("/advanced-ops/logs/capacity")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertFalse(body["over_limit"])

    @patch("utils.ops_log_manager.OpsLogManager")
    def test_purge_returns_result(self, mock_cls):
        mock_inst = MagicMock()
        mock_inst.purge_oldest.return_value = {"purged": 1, "freed_bytes": 1024}
        mock_cls.return_value = mock_inst
        resp = self.client.post("/advanced-ops/logs/purge")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertEqual(body["purged"], 1)


class TestOneShotValidateAutofillForwarding(unittest.TestCase):
    """Regression coverage for the Autofill wiring on pre-validation.

    The /advanced-ops/oneshot/validate endpoint must forward
    ``use_default_creds`` and ``config_path`` to ``OneShotRunner`` so the
    Switch SSH probe iterates the full ``default_switch_passwords`` list
    (Vastdata1! -> VastData1! -> Cumu1usLinux! -> admin/admin).  A prior
    regression omitted these kwargs, silently collapsing the probe to just
    the operator-entered password plus ``admin/admin`` (2 combos) even
    though the toggle was on in the UI.
    """

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    @patch("oneshot_runner.OneShotRunner")
    def test_validate_forwards_use_default_creds_and_config_path(self, mock_runner_cls):
        mock_runner = MagicMock()
        mock_runner_cls.return_value = mock_runner
        payload = {
            "selected_ops": ["switch_config"],
            "include_health": True,
            "use_default_creds": True,
            "cluster_ip": "10.0.0.1",
            "switch_password": "OperatorPw!",
        }
        resp = self.client.post(
            "/advanced-ops/oneshot/validate",
            data=json.dumps(payload),
            content_type="application/json",
        )
        # 200 on success, 409 if another job is already running; either way
        # the runner must have been constructed with the forwarded args.
        self.assertIn(resp.status_code, (200, 409))
        mock_runner_cls.assert_called_once()
        kwargs = mock_runner_cls.call_args.kwargs
        self.assertTrue(kwargs.get("use_default_creds"))
        self.assertEqual(kwargs.get("config_path"), self.app.config.get("CONFIG_PATH"))

    @patch("oneshot_runner.OneShotRunner")
    def test_validate_defaults_use_default_creds_false_when_absent(self, mock_runner_cls):
        mock_runner = MagicMock()
        mock_runner_cls.return_value = mock_runner
        payload = {
            "selected_ops": ["switch_config"],
            "cluster_ip": "10.0.0.1",
        }
        resp = self.client.post(
            "/advanced-ops/oneshot/validate",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertIn(resp.status_code, (200, 409))
        mock_runner_cls.assert_called_once()
        kwargs = mock_runner_cls.call_args.kwargs
        self.assertFalse(kwargs.get("use_default_creds"))


class TestOneShotStartHandoff(unittest.TestCase):
    """The /advanced-ops/oneshot/start endpoint must carry the per-switch
    password map from the preceding Pre-Validation runner onto the new
    execution runner.  Without this handoff the map is reset to an empty
    dict at construction time and ``VnetmapWorkflow`` falls back to the
    legacy single-password candidate sweep — which is exactly what
    ``import/Assets-2026-0420c/output-results-Output-Results-2026-0420d.txt``
    showed even though Pre-Validation authenticated every switch."""

    def setUp(self):
        self.app = create_flask_app(config={"DEVELOPER_MODE": True})
        self.client = self.app.test_client()

    @patch("oneshot_runner.OneShotRunner")
    def test_start_seeds_new_runner_from_prior_runner(self, mock_runner_cls):
        new_runner = MagicMock()
        mock_runner_cls.return_value = new_runner

        prior_runner = MagicMock()
        prior_runner.switch_password_by_ip = {
            "10.1.1.10": "Vastdata1!",
            "10.1.1.11": "VastData1!",
        }
        prior_runner.switch_user_by_ip = {
            "10.1.1.10": "cumulus",
            "10.1.1.11": "cumulus",
        }

        self.app.config["ONESHOT_RUNNING"] = False
        self.app.config["ONESHOT_RUNNER"] = prior_runner

        payload = {
            "selected_ops": ["vnetmap"],
            "cluster_ip": "10.0.0.1",
            "switch_password": "Vastdata1!",
        }
        resp = self.client.post(
            "/advanced-ops/oneshot/start",
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(resp.status_code, 200)
        new_runner.seed_switch_credentials.assert_called_once()
        call_kwargs = new_runner.seed_switch_credentials.call_args.kwargs
        self.assertEqual(
            call_kwargs["switch_password_by_ip"],
            {"10.1.1.10": "Vastdata1!", "10.1.1.11": "VastData1!"},
        )
        self.assertEqual(
            call_kwargs["switch_user_by_ip"],
            {"10.1.1.10": "cumulus", "10.1.1.11": "cumulus"},
        )

    @patch("oneshot_runner.OneShotRunner")
    def test_start_skips_seed_when_no_prior_runner(self, mock_runner_cls):
        """First-launch flow: nothing to hand off, so don't touch the
        setter.  This protects the runtime-fallback path in ``run_all``
        from being shadowed by an empty seed call."""
        new_runner = MagicMock()
        mock_runner_cls.return_value = new_runner

        self.app.config["ONESHOT_RUNNING"] = False
        self.app.config["ONESHOT_RUNNER"] = None

        payload = {
            "selected_ops": ["vnetmap"],
            "cluster_ip": "10.0.0.1",
            "switch_password": "Vastdata1!",
        }
        resp = self.client.post(
            "/advanced-ops/oneshot/start",
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(resp.status_code, 200)
        new_runner.seed_switch_credentials.assert_not_called()

    @patch("oneshot_runner.OneShotRunner")
    def test_start_returns_output_cursor_past_earlier_output(self, mock_runner_cls):
        """FR-16: the browser polls from here, so validation output isn't replayed."""
        from advanced_ops import get_advanced_ops_manager

        mock_runner_cls.return_value = MagicMock()
        self.app.config["ONESHOT_RUNNING"] = False
        mgr = get_advanced_ops_manager()
        mgr.clear_output()
        mgr._emit_output("info", "validation line 1")
        mgr._emit_output("info", "validation line 2")

        resp = self.client.post(
            "/advanced-ops/oneshot/start",
            data=json.dumps({"selected_ops": ["vnetmap"], "cluster_ip": "10.0.0.1"}),
            content_type="application/json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["output_cursor"], 2)
        mgr.clear_output()


class TestSR1ReporterTunnelAddressPlumbing(unittest.TestCase):
    """SR-1: when the Reporter tile runs in Tech-Port mode it builds a
    VMS API tunnel at ``127.0.0.1:<port>`` and threads ``tunnel_address``
    into ``api_handler``, but historically did NOT thread it into
    ``vnetmap_creds`` (the dict handed to ``VnetmapWorkflow.set_credentials``).
    Inside ``VnetmapWorkflow._get_switch_ips_from_api`` the missing key
    causes a fallback to ``cluster_ip`` (a CNode tech port that does not
    serve TCP/443), so ``/api/switches/`` returns Connection refused and
    the workflow silently mis-classifies the cluster as InfiniBand.

    Repro evidence: ``import/cluster202/output-logs-043026`` (Eth) +
    the 02:05:21 line of an IB-cluster Tech-Port run on 2026-04-30
    (``$ curl -k https://192.168.2.2/api/switches/``).

    Fix: ``vnetmap_creds["tunnel_address"]`` must be set to the
    ``VMSTunnel.local_bind_address`` whenever Tech-Port mode is on;
    when Tech-Port mode is off the key must be absent (or None) so
    downstream falls back to ``cluster_ip`` as before.
    """

    def setUp(self):
        self.app = create_flask_app()

    def _run_with_capture(self, *, tech_port: bool):
        """Drive ``_run_report_job`` far enough to see the
        ``vnetmap_creds`` dict, then bail before any real work happens.

        Bail strategy: stub ``api_handler.get_all_data`` to return an
        empty dict, which triggers the existing ``RuntimeError("Data
        collection returned empty results")`` branch in
        ``_run_report_job``.  The job records the error in
        ``JOB_RESULT`` but our captured ``set_credentials`` call has
        already happened.
        """
        from app import _run_report_job

        captured: Dict[str, Any] = {}

        class _FakeVMSTunnel:
            local_bind_address = "127.0.0.1:51475"
            vms_internal_ip = "172.16.128.9"
            vms_management_ip = "100.64.44.2"

            def __init__(self, *_args, **_kwargs):
                pass

            def connect(self):
                return None

            def close(self):
                return None

        class _FakeVnetmapWorkflow:
            def __init__(self, *_args, **_kwargs):
                pass

            def set_output_callback(self, _cb):
                return None

            def set_credentials(self, creds):
                captured["vnetmap_creds"] = dict(creds)

            def validate_prerequisites(self):
                return False, "skipped by test"

        fake_handler = MagicMock()
        fake_handler.authenticate.return_value = True
        fake_handler.get_all_data.return_value = {}
        fake_handler.username = "support"
        fake_handler._api_host = "127.0.0.1:51475" if tech_port else "10.0.0.1"

        params: Dict[str, Any] = {
            "cluster_ip": "10.0.0.1" if not tech_port else "192.168.2.2",
            "auth_method": "password",
            "username": "support",
            "password": "test-password",
            "node_user": "vastdata",
            "node_password": "node-pw",
            "switch_user": "cumulus",
            "switch_password": "Vastdata1!",
            "tech_port": tech_port,
            "run_vnetmap": True,
            "include_health_check": False,
            "enable_port_mapping": False,
            "output_dir": tempfile.mkdtemp(prefix="sr1_test_"),
            "auth_method": "password",
        }

        with (
            patch("utils.vms_tunnel.VMSTunnel", _FakeVMSTunnel),
            patch("api_handler.create_vast_api_handler", return_value=fake_handler),
            patch("app._preprobe_switch_passwords_for_job", return_value={}),
            patch("workflows.vnetmap_workflow.VnetmapWorkflow", _FakeVnetmapWorkflow),
        ):
            _run_report_job(self.app, params)

        return captured

    def test_tech_port_threads_tunnel_address_into_vnetmap_creds(self):
        captured = self._run_with_capture(tech_port=True)
        self.assertIn(
            "vnetmap_creds",
            captured,
            "VnetmapWorkflow.set_credentials was never called — test wiring broken",
        )
        creds = captured["vnetmap_creds"]
        self.assertIn(
            "tunnel_address",
            creds,
            "SR-1 regression: Tech-Port mode must thread tunnel_address into vnetmap_creds",
        )
        self.assertEqual(
            creds["tunnel_address"],
            "127.0.0.1:51475",
            "tunnel_address must equal VMSTunnel.local_bind_address",
        )
        self.assertEqual(creds["cluster_ip"], "192.168.2.2")

    def test_no_tech_port_omits_tunnel_address(self):
        captured = self._run_with_capture(tech_port=False)
        self.assertIn("vnetmap_creds", captured)
        creds = captured["vnetmap_creds"]
        self.assertFalse(
            creds.get("tunnel_address"),
            "Without Tech-Port mode tunnel_address must be absent or None "
            "so VnetmapWorkflow falls back to cluster_ip",
        )


class TestTuneReportOverrideMerge(unittest.TestCase):
    """v1.5.8 follow-up: ``/config/advanced/tune-report`` (Results-tab
    Regenerate PDF) used to do a SHALLOW ``update()`` that replaced
    ``report.template`` with the form's empty ``template: {}``, which
    wiped out YAML's ``template.margin_top: 0.5`` etc. and fell back to
    ``ReportConfig`` defaults of 1.0" margins. That is why regenerated
    reports had wider borders than the originals.

    Fix surface (pure helper, easy to unit-test):

    - ``_merge_report_overrides(base_config: dict, overrides: dict)
      -> dict`` — DEEP-merges ``overrides`` into ``base_config`` so an
      empty (or partial) ``template``/``pdf`` override does not blow
      away keys the YAML provided. Replaces the buggy shallow-update
      block in the route handler.
    """

    def _merger(self):
        from app import _merge_report_overrides

        return _merge_report_overrides

    def _yaml_like_config(self):
        return {
            "report": {
                "organization": "VAST Professional Services",
                "template": {
                    "page_size": "A4",
                    "margin_top": 0.5,
                    "margin_bottom": 0.5,
                    "margin_left": 0.5,
                    "margin_right": 0.5,
                },
                "pdf": {
                    "font_size": 10,
                    "include_toc": True,
                    "include_page_numbers": True,
                },
            },
            "data_collection": {
                "sections": {"executive_summary": True, "hardware_inventory": True},
            },
        }

    def test_empty_overrides_preserves_yaml_margins(self):
        """Form sends no template inputs -> overrides['template'] is {}.
        YAML margins must NOT be wiped."""
        base = self._yaml_like_config()
        overrides = {
            "organization": "VAST Professional Services",
            "template": {},
            "pdf": {},
            "sections": {"executive_summary": True},
        }
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["report"]["template"]["margin_top"], 0.5)
        self.assertEqual(merged["report"]["template"]["margin_bottom"], 0.5)
        self.assertEqual(merged["report"]["template"]["margin_left"], 0.5)
        self.assertEqual(merged["report"]["template"]["margin_right"], 0.5)
        self.assertEqual(merged["report"]["template"]["page_size"], "A4")

    def test_partial_template_override_merges_with_yaml(self):
        """Override sets a single template key (e.g. organization
        toggle) -> other YAML template keys must be preserved."""
        base = self._yaml_like_config()
        overrides = {
            "template": {"page_size": "letter"},
            "pdf": {},
            "sections": {},
        }
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["report"]["template"]["page_size"], "letter")
        self.assertEqual(merged["report"]["template"]["margin_top"], 0.5, "YAML margin_top must survive partial merge")

    def test_partial_pdf_override_merges_with_yaml(self):
        """Override sets pdf.include_toc -> other pdf keys (font_size)
        from YAML must survive."""
        base = self._yaml_like_config()
        overrides = {"template": {}, "pdf": {"include_toc": False}, "sections": {}}
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["report"]["pdf"]["include_toc"], False)
        self.assertEqual(merged["report"]["pdf"]["font_size"], 10, "YAML pdf.font_size must survive partial merge")

    def test_organization_override_replaces_yaml(self):
        """A flat organization override replaces YAML's value."""
        base = self._yaml_like_config()
        overrides = {"organization": "Acme Inc.", "template": {}, "pdf": {}, "sections": {}}
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["report"]["organization"], "Acme Inc.")

    def test_sections_override_replaces_yaml(self):
        """Form sends complete sections state -> replace YAML's sections
        wholesale (form is the canonical source for section toggles)."""
        base = self._yaml_like_config()
        overrides = {
            "template": {},
            "pdf": {},
            "sections": {"executive_summary": False, "hardware_inventory": False},
        }
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["data_collection"]["sections"]["executive_summary"], False)
        self.assertEqual(merged["data_collection"]["sections"]["hardware_inventory"], False)

    def test_missing_overrides_do_not_drop_yaml_keys(self):
        """If the form omits a key entirely (not even an empty dict),
        the YAML value must be untouched."""
        base = self._yaml_like_config()
        overrides = {}
        merged = self._merger()(base, overrides)
        self.assertEqual(merged["report"]["template"]["margin_top"], 0.5)
        self.assertEqual(merged["report"]["organization"], "VAST Professional Services")

    def test_does_not_mutate_caller_base_config(self):
        """Helper must return a NEW dict; caller's base_config stays
        intact so subsequent merges from the same source are deterministic."""
        base = self._yaml_like_config()
        original_margin = base["report"]["template"]["margin_top"]
        overrides = {"template": {"margin_top": 1.0}, "pdf": {}, "sections": {}}
        self._merger()(base, overrides)
        self.assertEqual(
            base["report"]["template"]["margin_top"],
            original_margin,
            "Helper must not mutate base_config in place",
        )


class TestAutoShutdownPolicy(unittest.TestCase):
    """QP-3 (3): pure auto-shutdown decision policy."""

    def _kwargs(self, **over):
        base = dict(
            enabled=True,
            ever_seen=True,
            last_heartbeat=100.0,
            now=130.0,
            grace_seconds=20.0,
            job_running=False,
        )
        base.update(over)
        return base

    def test_disabled_never_shuts_down(self):
        self.assertFalse(evaluate_auto_shutdown(**self._kwargs(enabled=False)))

    def test_never_seen_browser_stays_up(self):
        self.assertFalse(evaluate_auto_shutdown(**self._kwargs(ever_seen=False, last_heartbeat=None)))

    def test_within_grace_stays_up(self):
        self.assertFalse(evaluate_auto_shutdown(**self._kwargs(now=110.0)))

    def test_stale_and_idle_shuts_down(self):
        self.assertTrue(evaluate_auto_shutdown(**self._kwargs(now=125.0)))

    def test_exact_grace_boundary_shuts_down(self):
        self.assertTrue(evaluate_auto_shutdown(**self._kwargs(now=120.0)))

    def test_job_running_defers_shutdown(self):
        self.assertFalse(evaluate_auto_shutdown(**self._kwargs(now=200.0, job_running=True)))


class TestHeartbeatRoute(unittest.TestCase):
    """QP-3 (3): heartbeat route updates liveness state."""

    def setUp(self):
        self.app = create_flask_app()
        self.client = self.app.test_client()

    def test_heartbeat_marks_browser_seen_and_returns_ok(self):
        # Auto-shutdown is OFF by default, so use an opt-in app to exercise the
        # "browser seen" + auto_shutdown:true path.
        app = create_flask_app(config={"auto_shutdown": {"enabled": True}})
        self.assertFalse(app.config["BROWSER_SEEN"])
        resp = app.test_client().post("/api/heartbeat")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["auto_shutdown"])
        self.assertTrue(app.config["BROWSER_SEEN"])
        self.assertIsNotNone(app.config["LAST_HEARTBEAT"])

    def test_heartbeat_disabled_by_default(self):
        # The feature is opt-in: the default app reports auto_shutdown:false so
        # the client stops pinging after the first ping.
        resp = self.client.post("/api/heartbeat")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["auto_shutdown"])

    def test_heartbeat_not_dev_gated(self):
        # No --dev-mode: heartbeat must still work on every page.
        self.assertFalse(self.app.config.get("DEVELOPER_MODE", False))
        resp = self.client.post("/api/heartbeat")
        self.assertEqual(resp.status_code, 200)

    def test_heartbeat_reports_disabled_when_turned_off(self):
        app = create_flask_app(config={"auto_shutdown": {"enabled": False}})
        resp = app.test_client().post("/api/heartbeat")
        self.assertFalse(resp.get_json()["auto_shutdown"])


class TestAnyJobRunning(unittest.TestCase):
    """QP-3 (3): job-running guard for the watchdog."""

    def setUp(self):
        self.app = create_flask_app()

    def test_idle_when_no_jobs(self):
        with patch("advanced_ops.get_advanced_ops_manager", return_value=None):
            self.assertFalse(_any_job_running(self.app))

    def test_report_job_blocks(self):
        self.app.config["JOB_RUNNING"] = True
        with patch("advanced_ops.get_advanced_ops_manager", return_value=None):
            self.assertTrue(_any_job_running(self.app))

    def test_health_job_blocks(self):
        self.app.config["HEALTH_JOB_RUNNING"] = True
        with patch("advanced_ops.get_advanced_ops_manager", return_value=None):
            self.assertTrue(_any_job_running(self.app))

    def test_oneshot_job_blocks(self):
        self.app.config["ONESHOT_RUNNING"] = True
        with patch("advanced_ops.get_advanced_ops_manager", return_value=None):
            self.assertTrue(_any_job_running(self.app))

    def test_advanced_ops_running_blocks(self):
        mgr = MagicMock()
        mgr.is_running.return_value = True
        with patch("advanced_ops.get_advanced_ops_manager", return_value=mgr):
            self.assertTrue(_any_job_running(self.app))


class TestUpdateStatusRoute(unittest.TestCase):
    """QP-3 item 2: in-app update-check route (notify only)."""

    def test_update_status_reports_available(self):
        app = create_flask_app(config={"updates": {"enabled": True, "include_prereleases": False}})
        client = app.test_client()
        with patch("updater.get_update_status") as mock_status:
            mock_status.return_value = {
                "update_available": True,
                "current_version": "1.5.8-beta",
                "latest_version": "1.6.0",
                "latest_url": "http://x/1.6.0",
                "channel": "stable",
                "error": None,
            }
            resp = client.get("/api/update/status")
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertTrue(body["update_available"])
        self.assertEqual(body["latest_version"], "1.6.0")
        self.assertTrue(body["enabled"])

    def test_update_status_disabled_skips_check(self):
        app = create_flask_app(config={"updates": {"enabled": False}})
        client = app.test_client()
        with patch("updater.get_update_status") as mock_status:
            resp = client.get("/api/update/status")
            mock_status.assert_not_called()
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.data)
        self.assertFalse(body["enabled"])
        self.assertFalse(body["update_available"])

    def test_update_status_not_dev_gated(self):
        app = create_flask_app(config={"DEVELOPER_MODE": False, "updates": {"enabled": True}})
        client = app.test_client()
        with patch("updater.get_update_status") as mock_status:
            mock_status.return_value = {
                "update_available": False,
                "current_version": "1.5.8-beta",
                "latest_version": None,
                "latest_url": None,
                "channel": "stable",
                "error": None,
            }
            resp = client.get("/api/update/status")
        self.assertEqual(resp.status_code, 200)


class TestHCF3HealthJobAlarmPolicy(unittest.TestCase):
    """HCF-3: ``_run_health_job`` hands ``health_check.alarms.fail_on`` to ``HealthChecker``."""

    def setUp(self):
        self.app = create_flask_app()
        self.tmpdir = tempfile.mkdtemp(prefix="hcf3_test_")
        self.app.config["CONFIG_PATH"] = os.path.join(self.tmpdir, "config.yaml")

    def _run(self, config_text: str) -> MagicMock:
        from app import _run_health_job

        Path(self.app.config["CONFIG_PATH"]).write_text(config_text)
        handler = MagicMock()
        handler.authenticate.return_value = True
        mock_hc = MagicMock()
        mock_hc.run_all_checks.side_effect = RuntimeError("stop after construction")
        with (
            patch("api_handler.create_vast_api_handler", return_value=handler),
            patch("health_checker.HealthChecker", return_value=mock_hc) as MockHC,
        ):
            _run_health_job(self.app, {"cluster_ip": "192.0.2.10", "api_token": "test-token"})
        return MockHC

    def test_fail_on_from_config(self):
        MockHC = self._run("health_check:\n  alarms:\n    fail_on: none\n")
        MockHC.assert_called_once()
        self.assertEqual(MockHC.call_args.kwargs["alarm_fail_on"], "none")

    def test_default_when_key_absent(self):
        MockHC = self._run("api:\n  timeout: 30\n")
        self.assertEqual(MockHC.call_args.kwargs["alarm_fail_on"], "critical")


if __name__ == "__main__":
    unittest.main()

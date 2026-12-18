"""NET-7: VnetmapLLDPWorkflow steps with mocked SSH (deploy, readiness, show-mapping, validate, save)."""

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from workflows import WorkflowRegistry  # noqa: E402
from workflows.vnetmap_lldp_workflow import (  # noqa: E402
    AUDITED_TOOL_SHA256,
    LLDP_NOT_RUNNING_MESSAGE,
    MAPPING_FILE,
    MARKER,
    SHOW_MAPPING_SSH_TIMEOUT_S,
    TOOL_TIMEOUT_S,
    VnetmapLLDPWorkflow,
    assess_lldp_readiness,
    build_show_mapping_script,
    build_stop_tool_command,
    build_tool_command,
    parse_clush_lines,
    parse_guard_markers,
)

CLUSTER_IP = "192.0.2.10"
RUN_DIR = "/tmp/asbuilt_lldp.Qw3rTy9Z"


AUDITED = AUDITED_TOOL_SHA256[0]
OTHER = "0" * 64


def _mktemp_ssh(rc=0, out=f"{RUN_DIR}\n", remote_hashes=(AUDITED,)):
    hashes = iter(remote_hashes)

    def fake(host, user, password, command, timeout=30, **kwargs):
        if command.startswith("mktemp -d "):
            return rc, out, ""
        if command == f"sha256sum < {RUN_DIR}/vnetmap_lldp.py":
            return 0, f"{next(hashes)}  -\n", ""
        return 0, "", ""

    return patch("workflows.vnetmap_lldp_workflow.run_ssh_command", side_effect=fake)


NODES = ["192.0.2.11", "192.0.2.12", "192.0.2.13"]
PARTIAL_COVERAGE_FIXTURE = Path(__file__).parent / "fixtures" / "vnetmap_lldp" / "partial_coverage_show_mapping.txt"


def _row(hostname, interface, switch, port, mgmt="192.0.2.11"):
    return {
        "hostname": hostname,
        "node_ip": "198.51.100.11",
        "node_mgmt_ip": mgmt,
        "interface": interface,
        "switch_name": switch,
        "switch_ip": switch,
        "port": port,
        "mac": "",
        "network": "A",
    }


def _parser_module(result):
    mod = types.ModuleType("vnetmap_lldp_parser")
    mod.parse_lldp_text = MagicMock(return_value=result)
    return mod


def _parsed(rows, operation_failed=False):
    return {
        "available": bool(rows),
        "topology": rows,
        "total_connections": len(rows),
        "switch_names": sorted({r["switch_name"] for r in rows}),
        "lldp_service_status": {"active": 3, "inactive": 3},
        "operation_failed": operation_failed,
    }


@pytest.fixture
def workflow(tmp_path):
    wf = VnetmapLLDPWorkflow()
    wf.set_output_dir(tmp_path)
    wf.set_credentials({"cluster_ip": CLUSTER_IP, "node_user": "vastdata", "node_password": "nodepass"})
    return wf


def _clush(states):
    return "".join(f"{node}: {state}\n" for node, state in states.items())


def _readiness_ssh(lldpd, lldpad, rpm, clush_rc=0):
    def fake(host, user, password, command, timeout=30, **kwargs):
        if command == "which clush":
            return clush_rc, "/usr/bin/clush\n" if clush_rc == 0 else "", ""
        if "is-active lldpd " in command:
            return 0, _clush(lldpd), ""
        if "is-active lldpad " in command:
            return 0, _clush(lldpad), ""
        if "rpm -q " in command:
            return 0, rpm, ""
        return 0, "", ""

    return fake


RPM_BOTH = "".join(f"{n}: lldpad-1.0.1-13.el8.x86_64\n{n}: lldpd-1.0.18-1.el8.x86_64\n" for n in NODES)
RPM_LLDPD_ONLY = "".join(f"{n}: package lldpad is not installed\n{n}: lldpd-1.0.18-1.el8.x86_64\n" for n in NODES)


class TestRegistration:
    def test_registered_as_vnetmap_lldp(self):
        wf = WorkflowRegistry.get("vnetmap_lldp")
        assert isinstance(wf, VnetmapLLDPWorkflow)
        ids = [w["id"] for w in WorkflowRegistry.list_all()]
        assert "vnetmap_lldp" in ids

    def test_steps(self):
        steps = VnetmapLLDPWorkflow().get_steps()
        assert [s["name"] for s in steps] == [
            "Deploy vnetmap_lldp.py",
            "Check LLDP Readiness",
            "Run show-mapping",
            "Validate Results",
            "Save Output",
            "Clean Up",
        ]
        assert "No existing file is written" in steps[2]["description"]
        assert MAPPING_FILE in steps[2]["description"]

    def test_prerequisites_need_node_credentials_only(self, workflow):
        assert workflow.validate_prerequisites()[0] is True
        wf = VnetmapLLDPWorkflow()
        wf.set_credentials({"cluster_ip": CLUSTER_IP, "switch_user": "cumulus", "switch_password": "x"})
        ok, msg = wf.validate_prerequisites()
        assert ok is False
        assert "node_password" in msg

    def test_invalid_step(self, workflow):
        assert workflow.run_step(99)["success"] is False


class TestDeploy:
    def test_deploys_into_a_new_per_run_folder(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh() as ssh:
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (True, "Downloaded")
            result = workflow.run_step(1)
        assert result["success"] is True
        assert ssh.call_args_list[0].args[3] == "mktemp -d /tmp/asbuilt_lldp.XXXXXXXX"
        args, kwargs = tm.deploy_tool_to_cnode.call_args
        assert args[0] == "vnetmap_lldp.py"
        assert args[1] == CLUSTER_IP
        assert kwargs["skip_mkdir"] is True
        assert kwargs["remote_dir"] == RUN_DIR
        assert kwargs["port"] == 22
        assert workflow._step_data["remote_script"] == f"{RUN_DIR}/vnetmap_lldp.py"
        assert workflow._step_data["tool_sha256"] == AUDITED
        tm._ensure_remote_dir.assert_not_called()
        tm.copy_cached_tool_to_cnode.assert_not_called()

    def test_unaudited_download_is_replaced_with_the_audited_cached_copy(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh(
            remote_hashes=(OTHER, AUDITED)
        ):
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (True, "Downloaded")
            tm.cached_tool_sha256.return_value = AUDITED
            tm.copy_cached_tool_to_cnode.return_value = (True, "Copied")
            result = workflow.run_step(1)
        assert result["success"] is True
        tm.copy_cached_tool_to_cnode.assert_called_once_with(
            "vnetmap_lldp.py", CLUSTER_IP, "vastdata", "nodepass", f"{RUN_DIR}/vnetmap_lldp.py", port=22
        )
        assert workflow._step_data["tool_sha256"] == AUDITED

    def test_unaudited_download_without_an_audited_cache_fails(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh(remote_hashes=(OTHER,)):
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (True, "Downloaded")
            tm.cached_tool_sha256.return_value = None
            result = workflow.run_step(1)
        assert result["success"] is False
        assert "No audited vnetmap_lldp.py" in result["message"]
        tm.copy_cached_tool_to_cnode.assert_not_called()

    def test_cached_copy_that_still_does_not_match_fails(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh(remote_hashes=(OTHER, OTHER)):
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (True, "Downloaded")
            tm.cached_tool_sha256.return_value = AUDITED
            tm.copy_cached_tool_to_cnode.return_value = (True, "Copied")
            result = workflow.run_step(1)
        assert result["success"] is False
        assert "Could not deploy the audited" in result["message"]

    @pytest.mark.parametrize("rc,out", [(1, ""), (0, "/tmp/vast_scripts\n"), (0, "/tmp/asbuilt_lldp.a;rm\n")])
    def test_bad_mktemp_output_stops_before_deploy(self, workflow, rc, out):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh(rc, out):
            result = workflow.run_step(1)
        assert result["success"] is False
        tm_cls.return_value.deploy_tool_to_cnode.assert_not_called()
        assert "run_dir" not in workflow._step_data

    def test_login_banner_before_mktemp_output_is_ignored(self, workflow):
        out = f"Welcome to the CNode\n/tmp/asbuilt_lldp.Banner01\n{RUN_DIR}\n"
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh(0, out):
            tm_cls.return_value.deploy_tool_to_cnode.return_value = (True, "ok")
            assert workflow.run_step(1)["success"] is True
        assert workflow._step_data["run_dir"] == RUN_DIR

    def test_teleport_host_and_port(self, workflow):
        workflow.set_credentials(
            {
                "cluster_ip": CLUSTER_IP,
                "ssh_host": "127.0.0.1",
                "ssh_port": 40022,
                "node_user": "vastdata",
                "node_password": "nodepass",
            }
        )
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh():
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (True, "ok")
            workflow.run_step(1)
        args, kwargs = tm.deploy_tool_to_cnode.call_args
        assert args[1] == "127.0.0.1"
        assert kwargs["port"] == 40022

    def test_deploy_failure(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.ToolManager") as tm_cls, _mktemp_ssh():
            tm = tm_cls.return_value
            tm.deploy_tool_to_cnode.return_value = (False, "Tool not in local cache")
            result = workflow.run_step(1)
        assert result["success"] is False
        assert "vnetmap_lldp.py" in result["message"]

    def test_missing_password(self):
        wf = VnetmapLLDPWorkflow()
        wf.set_credentials({"cluster_ip": CLUSTER_IP, "node_user": "vastdata"})
        assert wf.run_step(1)["success"] is False


class TestReadiness:
    def _run(self, workflow, lldpd, lldpad, rpm=RPM_BOTH, clush_rc=0):
        with patch(
            "workflows.vnetmap_lldp_workflow.run_ssh_command", side_effect=_readiness_ssh(lldpd, lldpad, rpm, clush_rc)
        ):
            return workflow.run_step(2)

    def test_all_nodes_active_passes(self, workflow):
        result = self._run(workflow, {n: "active" for n in NODES}, {n: "inactive" for n in NODES})
        assert result["success"] is True
        assert workflow._step_data["readiness"]["nodes_without_lldp"] == []
        assert "3/3" in result["message"]

    def test_partial_passes_and_lists_nodes_without_lldp(self, workflow):
        lldpd = {NODES[0]: "active", NODES[1]: "inactive", NODES[2]: "inactive"}
        lldpad = {NODES[0]: "inactive", NODES[1]: "active", NODES[2]: "unknown"}
        result = self._run(workflow, lldpd, lldpad)
        assert result["success"] is True
        readiness = workflow._step_data["readiness"]
        assert readiness["active_nodes"] == NODES[:2]
        assert readiness["nodes_without_lldp"] == [NODES[2]]
        assert "1 without LLDP" in result["message"]

    def test_zero_active_fails_with_customer_message(self, workflow):
        result = self._run(workflow, {n: "inactive" for n in NODES}, {n: "inactive" for n in NODES})
        assert result["success"] is False
        assert result["message"] == LLDP_NOT_RUNNING_MESSAGE
        assert "7347404806" in result["message"]

    def test_inactive_is_not_counted_as_active(self, workflow):
        result = self._run(workflow, {n: "inactive" for n in NODES}, {n: "failed" for n in NODES})
        assert result["success"] is False
        assert workflow._step_data["readiness"]["active_nodes"] == []

    def test_no_lldpad_package_fails(self, workflow):
        result = self._run(workflow, {n: "active" for n in NODES}, {n: "inactive" for n in NODES}, rpm=RPM_LLDPD_ONLY)
        assert result["success"] is False
        assert "lldpad package" in result["message"]
        assert "-f" in result["message"]
        assert "never" in result["message"]

    def test_one_node_with_lldpad_package_is_enough(self, workflow):
        rpm = f"{NODES[0]}: lldpad-1.0.1-13.el8.x86_64\n" + RPM_LLDPD_ONLY
        result = self._run(workflow, {n: "active" for n in NODES}, {n: "inactive" for n in NODES}, rpm=rpm)
        assert result["success"] is True

    def test_no_clush_fails(self, workflow):
        result = self._run(workflow, {}, {}, clush_rc=1)
        assert result["success"] is False
        assert "clush" in result["message"]

    def test_no_node_output_fails(self, workflow):
        result = self._run(workflow, {}, {}, rpm="")
        assert result["success"] is False
        assert "Could not read LLDP state" in result["message"]

    def test_commands_are_read_only_and_use_clush_all(self, workflow):
        fake = MagicMock(side_effect=_readiness_ssh({n: "active" for n in NODES}, {}, RPM_BOTH))
        with patch("workflows.vnetmap_lldp_workflow.run_ssh_command", fake):
            workflow.run_step(2)
        commands = [c.args[3] for c in fake.call_args_list]
        assert commands == [
            "which clush",
            "clush -a 'systemctl is-active lldpd || true'",
            "clush -a 'systemctl is-active lldpad || true'",
            "clush -a 'rpm -q lldpad lldpd || true'",
        ]


class TestReadinessHelpers:
    def test_parse_clush_lines_skips_meta_and_groups(self):
        out = f"{NODES[0]}: active\nclush: {NODES[1]}: exited with exit code 3\n{NODES[1]}: inactive\n\n"
        assert parse_clush_lines(out) == {NODES[0]: ["active"], NODES[1]: ["inactive"]}

    def test_assess_whole_token(self):
        result = assess_lldp_readiness(
            {NODES[0]: ["inactive"], NODES[1]: ["activating"]},
            {NODES[0]: ["inactive"], NODES[1]: ["inactive"]},
            {NODES[0]: ["lldpad-1.0.1"], NODES[1]: ["lldpad-1.0.1"]},
        )
        assert result["active_nodes"] == []
        assert result["reason"] == "not_running"

    def test_assess_lldpad_vs_lldpd_package_prefix(self):
        result = assess_lldp_readiness(
            {NODES[0]: ["active"]},
            {},
            {NODES[0]: ["package lldpad is not installed", "lldpd-1.0.18-1.el8.x86_64"]},
        )
        assert result["lldpad_package_nodes"] == []
        assert result["lldpd_package_nodes"] == [NODES[0]]
        assert result["reason"] == "no_lldpad_package"

    def test_nodes_sorted_numerically(self):
        result = assess_lldp_readiness({"192.0.2.100": ["active"], "192.0.2.9": ["active"]}, {}, {})
        assert result["nodes"] == ["192.0.2.9", "192.0.2.100"]


class TestShowMapping:
    def _run(self, workflow, stdout, rc=0, run_dir=RUN_DIR):
        runner = MagicMock()
        runner.execute_remote.return_value = MagicMock(success=rc == 0, returncode=rc, stdout=stdout, stderr="")
        workflow._script_runner = runner
        if run_dir:
            workflow._step_data["run_dir"] = run_dir
        return workflow.run_step(3), runner

    def test_runs_one_guarded_script_in_the_run_dir(self, workflow):
        stdout = f"LLDP Connection Mapping:\n{MARKER} guard-unchanged: {MAPPING_FILE}\n"
        result, runner = self._run(workflow, stdout)
        assert result["success"] is True
        assert runner.execute_remote.call_count == 1
        cmd = runner.execute_remote.call_args.kwargs["command"]
        assert cmd.count(build_tool_command(RUN_DIR)) == 1
        assert f"cd {RUN_DIR} && " in cmd
        assert "/tmp/vast_scripts" not in cmd
        assert workflow._step_data["existing_file_guard"]["unchanged"] is True
        assert workflow._step_data["show_mapping_output"] == stdout

    def test_no_run_dir_never_runs_the_tool(self, workflow):
        result, runner = self._run(workflow, "", run_dir=None)
        assert result["success"] is False
        runner.execute_remote.assert_not_called()

    def test_tool_failure_fails_step(self, workflow):
        stdout = f"Operation failed - see logs for details\n{MARKER} guard-unchanged: {MAPPING_FILE}\n"
        result, _ = self._run(workflow, stdout, rc=1)
        assert result["success"] is False
        assert "rc=1" in result["message"]

    def test_changed_mapping_file_is_action_required(self, workflow):
        stdout = f"{MARKER} guard-changed: {MAPPING_FILE} changed during the run\n"
        result, _ = self._run(workflow, stdout)
        assert result["success"] is False
        assert "changed during the run" in result["message"]

    def test_unaudited_tool_version_fails(self, workflow):
        stdout = f"{MARKER} tool-unaudited: vnetmap_lldp.py version 2.0 is not audited; not run\n"
        result, _ = self._run(workflow, stdout, rc=4)
        assert result["success"] is False
        assert "not audited" in result["message"]

    def test_runs_under_timeout_in_isolated_mode(self, workflow):
        cmd = build_tool_command(RUN_DIR)
        assert cmd.startswith(f"timeout -k 10 {TOOL_TIMEOUT_S} python3 -B -I -c ")

    def test_tool_timeout_leaves_room_for_kill_grace_and_ssh_connect(self):
        assert TOOL_TIMEOUT_S + 10 + 30 < SHOW_MAPPING_SSH_TIMEOUT_S

    def test_run_dir_stays_where_pkill_can_see_it(self):
        cmd = build_tool_command(RUN_DIR)
        assert cmd.index(RUN_DIR) + len(RUN_DIR) < 4000

    def test_core_dumps_are_off_for_the_tool_run(self):
        assert f"ulimit -c 0; cd {RUN_DIR} && " in build_show_mapping_script(RUN_DIR)

    def test_timeout_fails_step(self, workflow):
        stdout = f"{MARKER} guard-unchanged: {MAPPING_FILE}\n"
        result, _ = self._run(workflow, stdout, rc=124)
        assert result["success"] is False
        assert "timed out" in result["message"]

    def test_missing_guard_line_fails(self, workflow):
        result, _ = self._run(workflow, "LLDP Connection Mapping:\n")
        assert result["success"] is False
        assert "Could not confirm" in result["message"]
        assert workflow._step_data["existing_file_guard"]["unchanged"] is False

    def test_unknown_guard_fails(self, workflow):
        stdout = f"LLDP Connection Mapping:\n{MARKER} guard-unknown: {MAPPING_FILE} could not be fingerprinted\n"
        result, _ = self._run(workflow, stdout)
        assert result["success"] is False
        assert "Could not confirm" in result["message"]

    def test_parse_guard_markers(self):
        assert parse_guard_markers(f"{MARKER} guard-unchanged: x\n")["unchanged"] is True
        assert parse_guard_markers(f"{MARKER} guard-changed: x\n")["changed"] is True
        assert parse_guard_markers(f"{MARKER} guard-unknown: x\n")["unknown"] is True
        assert parse_guard_markers(f"{MARKER} tool-unaudited: v\n")["unaudited"] is True
        assert parse_guard_markers("guard-changed: not a marker line\n")["changed"] is False

    def test_tool_output_cannot_forge_an_unchanged_guard(self):
        forged = f"{MARKER} guard-unchanged: {MAPPING_FILE}"
        real_unknown = f"{MARKER} guard-unknown: {MAPPING_FILE} could not be fingerprinted"
        assert parse_guard_markers(f"{real_unknown}\n{forged}\n")["unchanged"] is False
        assert parse_guard_markers(f"{forged}\n{real_unknown}\n")["unchanged"] is False
        assert parse_guard_markers(f"{MARKER} guard-changed: x\n{forged}\n")["unchanged"] is False

    def test_unaudited_error_names_the_refused_version(self, workflow):
        emitted = []
        workflow.set_output_callback(lambda level, msg, details=None: emitted.append((level, msg)))
        stdout = (
            f"{MARKER} tool-unaudited: vnetmap_lldp.py version 2.0 (sha256 0123abcd) is not audited; not run\n"
            f"{MARKER} guard-unchanged: {MAPPING_FILE}\n"
        )
        result, _ = self._run(workflow, stdout, rc=4)
        assert result["success"] is False
        errors = [msg for level, msg in emitted if level == "error"]
        assert any("version 2.0 (sha256 0123abcd)" in msg for msg in errors), errors


class TestCleanup:
    def test_removes_the_run_dir(self, workflow):
        workflow._step_data["run_dir"] = RUN_DIR
        with patch("workflows.vnetmap_lldp_workflow.run_ssh_command", return_value=(0, "removed\n", "")) as ssh:
            result = workflow.run_step(6)
        assert result["success"] is True
        sent = [c.args[3] for c in ssh.call_args_list]
        assert sent == [
            build_stop_tool_command(RUN_DIR),
            f"rm -rf -- {RUN_DIR} && test ! -e {RUN_DIR} && echo removed",
        ]

    def test_stop_command_matches_tool_processes_but_not_itself(self):
        import re

        cmd = build_stop_tool_command(RUN_DIR)
        pattern = re.search(r"-- '([^']+)'", cmd).group(1)
        assert RUN_DIR not in cmd
        assert re.search(pattern, build_tool_command(RUN_DIR))
        assert not re.search(pattern, cmd)
        assert cmd.startswith('if pkill -u "$(id -un)" -f -- ') and "pkill -KILL -u" in cmd

    def test_nothing_to_clean_without_run_dir(self, workflow):
        with patch("workflows.vnetmap_lldp_workflow.run_ssh_command") as ssh:
            assert workflow.run_step(6)["success"] is True
        ssh.assert_not_called()

    def test_reports_failed_removal(self, workflow):
        workflow._step_data["run_dir"] = RUN_DIR
        with patch("workflows.vnetmap_lldp_workflow.run_ssh_command", return_value=(1, "", "Permission denied")):
            assert workflow.run_step(6)["success"] is False


class TestValidate:
    def _run(self, workflow, parsed, readiness=None):
        workflow._step_data["show_mapping_output"] = "LLDP Connection Mapping:\n"
        workflow._step_data["readiness"] = readiness or {"nodes": NODES}
        mod = _parser_module(parsed)
        with patch.dict(sys.modules, {"vnetmap_lldp_parser": mod}):
            result = workflow.run_step(4)
        mod.parse_lldp_text.assert_called_once_with("LLDP Connection Mapping:\n")
        return result

    def test_two_ports_per_node_passes(self, workflow):
        rows = [
            _row("acme-cn1", "enp7s0f0", "ACME-SW-01", "swp1s0"),
            _row("acme-cn1", "enp7s0f1", "ACME-SW-02", "swp1s0"),
            _row("acme-dn1", "enp7s0f0", "ACME-SW-01", "Eth1/13/1", mgmt="192.0.2.12"),
            _row("acme-dn1", "enp7s0f1", "ACME-SW-02", "Eth1/13/1", mgmt="192.0.2.12"),
        ]
        result = self._run(workflow, _parsed(rows), readiness={"nodes": NODES[:2]})
        assert result["success"] is True
        validation = workflow._step_data["validation_results"]
        assert validation["total_connections"] == 4
        assert validation["switch_names"] == ["ACME-SW-01", "ACME-SW-02"]
        assert validation["under_mapped_nodes"] == []
        assert validation["unmapped_nodes"] == []
        assert validation["warnings"] == []

    def test_lab_partial_coverage_lists_every_unmapped_node(self, workflow):
        from vnetmap_lldp_parser import parse_lldp_text

        parsed = parse_lldp_text(PARTIAL_COVERAGE_FIXTURE.read_text())
        nodes = ["192.0.2.11", "192.0.2.12", "192.0.2.13", "192.0.2.21", "192.0.2.22"]
        readiness = {"nodes": nodes, "nodes_without_lldp": ["192.0.2.11", "192.0.2.12", "192.0.2.21", "192.0.2.22"]}
        result = self._run(workflow, parsed, readiness=readiness)

        assert result["success"] is True
        validation = workflow._step_data["validation_results"]
        assert validation["nodes_mapped"] == 1
        assert validation["nodes_checked"] == 5
        assert validation["unmapped_nodes"] == [
            {"node": n, "reason": "LLDP not running"} for n in ["192.0.2.11", "192.0.2.12", "192.0.2.21", "192.0.2.22"]
        ]
        assert "Node 192.0.2.21: no port mapped (LLDP not running)" in validation["warnings"]
        assert "1 of 5 node(s)" in result["message"]

    def test_node_with_lldp_but_no_neighbour_is_unmapped(self, workflow):
        rows = [
            _row("acme-cn1", "enp7s0f0", "ACME-SW-01", "swp1s0"),
            _row("acme-cn1", "enp7s0f1", "ACME-SW-02", "swp1s0"),
        ]
        readiness = {"nodes": NODES[:2], "nodes_without_lldp": []}
        self._run(workflow, _parsed(rows), readiness=readiness)
        validation = workflow._step_data["validation_results"]
        assert validation["unmapped_nodes"] == [{"node": "192.0.2.12", "reason": "no LLDP neighbour found"}]
        assert "Node 192.0.2.12: no port mapped (no LLDP neighbour found)" in validation["warnings"]

    def test_node_with_one_port_warns_not_fails(self, workflow):
        rows = [
            _row("acme-cn1", "enp7s0f0", "ACME-SW-01", "swp1s0"),
            _row("acme-cn1", "enp7s0f1", "ACME-SW-02", "swp1s0"),
            _row("acme-cn2", "enp7s0f0", "ACME-SW-01", "swp2s0", mgmt="192.0.2.12"),
        ]
        result = self._run(workflow, _parsed(rows))
        assert result["success"] is True
        assert workflow._step_data["validation_results"]["under_mapped_nodes"] == ["acme-cn2"]
        assert "warning" in result["message"]

    def test_zero_connections_fails(self, workflow):
        result = self._run(workflow, _parsed([]))
        assert result["success"] is False
        assert "No LLDP connections" in result["message"]

    def test_operation_failed_with_rows_warns(self, workflow):
        rows = [
            _row("acme-cn1", "enp7s0f0", "ACME-SW-01", "swp1s0"),
            _row("acme-cn1", "enp7s0f1", "ACME-SW-02", "swp1s0"),
        ]
        result = self._run(workflow, _parsed(rows, operation_failed=True))
        assert result["success"] is True
        assert workflow._step_data["validation_results"]["operation_failed"] is True

    def test_parser_missing_fails_cleanly(self, workflow):
        workflow._step_data["show_mapping_output"] = "x"
        with patch.dict(sys.modules, {"vnetmap_lldp_parser": None}):
            result = workflow.run_step(4)
        assert result["success"] is False
        assert "parser" in result["message"]


class TestSave:
    def test_filenames_and_contents(self, workflow, tmp_path):
        workflow._step_data.update(
            {
                "show_mapping_output": "LLDP Connection Mapping:\n| acme-cn1 | ...",
                "tool_command": "vnetmap_lldp.py --operation show-mapping",
                "readiness": {"nodes": NODES},
                "validation_results": {"total_connections": 2},
                "existing_file_guard": {"unchanged": True},
                "run_dir": RUN_DIR,
            }
        )
        result = workflow.run_step(5)
        assert result["success"] is True
        outputs = list(tmp_path.glob(f"vnetmap_lldp_output_{CLUSTER_IP}_*.txt"))
        results = list(tmp_path.glob(f"vnetmap_lldp_results_{CLUSTER_IP}_*.json"))
        assert len(outputs) == 1 and len(results) == 1
        assert outputs[0].read_text().startswith("LLDP Connection Mapping:")
        data = json.loads(results[0].read_text())
        assert data["source"] == "lldp"
        assert data["tool_command"] == "vnetmap_lldp.py --operation show-mapping"
        assert data["existing_file_guard"] == {"unchanged": True}
        assert data["remote_run_dir"] == RUN_DIR
        assert "nodepass" not in results[0].read_text()
        assert not list(tmp_path.glob("vnetmap_output_*"))

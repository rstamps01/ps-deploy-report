"""NET-7 wiring: output discovery, Reporter job and One-Shot source selection, bundler and scanner."""

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from workflows.topology_source import find_latest_topology_output, parse_topology_output  # noqa: E402

IP = "10.0.0.1"
_FIXTURES = Path(__file__).parent / "fixtures" / "vnetmap_lldp"


def _touch(directory: Path, name: str, mtime: Optional[float] = None) -> Path:
    path = directory / name
    path.write_text("x")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


# ---------------------------------------------------------------------------
# find_latest_topology_output / parse_topology_output
# ---------------------------------------------------------------------------


class TestFindLatestTopologyOutput:
    def test_auto_picks_newest_of_either_by_filename_timestamp(self, tmp_path):
        _touch(tmp_path, f"vnetmap_output_{IP}_20261201_100000.txt", mtime=2_000_000_000)
        lldp = _touch(tmp_path, f"vnetmap_lldp_output_{IP}_20261202_090000.txt", mtime=1_000_000_000)
        assert find_latest_topology_output(tmp_path, IP) == (lldp, "lldp")

    def test_auto_prefers_source_produced_this_run(self, tmp_path):
        vnet = _touch(tmp_path, f"vnetmap_output_{IP}_20261201_100000.txt")
        _touch(tmp_path, f"vnetmap_lldp_output_{IP}_20261202_090000.txt")
        assert find_latest_topology_output(tmp_path, IP, produced="vnetmap") == (vnet, "vnetmap")

    def test_explicit_source_only_considers_its_files(self, tmp_path):
        vnet = _touch(tmp_path, f"vnetmap_output_{IP}_20261201_100000.txt")
        lldp = _touch(tmp_path, f"vnetmap_lldp_output_{IP}_20261202_090000.txt")
        assert find_latest_topology_output(tmp_path, IP, requested="vnetmap") == (vnet, "vnetmap")
        assert find_latest_topology_output(tmp_path, IP, requested="lldp") == (lldp, "lldp")

    def test_explicit_source_without_files_returns_none(self, tmp_path):
        _touch(tmp_path, f"vnetmap_output_{IP}_20261201_100000.txt")
        assert find_latest_topology_output(tmp_path, IP, requested="lldp") is None

    def test_other_cluster_ignored(self, tmp_path):
        _touch(tmp_path, "vnetmap_lldp_output_10.0.0.2_20261202_090000.txt")
        assert find_latest_topology_output(tmp_path, IP) is None

    def test_missing_dir_or_ip(self, tmp_path):
        assert find_latest_topology_output(tmp_path / "nope", IP) is None
        assert find_latest_topology_output(tmp_path, "") is None

    def test_parse_dispatches_on_source(self, tmp_path):
        lldp = tmp_path / f"vnetmap_lldp_output_{IP}_20261202_090000.txt"
        lldp.write_text((_FIXTURES / "onyx_show_mapping.txt").read_text())
        assert parse_topology_output(lldp, "lldp")["source"] == "lldp"

        with patch("vnetmap_parser.VNetMapParser") as mock_parser:
            mock_parser.return_value.parse.return_value = {"available": True}
            assert parse_topology_output(tmp_path / "v.txt", "vnetmap") == {"available": True}
            mock_parser.assert_called_once_with(str(tmp_path / "v.txt"))


# ---------------------------------------------------------------------------
# Reporter job (_run_report_job) source selection
# ---------------------------------------------------------------------------


class _FakeVnetmapWorkflow:
    """vnetmap double whose step 4 reports the configured auth outcome."""

    instances: List["_FakeVnetmapWorkflow"] = []
    auth_failed_all = False
    skip_before_login = False

    def __init__(self, *_a, **_k):
        self.steps_run: List[int] = []
        _FakeVnetmapWorkflow.instances.append(self)

    def set_output_callback(self, _cb):
        return None

    def set_credentials(self, _creds):
        return None

    def validate_prerequisites(self):
        return True, "ok"

    def run_step(self, step_id):
        self.steps_run.append(step_id)
        if step_id == 2 and self.skip_before_login:
            return {"success": False, "skipped": True, "skipped_before_switch_login": True, "message": "no switches"}
        if step_id == 4 and self.auth_failed_all:
            return {"success": False, "message": "auth failed", "switch_auth_failed_all": True}
        return {"success": True, "message": "ok", "switch_auth_failed_all": False}


_PREPROBE_CALLS: List[Dict[str, Any]] = []


def _run_job(source: str, switch_password: str) -> Dict[str, Any]:
    """Drive ``_run_report_job`` through the port-map phase; bail at data collection."""
    from app import _run_report_job, create_flask_app

    _FakeVnetmapWorkflow.instances = []
    _PREPROBE_CALLS.clear()
    handler = MagicMock()
    handler.authenticate.return_value = True
    handler.get_all_data.return_value = {}
    lldp_calls: List[Dict[str, Any]] = []

    def _fake_lldp(_app, params, _seg_cp, _logger):
        lldp_calls.append(params)
        return True

    params: Dict[str, Any] = {
        "cluster_ip": IP,
        "auth_method": "password",
        "username": "support",
        "password": "pw",
        "node_user": "vastdata",
        "node_password": "node-pw",
        "switch_user": "cumulus",
        "switch_password": switch_password,
        "run_vnetmap": True,
        "vnetmap_source": source,
        "include_health_check": False,
        "enable_port_mapping": False,
        "output_dir": tempfile.mkdtemp(prefix="net7_job_"),
    }

    def _fake_preprobe(**kwargs):
        _PREPROBE_CALLS.append(kwargs)
        return {}

    with patch("api_handler.create_vast_api_handler", return_value=handler), patch(
        "app._preprobe_switch_passwords_for_job", side_effect=_fake_preprobe
    ), patch("app._resolve_early_cluster_paths", return_value=(None, None)), patch(
        "workflows.vnetmap_workflow.VnetmapWorkflow", _FakeVnetmapWorkflow
    ), patch(
        "app._run_lldp_workflow_for_job", side_effect=_fake_lldp
    ):
        _run_report_job(create_flask_app(), params)
    return {"vnetmap_runs": len(_FakeVnetmapWorkflow.instances), "lldp_runs": len(lldp_calls)}


class TestReporterJobSourceSelection:
    def setup_method(self):
        _FakeVnetmapWorkflow.auth_failed_all = False
        _FakeVnetmapWorkflow.skip_before_login = False

    def teardown_method(self):
        _FakeVnetmapWorkflow.skip_before_login = False

    def test_auto_falls_back_to_lldp_when_vnetmap_skips_before_login(self):
        _FakeVnetmapWorkflow.skip_before_login = True
        assert _run_job("auto", "pw") == {"vnetmap_runs": 1, "lldp_runs": 1}
        assert _FakeVnetmapWorkflow.instances[0].steps_run == [1, 2]

    def test_explicit_vnetmap_does_not_fall_back_after_a_skip(self):
        _FakeVnetmapWorkflow.skip_before_login = True
        assert _run_job("vnetmap", "pw") == {"vnetmap_runs": 1, "lldp_runs": 0}

    def test_auto_without_switch_creds_runs_lldp_only(self):
        with patch("utils.switch_password_candidates.resolve_switch_password_candidates", return_value=[]):
            assert _run_job("auto", "") == {"vnetmap_runs": 0, "lldp_runs": 1}

    def test_auto_with_creds_runs_vnetmap_only_when_login_works(self):
        assert _run_job("auto", "pw") == {"vnetmap_runs": 1, "lldp_runs": 0}

    def test_auto_falls_back_to_lldp_when_every_login_fails(self):
        _FakeVnetmapWorkflow.auth_failed_all = True
        assert _run_job("auto", "pw") == {"vnetmap_runs": 1, "lldp_runs": 1}

    def test_explicit_vnetmap_never_falls_back(self):
        _FakeVnetmapWorkflow.auth_failed_all = True
        assert _run_job("vnetmap", "pw") == {"vnetmap_runs": 1, "lldp_runs": 0}

    def test_explicit_lldp_skips_switch_login(self):
        assert _run_job("lldp", "pw") == {"vnetmap_runs": 0, "lldp_runs": 1}

    def test_lldp_source_does_not_preprobe_switches_for_vnetmap(self):
        _run_job("lldp", "pw")
        assert [c["has_vnetmap"] for c in _PREPROBE_CALLS] == [False]

    def test_vnetmap_source_still_preprobes(self):
        _run_job("auto", "pw")
        assert [c["has_vnetmap"] for c in _PREPROBE_CALLS] == [True]

    def test_autofill_candidates_alone_are_not_switch_creds(self):
        with patch("utils.switch_password_candidates.resolve_switch_password_candidates", return_value=["default"]):
            assert _run_job("auto", "") == {"vnetmap_runs": 0, "lldp_runs": 1}


class TestRunLLDPWorkflowForJob:
    def test_runs_every_step_with_node_credentials_only(self):
        from app import _run_lldp_workflow_for_job, create_flask_app

        wf = MagicMock()
        wf.validate_prerequisites.return_value = (True, "ok")
        wf.get_steps.return_value = [{"id": i} for i in range(1, 6)]
        wf.run_step.return_value = {"success": True}
        params = {
            "cluster_ip": IP,
            "node_user": "vastdata",
            "node_password": "node-pw",
            "switch_password": "sw-pw",
            "ssh_host": "127.0.0.1",
            "ssh_port": 2222,
        }
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf):
            assert _run_lldp_workflow_for_job(create_flask_app(), params, None, MagicMock()) is True

        creds = wf.set_credentials.call_args[0][0]
        assert "switch_password" not in creds
        assert creds["ssh_host"] == "127.0.0.1" and creds["ssh_port"] == 2222
        assert [c.args[0] for c in wf.run_step.call_args_list] == [1, 2, 3, 4, 5]

    def test_step_failure_returns_false(self):
        from app import _run_lldp_workflow_for_job, create_flask_app

        wf = MagicMock()
        wf.validate_prerequisites.return_value = (True, "ok")
        wf.get_steps.return_value = [{"id": 1}, {"id": 2}]
        wf.run_step.side_effect = [{"success": True}, {"success": False, "message": "LLDP not running"}]
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf):
            params = {"cluster_ip": IP, "node_password": "pw"}
            assert _run_lldp_workflow_for_job(create_flask_app(), params, None, MagicMock()) is False

    def _cleanup_wf(self, side_effect):
        wf = MagicMock()
        wf.CLEANUP_STEPS = (6,)
        wf.CLEANUP_REQUIRED_AFTER_STEP = 1
        wf.validate_prerequisites.return_value = (True, "ok")
        wf.get_steps.return_value = [{"id": i} for i in range(1, 7)]
        wf.run_step.side_effect = side_effect
        return wf

    def test_failed_step_still_removes_the_run_dir(self):
        from app import _run_lldp_workflow_for_job, create_flask_app

        wf = self._cleanup_wf(lambda sid: {"success": sid != 3})
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf):
            params = {"cluster_ip": IP, "node_password": "pw"}
            assert _run_lldp_workflow_for_job(create_flask_app(), params, None, MagicMock()) is False
        assert [c.args[0] for c in wf.run_step.call_args_list] == [1, 2, 3, 6]

    def test_cancel_still_removes_the_run_dir(self):
        from app import _JobCancelled, _run_lldp_workflow_for_job, create_flask_app

        def run_step(sid):
            if sid == 2:
                raise _JobCancelled()
            return {"success": True}

        wf = self._cleanup_wf(run_step)
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf):
            with pytest.raises(_JobCancelled):
                _run_lldp_workflow_for_job(
                    create_flask_app(), {"cluster_ip": IP, "node_password": "pw"}, None, MagicMock()
                )
        assert [c.args[0] for c in wf.run_step.call_args_list] == [1, 2, 6]

    def test_cancel_between_steps_still_removes_the_run_dir(self):
        from app import _JobCancelled, _run_lldp_workflow_for_job, create_flask_app

        checks = iter([None, _JobCancelled()])

        def check_cancel(_app):
            exc = next(checks)
            if exc is not None:
                raise exc

        wf = self._cleanup_wf(lambda sid: {"success": True})
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf), patch(
            "app._check_cancel", side_effect=check_cancel
        ):
            with pytest.raises(_JobCancelled):
                _run_lldp_workflow_for_job(
                    create_flask_app(), {"cluster_ip": IP, "node_password": "pw"}, None, MagicMock()
                )
        assert [c.args[0] for c in wf.run_step.call_args_list] == [1, 6]

    def test_success_runs_cleanup_once(self):
        from app import _run_lldp_workflow_for_job, create_flask_app

        wf = self._cleanup_wf(lambda sid: {"success": True})
        with patch("workflows.vnetmap_lldp_workflow.VnetmapLLDPWorkflow", return_value=wf):
            assert _run_lldp_workflow_for_job(
                create_flask_app(), {"cluster_ip": IP, "node_password": "pw"}, None, MagicMock()
            )
        assert [c.args[0] for c in wf.run_step.call_args_list] == [1, 2, 3, 4, 5, 6]


# ---------------------------------------------------------------------------
# One-Shot
# ---------------------------------------------------------------------------


def _runner(ops: List[str], source: str = "auto", switch_password: str = "pw", candidates: Optional[List[str]] = None):
    from oneshot_runner import OneShotRunner

    with patch("oneshot_runner._shared_resolve_switch_password_candidates", return_value=candidates or []):
        return OneShotRunner(
            selected_ops=ops,
            credentials={
                "cluster_ip": IP,
                "username": "support",
                "password": "pw",
                "node_user": "vastdata",
                "node_password": "node-pw",
                "switch_user": "cumulus",
                "switch_password": switch_password,
                "vnetmap_source": source,
            },
        )


def _registry(auth_failed_all: bool = False, skip_before_login: bool = False):
    order: List[str] = []

    def make(op_id):
        wf = MagicMock()
        wf.name = op_id
        wf.get_steps.return_value = [{"id": i, "name": f"S{i}"} for i in range(1, 7 if op_id == "vnetmap" else 6)]

        def run_step(step_id):
            order.append(f"{op_id}:{step_id}")
            if op_id == "vnetmap" and step_id == 2 and skip_before_login:
                return {
                    "success": False,
                    "skipped": True,
                    "skipped_before_switch_login": True,
                    "message": "no switches",
                }
            if op_id == "vnetmap" and step_id == 4 and auth_failed_all:
                return {"success": False, "message": "auth", "switch_auth_failed_all": True}
            return {"success": True, "message": "ok"}

        wf.run_step.side_effect = run_step
        return wf

    registry = MagicMock()
    registry.get.side_effect = make
    return registry, order


def _ops_run(order: List[str]) -> List[str]:
    return list(dict.fromkeys(entry.split(":")[0] for entry in order))


class TestOneShotPortMapSource:
    def test_effective_ops_swap_when_no_switch_creds(self):
        assert _runner(["vnetmap"], switch_password="")._effective_ops() == {"vnetmap_lldp"}
        assert _runner(["vnetmap"], source="lldp")._effective_ops() == {"vnetmap_lldp"}
        assert _runner(["vnetmap"])._effective_ops() == {"vnetmap"}

    def test_credentials_check_does_not_need_switch_password_for_lldp(self):
        runner = _runner(["vnetmap"], switch_password="")
        assert runner._validate_credentials().status == "pass"
        assert _runner(["vnetmap"], source="vnetmap", switch_password="")._validate_credentials().status == "fail"

    def test_vnetmap_op_runs_lldp_when_source_is_lldp(self):
        registry, order = _registry()
        runner = _runner(["vnetmap"], source="lldp")
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap_lldp"]
        assert runner._state.operation_results["vnetmap"] == "success"
        assert runner._produced_port_map_source == "lldp"

    def test_auto_falls_back_after_every_login_fails(self):
        registry, order = _registry(auth_failed_all=True)
        runner = _runner(["vnetmap"])
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap", "vnetmap_lldp"]
        assert runner._state.operation_results["vnetmap_output"] == "success"
        assert "LLDP" in runner._state.operation_details["vnetmap"]
        assert runner._produced_port_map_source == "lldp"

    def test_auto_falls_back_when_vnetmap_skips_before_login(self):
        registry, order = _registry(skip_before_login=True)
        runner = _runner(["vnetmap"])
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap", "vnetmap_lldp"]
        assert "vnetmap:3" not in order
        assert runner._state.operation_results["vnetmap"] == "success"
        assert "skipped before any switch login (no switches)" in runner._state.operation_details["vnetmap"]
        assert runner._produced_port_map_source == "lldp"

    def test_explicit_vnetmap_does_not_fall_back_after_a_skip(self):
        registry, order = _registry(skip_before_login=True)
        runner = _runner(["vnetmap"], source="vnetmap")
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap"]
        assert runner._state.operation_results["vnetmap"] == "skipped"

    def test_auto_keeps_vnetmap_when_login_works(self):
        registry, order = _registry()
        runner = _runner(["vnetmap"])
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap"]
        assert runner._produced_port_map_source == "vnetmap"

    def test_explicit_vnetmap_never_falls_back(self):
        registry, order = _registry(auth_failed_all=True)
        runner = _runner(["vnetmap"], source="vnetmap")
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap"]
        assert runner._state.operation_results["vnetmap"] == "failed"

    def test_both_selected_runs_lldp_once(self):
        registry, order = _registry()
        runner = _runner(["vnetmap", "vnetmap_lldp"], source="lldp")
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap_lldp"]

    @pytest.mark.parametrize("source", ["vnetmap", "auto"])
    def test_both_selected_with_switch_login_runs_both(self, source):
        registry, order = _registry()
        runner = _runner(["vnetmap", "vnetmap_lldp"], source=source)
        with patch("workflows.WorkflowRegistry", registry):
            runner._run_operations()
        assert _ops_run(order) == ["vnetmap", "vnetmap_lldp"]
        assert runner._state.operation_results["vnetmap"] == "success"

    def test_autofill_candidates_alone_pick_lldp_and_pass_validation(self):
        runner = _runner(["vnetmap"], switch_password="", candidates=["default"])
        runner._credentials["use_default_creds"] = True
        assert runner._effective_ops() == {"vnetmap_lldp"}
        assert runner._validate_credentials().status == "pass"

    def test_report_phase_discovery_prefers_produced_source(self, tmp_path):
        scripts = tmp_path / "output" / "scripts"
        scripts.mkdir(parents=True)
        lldp = _touch(scripts, f"vnetmap_lldp_output_{IP}_20261201_100000.txt")
        _touch(scripts, f"vnetmap_output_{IP}_20261202_100000.txt")
        runner = _runner(["vnetmap"])
        runner._produced_port_map_source = "lldp"
        with patch("utils.get_data_dir", return_value=tmp_path):
            assert runner._find_latest_topology_output(IP) == (lldp, "lldp")


# ---------------------------------------------------------------------------
# Bundler and Results scanner
# ---------------------------------------------------------------------------


class TestBundlerAndScanner:
    def test_bundler_picks_lldp_files_into_vnetmap_categories(self, tmp_path):
        from result_bundler import ResultBundler

        scripts = tmp_path / "output" / "scripts"
        scripts.mkdir(parents=True)
        _touch(scripts, f"vnetmap_output_{IP}_20261201_100000.txt", mtime=1_000_000_000)
        (scripts / f"vnetmap_lldp_results_{IP}_20261202_100000.json").write_text(json.dumps({"cluster_ip": IP}))
        _touch(scripts, f"vnetmap_lldp_output_{IP}_20261202_100000.txt", mtime=2_000_000_000)

        collected = ResultBundler(output_dir=tmp_path / "bundles").collect_results(tmp_path / "output", cluster_ip=IP)
        assert collected["vnetmap"].name.startswith("vnetmap_lldp_results_")
        assert collected["vnetmap_output"].name.startswith("vnetmap_lldp_output_")

    def test_scanner_lists_lldp_files(self, tmp_path):
        from result_scanner import ResultScanner

        scripts = tmp_path / "output" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / f"vnetmap_lldp_results_{IP}_20261202_100000.json").write_text(json.dumps({"cluster_ip": IP}))
        _touch(scripts, f"vnetmap_lldp_output_{IP}_20261202_100000.txt")

        entries = ResultScanner(data_dir=tmp_path).scan_all(cluster_ip=IP)["vnetmap"]
        names = sorted(e["filename"] if "filename" in e else e["name"] for e in entries)
        assert names == [
            f"vnetmap_lldp_output_{IP}_20261202_100000.txt",
            f"vnetmap_lldp_results_{IP}_20261202_100000.json",
        ]


@pytest.fixture(autouse=True)
def _isolate_data_dir(tmp_path, monkeypatch):
    """Keep Reporter jobs from reading or writing the real data dir."""
    import app
    import utils

    monkeypatch.setattr(utils, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app, "get_data_dir", lambda: tmp_path)

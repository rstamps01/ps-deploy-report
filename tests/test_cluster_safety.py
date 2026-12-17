"""SAFE-1: a blocked workflow is hidden, refused by the server and sends nothing to the cluster.

No workflow is blocked today (owner, 2026-12-17); the guard is exercised by blocking the three
workflows that drive external tools for the duration of a test."""

import socket
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Callable, List
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from workflows import WorkflowRegistry  # noqa: E402
from workflows.cluster_safety import BLOCKED_WORKFLOWS, blocked_message  # noqa: E402

BLOCKED = ["vperfsanity", "support_tool", "log_bundle"]
MODULES = {
    "vperfsanity": "workflows.vperfsanity_workflow",
    "support_tool": "workflows.support_tool_workflow",
    "log_bundle": "workflows.log_bundle_workflow",
}
CREDS = {
    "cluster_ip": "192.0.2.10",
    "node_user": "vastdata",
    "node_password": "x",
    "username": "admin",
    "password": "x",
    "switch_user": "cumulus",
    "switch_password": "x",
}


def _refuser(contacts: List[str], name: str) -> Callable[..., None]:
    def _refuse(*_a, **_k):
        contacts.append(name)
        raise ConnectionRefusedError(f"SAFE-1 test: {name} attempted")

    return _refuse


@pytest.fixture
def blocked():
    """Block the three tool workflows for one test."""
    with patch.dict(BLOCKED_WORKFLOWS, {wf_id: f"test reason for {wf_id}" for wf_id in BLOCKED}):
        yield


@pytest.fixture
def cluster_contacts():
    """Records (and refuses) every socket connect, subprocess, remote command and API login."""
    contacts: List[str] = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(socket.socket, "connect", _refuser(contacts, "socket.connect")))
        stack.enter_context(patch.object(socket.socket, "connect_ex", _refuser(contacts, "socket.connect_ex")))
        stack.enter_context(patch("subprocess.Popen", _refuser(contacts, "subprocess")))
        stack.enter_context(patch("utils.ssh_adapter.run_ssh_command", _refuser(contacts, "ssh")))
        stack.enter_context(patch("script_runner.ScriptRunner.execute_remote", _refuser(contacts, "execute_remote")))
        stack.enter_context(patch("api_handler.create_vast_api_handler", _refuser(contacts, "api")))
        for module_name in MODULES.values():
            module = sys.modules[module_name]
            if hasattr(module, "run_ssh_command"):
                stack.enter_context(patch.object(module, "run_ssh_command", _refuser(contacts, "ssh")))
        yield contacts


def test_no_workflow_is_blocked():
    assert BLOCKED_WORKFLOWS == {}


@pytest.mark.parametrize("workflow_id", BLOCKED)
def test_tool_workflows_are_enabled(workflow_id, client):
    listed = {w["id"]: w for w in client.get("/advanced-ops/workflows").get_json()["workflows"]}
    assert listed[workflow_id]["enabled"] is True
    assert {w["id"]: w for w in WorkflowRegistry.list_all()}[workflow_id]["enabled"] is True


@pytest.mark.usefixtures("blocked")
def test_message_names_the_reason_and_the_rule():
    msg = blocked_message("support_tool")
    assert "test reason for support_tool" in msg
    assert "no core cluster file or object is changed" in msg


def test_cluster_safety_rule_is_always_applied():
    rule = (ROOT / ".cursor" / "rules" / "cluster-safety-18.mdc").read_text()
    assert "alwaysApply: true" in rule
    assert "Core cluster files and objects are never" in rule


# -- Workflow steps ------------------------------------------------------------


@pytest.mark.parametrize("workflow_id", BLOCKED)
@pytest.mark.usefixtures("blocked")
def test_every_step_is_refused_without_contacting_the_cluster(workflow_id, cluster_contacts):
    wf = WorkflowRegistry.get(workflow_id)
    wf.set_credentials(dict(CREDS))
    messages = []
    wf.set_output_callback(lambda level, msg, details=None: messages.append((level, msg)))

    for step in wf.get_steps():
        result = wf.run_step(step["id"])
        assert result == {
            "success": False,
            "skipped": True,
            "blocked": True,
            "message": blocked_message(workflow_id),
        }

    assert cluster_contacts == []
    assert wf._script_runner is None
    assert messages == []


# -- Listing -------------------------------------------------------------------


@pytest.fixture
def client():
    from app import create_flask_app

    return create_flask_app(config={"DEVELOPER_MODE": True}).test_client()


@pytest.mark.usefixtures("blocked")
def test_workflows_endpoint_lists_blocked_as_disabled(client):
    listed = {w["id"]: w for w in client.get("/advanced-ops/workflows").get_json()["workflows"]}
    for workflow_id in BLOCKED:
        assert listed[workflow_id]["enabled"] is False
    assert listed["switch_config"]["enabled"] is True


# -- Advanced Ops --------------------------------------------------------------


@pytest.mark.parametrize("workflow_id", BLOCKED)
@pytest.mark.usefixtures("blocked")
def test_advanced_ops_start_route_returns_403(workflow_id, client, cluster_contacts):
    resp = client.post("/advanced-ops/start", data={"workflow_id": workflow_id, **CREDS})
    assert resp.status_code == 403
    body = resp.get_json()
    assert body["blocked"] == [workflow_id]
    assert blocked_message(workflow_id) in body["error"]
    assert cluster_contacts == []


@pytest.mark.parametrize("workflow_id", BLOCKED)
@pytest.mark.usefixtures("blocked")
def test_advanced_ops_manager_refuses_blocked_workflow(workflow_id, cluster_contacts):
    from advanced_ops import AdvancedOpsManager

    manager = AdvancedOpsManager()
    assert manager.start_workflow(workflow_id, dict(CREDS)) is False
    assert manager.is_running() is False
    assert cluster_contacts == []


@pytest.mark.usefixtures("blocked")
def test_advanced_ops_step_of_blocked_workflow_is_skipped_before_identity_lookup(
    cluster_contacts,
):
    from advanced_ops import AdvancedOpsManager, StepStatus

    manager = AdvancedOpsManager()
    with patch.dict(BLOCKED_WORKFLOWS, clear=True):
        assert manager.start_workflow("vperfsanity", dict(CREDS)) is True

    result = manager.run_step(1, dict(CREDS))
    assert result.status is StepStatus.SKIPPED
    assert result.message == blocked_message("vperfsanity")
    assert cluster_contacts == []


# -- One-Shot ------------------------------------------------------------------


@pytest.mark.parametrize("route", ["/advanced-ops/oneshot/validate", "/advanced-ops/oneshot/start"])
@pytest.mark.usefixtures("blocked")
def test_oneshot_routes_return_403_before_building_a_runner(route, client, cluster_contacts):
    with patch("oneshot_runner.OneShotRunner", _refuser(cluster_contacts, "runner")):
        resp = client.post(route, json={"selected_ops": ["switch_config", "log_bundle"], **CREDS})
    assert resp.status_code == 403
    assert resp.get_json()["blocked"] == ["log_bundle"]
    assert cluster_contacts == []


def _runner(ops):
    from oneshot_runner import OneShotRunner

    return OneShotRunner(selected_ops=ops, credentials=dict(CREDS), include_health=False)


@pytest.mark.usefixtures("blocked")
def test_oneshot_runner_drops_blocked_ops_and_records_the_reason():
    runner = _runner(["switch_config", *BLOCKED])
    assert runner._selected_ops == ["switch_config"]
    results = runner._state.operation_results
    details = runner._state.operation_details
    assert results == {"vperfsanity": "skipped", "support_tools": "skipped", "log_bundle": "skipped"}
    assert details["support_tools"] == blocked_message("support_tool")


@pytest.mark.usefixtures("blocked")
def test_oneshot_prevalidation_sends_no_probe_for_blocked_ops(cluster_contacts):
    runner = _runner(list(BLOCKED))
    with (
        patch.object(runner, "_validate_cluster_api", return_value=MagicMock()),
        patch.object(runner, "_validate_tool_freshness", return_value=MagicMock()),
    ):
        results = runner.run_prevalidation()

    names = {r["name"] for r in results}
    assert not names & {"Node SSH", "Internet Access", "vperfsanity VIP Pool", "vperfsanity Duration"}
    assert cluster_contacts == []


@pytest.mark.usefixtures("blocked")
def test_oneshot_run_all_never_runs_a_blocked_workflow(cluster_contacts):
    runner = _runner(["switch_config", *BLOCKED])
    requested = []
    fake = MagicMock()
    fake.name = "Switch Config"
    fake.get_steps.return_value = [{"id": 1, "name": "Step 1"}]
    fake.run_step.return_value = {"success": True, "message": "ok"}

    def _get(op_id):
        requested.append(op_id)
        return fake

    with (
        patch("workflows.WorkflowRegistry.get", side_effect=_get),
        patch.object(runner, "_validate_switch_ssh"),
        patch.object(runner, "_resolve_cluster_identity_early"),
        patch.object(runner, "_run_bundling"),
        patch.object(runner, "_persist_ops_log"),
    ):
        result = runner.run_all()

    assert result["status"] == "completed"
    assert requested == ["switch_config"]
    assert runner._state.total_operations == 2  # switch_config + bundling
    assert runner._state.operation_results["vperfsanity"] == "skipped"
    assert cluster_contacts == []


@pytest.mark.usefixtures("blocked")
def test_oneshot_records_a_blocked_step_result_as_skipped_not_failed(cluster_contacts):
    with patch.dict(BLOCKED_WORKFLOWS, clear=True):
        runner = _runner(["log_bundle"])
    runner._run_operations()

    assert runner._state.operation_results["log_bundle"] == "skipped"
    assert blocked_message("log_bundle") in runner._state.operation_details["log_bundle"]
    assert cluster_contacts == []

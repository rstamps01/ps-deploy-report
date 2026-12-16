"""SAFE-1: workflows that change existing cluster files or objects are blocked and send nothing."""

import sys
from pathlib import Path
from unittest.mock import patch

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


def test_blocked_set_is_exactly_the_audited_violations():
    assert sorted(BLOCKED_WORKFLOWS) == sorted(BLOCKED)


@pytest.mark.parametrize("workflow_id", BLOCKED)
def test_listed_as_disabled(workflow_id):
    listed = {w["id"]: w for w in WorkflowRegistry.list_all()}
    assert listed[workflow_id]["enabled"] is False


@pytest.mark.parametrize("workflow_id", BLOCKED)
def test_every_step_is_refused_without_contacting_the_cluster(workflow_id):
    wf = WorkflowRegistry.get(workflow_id)
    wf.set_credentials(
        {
            "cluster_ip": "192.0.2.10",
            "node_user": "vastdata",
            "node_password": "x",
            "username": "admin",
            "password": "x",
        }
    )
    messages = []
    wf.set_output_callback(lambda level, msg, details=None: messages.append((level, msg)))

    def _no_cluster(*_a, **_k):
        raise AssertionError("a blocked workflow contacted the cluster")

    module = sys.modules[MODULES[workflow_id]]
    patches = [patch("script_runner.ScriptRunner.execute_remote", _no_cluster)]
    if hasattr(module, "run_ssh_command"):
        patches.append(patch.object(module, "run_ssh_command", _no_cluster))
    for p in patches:
        p.start()
    try:
        for step in wf.get_steps():
            result = wf.run_step(step["id"])
            assert result["success"] is False
            assert result["blocked"] is True
            assert result["message"] == blocked_message(workflow_id)
    finally:
        for p in patches:
            p.stop()
    assert messages and all(level == "error" for level, _ in messages)


def test_message_names_the_change_and_the_rule():
    msg = blocked_message("support_tool")
    assert "/vast/data/vast_support_tools.py" in msg
    assert "nothing existing on the cluster is changed" in msg


@pytest.mark.parametrize("template", ["reporter.html", "advanced_ops.html"])
def test_pages_hide_disabled_workflows(template):
    assert "wf.enabled" in (ROOT / "frontend" / "templates" / template).read_text()


def test_cluster_safety_rule_is_always_applied():
    rule = (ROOT / ".cursor" / "rules" / "cluster-safety-18.mdc").read_text()
    assert "alwaysApply: true" in rule
    assert "never edited, overwritten" in rule

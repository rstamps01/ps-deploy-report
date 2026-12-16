"""Cluster safety: workflows blocked because they change existing files or objects on the cluster.

Owner rule (2026-12-16, SAFE-1): no existing file on the cluster is ever edited, overwritten,
moved or removed. Only files a workflow adds for testing may be touched, and it removes them
afterwards. A workflow listed here refuses every step until it is reworked to follow that rule.
"""

from typing import Any, Dict, Iterable, List

BLOCKED_WORKFLOWS: Dict[str, str] = {
    "vperfsanity": (
        "before creating anything it deletes existing 'vperfsanity' views in every tenant and the "
        "'vperfsanity' view policy and user, force-unmounts /mnt/vperfsanity and stops elbencho"
    ),
    "support_tool": (
        "it overwrites and re-owns /vast/data/vast_support_tools.py, and the tool appends to and "
        "rotates the existing /vast/data/support-checks/support-checks.log"
    ),
    "log_bundle": "it runs 'sudo rm -rf' on the fixed path /tmp/vast_log_bundle before staging logs",
}


def blocked_message(workflow_id: str) -> str:
    """Operator-facing reason a workflow is blocked."""
    return (
        f"Blocked: this workflow changes existing files or objects on the cluster ({BLOCKED_WORKFLOWS[workflow_id]}). "
        "It stays disabled until it is reworked so that nothing existing on the cluster is changed (SAFE-1)."
    )


def blocked_ids(workflow_ids: Iterable[str]) -> List[str]:
    """The requested workflow ids that are blocked, in request order."""
    return [wf_id for wf_id in workflow_ids if wf_id in BLOCKED_WORKFLOWS]


def blocked_result(workflow_id: str) -> Dict[str, Any]:
    """Step result returned for every step of a blocked workflow; nothing is sent to the cluster.

    ``skipped`` makes both runners stop the workflow without counting it as failed or running
    its cleanup steps, which would themselves contact the cluster.
    """
    return {"success": False, "skipped": True, "blocked": True, "message": blocked_message(workflow_id)}

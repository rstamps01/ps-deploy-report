"""Cluster safety: workflows blocked because they would change core cluster files or objects.

Owner rule (SAFE-1, clarified 2026-12-17): core cluster files and objects are never changed.
Resources that belong to an external validation tool (vperfsanity, vast_support_tools.py, ...),
including leftovers from that tool's earlier runs, and the /tmp staging a workflow uses may be
added, replaced and removed. A workflow listed here is hidden, refused by the server and refuses
every step. Adding or removing an entry needs owner approval.
"""

from typing import Any, Dict, Iterable, List

BLOCKED_WORKFLOWS: Dict[str, str] = {}


def blocked_message(workflow_id: str) -> str:
    """Operator-facing reason a workflow is blocked."""
    return (
        f"Blocked: this workflow would change core cluster files or objects ({BLOCKED_WORKFLOWS[workflow_id]}). "
        "It stays disabled until it is reworked so that no core cluster file or object is changed (SAFE-1)."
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

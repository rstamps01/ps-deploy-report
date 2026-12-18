"""
vnetmap_lldp Workflow (NET-7)

6-step workflow that maps node data ports to switch ports from the LLDP neighbour data on
the nodes, using ``vnetmap_lldp.py --operation show-mapping``. No switch login is needed,
so it covers customer-managed switches where vnetmap.py cannot run.

The workflow never edits, overwrites or removes an existing file on the cluster. The tool
runs from a fresh ``mktemp -d`` folder that the cleanup step removes (also after a failure
or cancel). The tool's only two writes (``/userdata/switch_mapping.json`` and
``~/logs/vnetmap_<ts>.log``) are redirected into that folder, and the existing mapping
file is fingerprinted read-only before and after the run. Only the audited tool (version and
SHA-256) runs.
LLDP service and package state is only read (``tests/test_vnetmap_lldp_guardrails.py``).
"""

import base64
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from script_runner import ScriptRunner
from tool_manager import ToolManager
from utils.logger import get_logger
from utils.ssh_adapter import run_ssh_command

logger = get_logger(__name__)

TOOL_NAME = "vnetmap_lldp.py"
TOOL_OPERATION = "show-mapping"
MAPPING_FILE = "/userdata/switch_mapping.json"
RUN_DIR_TEMPLATE = "/tmp/asbuilt_lldp.XXXXXXXX"  # nosec B108 - unique per run, removed by step 6
RUN_DIR_RE = re.compile(r"^/tmp/asbuilt_lldp\.[A-Za-z0-9]{8}$")
# Versions whose writes are known to be exactly SWITCH_MAPPING_FILE and LOG_DIR; any other
# version is refused until it is re-audited. The SHA-256 pins the audited bytes, so a changed
# file that keeps the version string is refused too.
AUDITED_TOOL_VERSIONS = ("1.0.1",)
AUDITED_TOOL_SHA256: Tuple[str, ...] = tuple(ToolManager.TOOLS[TOOL_NAME]["audited_sha256"])
SHA256_RE = re.compile(r"\b[0-9a-f]{64}\b")
SHOW_MAPPING_SSH_TIMEOUT_S = 900
# TOOL_TIMEOUT_S + the 10 s kill grace + SSH connect time stays under the step 3 SSH
# timeout, so the remote tool is stopped and the guard still runs before the channel gives up.
TOOL_TIMEOUT_S = 840
TOOL_TIMEOUT_RCS = (124, 137)
CONFLUENCE_PAGE = "7347404806"
MARKER = "[asbuilt-reporter]"

LLDP_NOT_RUNNING_MESSAGE = (
    "LLDP is not running on the nodes. Enabling it changes node configuration; "
    f"arrange it with the customer (Confluence {CONFLUENCE_PAGE})."
)
LLDPAD_PACKAGE_MISSING_MESSAGE = (
    "No node has the lldpad package installed. The vnetmap_lldp tool requires lldpad and stops "
    "without it unless forced (-f), and this workflow never forces it. Arrange the package with "
    f"the customer (Confluence {CONFLUENCE_PAGE})."
)


WRAPPER_SOURCE = f"""
import hashlib, os, re, sys, types
sys.dont_write_bytecode = True
d = sys.argv[1]
tool = os.path.join(d, {TOOL_NAME!r})
with open(tool, "rb") as f:
    raw = f.read()
h = hashlib.sha256(raw).hexdigest()
m = re.search(r"^__version__\\s*=\\s*['\\"]([^'\\"]+)['\\"]", raw.decode("utf-8", "replace"), re.M)
v = m.group(1) if m else None
if v not in {AUDITED_TOOL_VERSIONS!r} or h not in {AUDITED_TOOL_SHA256!r}:
    print({MARKER!r} + " tool-unaudited: vnetmap_lldp.py version %s (sha256 %s) is not audited; not run" % (v, h[:16]))
    sys.exit(4)
mod = types.ModuleType("vnetmap_lldp_tool")
mod.__file__ = tool
sys.modules[mod.__name__] = mod
exec(compile(raw, tool, "exec"), mod.__dict__)
if getattr(mod, "SWITCH_MAPPING_FILE", None) != {MAPPING_FILE!r} or getattr(mod, "LOG_DIR", None) != os.path.expanduser("~/logs"):
    print({MARKER!r} + " tool-unaudited: vnetmap_lldp.py write paths changed; not run")
    sys.exit(4)
mod.SWITCH_MAPPING_FILE = os.path.join(d, "switch_mapping.json")
mod.LOG_DIR = os.path.join(d, "logs")
sys.argv = [{TOOL_NAME!r}, "--operation", {TOOL_OPERATION!r}]
mod.main()
"""


def build_tool_command(run_dir: str) -> str:
    """The only interpreter command sent to the CNode: the wrapper, run against ``run_dir``.

    ``-B -I`` keep Python from writing bytecode or reading ``PYTHON*`` variables, the user
    site or the current folder before the wrapper starts; ``timeout`` stops the tool even if
    SSH drops. ``run_dir`` must stay within the first 4 KB of the command line, where
    ``pkill -f`` (:func:`build_stop_tool_command`) can see it.
    """
    encoded = base64.b64encode(WRAPPER_SOURCE.encode()).decode()
    return (
        f"timeout -k 10 {TOOL_TIMEOUT_S} python3 -B -I -c "
        f"\"import base64;exec(base64.b64decode('{encoded}'))\" {run_dir}"
    )


def build_show_mapping_script(run_dir: str) -> str:
    """Build the single remote shell command that runs show-mapping without touching existing files.

    The tool runs from ``run_dir`` with its mapping file and log redirected into it. The
    existing ``/userdata/switch_mapping.json`` is only fingerprinted (``stat`` with
    nanosecond times, plus a hash when readable) before and after. The marker is
    ``guard-unchanged`` or ``guard-changed``, or ``guard-unknown`` when either fingerprint
    could not be taken. The tool's exit status is preserved.

    Raises:
        ValueError: ``run_dir`` is not a per-run ``mktemp`` folder.
    """
    if not RUN_DIR_RE.match(run_dir):
        raise ValueError(f"Refusing to run outside a per-run folder: {run_dir!r}")
    m = MAPPING_FILE
    return (
        f"_vlm_fp() {{ if [ -e {m} ]; then stat -c '%s %y %z %i %a %u:%g' {m} || echo FPERR; "
        f"if [ -r {m} ]; then sha256sum < {m} || echo FPERR; fi; else echo absent; fi; }}; "
        "_VLM_G0=$(_vlm_fp 2>&1); "
        f"ulimit -c 0; cd {run_dir} && {build_tool_command(run_dir)}; _VLM_RC=$?; "
        "_VLM_G1=$(_vlm_fp 2>&1); "
        f'case "$_VLM_G0 $_VLM_G1" in *FPERR*) echo "{MARKER} guard-unknown: {m} could not be fingerprinted";; '
        f'*) if [ "$_VLM_G0" = "$_VLM_G1" ]; then echo "{MARKER} guard-unchanged: {m}"; '
        f'else echo "{MARKER} guard-changed: {m} changed during the run"; fi;; esac; '
        "exit $_VLM_RC"
    )


def build_stop_tool_command(run_dir: str) -> str:
    """Stop this user's processes that still reference ``run_dir`` (TERM, then KILL 1 s later if any matched).

    The pattern is bracketed (``[/]tmp/...[.]...``) so it never matches the command line of
    the shell running it, and this command must not contain ``run_dir`` literally.

    Raises:
        ValueError: ``run_dir`` is not a per-run ``mktemp`` folder.
    """
    if not RUN_DIR_RE.match(run_dir):
        raise ValueError(f"Refusing to stop processes outside a per-run folder: {run_dir!r}")
    pattern = "[/]" + run_dir[1:].replace(".", "[.]")
    stop = f"pkill -u \"$(id -un)\" -f -- '{pattern}'"
    return f"if {stop}; then sleep 1; {stop.replace('pkill ', 'pkill -KILL ', 1)}; fi; true"


def parse_guard_markers(output: str) -> Dict[str, Any]:
    """Read the marker lines written by :func:`build_show_mapping_script` and the wrapper.

    The tool's own output comes first and may echo text from nodes and switches, so a marker
    line in it can only make the result fail: ``unchanged`` needs the last guard line (the
    shell's, printed after the tool exits) to say so, with no ``changed`` or ``unknown`` line
    anywhere.

    Returns:
        Dict with ``unchanged`` (True only when the guard confirmed the file is unchanged),
        ``changed``, ``unknown`` and ``unaudited`` flags, the wrapper's ``unaudited_message``,
        and the ``message`` of the last marker seen.
    """
    status: Dict[str, Any] = {
        "unchanged": False,
        "changed": False,
        "unknown": False,
        "unaudited": False,
        "unaudited_message": None,
        "message": None,
    }
    last_guard = None
    for raw in (output or "").splitlines():
        line = raw.strip()
        if not line.startswith(MARKER):
            continue
        kind, _, text = line[len(MARKER) :].strip().partition(": ")
        if kind in ("guard-unchanged", "guard-changed", "guard-unknown"):
            last_guard = kind
            status["changed"] = status["changed"] or kind == "guard-changed"
            status["unknown"] = status["unknown"] or kind == "guard-unknown"
        elif kind == "tool-unaudited":
            status["unaudited"] = True
            status["unaudited_message"] = status["unaudited_message"] or text
        else:
            continue
        status["message"] = text
    status["unchanged"] = last_guard == "guard-unchanged" and not status["changed"] and not status["unknown"]
    return status


def _node_sort_key(node: str) -> Tuple[Any, ...]:
    parts = node.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return (0, *(int(p) for p in parts))
    return (1, node)


def parse_clush_lines(output: str) -> Dict[str, List[str]]:
    """Group ``clush`` output (``<node>: <line>``) by node, skipping clush's own messages.

    Args:
        output: Combined stdout/stderr of a ``clush -a`` call.

    Returns:
        Mapping of node to its output lines, in order.
    """
    by_node: Dict[str, List[str]] = {}
    for raw in (output or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("clush:"):
            continue
        node, sep, content = line.partition(": ")
        if not sep or not node or " " in node:
            continue
        by_node.setdefault(node, []).append(content.strip())
    return by_node


def assess_lldp_readiness(
    lldpd: Dict[str, List[str]],
    lldpad: Dict[str, List[str]],
    packages: Dict[str, List[str]],
) -> Dict[str, Any]:
    """Decide whether show-mapping can run from read-only per-node LLDP state.

    A service counts as running only when ``systemctl is-active`` printed exactly the token
    ``active`` (``inactive`` contains ``active`` as a substring, which is why the tool's own
    count is inflated).

    Args:
        lldpd: Per-node ``systemctl is-active lldpd`` output.
        lldpad: Per-node ``systemctl is-active lldpad`` output.
        packages: Per-node ``rpm -q lldpad lldpd`` output.

    Returns:
        Dict with per-node lists (``nodes``, ``lldpd_active``, ``lldpad_active``,
        ``active_nodes``, ``nodes_without_lldp``, ``lldpad_package_nodes``,
        ``lldpd_package_nodes``), ``ready`` and ``reason`` (``None``, ``"no_nodes"``,
        ``"not_running"`` or ``"no_lldpad_package"``).
    """

    def _is_active(lines: List[str]) -> bool:
        tokens = lines[0].split() if lines else []
        return bool(tokens) and tokens[0].lower() == "active"

    def _has_package(lines: List[str], name: str) -> bool:
        return any(line.split()[0].startswith(f"{name}-") for line in lines if line.split())

    nodes = sorted(set(lldpd) | set(lldpad) | set(packages), key=_node_sort_key)
    lldpd_active = [n for n in nodes if _is_active(lldpd.get(n, []))]
    lldpad_active = [n for n in nodes if _is_active(lldpad.get(n, []))]
    active = [n for n in nodes if n in lldpd_active or n in lldpad_active]
    lldpad_pkg = [n for n in nodes if _has_package(packages.get(n, []), "lldpad")]
    lldpd_pkg = [n for n in nodes if _has_package(packages.get(n, []), "lldpd")]

    if not nodes:
        reason: Optional[str] = "no_nodes"
    elif not active:
        reason = "not_running"
    elif not lldpad_pkg:
        reason = "no_lldpad_package"
    else:
        reason = None

    return {
        "nodes": nodes,
        "lldpd_active": lldpd_active,
        "lldpad_active": lldpad_active,
        "active_nodes": active,
        "nodes_without_lldp": [n for n in nodes if n not in active],
        "lldpad_package_nodes": lldpad_pkg,
        "lldpd_package_nodes": lldpd_pkg,
        "ready": reason is None,
        "reason": reason,
    }


class VnetmapLLDPWorkflow:
    """Port map from node-side LLDP with vnetmap_lldp.py (node credentials only)."""

    name = "VAST vnetmap (LLDP from nodes)"
    description = "Map node ports to switch ports from LLDP on the nodes with vnetmap_lldp.py (no switch login)"
    enabled = True
    min_vast_version = "5.0"

    REQUIRED_SCRIPTS = [TOOL_NAME]
    CLEANUP_STEPS = (6,)
    CLEANUP_REQUIRED_AFTER_STEP = 1

    def __init__(self):
        self._output_callback: Optional[Callable[[str, str, Optional[str]], None]] = None
        self._credentials: Dict[str, Any] = {}
        self._script_runner: Optional[ScriptRunner] = None
        self._output_dir: Optional[Path] = None
        self._step_data: Dict[str, Any] = {}

    def set_output_callback(self, callback: Callable[[str, str, Optional[str]], None]) -> None:
        self._output_callback = callback
        if self._script_runner:
            self._script_runner._output_callback = callback

    def set_output_dir(self, output_dir: Any) -> None:
        """Point local output at a per-cluster scripts dir (QP-2)."""
        self._output_dir = Path(output_dir)
        if self._script_runner is not None:
            self._script_runner.set_local_dir(self._output_dir)

    def set_credentials(self, credentials: Dict[str, Any]) -> None:
        self._credentials = credentials

    def _ssh_host(self) -> Optional[str]:
        """SSH target: the Teleport-forwarded local endpoint when set, else the cluster IP."""
        host = self._credentials.get("ssh_host") or self._credentials.get("cluster_ip")
        return str(host) if host else None

    def _ssh_port(self) -> int:
        """SSH port: the Teleport-forwarded local port when set, else 22."""
        try:
            return int(self._credentials.get("ssh_port") or 22)
        except (TypeError, ValueError):
            return 22

    def emit(self, level: str, message: str, details: Optional[str] = None) -> None:
        if self._output_callback:
            try:
                self._output_callback(level, message, details)
            except Exception:
                pass

    def get_steps(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": 1,
                "name": "Deploy vnetmap_lldp.py",
                "description": (
                    "Create a new per-run folder on the CNode (mktemp -d /tmp/asbuilt_lldp.*) and deploy "
                    "vnetmap_lldp.py into it (internet-first, local cache fallback). Only an audited release "
                    "is kept: a different download is replaced with the audited copy from the local cache."
                ),
            },
            {
                "id": 2,
                "name": "Check LLDP Readiness",
                "description": (
                    "Read-only: which clush, then systemctl is-active lldpd / lldpad and rpm -q lldpad lldpd "
                    "on every node. LLDP services and packages are never changed."
                ),
            },
            {
                "id": 3,
                "name": "Run show-mapping",
                "description": (
                    "Run vnetmap_lldp.py --operation show-mapping with its mapping file and log redirected "
                    f"into the per-run folder. No existing file is written; {MAPPING_FILE} is only "
                    "fingerprinted before and after to prove it is unchanged."
                ),
            },
            {
                "id": 4,
                "name": "Validate Results",
                "description": "Parse the LLDP connection map; nodes with fewer than two mapped ports are warned",
            },
            {
                "id": 5,
                "name": "Save Output",
                "description": "Save vnetmap_lldp output and results to the local output directory",
            },
            {
                "id": 6,
                "name": "Clean Up",
                "description": (
                    "Stop any tool process left in the per-run folder, then remove the folder from the CNode "
                    "(also runs after a failure or cancel)"
                ),
            },
        ]

    def validate_prerequisites(self) -> tuple[bool, str]:
        required = ["cluster_ip", "node_user", "node_password"]
        missing = [k for k in required if not self._credentials.get(k)]
        if missing:
            return False, "Missing credentials: " + ", ".join(missing)
        return True, "Prerequisites met"

    def run_step(self, step_id: int) -> Dict[str, Any]:
        step_methods = {
            1: self._step_deploy_tool,
            2: self._step_check_readiness,
            3: self._step_run_show_mapping,
            4: self._step_validate_results,
            5: self._step_save_output,
            6: self._step_cleanup,
        }

        method = step_methods.get(step_id)
        if not method:
            return {"success": False, "message": f"Invalid step ID: {step_id}"}

        if self._script_runner is None:
            self._script_runner = ScriptRunner(output_callback=self._output_callback, local_dir=self._output_dir)
        self._script_runner.set_ssh_port(self._ssh_port())

        try:
            return method()
        except Exception as e:
            logger.exception(f"Step {step_id} failed")
            return {"success": False, "message": str(e)}

    def _node_ssh(self, command: str, timeout: int = 60, login_shell: bool = False) -> Tuple[int, str, str]:
        user = self._credentials.get("node_user", "vastdata")
        host = self._ssh_host()
        self.emit("info", f"$ ssh {user}@{host} '{command}'")
        rc, stdout, stderr = run_ssh_command(
            host,
            user,
            self._credentials.get("node_password"),
            command,
            timeout=timeout,
            login_shell=login_shell,
            port=self._ssh_port(),
        )
        return int(rc), str(stdout or ""), str(stderr or "")

    def _clush_all(self, node_command: str) -> Dict[str, List[str]]:
        rc, stdout, stderr = self._node_ssh(f"clush -a '{node_command}'", timeout=120, login_shell=True)
        by_node = parse_clush_lines(f"{stdout}\n{stderr}")
        if rc != 0 and not by_node:
            self.emit("warn", f"clush returned rc={rc}: {(stderr or stdout).strip()[:200]}")
        return by_node

    def _step_deploy_tool(self) -> Dict[str, Any]:
        host = self._ssh_host()
        ssh_port = self._ssh_port()
        user = self._credentials.get("node_user", "vastdata")
        password = self._credentials.get("node_password")

        if not host:
            self.emit("error", "Cluster IP is required. Please fill in Connection Settings.")
            return {"success": False, "message": "Cluster IP is required"}
        if not password:
            self.emit("error", "Node SSH Password is required. Please fill in Connection Settings.")
            return {"success": False, "message": "Node SSH Password is required"}

        self.emit("info", f"Deploying {TOOL_NAME} to CNode (no switch credentials are used)...")
        rc, stdout, stderr = self._node_ssh(f"mktemp -d {RUN_DIR_TEMPLATE}", timeout=30)
        # Login scripts may print first; mktemp's own line is the last one that matches.
        created = [line.strip() for line in stdout.splitlines() if RUN_DIR_RE.match(line.strip())]
        run_dir = created[-1] if created else ""
        if rc != 0 or not run_dir:
            self.emit("error", f"Could not create a per-run folder on the CNode: {(stderr or stdout).strip()[:200]}")
            return {"success": False, "message": "Could not create a per-run folder on the CNode"}
        self._step_data["run_dir"] = run_dir
        self.emit("info", f"Target: {user}@{host}:{run_dir} (new folder, removed by the Clean Up step)")
        self.emit("info", "Strategy: Internet download first, local cache fallback")
        self.emit("info", "")

        tool_manager = ToolManager(output_callback=self._output_callback)
        ok, message = tool_manager.deploy_tool_to_cnode(
            TOOL_NAME, host, user, password, skip_mkdir=True, port=ssh_port, remote_dir=run_dir
        )
        if not ok:
            self.emit("error", f"Deployment failed for {TOOL_NAME}: {message}")
            return {"success": False, "message": f"Failed to deploy {TOOL_NAME}: {message}"}

        remote_path = f"{run_dir}/{TOOL_NAME}"
        self._step_data["remote_script"] = remote_path
        self.emit("info", f"When running steps one at a time, finish with step 6 (Clean Up) to remove {run_dir}.")

        digest = self._remote_sha256(remote_path)
        if digest not in AUDITED_TOOL_SHA256:
            self.emit(
                "warn",
                f"The deployed {TOOL_NAME} (sha256 {(digest or 'unknown')[:16]}) is not an audited release; "
                "using the audited copy from the local tool cache.",
            )
            if tool_manager.cached_tool_sha256(TOOL_NAME) not in AUDITED_TOOL_SHA256:
                self.emit(
                    "error",
                    f"No audited {TOOL_NAME} is available: the local tool cache does not hold an audited copy. "
                    "The published version must be audited before it can run.",
                )
                return {"success": False, "message": f"No audited {TOOL_NAME} available"}
            ok, message = tool_manager.copy_cached_tool_to_cnode(
                TOOL_NAME, host, user, password, remote_path, port=ssh_port
            )
            digest = self._remote_sha256(remote_path) if ok else None
            if digest not in AUDITED_TOOL_SHA256:
                self.emit("error", f"Could not deploy the audited {TOOL_NAME} from the local cache: {message}")
                return {"success": False, "message": f"Could not deploy the audited {TOOL_NAME}"}
        self._step_data["tool_sha256"] = digest
        self.emit("success", f"{TOOL_NAME} is an audited release (sha256 {str(digest)[:16]})")
        return {"success": True, "message": f"Deployed {TOOL_NAME} to CNode", "details": remote_path}

    def _remote_sha256(self, remote_path: str) -> Optional[str]:
        """SHA-256 of a file on the CNode (read-only), or None when it cannot be read."""
        rc, stdout, _stderr = self._node_ssh(f"sha256sum < {remote_path}", timeout=30)
        found = SHA256_RE.findall(stdout) if rc == 0 else []
        return str(found[-1]) if found else None

    def _step_check_readiness(self) -> Dict[str, Any]:
        self.emit("info", "Checking LLDP readiness (read-only; no service or package is changed)...")

        rc, stdout, stderr = self._node_ssh("which clush", timeout=30, login_shell=True)
        if rc != 0 or not stdout.strip():
            self.emit("error", "clush is not available on the CNode; vnetmap_lldp.py needs it to reach the nodes.")
            return {"success": False, "message": "clush is not available on the CNode"}
        self.emit("success", f"clush: {stdout.strip().splitlines()[0]}")

        lldpd = self._clush_all("systemctl is-active lldpd || true")
        lldpad = self._clush_all("systemctl is-active lldpad || true")
        packages = self._clush_all("rpm -q lldpad lldpd || true")

        readiness = assess_lldp_readiness(lldpd, lldpad, packages)
        self._step_data["readiness"] = readiness

        self.emit("info", "")
        self.emit("info", "─── LLDP state per node ───")
        for node in readiness["nodes"]:
            pkgs = [p for p in ("lldpad", "lldpd") if node in readiness[f"{p}_package_nodes"]]
            state_lldpd = (lldpd.get(node) or ["?"])[0]
            state_lldpad = (lldpad.get(node) or ["?"])[0]
            level = "info" if node in readiness["active_nodes"] else "warn"
            self.emit(
                level,
                f"  {node}  lldpd={state_lldpd}  lldpad={state_lldpad}  packages={','.join(pkgs) or 'none'}",
            )

        total = len(readiness["nodes"])
        active = len(readiness["active_nodes"])
        reason = readiness["reason"]
        if reason == "no_nodes":
            self.emit("error", "Could not read LLDP state from any node through clush.")
            return {"success": False, "message": "Could not read LLDP state from any node through clush"}
        if reason == "not_running":
            self.emit("error", LLDP_NOT_RUNNING_MESSAGE)
            return {"success": False, "message": LLDP_NOT_RUNNING_MESSAGE, "details": readiness}
        if reason == "no_lldpad_package":
            self.emit("error", LLDPAD_PACKAGE_MISSING_MESSAGE)
            return {"success": False, "message": LLDPAD_PACKAGE_MISSING_MESSAGE, "details": readiness}

        missing = readiness["nodes_without_lldp"]
        if missing:
            self.emit(
                "warn",
                f"LLDP is not active on {len(missing)} node(s): {', '.join(missing)}. "
                "Their ports will be missing from the map; enabling LLDP is arranged with the customer "
                f"(Confluence {CONFLUENCE_PAGE}).",
            )
            message = f"LLDP active on {active}/{total} node(s); {len(missing)} without LLDP"
        else:
            self.emit("success", f"LLDP active on all {total} node(s)")
            message = f"LLDP active on {active}/{total} node(s)"
        return {"success": True, "message": message, "details": readiness}

    def _step_run_show_mapping(self) -> Dict[str, Any]:
        host = self._ssh_host()
        user = self._credentials.get("node_user", "vastdata")
        password = self._credentials.get("node_password")

        run_dir = str(self._step_data.get("run_dir") or "")
        if not RUN_DIR_RE.match(run_dir):
            self.emit("error", "No per-run folder from the deploy step; show-mapping was not run.")
            return {"success": False, "message": "No per-run folder; show-mapping was not run"}

        self.emit("info", "Running vnetmap_lldp.py show-mapping (reads LLDP neighbours on the nodes)...")
        self.emit("info", f"The tool's mapping file and log go into {run_dir}; no existing file is written.")

        result = self._script_runner.execute_remote(
            host=host,
            username=user,
            password=password,
            command=build_show_mapping_script(run_dir),
            timeout=SHOW_MAPPING_SSH_TIMEOUT_S,
        )
        stdout = result.stdout or ""
        guard = parse_guard_markers(stdout)
        self._step_data["show_mapping_output"] = stdout
        self._step_data["existing_file_guard"] = guard
        self._step_data["tool_command"] = (
            f"{TOOL_NAME} --operation {TOOL_OPERATION} (wrapper redirects its writes into the per-run folder)"
        )

        if guard["unaudited"]:
            self.emit("error", f"{guard['unaudited_message']}. Re-audit the new version before allowing it.")
            return {"success": False, "message": "vnetmap_lldp.py version not audited; not run"}
        if guard["changed"]:
            self.emit(
                "error",
                f"ACTION REQUIRED: {MAPPING_FILE} changed while show-mapping ran. This workflow never writes it; "
                "check the file and report this run.",
            )
            return {"success": False, "message": f"{MAPPING_FILE} changed during the run", "details": stdout}
        if not guard["unchanged"]:
            why = "could not be fingerprinted" if guard["unknown"] else "no guard result was returned"
            self.emit(
                "error",
                f"Could not confirm that {MAPPING_FILE} is unchanged ({why}); the output is not used. "
                "Check the file on the CNode.",
            )
            return {"success": False, "message": f"Could not confirm that {MAPPING_FILE} is unchanged"}
        self.emit("success", f"{MAPPING_FILE}: unchanged (fingerprint checked before and after)")

        if result.returncode in TOOL_TIMEOUT_RCS:
            self.emit(
                "error", f"show-mapping timed out (limit {TOOL_TIMEOUT_S} s) or was stopped (rc={result.returncode})."
            )
            return {
                "success": False,
                "message": f"vnetmap_lldp show-mapping timed out or was stopped (rc={result.returncode})",
                "details": stdout,
            }
        if not result.success:
            self.emit("error", f"show-mapping exited with return code: {result.returncode}")
            return {
                "success": False,
                "message": f"vnetmap_lldp show-mapping failed with rc={result.returncode}",
                "details": result.stderr or stdout,
            }
        return {"success": True, "message": "show-mapping completed", "details": stdout}

    def _step_validate_results(self) -> Dict[str, Any]:
        output = self._step_data.get("show_mapping_output", "")
        self.emit("info", "Parsing vnetmap_lldp output...")
        self.emit("info", f"Output length: {len(output)} characters")

        try:
            from vnetmap_lldp_parser import parse_lldp_text
        except ImportError as exc:
            self.emit("error", f"LLDP output parser is not available: {exc}")
            return {"success": False, "message": "LLDP output parser is not available"}

        parsed = parse_lldp_text(output) or {}
        rows: List[Dict[str, Any]] = list(parsed.get("topology") or [])
        warnings: List[str] = []

        if parsed.get("operation_failed"):
            warnings.append("vnetmap_lldp reported 'Operation failed'; the map may be incomplete")

        status = parsed.get("lldp_service_status") or {}
        if status:
            self.emit(
                "info",
                f"Tool-reported LLDP service status: {status.get('active', 0)} active, "
                f"{status.get('inactive', 0)} inactive (informational; its count also matches 'inactive')",
            )

        ports_by_node: Dict[str, int] = {}
        for row in rows:
            node = str(row.get("hostname") or row.get("node_mgmt_ip") or row.get("node_ip") or "unknown")
            ports_by_node[node] = ports_by_node.get(node, 0) + 1
        under_mapped = {n: c for n, c in sorted(ports_by_node.items()) if c < 2}
        for node, count in under_mapped.items():
            warnings.append(f"Node {node}: {count} port mapped (expected at least 2)")

        switch_names = list(parsed.get("switch_names") or sorted({str(r.get("switch_name")) for r in rows}))
        readiness = self._step_data.get("readiness") or {}

        # Readiness names nodes by the address clush uses, which is the tool's "Node" column.
        mapped_addresses = {str(r.get("node_mgmt_ip")) for r in rows if r.get("node_mgmt_ip")}
        without_lldp = set(readiness.get("nodes_without_lldp") or [])
        unmapped = [
            {"node": n, "reason": "LLDP not running" if n in without_lldp else "no LLDP neighbour found"}
            for n in readiness.get("nodes", [])
            if n not in mapped_addresses
        ]
        for entry in unmapped:
            warnings.append(f"Node {entry['node']}: no port mapped ({entry['reason']})")

        results = {
            "total_connections": len(rows),
            "nodes_mapped": len(ports_by_node),
            "nodes_checked": len(readiness.get("nodes", [])),
            "ports_by_node": ports_by_node,
            "under_mapped_nodes": sorted(under_mapped),
            "unmapped_nodes": unmapped,
            "switch_names": switch_names,
            "lldp_service_status": status,
            "operation_failed": bool(parsed.get("operation_failed")),
            "warnings": warnings,
        }
        self._step_data["validation_results"] = results

        self.emit("info", "")
        self.emit("info", "─── Validation Summary ───")
        self.emit("info", f"Connections: {len(rows)}")
        self.emit("info", f"Nodes mapped: {len(ports_by_node)} (LLDP checked on {results['nodes_checked']})")
        self.emit("info", f"Switches (LLDP system names): {', '.join(switch_names) or 'none'}")
        for warning in warnings:
            self.emit("warn", f"  {warning}")

        if not rows:
            self.emit("error", "No LLDP connections found in the show-mapping output.")
            return {"success": False, "message": "No LLDP connections found", "details": "\n".join(warnings)}

        mapped_of = f"{len(ports_by_node)} of {results['nodes_checked']}" if unmapped else f"{len(ports_by_node)}"
        message = f"{len(rows)} connection(s) across {mapped_of} node(s) and {len(switch_names)} switch(es)"
        if warnings:
            message += f" ({len(warnings)} warning(s))"
        else:
            self.emit("success", message)
        return {"success": True, "message": message, "details": "\n".join(warnings) or None}

    def _step_save_output(self) -> Dict[str, Any]:
        self.emit("info", "Saving vnetmap_lldp results...")
        local_dir = self._script_runner.get_local_dir()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        cluster_ip = self._credentials.get("cluster_ip", "unknown")

        output_file = local_dir / f"vnetmap_lldp_output_{cluster_ip}_{timestamp}.txt"
        output_file.write_text(self._step_data.get("show_mapping_output", ""))
        self.emit("info", f"[SAVED] {output_file}")

        results_file = local_dir / f"vnetmap_lldp_results_{cluster_ip}_{timestamp}.json"
        results_data = {
            "timestamp": timestamp,
            "cluster_ip": cluster_ip,
            "source": "lldp",
            "tool_command": self._step_data.get("tool_command"),
            "tool_sha256": self._step_data.get("tool_sha256"),
            "readiness": self._step_data.get("readiness", {}),
            "validation": self._step_data.get("validation_results", {}),
            "existing_file_guard": self._step_data.get("existing_file_guard", {}),
            "remote_run_dir": self._step_data.get("run_dir"),
        }
        results_file.write_text(json.dumps(results_data, indent=2))
        self.emit("info", f"[SAVED] {results_file}")

        return {"success": True, "message": "Saved output files", "details": f"{output_file}\n{results_file}"}

    def _step_cleanup(self) -> Dict[str, Any]:
        run_dir = str(self._step_data.get("run_dir") or "")
        if not run_dir:
            self.emit("info", "No per-run folder to remove.")
            return {"success": True, "message": "Nothing to clean up"}
        if not RUN_DIR_RE.match(run_dir):
            self.emit("error", f"Refusing to remove {run_dir!r}: not a per-run folder created by this workflow.")
            return {"success": False, "message": "Refused to remove an unexpected path"}

        self.emit("info", f"Removing the per-run folder {run_dir} from the CNode...")
        # A tool left running (SSH dropped, cancel) could re-create the folder after rm.
        self._node_ssh(build_stop_tool_command(run_dir), timeout=30)
        rc, stdout, stderr = self._node_ssh(f"rm -rf -- {run_dir} && test ! -e {run_dir} && echo removed", timeout=60)
        if rc != 0 or "removed" not in stdout:
            self.emit("error", f"Could not remove {run_dir}: {(stderr or stdout).strip()[:200]}")
            return {"success": False, "message": f"Could not remove {run_dir} from the CNode"}
        self._step_data["run_dir_removed"] = True
        self.emit("success", f"Removed {run_dir}; nothing from this run is left on the CNode.")
        return {"success": True, "message": f"Removed {run_dir}"}

"""
One-Shot Runner for Advanced Operations

Orchestrates sequential execution of multiple Advanced Operations workflows
in a single pass: pre-validation, health checks, selected workflows, optional
As-Built report generation, and automatic result bundling.

Module boundary: may import health_checker, advanced_ops, result_bundler,
workflow registry, and the report pipeline (api_handler -> data_extractor ->
report_builder).  See architecture-03.mdc for full boundary rules.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests as _requests_lib

from tool_manager import TOOL_FRESHNESS_WARN_DAYS
from utils.alarm_policy import alarm_fail_on_from_config
from utils.logger import get_logger, is_access_log_record
from workflows.topology_source import (
    SOURCE_LLDP,
    SOURCE_VNETMAP,
    find_latest_topology_output,
    lldp_fallback_reason,
    normalize_topology_source,
    parse_topology_output,
    port_map_outcome,
    select_topology_source,
)
from utils.switch_password_candidates import (
    BUILTIN_AUTOFILL_SWITCH_PASSWORDS as _SHARED_BUILTIN_AUTOFILL_SWITCH_PASSWORDS,
    resolve_switch_password_candidates as _shared_resolve_switch_password_candidates,
)

logger = get_logger(__name__)

DOWNLOAD_DEPENDENT_OPS = frozenset({"vnetmap", "vnetmap_lldp", "support_tool", "vperfsanity"})
SSH_NODE_OPS = frozenset({"vnetmap", "vnetmap_lldp", "support_tool", "vperfsanity", "log_bundle", "network_config"})
# Operations that authenticate against the cluster switches.  ``vnetmap`` is
# included because its Step 4 invokes ``vnetmap.py`` with switch credentials
# and, on mixed-default clusters, relies on the per-switch password map that
# ``_validate_switch_ssh`` populates during pre-validation.  Skipping this
# check when vnetmap is selected would leave ``_switch_password_by_ip``
# empty, forcing the workflow back onto the legacy single-password
# candidate sweep even when the operator has correct credentials.
SSH_SWITCH_OPS = frozenset({"switch_config", "vnetmap"})

VPERFSANITY_DURATION_NOTICE = (
    "vperfsanity can take 1-4 hours on large clusters: writes, then up to 2 hours waiting for "
    "burst recovery, then reads. If it fails or is cancelled, its test data and infrastructure "
    "are cleaned up automatically."
)

_STATUS_ICONS = {
    "pass": "[PASS]",
    "warn": "[WARN]",
    "warning": "[WARN]",
    "fail": "[FAIL]",
    "error": "[ERR]",
    "info": "[INFO]",
    "skipped": "[SKIP]",
}
_STATUS_LEVELS = {"pass": "success", "warn": "warn", "warning": "warn", "fail": "error", "error": "error"}


def _status_icon(status: str) -> str:
    return _STATUS_ICONS.get(status, f"[{str(status).upper()}]")


# Config override for validation API calls: disable SSL verify, short timeout, single retry
_VALIDATION_API_CONFIG: Dict[str, Any] = {
    "api": {"verify_ssl": False, "timeout": 10, "max_retries": 1, "retry_delay": 1}
}


class _OneShotLogHandler(logging.Handler):
    """Routes Python logger output to the One-Shot output pane."""

    def __init__(self, callback):
        super().__init__(logging.DEBUG)
        self._callback = callback

    def emit(self, record):
        if is_access_log_record(record):
            return
        try:
            tier = "debug" if record.levelno <= logging.DEBUG else "live"
            level_map = {
                logging.DEBUG: "info",
                logging.INFO: "info",
                logging.WARNING: "warn",
                logging.ERROR: "error",
                logging.CRITICAL: "error",
            }
            ui_level = level_map.get(record.levelno, "info")
            msg = f"[{record.name}] {record.getMessage()}"
            if self._callback:
                self._callback(ui_level, msg, None, tier)
        except Exception:
            pass


@dataclass
class ValidationCheck:
    """Result of a single pre-validation check."""

    name: str
    status: str  # "pass" | "warn" | "fail" | "info"
    message: str
    category: str = ""  # "credentials" | "connectivity" | "internet" | "tools" | "notice"


def _build_switch_auth_exhausted_message(
    *,
    switch_ip: str,
    candidate_count: int,
    attempts: List[str],
) -> str:
    """RM-7: build an actionable ``[ERROR]`` message for an exhausted switch.

    When pre-validation burns through every ``(user, password)`` combo
    for a switch and none authenticate, the operator usually just sees a
    wall of ``[WARN]`` lines about individual combos failing.  This
    helper builds the single high-signal line that tells them exactly
    which switch failed, how many combos were tried, which usernames
    were attempted, and — crucially — where to add the real password so
    the next run succeeds.

    Kept as a module-level function so it's cheap to unit-test without
    spinning up an ``OneShotRunner`` instance.
    """
    users_tried: List[str] = []
    seen: set = set()
    for line in attempts or []:
        # Lines look like ``1. std-ssh cumulus@10.143.11.156: auth failed …``
        # or ``... interactive-ssh admin@10.143.11.156: …``.  Extract
        # everything between the last ``ssh `` and ``@`` for the user.
        try:
            head = line.split("@", 1)[0]
            if " " in head:
                candidate = head.rsplit(" ", 1)[-1].strip()
                if candidate and candidate not in seen:
                    seen.add(candidate)
                    users_tried.append(candidate)
        except Exception:
            continue

    users_part = ", ".join(users_tried) if users_tried else "unknown"
    return (
        f"Switch {switch_ip} auth exhausted: tried {candidate_count} credential "
        f"candidate(s) with username(s) {users_part}; all rejected (the VAST / "
        f"Cumulus / MLNX-OS published defaults were included automatically). "
        f"Add the site-specific password to "
        f"'advanced_operations.default_switch_passwords' in config/config.yaml "
        f"(or set the VAST_DEFAULT_SWITCH_PASSWORDS env var to a colon-separated "
        f"list) and re-run. Switch operations that depend on {switch_ip} "
        f"(vnetmap, switch_config) will be skipped or fail this run."
    )


@dataclass
class OneShotState:
    """Tracks overall one-shot execution progress."""

    phase: str = (
        "idle"  # idle | validating | health_checks | operations | report | bundling | completed | error | cancelled
    )
    current_operation: str = ""
    operation_index: int = 0
    total_operations: int = 0
    status: str = "idle"  # idle | running | completed | error | cancelled
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    error: Optional[str] = None
    bundle_path: Optional[str] = None
    validation_results: List[Dict[str, str]] = field(default_factory=list)
    # Per-operation outcome keyed by the bundler-facing category name
    # ("vnetmap", "vperfsanity", "support_tools", ...).  Values are
    # "success", "failed" or "skipped".  Used by the bundler to flag
    # stale/missing categories and by the UI to render per-op status.
    operation_results: Dict[str, str] = field(default_factory=dict)
    # Human-readable reason for a failed/skipped operation ("Step 3 (Run Support
    # Tools): ..."), surfaced in bundle placeholders so bundles explain failures.
    operation_details: Dict[str, str] = field(default_factory=dict)


class OneShotRunner:
    """Orchestrates one-shot execution of multiple Advanced Operations workflows."""

    def __init__(
        self,
        selected_ops: List[str],
        credentials: Dict[str, Any],
        include_report: bool = False,
        include_health: bool = True,
        cancel_event: Optional[threading.Event] = None,
        output_callback: Optional[Callable[..., None]] = None,
        config_path: Optional[str] = None,
        use_default_creds: bool = False,
    ):
        from workflows.cluster_safety import blocked_ids, blocked_message

        # SAFE-1: blocked ids never reach pre-validation (node/internet probes, the vperfsanity
        # VIP-pool login) or the operations phase.
        blocked = blocked_ids(selected_ops)
        self._selected_ops = [op for op in selected_ops if op not in blocked]
        self._credentials = credentials
        self._include_report = include_report
        self._include_health = include_health
        self._cancel_event = cancel_event or threading.Event()
        self._output_callback = output_callback
        self._config_path = config_path
        self._use_default_creds = use_default_creds
        self._state = OneShotState()
        for op_id in blocked:
            self._emit("warn", f"Skipping {op_id}: {blocked_message(op_id)}")
            for cat in self._categories_for(self._OP_CATEGORY_MAP.get(op_id, op_id)):
                self._state.operation_results[cat] = "skipped"
                self._state.operation_details[cat] = blocked_message(op_id)
        self._lock = threading.Lock()
        self._tunnel = None
        self._tunnel_address: Optional[str] = None
        # Teleport mode: forwarded local SSH endpoint (set by _setup_teleport_tunnel).
        self._teleport_ssh_host: Optional[str] = None
        self._teleport_ssh_port: int = 22
        self._switch_password_candidates: List[str] = self._resolve_switch_password_candidates()
        if self._switch_password_candidates:
            self._credentials.setdefault("switch_password_candidates", list(self._switch_password_candidates))
        # Populated by ``_validate_switch_ssh`` after the pre-validation probe
        # determines which credential combo authenticates against each switch.
        # Workflows (notably ``VnetmapWorkflow``) consume this via
        # ``_get_workflow_credentials`` so they can hand per-switch passwords
        # to tools like ``vnetmap.py --multiple-passwords`` in clusters where
        # different switches carry different default passwords.
        self._switch_password_by_ip: Dict[str, str] = {}
        self._switch_user_by_ip: Dict[str, str] = {}
        # QP-2: resolved once at job start (before operations) so every phase
        # writes under the same ``clusters/<key>/`` tree.  ``None`` means
        # segmentation is disabled (legacy flat layout).
        self._cluster_key: Optional[str] = None
        self._cluster_paths: Optional[Any] = None
        self._resolved_cluster_version: Optional[str] = None
        # NET-7: "vnetmap" or "lldp" once that port-map workflow succeeds in this run.
        self._produced_port_map_source: Optional[str] = None

    _SUPPORT_CREDS = {"username": "support", "password": "654321"}
    _ADMIN_CREDS = {"username": "admin", "password": "123456"}

    # RM-12: Autofill built-in defaults for the ``cumulus`` primary user.
    #
    # These are the three *published* default passwords documented in the
    # VAST installation guide (``Vastdata1!`` and its mixed-case twin) and
    # the Cumulus Linux factory default (``Cumu1usLinux!``).  They are NOT
    # site-specific secrets; any operator with a VAST install doc or a
    # Cumulus Linux doc already has them.
    #
    # The ``(admin, admin)`` MLNX-OS / Onyx factory default is contributed
    # separately by :func:`utils.ssh_adapter.build_switch_credential_combos`
    # so we do not list it here.  Site-specific per-switch passwords — the
    # ones RM-1 Supplementary scrubbed from the repo — still belong in
    # ``advanced_operations.default_switch_passwords`` in the operator's
    # local (gitignored) ``config/config.yaml`` or in the
    # ``VAST_DEFAULT_SWITCH_PASSWORDS`` environment variable.
    #
    # Shipping these three is the direct remediation for the regression
    # surfaced by ``10.143.11.156`` after RM-1 Supplementary: autofill was
    # advertised as "Autofill Password" in the UI but silently fell through
    # to the single UI-entered password when the operator's config had an
    # empty ``default_switch_passwords`` list.  Now "Autofill Password"
    # actually autofills.
    # Backward-compat alias for call sites and tests that reference the
    # class-level constant.  Canonical source of truth now lives in
    # :mod:`utils.switch_password_candidates` so the Reporter tile can
    # reuse the same defaults without importing ``OneShotRunner``.
    _BUILTIN_AUTOFILL_SWITCH_PASSWORDS: Tuple[str, ...] = _SHARED_BUILTIN_AUTOFILL_SWITCH_PASSWORDS

    def _resolve_switch_password_candidates(self) -> List[str]:
        """Build the ordered list of switch SSH passwords to try.

        Delegates to :func:`utils.switch_password_candidates.resolve_switch_password_candidates`;
        see that function's docstring for the full precedence rules.
        The Reporter tile (``src.app._run_report_job``) calls the same
        helper so both tiles share one implementation.
        """
        existing = self._credentials.get("switch_password_candidates")
        resolved: List[str] = _shared_resolve_switch_password_candidates(
            user_password=self._credentials.get("switch_password", ""),
            config_path=self._config_path,
            use_default_creds=self._use_default_creds,
            existing=existing if isinstance(existing, (list, tuple)) else None,
        )
        return resolved

    def _get_api_creds(self, phase: str) -> Dict[str, str]:
        """Return API credentials appropriate for the given phase.

        When default credentials are active the support account is used
        everywhere except vperfsanity, which requires admin.
        """
        if self._use_default_creds:
            if phase == "vperfsanity":
                return dict(self._ADMIN_CREDS)
            return dict(self._SUPPORT_CREDS)
        return {
            "username": self._credentials.get("username", ""),
            "password": self._credentials.get("password", ""),
        }

    def _has_switch_creds(self) -> bool:
        """A typed (or UI-autofilled) switch password, the credential the vnetmap check requires."""
        return bool(self._credentials.get("switch_password"))

    def _port_map_source(self) -> str:
        """Operator-selected port-map source for the vnetmap operation (NET-7)."""
        return str(normalize_topology_source(self._credentials.get("vnetmap_source")))

    def _effective_ops(self) -> set:
        """Selected ops, with vnetmap replaced by vnetmap_lldp when the source picks LLDP up front.

        Switch credentials are then not needed for vnetmap.
        """
        ops = set(self._selected_ops)
        if (
            "vnetmap" in ops
            and select_topology_source(self._port_map_source(), self._has_switch_creds()) == SOURCE_LLDP
        ):
            ops.discard("vnetmap")
            ops.add("vnetmap_lldp")
        return ops

    def _get_workflow_credentials(self, op_id: str) -> Dict[str, Any]:
        """Build the credential dict handed to a workflow's set_credentials().

        For vperfsanity with default creds, the API username/password are
        overridden to admin while the SSH credentials remain unchanged.
        """
        creds = dict(self._credentials)
        if self._use_default_creds and op_id == "vperfsanity":
            creds["username"] = self._ADMIN_CREDS["username"]
            creds["password"] = self._ADMIN_CREDS["password"]
        if self._switch_password_candidates:
            creds["switch_password_candidates"] = list(self._switch_password_candidates)
        # Per-switch credentials discovered during pre-validation.  Workflows
        # use this to talk to each switch with the exact password that
        # authenticated during the Switch SSH check rather than probing blind.
        if self._switch_password_by_ip:
            creds["switch_password_by_ip"] = dict(self._switch_password_by_ip)
        if self._switch_user_by_ip:
            creds["switch_user_by_ip"] = dict(self._switch_user_by_ip)
        if self._tunnel_address:
            creds["tunnel_address"] = self._tunnel_address
        if self._teleport_ssh_host:
            creds["ssh_host"] = self._teleport_ssh_host
            creds["ssh_port"] = self._teleport_ssh_port
        if self._tunnel:
            # VMSTunnel exposes these; TeleportTunnel does not (guarded).
            if getattr(self._tunnel, "vms_internal_ip", None):
                creds["vms_internal_ip"] = self._tunnel.vms_internal_ip
            if getattr(self._tunnel, "vms_management_ip", None):
                creds["vms_management_ip"] = self._tunnel.vms_management_ip
        return creds

    def seed_switch_credentials(
        self,
        switch_user_by_ip: Optional[Dict[str, str]] = None,
        switch_password_by_ip: Optional[Dict[str, str]] = None,
    ) -> None:
        """Pre-populate the per-switch credential map from an external source.

        The Web UI flow is split across two HTTP endpoints
        (``/advanced-ops/oneshot/validate`` runs pre-validation, then
        ``/advanced-ops/oneshot/start`` executes the operations), and each
        endpoint spins up a fresh ``OneShotRunner``.  Without this hook the
        per-switch password map discovered during pre-validation would be
        discarded the moment the operator clicks "Run", forcing
        ``VnetmapWorkflow`` to fall back to the legacy single-password
        candidate sweep even though we already know exactly which password
        authenticates against each switch.  ``app.py`` uses this setter to
        hand the map from the completed pre-validation runner to the new
        execution runner.
        """
        if switch_password_by_ip:
            for ip, pw in switch_password_by_ip.items():
                if ip and pw:
                    self._switch_password_by_ip[str(ip)] = str(pw)
        if switch_user_by_ip:
            for ip, user in switch_user_by_ip.items():
                if ip and user:
                    self._switch_user_by_ip[str(ip)] = str(user)

    @property
    def switch_password_by_ip(self) -> Dict[str, str]:
        """Read-only view of the per-switch winning password map."""
        return dict(self._switch_password_by_ip)

    @property
    def switch_user_by_ip(self) -> Dict[str, str]:
        """Read-only view of the per-switch winning SSH user map."""
        return dict(self._switch_user_by_ip)

    # ------------------------------------------------------------------
    # Output helper
    # ------------------------------------------------------------------

    def _emit(self, level: str, message: str, details: Optional[str] = None) -> None:
        if self._output_callback:
            try:
                self._output_callback(level, message, details, "status")
            except Exception:
                pass
        else:
            logger.info("[%s] %s", level, message)

    def _emit_health_results(self, results: List[Any]) -> None:
        """Emit one line per health check, plus the message for non-pass outcomes."""
        total = len(results)
        for idx, result in enumerate(results, start=1):
            level = _STATUS_LEVELS.get(result.status, "info")
            self._emit(level, f"  {_status_icon(result.status)} {result.check_name} ({idx}/{total})")
            if result.status in ("fail", "error", "warning", "skipped") and result.message:
                self._emit(level, f"        {result.message}")

    def _emit_live(self, level: str, message: str, details: Optional[str] = None) -> None:
        if self._output_callback:
            try:
                self._output_callback(level, message, details, "live")
            except Exception:
                pass

    def _emit_debug(self, level: str, message: str, details: Optional[str] = None) -> None:
        if self._output_callback:
            try:
                self._output_callback(level, message, details, "debug")
            except Exception:
                pass

    def _check_cancel(self) -> None:
        if self._cancel_event.is_set():
            with self._lock:
                self._state.status = "cancelled"
                self._state.phase = "cancelled"
                self._state.completed_at = datetime.now().isoformat()
            self._emit("warn", "One-shot execution cancelled by user")
            raise _OneShotCancelled("Cancelled by user")

    # ------------------------------------------------------------------
    # State access
    # ------------------------------------------------------------------

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "phase": self._state.phase,
                "current_operation": self._state.current_operation,
                "operation_index": self._state.operation_index,
                "total_operations": self._state.total_operations,
                "status": self._state.status,
                "started_at": self._state.started_at,
                "completed_at": self._state.completed_at,
                "error": self._state.error,
                "bundle_path": self._state.bundle_path,
                "validation_results": list(self._state.validation_results),
                "operation_results": dict(self._state.operation_results),
                "selected_operations": list(self._selected_ops),
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._state.status == "running" or self._state.phase == "validating"

    # ------------------------------------------------------------------
    # Pre-validation
    # ------------------------------------------------------------------

    def run_prevalidation(self) -> List[Dict[str, str]]:
        """Run pre-validation checks and return structured results.

        Returns:
            List of dicts with keys: name, status (pass/warn/fail/info), message, category.
        """
        checks: List[ValidationCheck] = []

        with self._lock:
            self._state.phase = "validating"
            self._state.status = "running"

        self._emit("info", "=" * 65)
        self._emit("info", "ONE-SHOT PRE-VALIDATION")
        self._emit("info", "=" * 65)

        try:
            if self._credentials.get("tech_port"):
                self._setup_tunnel()
            elif self._credentials.get("teleport"):
                self._setup_teleport_tunnel()

            self._check_cancel()
            checks.append(self._validate_credentials())
            self._check_cancel()
            checks.append(self._validate_cluster_api())

            health_needs_ssh = self._include_health and self._include_report
            effective_ops = self._effective_ops()
            needs_node_ssh = bool(effective_ops & SSH_NODE_OPS) or health_needs_ssh
            needs_switch_ssh = bool(effective_ops & SSH_SWITCH_OPS) or health_needs_ssh
            needs_internet = bool(effective_ops & DOWNLOAD_DEPENDENT_OPS)

            if needs_node_ssh:
                self._check_cancel()
                checks.append(self._validate_node_ssh())
            if needs_switch_ssh:
                self._check_cancel()
                checks.append(self._validate_switch_ssh())
            if needs_internet:
                self._check_cancel()
                checks.append(self._validate_internet_access())

            self._check_cancel()
            checks.append(self._validate_tool_freshness())

            if "vperfsanity" in self._selected_ops:
                self._check_cancel()
                checks.append(self._validate_vip_pool())
                checks.append(
                    ValidationCheck(
                        name="vperfsanity Duration",
                        status="info",
                        message=VPERFSANITY_DURATION_NOTICE,
                        category="notice",
                    )
                )
        except _OneShotCancelled:
            checks.append(ValidationCheck("Cancelled", "fail", "Pre-validation cancelled by user.", ""))
        finally:
            self._teardown_tunnel()

        results = [{"name": c.name, "status": c.status, "message": c.message, "category": c.category} for c in checks]

        with self._lock:
            self._state.validation_results = results
            if self._state.status != "cancelled":
                self._state.status = "idle"
                self._state.phase = "idle"

        for c in checks:
            self._emit(_STATUS_LEVELS.get(c.status, "info"), f"{_status_icon(c.status)} {c.name}: {c.message}")

        self._emit("info", "-" * 65)
        return results

    def _validate_credentials(self) -> ValidationCheck:
        cluster_ip = self._credentials.get("cluster_ip", "").strip()
        username = self._credentials.get("username", "").strip()
        password = self._credentials.get("password", "")

        if not cluster_ip:
            return ValidationCheck("Credentials", "fail", "Cluster IP is required.", "credentials")
        if not username or not password:
            api_token = self._credentials.get("api_token", "").strip()
            if not api_token:
                return ValidationCheck(
                    "Credentials", "fail", "API username/password or API token required.", "credentials"
                )

        effective_ops = self._effective_ops()
        needs_node = bool(effective_ops & SSH_NODE_OPS)
        needs_switch = bool(effective_ops & SSH_SWITCH_OPS)
        if needs_node and not self._credentials.get("node_password"):
            return ValidationCheck(
                "Credentials", "fail", "Node SSH password required for selected operations.", "credentials"
            )
        if needs_switch and not self._credentials.get("switch_password"):
            return ValidationCheck(
                "Credentials", "fail", "Switch SSH password required for selected operations.", "credentials"
            )

        return ValidationCheck("Credentials", "pass", "All required credentials provided.", "credentials")

    def _validate_cluster_api(self) -> ValidationCheck:
        cluster_ip = self._credentials.get("cluster_ip", "").strip()
        if not cluster_ip:
            return ValidationCheck("Cluster API", "fail", "No cluster IP to test.", "connectivity")

        if self._credentials.get("tech_port"):
            return self._validate_tech_port_discovery(cluster_ip)

        if self._credentials.get("teleport"):
            return self._validate_teleport_tunnel(cluster_ip)

        try:
            url = f"https://{cluster_ip}/api/clusters/"
            # Intentional [B501]: VAST VMS uses self-signed certs; verify_ssl disabled is the documented default.
            resp = _requests_lib.get(url, timeout=10, verify=False)  # noqa: S501  # nosec B501
            if resp.status_code in (200, 401, 403):
                return ValidationCheck(
                    "Cluster API", "pass", f"Cluster API reachable (HTTP {resp.status_code}).", "connectivity"
                )
            return ValidationCheck(
                "Cluster API", "warn", f"Cluster responded with HTTP {resp.status_code}.", "connectivity"
            )
        except Exception as exc:
            return ValidationCheck("Cluster API", "fail", f"Cannot reach cluster API: {exc}", "connectivity")

    def _validate_vip_pool(self) -> ValidationCheck:
        """Confirm the vperfsanity VIP pool exists and has VIPs assigned to CNodes.

        Uses the same query as vperfsanity's ``vast_get_vippool_cnodes.sh``
        (``vips/?vippool__name=<pool>``), so a wrong pool name fails here
        instead of at the workflow's Prepare Infrastructure step.
        """
        from workflows.vperfsanity_workflow import VperfsanityWorkflow

        name = "vperfsanity VIP Pool"
        pool = (self._credentials.get("vip_pool") or "").strip() or VperfsanityWorkflow.DEFAULT_VIP_POOL
        vips: Any = None
        pools: Any = None
        try:
            from api_handler import create_vast_api_handler

            api = create_vast_api_handler(
                cluster_ip=self._credentials.get("cluster_ip", "").strip(),
                username=self._credentials.get("username"),
                password=self._credentials.get("password"),
                token=self._credentials.get("api_token"),
                config=_VALIDATION_API_CONFIG,
                tunnel_address=self._tunnel_address,
            )
            api.authenticate()
            vips = api._make_api_request("vips/", params={"vippool__name": pool})
            if isinstance(vips, list) and not vips:
                pools = api._make_api_request("vippools/")
            api.close()
        except Exception as exc:
            return ValidationCheck(name, "warn", f"Could not verify VIP pool '{pool}': {exc}", "configuration")

        if not isinstance(vips, list):
            return ValidationCheck(
                name, "warn", f"Could not verify VIP pool '{pool}': no response from the VIPs API.", "configuration"
            )

        cnodes = {v.get("cnode") for v in vips if isinstance(v, dict) and v.get("cnode")}
        if cnodes:
            return ValidationCheck(
                name,
                "pass",
                f"VIP pool '{pool}' has {len(vips)} VIP(s) on {len(cnodes)} CNode(s).",
                "configuration",
            )
        if vips:
            return ValidationCheck(
                name,
                "fail",
                f"VIP pool '{pool}' exists but none of its VIPs are assigned to a CNode, so vperfsanity "
                "cannot prepare its test clients. Check the pool in VMS before running vperfsanity.",
                "configuration",
            )

        protocol_pools = [
            str(p.get("name"))
            for p in (pools if isinstance(pools, list) else [])
            if isinstance(p, dict) and p.get("name") and str(p.get("role", "")).upper() == "PROTOCOLS"
        ]
        hint = f" Protocol VIP pools on this cluster: {', '.join(protocol_pools)}." if protocol_pools else ""
        return ValidationCheck(
            name,
            "fail",
            f"VIP pool '{pool}' not found on the cluster.{hint} "
            "Set the vperfsanity VIP Pool field to an existing pool and re-run.",
            "configuration",
        )

    def _validate_teleport_tunnel(self, cluster_ip: str) -> "ValidationCheck":
        """In Teleport mode, verify the tsh tunnel is up and the API answers."""
        if not self._tunnel_address:
            return ValidationCheck(
                "Cluster API",
                "fail",
                "Teleport tunnel not established. Verify `tsh login` and the node target.",
                "connectivity",
            )
        try:
            url = f"https://{self._tunnel_address}/api/clusters/"
            # Intentional [B501]: VAST VMS uses self-signed certs.
            resp = _requests_lib.get(url, timeout=10, verify=False)  # noqa: S501  # nosec B501
            if resp.status_code in (200, 401, 403):
                return ValidationCheck(
                    "Cluster API",
                    "pass",
                    f"Teleport: API reachable via tunnel {self._tunnel_address} (HTTP {resp.status_code}).",
                    "connectivity",
                )
            return ValidationCheck(
                "Cluster API",
                "warn",
                f"Teleport tunnel up but API returned HTTP {resp.status_code}.",
                "connectivity",
            )
        except Exception as exc:
            return ValidationCheck(
                "Cluster API",
                "fail",
                f"Teleport tunnel up but API unreachable: {exc}",
                "connectivity",
            )

    def _validate_tech_port_discovery(self, cluster_ip: str) -> "ValidationCheck":
        """In Tech Port mode, verify VMS discovery instead of direct API access."""
        if self._tunnel and self._tunnel_address:
            return ValidationCheck(
                "Cluster API",
                "pass",
                f"Tech Port: VMS discovered (internal={self._tunnel.vms_internal_ip}, "
                f"management={self._tunnel.vms_management_ip}), tunnel={self._tunnel_address}.",
                "connectivity",
            )
        node_user = self._credentials.get("node_user", "vastdata")
        node_password = self._credentials.get("node_password", "")
        if not node_password:
            return ValidationCheck(
                "Cluster API",
                "fail",
                "Tech Port mode requires Node SSH password for VMS discovery.",
                "connectivity",
            )
        try:
            from utils.vms_tunnel import discover_vms_management_ip

            vms_internal, vms_mgmt = discover_vms_management_ip(
                cluster_ip,
                node_user,
                node_password,
                timeout=15,
            )
            return ValidationCheck(
                "Cluster API",
                "pass",
                f"Tech Port: VMS discovered (internal={vms_internal}, management={vms_mgmt}).",
                "connectivity",
            )
        except Exception as exc:
            return ValidationCheck(
                "Cluster API",
                "fail",
                f"Tech Port: VMS discovery failed: {exc}",
                "connectivity",
            )

    def _validate_node_ssh(self) -> ValidationCheck:
        cluster_ip = self._credentials.get("cluster_ip", "").strip()
        node_user = self._credentials.get("node_user", "vastdata")
        node_password = self._credentials.get("node_password", "")

        if not node_password:
            return ValidationCheck("Node SSH", "fail", "Node SSH password not provided.", "connectivity")

        # Teleport mode: SSH to the forwarded local CNode endpoint.
        node_host = self._teleport_ssh_host or cluster_ip
        node_port = self._teleport_ssh_port if self._teleport_ssh_host else 22

        try:
            from utils.ssh_adapter import run_ssh_command

            rc, stdout, _stderr = run_ssh_command(
                node_host, node_user, node_password, "hostname", timeout=15, port=node_port
            )
            if rc == 0:
                hostname = stdout.strip() if stdout else "unknown"
                return ValidationCheck("Node SSH", "pass", f"Node SSH connected ({hostname}).", "connectivity")
            return ValidationCheck(
                "Node SSH",
                "warn",
                f"SSH connected but command failed (rc={rc}). Health check SSH tiers may be limited.",
                "connectivity",
            )
        except Exception as exc:
            return ValidationCheck(
                "Node SSH",
                "warn",
                f"Cannot SSH to node ({exc}). Health check Tiers 2-3 and SSH-dependent operations may fail. Fix credentials/network or proceed with limitations.",
                "connectivity",
            )

    _SWITCH_AUTH_FAILURE_INDICATORS = (
        "authentication failed",
        "permission denied",
        "login incorrect",
        "access denied",
    )
    _SWITCH_CONNECTIVITY_FAILURE_INDICATORS = (
        "timed out",
        "timeout",
        "connection refused",
        "connection failed",
        "unable to connect",
        "no route to host",
        "host unreachable",
        "network is unreachable",
        "name or service not known",
    )

    @classmethod
    def _stderr_is_auth_failure(cls, stderr: str) -> bool:
        """True when stderr looks like a credential problem vs. connectivity/command issue."""
        if not stderr:
            return False
        lowered = stderr.lower()
        return any(token in lowered for token in cls._SWITCH_AUTH_FAILURE_INDICATORS)

    @classmethod
    def _stderr_is_connectivity_failure(cls, stderr: str) -> bool:
        """True when stderr indicates the switch is not reachable at the network/SSH layer."""
        if not stderr:
            return False
        lowered = stderr.lower()
        return any(token in lowered for token in cls._SWITCH_CONNECTIVITY_FAILURE_INDICATORS)

    def _switch_jump_kwargs(self) -> Dict[str, Any]:
        """Return jump-host SSH kwargs matching the workflow path.

        In Tech Port mode the Reporter has no direct L3 path to the cluster
        management network, so switch SSH must ProxyJump through a cluster
        node.  :meth:`SwitchConfigWorkflow._jump_kwargs` uses exactly this
        shape; pre-validation must match or it will falsely report switches
        as unreachable/auth-failed on clusters where only some switches are
        reachable from the Reporter's LAN.
        """
        node_password = self._credentials.get("node_password")
        if not node_password:
            return {}
        # Teleport mode: jump through the forwarded local SSH endpoint.
        if self._teleport_ssh_host:
            kwargs: Dict[str, Any] = {
                "jump_host": self._teleport_ssh_host,
                "jump_user": self._credentials.get("node_user", "vastdata"),
                "jump_password": node_password,
            }
            if self._teleport_ssh_port != 22:
                kwargs["jump_port"] = self._teleport_ssh_port
            return kwargs
        if not self._tunnel_address:
            return {}
        return {
            "jump_host": self._credentials.get("cluster_ip"),
            "jump_user": self._credentials.get("node_user", "vastdata"),
            "jump_password": node_password,
        }

    def _probe_switch_candidates(self, switch_ip: str, switch_user: str, candidates: List[str]) -> Dict[str, Any]:
        """Probe a single switch with each ``(user, password)`` combination.

        Builds the combo list via
        :func:`utils.ssh_adapter.build_switch_credential_combos` so this
        pre-validation step agrees with
        :meth:`ExternalPortMapper._detect_switch_os` and
        :meth:`SwitchConfigWorkflow._step_discover_switches` on which
        credentials to try (Cumulus default first, then Onyx's
        ``admin``/factory password, then Onyx with a VMS-synced password).

        Uses the same ProxyJump kwargs as the runtime workflow so Tech Port
        mode routes through a cluster node instead of going direct.

        Returns a dict with keys: ``status`` (``pass`` / ``reachable`` /
        ``auth_failed`` / ``unreachable``), ``user`` / ``password`` (winning
        pair when status is ``pass`` or ``reachable``), and ``detail``
        (human-readable note).
        """
        from utils.ssh_adapter import run_ssh_command, run_interactive_ssh, build_switch_credential_combos

        combos = build_switch_credential_combos(switch_user, list(candidates or []))
        if not combos:
            return {"status": "auth_failed", "user": None, "password": None, "detail": "no credentials available"}

        jump_kwargs = self._switch_jump_kwargs()
        via = f" via ProxyJump {jump_kwargs['jump_host']}" if jump_kwargs else ""
        self._emit(
            "info",
            f"  Probing {switch_ip} with {len(combos)} credential combo(s){via}",
        )
        attempt_log: List[str] = []

        last_stderr = ""
        last_rc = -1
        reachable_user: Optional[str] = None
        reachable_password: Optional[str] = None
        connectivity_failure = False

        def _stderr_snippet(s: str) -> str:
            if not s:
                return "no stderr"
            line = s.strip().split("\n")[-1][:160]
            return line or "empty"

        for idx, (user, password) in enumerate(combos, start=1):
            rc, stdout, stderr = run_ssh_command(switch_ip, user, password, "hostname", timeout=15, **jump_kwargs)
            last_rc, last_stderr = rc, stderr

            if rc == 0:
                attempt_log.append(f"{idx}. std-ssh {user}@{switch_ip}: OK")
                self._emit("info", f"    combo {idx}/{len(combos)} std-ssh {user}@{switch_ip}: OK")
                return {
                    "status": "pass",
                    "user": user,
                    "password": password,
                    "detail": stdout.strip() or switch_ip,
                    "attempt_log": attempt_log,
                }

            if self._stderr_is_connectivity_failure(stderr):
                # Network/SSH-layer failure — retrying with another credential
                # combo will hit the same error.  Bail out.
                reason = _stderr_snippet(stderr)
                attempt_log.append(f"{idx}. std-ssh {user}@{switch_ip}: connectivity — {reason}")
                self._emit(
                    "warn",
                    f"    combo {idx}/{len(combos)} std-ssh {user}@{switch_ip}: connectivity — {reason}",
                )
                connectivity_failure = True
                break

            if self._stderr_is_auth_failure(stderr):
                attempt_log.append(f"{idx}. std-ssh {user}@{switch_ip}: auth failed — {_stderr_snippet(stderr)}")
                self._emit(
                    "info",
                    f"    combo {idx}/{len(combos)} std-ssh {user}@{switch_ip}: auth failed — "
                    f"{_stderr_snippet(stderr)}",
                )
                # Onyx often rejects std-ssh auth in a way that looks like a permission
                # denial — retry through the MLNX-OS interactive path.  If that also
                # fails we move on to the next credential combo.
                rc_i, stdout_i, stderr_i = run_interactive_ssh(
                    switch_ip, user, password, "show version", timeout=15, **jump_kwargs
                )
                last_rc, last_stderr = rc_i, stderr_i
                if rc_i == 0:
                    attempt_log.append(f"{idx}. interactive-ssh {user}@{switch_ip}: OK")
                    self._emit(
                        "info",
                        f"    combo {idx}/{len(combos)} interactive-ssh {user}@{switch_ip}: OK",
                    )
                    return {
                        "status": "pass",
                        "user": user,
                        "password": password,
                        "detail": (stdout_i.strip().split("\n")[0] if stdout_i else switch_ip),
                        "attempt_log": attempt_log,
                    }
                if self._stderr_is_connectivity_failure(stderr_i):
                    reason = _stderr_snippet(stderr_i)
                    attempt_log.append(f"{idx}. interactive-ssh {user}@{switch_ip}: connectivity — {reason}")
                    self._emit(
                        "warn",
                        f"    combo {idx}/{len(combos)} interactive-ssh {user}@{switch_ip}: connectivity — "
                        f"{reason}",
                    )
                    connectivity_failure = True
                    break
                if self._stderr_is_auth_failure(stderr_i):
                    attempt_log.append(
                        f"{idx}. interactive-ssh {user}@{switch_ip}: auth failed — {_stderr_snippet(stderr_i)}"
                    )
                    continue
                # Reached + authenticated, probe command rejected — Onyx runtime.
                attempt_log.append(
                    f"{idx}. interactive-ssh {user}@{switch_ip}: reachable (cmd rc={rc_i}) — "
                    f"{_stderr_snippet(stderr_i)}"
                )
                if reachable_user is None:
                    reachable_user, reachable_password = user, password
                continue

            # std-ssh returned non-zero but the error is neither auth nor a
            # network-layer failure: the switch is reachable and authenticated
            # (Onyx rejects raw ``hostname`` outside the MLNX-OS shell).  Keep
            # looking for a combo that returns a clean rc==0.
            attempt_log.append(
                f"{idx}. std-ssh {user}@{switch_ip}: reachable (cmd rc={rc}) — {_stderr_snippet(stderr)}"
            )
            if reachable_user is None:
                reachable_user, reachable_password = user, password

        if reachable_user is not None:
            detail = f"rc={last_rc}"
            if last_stderr:
                first_line = last_stderr.strip().split("\n")[-1][:120]
                if first_line:
                    detail = f"{detail}: {first_line}"
            return {
                "status": "reachable",
                "user": reachable_user,
                "password": reachable_password,
                "detail": detail,
                "attempt_log": attempt_log,
            }

        # All combos exhausted without authenticating.  Surface the most
        # actionable reason — auth failure vs. network unreachability.
        if connectivity_failure or self._stderr_is_connectivity_failure(last_stderr):
            detail = (last_stderr.strip().split("\n")[-1][:160] if last_stderr else "timeout") or "timeout"
            return {
                "status": "unreachable",
                "user": None,
                "password": None,
                "detail": detail,
                "attempt_log": attempt_log,
            }
        if self._stderr_is_auth_failure(last_stderr):
            return {
                "status": "auth_failed",
                "user": None,
                "password": None,
                "detail": last_stderr.strip().split("\n")[-1][:160],
                "attempt_log": attempt_log,
            }
        return {
            "status": "unreachable",
            "user": None,
            "password": None,
            "detail": (last_stderr.strip().split("\n")[-1][:160] if last_stderr else "timeout") or "timeout",
            "attempt_log": attempt_log,
        }

    def _validate_switch_ssh(self) -> ValidationCheck:
        cluster_ip = self._credentials.get("cluster_ip", "").strip()
        switch_user = self._credentials.get("switch_user", "cumulus")
        switch_password = self._credentials.get("switch_password", "")

        candidates = list(self._switch_password_candidates or [])
        if switch_password and switch_password not in candidates:
            candidates.insert(0, switch_password)
        if not candidates:
            return ValidationCheck("Switch SSH", "fail", "Switch SSH password not provided.", "connectivity")

        try:
            from api_handler import create_vast_api_handler

            api = create_vast_api_handler(
                cluster_ip=cluster_ip,
                username=self._credentials.get("username"),
                password=self._credentials.get("password"),
                token=self._credentials.get("api_token"),
                config=_VALIDATION_API_CONFIG,
                tunnel_address=self._tunnel_address,
            )
            api.authenticate()
            switches = api._make_api_request("switches/") or []
            api.close()

            if not switches:
                return ValidationCheck(
                    "Switch SSH", "warn", "No switches found via API; switch operations may be skipped.", "connectivity"
                )

            switch_ips = [sw.get("mgmt_ip", "") for sw in switches if sw.get("mgmt_ip")]
            if not switch_ips:
                return ValidationCheck(
                    "Switch SSH", "warn", "Switches found but none have mgmt_ip; cannot test SSH.", "connectivity"
                )

            results_by_ip: Dict[str, Dict[str, Any]] = {
                ip: self._probe_switch_candidates(ip, switch_user, candidates) for ip in switch_ips
            }

            # Remember the winning (user, password) for every switch that
            # authenticated so downstream workflows can use per-switch creds
            # instead of guessing one password at a time.
            for ip, r in results_by_ip.items():
                if r.get("status") in ("pass", "reachable") and r.get("password"):
                    self._switch_password_by_ip[ip] = r["password"]
                    if r.get("user"):
                        self._switch_user_by_ip[ip] = r["user"]

            passes = [ip for ip, r in results_by_ip.items() if r["status"] == "pass"]
            reachables = [ip for ip, r in results_by_ip.items() if r["status"] == "reachable"]
            auth_failures = [ip for ip, r in results_by_ip.items() if r["status"] == "auth_failed"]
            unreachables = [ip for ip, r in results_by_ip.items() if r["status"] == "unreachable"]
            total = len(switch_ips)
            successful = len(passes) + len(reachables)

            primary_user = switch_user
            primary_password = candidates[0] if candidates else ""
            used_fallback = any(
                r.get("password") and (r.get("user") != primary_user or r.get("password") != primary_password)
                for r in results_by_ip.values()
                if r["status"] in ("pass", "reachable")
            )
            fallback_note = " (one or more switches authenticated via fallback credentials)" if used_fallback else ""

            if auth_failures or unreachables:
                failure_bits: List[str] = []
                if auth_failures:
                    failure_bits.append(f"auth failed on {len(auth_failures)}/{total} ({', '.join(auth_failures)})")
                if unreachables:
                    failure_bits.append(f"unreachable {len(unreachables)}/{total} ({', '.join(unreachables)})")

                # RM-7: surface one actionable ``[ERROR]`` line per auth-failed
                # switch before the per-combo ``[WARN]`` attempt log so the
                # operator sees the fix (which config knob to populate)
                # instead of having to scroll through combo noise.  The
                # detail log below is kept for triage parity.
                for ip in auth_failures:
                    attempts = results_by_ip[ip].get("attempt_log") or []
                    self._emit(
                        "error",
                        _build_switch_auth_exhausted_message(
                            switch_ip=ip,
                            candidate_count=len(candidates),
                            attempts=attempts,
                        ),
                    )

                # Echo the per-combo attempt log for each failing switch so
                # the operator (and future me) can see exactly which
                # (user, password) combos were tried and how each one was
                # rejected.  Indispensable when the UI warns "auth failed"
                # but the operator can manually SSH in with the same creds.
                for ip in auth_failures + unreachables:
                    attempts = results_by_ip[ip].get("attempt_log") or []
                    if attempts:
                        self._emit("warn", f"  Switch {ip} attempt log:")
                        for line in attempts:
                            self._emit("warn", f"    - {line}")

                return ValidationCheck(
                    "Switch SSH",
                    "warn",
                    f"Switch SSH connected on {successful}/{total} switches{fallback_note}; "
                    + "; ".join(failure_bits)
                    + ". Switch operations may skip affected switches.",
                    "connectivity",
                )

            if not passes and reachables:
                # Every switch is reachable with an authenticated candidate but the
                # raw probe command didn't return 0 on any of them (e.g. an Onyx-only
                # cluster rejecting ``hostname`` outside MLNX-OS).  Treat as pass
                # because workflows use the right shell per OS.
                return ValidationCheck(
                    "Switch SSH",
                    "pass",
                    f"Switch SSH authenticated on {total}/{total} switch(es){fallback_note}; probe command returned non-zero but switch is reachable.",
                    "connectivity",
                )

            summary_bits: List[str] = []
            for ip in passes:
                detail = results_by_ip[ip]["detail"]
                summary_bits.append(f"{ip} ({detail})" if detail else ip)

            return ValidationCheck(
                "Switch SSH",
                "pass",
                f"Switch SSH connected on {total}/{total} switch(es){fallback_note}: {', '.join(summary_bits)}.",
                "connectivity",
            )
        except Exception as exc:
            return ValidationCheck(
                "Switch SSH",
                "warn",
                f"Cannot verify switch SSH ({exc}). Switch configuration extraction and Tier-3 health checks may fail.",
                "connectivity",
            )

    def _validate_internet_access(self) -> ValidationCheck:
        """Check if the cluster has outbound internet access (required for tool downloads)."""
        cluster_ip = self._credentials.get("cluster_ip", "").strip()
        node_user = self._credentials.get("node_user", "vastdata")
        node_password = self._credentials.get("node_password", "")

        if not node_password:
            return ValidationCheck(
                "Internet Access",
                "warn",
                "Cannot verify internet access without node SSH credentials. Tool downloads may fail.",
                "internet",
            )

        try:
            from utils.ssh_adapter import run_ssh_command

            rc, stdout, _ = run_ssh_command(
                self._teleport_ssh_host or cluster_ip,
                node_user,
                node_password,
                "curl -sI --max-time 10 https://github.com 2>&1 | head -1",
                timeout=20,
                port=self._teleport_ssh_port if self._teleport_ssh_host else 22,
            )
            if rc == 0 and stdout and ("200" in stdout or "301" in stdout or "HTTP" in stdout):
                return ValidationCheck("Internet Access", "pass", "Cluster has outbound internet access.", "internet")
            return ValidationCheck(
                "Internet Access",
                "warn",
                "Cluster may not have outbound internet access. Selected operations (vnetmap, support tools, vperfsanity) download files directly to the cluster and may fail.",
                "internet",
            )
        except Exception as exc:
            return ValidationCheck(
                "Internet Access",
                "warn",
                f"Cannot verify internet access ({exc}). Tool downloads to cluster may fail.",
                "internet",
            )

    def _validate_tool_freshness(self) -> ValidationCheck:
        try:
            from tool_manager import ToolManager

            tm = ToolManager()
            tools = tm.get_all_tools_info()
            stale: List[str] = []
            for t in tools:
                if not t:
                    continue
                cached_date = t.get("cached_date")
                if not cached_date:
                    continue
                age_days = (datetime.now() - datetime.fromisoformat(cached_date)).days
                if age_days > TOOL_FRESHNESS_WARN_DAYS:
                    stale.append(f"{t['name']} ({age_days}d)")

            if stale:
                return ValidationCheck(
                    "Tool Freshness",
                    "warn",
                    f"Tools older than {TOOL_FRESHNESS_WARN_DAYS} days: {', '.join(stale)}. Consider updating before running.",
                    "tools",
                )
            return ValidationCheck("Tool Freshness", "pass", "All cached tools are up to date.", "tools")
        except Exception as exc:
            return ValidationCheck("Tool Freshness", "warn", f"Cannot check tool freshness: {exc}", "tools")

    # ------------------------------------------------------------------
    # Main execution
    # ------------------------------------------------------------------

    def run_all(self) -> Dict[str, Any]:
        """Execute the full one-shot sequence.

        Order: Selected Operations -> Optional Report (with optional Health Checks) -> Bundle.

        Returns:
            Dict with status, bundle_path, and any errors.
        """
        with self._lock:
            self._state.status = "running"
            self._state.started_at = datetime.now().isoformat()
            total = len(self._selected_ops)
            if self._include_report:
                total += 1
            total += 1  # bundling
            self._state.total_operations = total

        health_label = " (w/ Health Checks)" if self._include_health else ""
        report_label = f" + As-Built Report{health_label}" if self._include_report else ""
        self._emit("info", "=" * 65)
        self._emit("info", "ONE-SHOT EXECUTION STARTED")
        self._emit(
            "info",
            f"Operations: {len(self._selected_ops)} workflows{report_label}",
        )
        self._emit("info", "=" * 65)

        log_handler = _OneShotLogHandler(self._output_callback)
        logging.getLogger().addHandler(log_handler)

        try:
            if self._credentials.get("tech_port"):
                self._setup_tunnel()
            elif self._credentials.get("teleport"):
                self._setup_teleport_tunnel()

            # Safety net: when a switch-touching op is selected but the
            # per-switch password map is empty (e.g. the operator clicked
            # "Run" without running Pre-Validation first, or app.py did not
            # hand off the map from the previous runner), probe the
            # switches now so ``VnetmapWorkflow`` can take its per-switch
            # fast path.  This is a no-op when the map is already seeded
            # via ``seed_switch_credentials`` or a prior
            # ``_validate_switch_ssh`` call.
            if (
                bool(self._effective_ops() & SSH_SWITCH_OPS)
                and not self._switch_password_by_ip
                and self._credentials.get("cluster_ip")
                and self._credentials.get("switch_password")
            ):
                try:
                    self._validate_switch_ssh()
                except Exception as probe_exc:  # pragma: no cover - defensive
                    # A probe failure here must never block execution; the
                    # workflow will simply fall back to the legacy sweep.
                    self._emit("warn", f"Pre-execution switch probe failed: {probe_exc}")

            # QP-2: resolve the per-cluster key + paths up front so Phase 1
            # operation artifacts land under clusters/<key>/ instead of the
            # flat dir (the report phase that knows the PSNT runs later).
            self._resolve_cluster_identity_early()

            # Phase 1: Selected Operations
            self._run_operations()

            # Phase 2: Optional Report (health checks run inside when selected)
            if self._include_report:
                self._run_report()

            # Phase 3: Bundle
            self._run_bundling()

            with self._lock:
                self._state.status = "completed"
                self._state.phase = "completed"
                self._state.completed_at = datetime.now().isoformat()

            self._persist_ops_log()

            self._emit("success", "=" * 65)
            self._emit("success", "ONE-SHOT EXECUTION COMPLETED SUCCESSFULLY")
            self._emit("success", "=" * 65)

            return {"status": "completed", "bundle_path": self._state.bundle_path}

        except _OneShotCancelled:
            self._persist_ops_log()
            return {"status": "cancelled"}
        except Exception as exc:
            logger.exception("One-shot execution failed")
            with self._lock:
                self._state.status = "error"
                self._state.phase = "error"
                self._state.error = str(exc)
                self._state.completed_at = datetime.now().isoformat()
            self._emit("error", f"One-shot execution failed: {exc}")
            self._persist_ops_log()
            return {"status": "error", "error": str(exc)}
        finally:
            self._teardown_tunnel()
            logging.getLogger().removeHandler(log_handler)

    def _setup_tunnel(self) -> None:
        """Establish the VMS tunnel for Tech Port mode."""
        from utils.vms_tunnel import VMSTunnel

        cluster_ip = self._credentials["cluster_ip"]
        node_user = self._credentials.get("node_user", "vastdata")
        node_password = self._credentials.get("node_password", "vastdata")
        self._emit("info", f"Tech Port mode: discovering VMS via {cluster_ip}...")
        tunnel = VMSTunnel(cluster_ip, node_user, node_password)
        tunnel.connect()
        self._tunnel = tunnel
        self._tunnel_address = tunnel.local_bind_address
        self._emit(
            "info",
            f"VMS discovered: internal={tunnel.vms_internal_ip}, "
            f"management={tunnel.vms_management_ip}, tunnel={self._tunnel_address}",
        )

    def _setup_teleport_tunnel(self) -> None:
        """Establish the Teleport (tsh) tunnel for Teleport mode.

        Forwards the CNode's API (443) and SSH (22) to local ports; the API
        port becomes ``tunnel_address`` and the SSH port is threaded to
        workflows/switch-jumps via ``ssh_host``/``ssh_port``.
        """
        from utils.teleport_tunnel import TeleportTunnel, options_from_config

        node = self._credentials.get("teleport_node", "")
        user = self._credentials.get("teleport_user", "vastdata")
        self._emit("info", f"Teleport mode: launching tsh tunnel to {node}...")
        # Forward the API to the entered VMS IP/VIP when routable, so the VMS is
        # reachable from any node (loopback only works on the VMS-hosting node).
        cluster_ip = (self._credentials.get("cluster_ip", "") or "").strip()
        api_remote_host = (
            "127.0.0.1"
            if (not cluster_ip or cluster_ip == "localhost" or cluster_ip.startswith("127."))
            else cluster_ip
        )
        tunnel = TeleportTunnel(node, user, api_remote_host=api_remote_host, **options_from_config(self._load_config()))
        tunnel.connect()
        self._tunnel = tunnel
        self._tunnel_address = tunnel.api_local_address
        ssh_host, ssh_port = tunnel.ssh_endpoint
        self._teleport_ssh_host = ssh_host
        self._teleport_ssh_port = ssh_port
        self._emit(
            "info",
            f"Teleport tunnel active: API {self._tunnel_address}, SSH {ssh_host}:{ssh_port}",
        )

    def _teardown_tunnel(self) -> None:
        if self._tunnel is not None:
            try:
                self._tunnel.close()
            except Exception:
                pass
            self._tunnel = None
            self._tunnel_address = None
            self._teleport_ssh_host = None
            self._teleport_ssh_port = 22

    # ------------------------------------------------------------------
    # Phase: Health Checks
    # ------------------------------------------------------------------

    def _run_health_checks(self) -> None:
        self._check_cancel()

        with self._lock:
            self._state.phase = "health_checks"
            self._state.current_operation = "Health Checks (Tiers 1-3)"
            self._state.operation_index = 1

        self._emit("info", "")
        self._emit("info", "=" * 65)
        self._emit("info", "PHASE: HEALTH CHECKS (Tiers 1-3)")
        self._emit("info", "=" * 65)

        try:
            from api_handler import create_vast_api_handler
            from health_checker import HealthChecker

            config = self._load_config()
            config.setdefault("api", {})["verify_ssl"] = False

            api_creds = self._get_api_creds("health_checks")
            api = create_vast_api_handler(
                cluster_ip=self._credentials["cluster_ip"],
                username=api_creds["username"],
                password=api_creds["password"],
                token=self._credentials.get("api_token"),
                config=config,
                tunnel_address=self._tunnel_address,
            )
            api.authenticate()

            ssh_config = None
            switch_ssh_config = None
            tiers = [1]

            node_pw = self._credentials.get("node_password", "")
            switch_pw = self._credentials.get("switch_password", "")

            if node_pw:
                ssh_config = {
                    "username": self._credentials.get("node_user", "vastdata"),
                    "password": node_pw,
                }
                tiers.append(2)
            if switch_pw:
                switch_ssh_config = {
                    "username": self._credentials.get("switch_user", "cumulus"),
                    "password": switch_pw,
                }
                # RM-2: propagate the pre-validated per-IP password map so
                # health_checker.run_switch_ssh_checks uses the correct
                # credential for each switch instead of falling back to
                # ``switch_pw`` on every call (which mis-authenticates any
                # switch on a different default password).
                if self._switch_password_by_ip:
                    switch_ssh_config["password_by_ip"] = dict(self._switch_password_by_ip)
                # Also propagate the winning per-IP *user*.  On Onyx the
                # working combo is ``admin/admin`` while the operator default
                # is ``cumulus``; without this the checks re-auth as the wrong
                # user and MLAG/NTP/config-readability fail with SSH auth
                # errors even though pre-validation connected successfully.
                if self._switch_user_by_ip:
                    switch_ssh_config["user_by_ip"] = dict(self._switch_user_by_ip)
                if self._teleport_ssh_host:
                    switch_ssh_config["proxy_jump"] = {
                        "host": self._teleport_ssh_host,
                        "username": self._credentials.get("node_user", "vastdata"),
                        "password": self._credentials.get("node_password"),
                        "port": self._teleport_ssh_port,
                    }
                elif self._tunnel_address:
                    switch_ssh_config["proxy_jump"] = {
                        "host": self._credentials.get("cluster_ip"),
                        "username": self._credentials.get("node_user", "vastdata"),
                        "password": self._credentials.get("node_password"),
                    }
                tiers.append(3)

            checker = HealthChecker(
                api_handler=api,
                ssh_config=ssh_config,
                switch_ssh_config=switch_ssh_config,
                cancel_event=self._cancel_event,
                alarm_fail_on=alarm_fail_on_from_config(config),
            )

            tier_desc = f"Tier {', '.join(str(t) for t in tiers)}"
            self._emit("info", f"Running health checks ({tier_desc})...")

            report = checker.run_all_checks(tiers=tiers)

            self._emit_health_results(report.results)

            summary = report.summary

            self._emit(
                "info",
                f"Health checks complete: {summary.get('pass', 0)} pass, {summary.get('fail', 0)} fail, {summary.get('warning', 0)} warning",
            )

            # Save results
            from utils import get_data_dir

            output_dir = (
                str(self._cluster_paths.output) if self._cluster_paths is not None else str(get_data_dir() / "output")
            )
            checker.save_json(report, output_dir=output_dir)
            checker.generate_remediation_report(report, output_dir=output_dir)

            self._emit("success", "Health check results saved.")

            with self._lock:
                self._state.operation_results["health_check"] = "success"

            api.close()
        except _OneShotCancelled:
            raise
        except Exception as exc:
            self._emit("error", f"Health checks failed (non-blocking): {exc}")
            logger.warning("Health checks failed: %s", exc)
            with self._lock:
                self._state.operation_results["health_check"] = "failed"

    # ------------------------------------------------------------------
    # Phase: Operations
    # ------------------------------------------------------------------

    # Map runner operation ids → the category keys used by ResultBundler
    # and `OneShotState.operation_results`.  Keeping the mapping local
    # avoids pulling the bundler into this phase purely for naming.
    _OP_CATEGORY_MAP = {
        "vnetmap": "vnetmap",
        "vnetmap_lldp": "vnetmap",
        "support_tool": "support_tools",
        "vperfsanity": "vperfsanity",
        "log_bundle": "log_bundle",
        "switch_config": "switch_config",
        "network_config": "network_config",
    }

    def _resolve_cluster_identity_early(self) -> None:
        """Resolve the per-cluster key + paths once, before operations run (QP-2).

        Operations (Phase 1) execute before the report phase authenticates and
        collects full cluster data, so the PSNT/GUID identity is unknown when
        workflows write their script output.  This performs a lightweight
        authenticated cluster-info fetch up front so every phase shares one
        stable ``clusters/<key>/`` tree.

        Resilient by design: any failure (auth, network, missing identity)
        falls back to a provisional IP/name-based key so the run still
        segments coherently; the report phase later refreshes the marker with
        the full identity without moving anything already written.

        No-op (and no ``clusters/`` dir) when ``output.segment_by_cluster`` is
        disabled.
        """
        from utils.cluster_paths import (
            cluster_paths,
            resolve_cluster_key,
            segment_enabled,
            write_cluster_marker,
        )

        config = self._load_config()
        if not segment_enabled(config):
            return

        cluster_ip = self._credentials.get("cluster_ip", "")
        name = psnt = guid = version = None
        try:
            from api_handler import create_vast_api_handler

            api_cfg = dict(config)
            api_cfg.setdefault("api", {})["verify_ssl"] = False
            api_creds = self._get_api_creds("report")
            api = create_vast_api_handler(
                cluster_ip=cluster_ip,
                username=api_creds["username"],
                password=api_creds["password"],
                token=self._credentials.get("api_token"),
                config=api_cfg,
                tunnel_address=self._tunnel_address,
            )
            api.authenticate()
            info = api.get_cluster_info()
            api.close()
            if info is not None:
                name = getattr(info, "name", None)
                guid = getattr(info, "guid", None)
                psnt = getattr(info, "psnt", None)
                version = getattr(info, "version", None)
        except Exception as exc:  # noqa: BLE001 - identity is best-effort
            self._emit("warn", f"QP-2 early identity fetch failed ({exc}); using provisional key")

        # Drop API placeholders so they never become part of the folder key.
        name = None if name in (None, "", "Unknown") else name
        guid = None if guid in (None, "", "Unknown") else guid
        psnt = None if psnt in (None, "", "Unknown") else psnt

        try:
            from utils import get_data_dir

            key = resolve_cluster_key(name=name, psnt=psnt, guid=guid, cluster_ip=cluster_ip)
            cp = cluster_paths(get_data_dir(), key)
            cp.ensure_all()
            self._cluster_key = key
            self._cluster_paths = cp
            self._resolved_cluster_version = version
            write_cluster_marker(
                cp.root,
                {
                    "name": name,
                    "psnt": psnt,
                    "guid": guid,
                    "cluster_ip": cluster_ip,
                    "version": version,
                },
            )
            self._emit("info", f"QP-2 segmentation active: artifacts under {cp.root}")
        except Exception as exc:  # noqa: BLE001 - never block the run
            self._emit("warn", f"QP-2 path setup failed ({exc}); operations use the flat dir")
            self._cluster_paths = None

    def _run_operations(self) -> None:
        self._check_cancel()

        with self._lock:
            self._state.phase = "operations"

        self._emit("info", "")
        self._emit("info", "=" * 65)
        self._emit("info", f"PHASE: OPERATIONS ({len(self._selected_ops)} selected)")
        self._emit("info", "=" * 65)

        lldp_selected = "vnetmap_lldp" in self._selected_ops
        for idx, op_id in enumerate(self._selected_ops, start=1):
            self._check_cancel()

            # NET-7: the port-map source decides whether the vnetmap operation logs into
            # the switches or maps ports from LLDP on the nodes.
            run_id = op_id
            if op_id == "vnetmap" and "vnetmap" not in self._effective_ops():
                if lldp_selected:
                    self._emit("info", "Port map source is LLDP and vnetmap_lldp is selected; skipping vnetmap.")
                    continue
                self._emit("info", "Port map source: LLDP from the nodes (vnetmap_lldp.py); switch login not used.")
                run_id = "vnetmap_lldp"

            step_results = self._run_operation(idx, run_id)

            if run_id != "vnetmap" or lldp_selected:
                continue
            outcome = port_map_outcome(step_results)
            follow_up = select_topology_source(self._port_map_source(), self._has_switch_creds(), outcome)
            if follow_up == SOURCE_LLDP:
                reason = lldp_fallback_reason(outcome)
                self._emit(
                    "warn",
                    f"{reason[:1].upper() + reason[1:]}; mapping ports from LLDP on the nodes (vnetmap_lldp.py).",
                )
                self._run_operation(idx, "vnetmap_lldp")
                with self._lock:
                    if self._state.operation_results.get("vnetmap") == "success":
                        for cat in self._categories_for("vnetmap"):
                            self._state.operation_details[cat] = f"{reason}; port map from LLDP on the nodes"

    def _run_operation(self, idx: int, op_id: str) -> Dict[int, Dict[str, Any]]:
        """Run every step of one workflow and record its outcome under its bundle categories.

        Returns:
            Step results by step id (empty when the workflow is not registered).
        """
        from workflows import WorkflowRegistry

        with self._lock:
            self._state.operation_index = idx
            self._state.current_operation = op_id

        category = self._OP_CATEGORY_MAP.get(op_id, op_id)
        step_results: Dict[int, Dict[str, Any]] = {}

        wf_instance = WorkflowRegistry.get(op_id)
        if not wf_instance:
            self._emit("warn", f"Workflow '{op_id}' not found in registry, skipping.")
            with self._lock:
                self._state.operation_results[category] = "skipped"
            return step_results

        self._emit("info", "")
        self._emit("info", f"--- Operation {idx}/{len(self._selected_ops)}: {getattr(wf_instance, 'name', op_id)} ---")

        if hasattr(wf_instance, "set_output_callback"):
            wf_instance.set_output_callback(self._output_callback or (lambda *a: None))
        # QP-2: redirect this workflow's local script output into the
        # per-cluster scripts dir so its artifacts are segmented and the
        # bundler/report can find them under clusters/<key>/output/scripts.
        if self._cluster_paths is not None and hasattr(wf_instance, "set_output_dir"):
            wf_instance.set_output_dir(self._cluster_paths.scripts)
        if hasattr(wf_instance, "set_credentials"):
            wf_instance.set_credentials(self._get_workflow_credentials(op_id))

        op_success = True
        op_skipped = False
        op_detail = ""
        steps = wf_instance.get_steps()
        attempted: set = set()
        reached_step = 0
        try:
            for step in steps:
                self._check_cancel()
                step_id = step.get("id", 0)
                step_name = step.get("name", f"Step {step_id}")
                self._emit("info", f"  Step {step_id}: {step_name}")
                attempted.add(step_id)
                reached_step = max(reached_step, step_id)

                start = time.time()
                try:
                    result = wf_instance.run_step(step_id)
                    step_results[step_id] = result
                    elapsed = int((time.time() - start) * 1000)
                    success = result.get("success", False)
                    msg = result.get("message", "")
                    if success:
                        self._emit("success", f"  [DONE] {msg} ({elapsed}ms)")
                    elif result.get("skipped"):
                        self._emit("warn", f"  [SKIPPED] {msg} ({elapsed}ms)")
                        op_skipped = True
                        op_detail = f"Step {step_id} ({step_name}): {msg}"
                        break
                    else:
                        self._emit("error", f"  [ERROR] {msg} ({elapsed}ms)")
                        self._emit("warn", f"  Workflow '{op_id}' step {step_id} failed; continuing to next operation.")
                        op_success = False
                        op_detail = f"Step {step_id} ({step_name}): {msg}"
                        break
                except Exception as step_exc:
                    elapsed = int((time.time() - start) * 1000)
                    self._emit("error", f"  [EXCEPTION] {step_exc} ({elapsed}ms)")
                    self._emit("warn", f"  Workflow '{op_id}' aborted; continuing to next operation.")
                    op_success = False
                    op_detail = f"Step {step_id} ({step_name}): {step_exc}"
                    break
        except _OneShotCancelled:
            self._run_cleanup_steps(wf_instance, op_id, attempted, reached_step, reason="cancel")
            raise

        if not op_success:
            self._run_cleanup_steps(wf_instance, op_id, attempted, reached_step, reason="failure")

        status = "skipped" if op_skipped else ("success" if op_success else "failed")
        with self._lock:
            for cat in self._categories_for(category):
                self._state.operation_results[cat] = status
                if op_detail:
                    self._state.operation_details[cat] = op_detail
        if status == "success" and op_id in ("vnetmap", "vnetmap_lldp"):
            self._produced_port_map_source = SOURCE_LLDP if op_id == "vnetmap_lldp" else SOURCE_VNETMAP
        self._emit("info", f"--- {getattr(wf_instance, 'name', op_id)} complete ---")
        return step_results

    @staticmethod
    def _categories_for(category: str) -> List[str]:
        """Bundle categories an operation's outcome applies to (vnetmap owns two)."""
        if category == "vnetmap":
            return ["vnetmap", "vnetmap_output"]
        return [category]

    def _run_cleanup_steps(self, wf_instance: Any, op_id: str, attempted: set, reached_step: int, reason: str) -> None:
        """Run a workflow's declared cleanup steps after a failure or cancel.

        Deliberately ignores the cancel flag: cleanup must still run when the user cancels,
        otherwise test data and services are left on the customer cluster.
        """
        from workflows import get_cleanup_plan

        cleanup_steps, required_after = get_cleanup_plan(wf_instance)
        pending = [sid for sid in cleanup_steps if sid not in attempted]
        if not pending or reached_step < required_after:
            return

        self._emit("warn", f"  Running cleanup for '{op_id}' after {reason} so no test artifacts remain on the cluster")
        for step_id in pending:
            start = time.time()
            try:
                result = wf_instance.run_step(step_id)
                elapsed = int((time.time() - start) * 1000)
                if result.get("success", False):
                    self._emit("success", f"  [CLEANUP] Step {step_id}: {result.get('message', '')} ({elapsed}ms)")
                else:
                    self._emit(
                        "error",
                        f"  [CLEANUP FAILED] Step {step_id}: {result.get('message', '')} ({elapsed}ms) - "
                        "test artifacts may remain on the cluster; clean up manually",
                    )
            except Exception as exc:  # noqa: BLE001 - cleanup must never mask the original outcome
                self._emit("error", f"  [CLEANUP FAILED] Step {step_id}: {exc} - clean up manually")

    # ------------------------------------------------------------------
    # Phase: Report
    # ------------------------------------------------------------------

    def _run_report(self) -> None:
        self._check_cancel()

        with self._lock:
            base_idx = len(self._selected_ops) + 1
            self._state.phase = "report"
            self._state.operation_index = base_idx
            self._state.current_operation = "As-Built Report"

        self._emit("info", "")
        self._emit("info", "=" * 65)
        self._emit("info", "PHASE: AS-BUILT REPORT GENERATION")
        self._emit("info", "=" * 65)

        try:
            from api_handler import create_vast_api_handler
            from data_extractor import create_data_extractor
            from report_builder import ReportConfig, create_report_builder
            from utils import get_data_dir

            config = self._load_config()
            config.setdefault("api", {})["verify_ssl"] = False

            api_creds = self._get_api_creds("report")
            api = create_vast_api_handler(
                cluster_ip=self._credentials["cluster_ip"],
                username=api_creds["username"],
                password=api_creds["password"],
                token=self._credentials.get("api_token"),
                config=config,
                tunnel_address=self._tunnel_address,
            )
            self._emit("info", "Authenticating with cluster API...")
            api.authenticate()
            self._emit("info", "Collecting cluster data...")
            raw_data = api.get_all_data()
            self._emit("info", f"Data collected: {len(raw_data)} sections")
            if not raw_data:
                self._emit("error", "Data collection returned empty results, skipping report.")
                api.close()
                return

            # Include health check in report data (only when selected)
            use_ext_port_mapping = False
            node_pw = self._credentials.get("node_password", "")
            switch_pw = self._credentials.get("switch_password", "")

            if self._include_health:
                self._check_cancel()
                try:
                    from health_checker import HealthChecker

                    tiers = [1]
                    ssh_cfg = None
                    sw_cfg = None
                    if node_pw:
                        ssh_cfg = {
                            "username": self._credentials.get("node_user", "vastdata"),
                            "password": node_pw,
                        }
                        tiers.append(2)
                    if switch_pw:
                        sw_cfg = {
                            "username": self._credentials.get("switch_user", "cumulus"),
                            "password": switch_pw,
                        }
                        # RM-16: match _run_health (RM-2) + _run_report_job
                        # (RM-13 + RM-15) parity so the report-embedded
                        # HealthChecker uses the pre-validated per-IP
                        # password for each switch.  Without this, a
                        # heterogeneous fleet (switches on different
                        # default passwords) authenticates every switch
                        # with the single UI-entered password and
                        # mis-reports switch_ssh as error/warning even
                        # though vnetmap / switch_config succeeded in
                        # the same one-shot run.
                        if self._switch_password_by_ip:
                            sw_cfg["password_by_ip"] = dict(self._switch_password_by_ip)
                        # Propagate the winning per-IP user (Onyx=admin) so the
                        # report-embedded checks authenticate as the right user.
                        if self._switch_user_by_ip:
                            sw_cfg["user_by_ip"] = dict(self._switch_user_by_ip)
                        if self._switch_password_candidates:
                            sw_cfg["password_candidates"] = list(self._switch_password_candidates)
                        if self._teleport_ssh_host:
                            sw_cfg["proxy_jump"] = {
                                "host": self._teleport_ssh_host,
                                "username": self._credentials.get("node_user", "vastdata"),
                                "password": self._credentials.get("node_password"),
                                "port": self._teleport_ssh_port,
                            }
                        elif self._tunnel_address:
                            sw_cfg["proxy_jump"] = {
                                "host": self._credentials.get("cluster_ip"),
                                "username": self._credentials.get("node_user", "vastdata"),
                                "password": self._credentials.get("node_password"),
                            }
                        tiers.append(3)

                    tier_desc = f"Tier {', '.join(str(t) for t in tiers)}"
                    self._emit("info", f"Running health checks ({tier_desc})...")

                    checker = HealthChecker(
                        api_handler=api,
                        ssh_config=ssh_cfg,
                        switch_ssh_config=sw_cfg,
                        cancel_event=self._cancel_event,
                        alarm_fail_on=alarm_fail_on_from_config(config),
                    )
                    hc_report = checker.run_all_checks(tiers=tiers)

                    self._emit_health_results(hc_report.results)

                    raw_data["health_check_results"] = checker.to_dict(hc_report)
                    with self._lock:
                        self._state.operation_results["health_check"] = "success"

                    try:
                        from utils import get_data_dir

                        # Under QP-2 per-cluster segmentation, write into the
                        # cluster's output dir so the bundler (which scans
                        # ``clusters/<key>/output/health/``) finds these files;
                        # otherwise fall back to the flat data dir.
                        health_out = (
                            str(self._cluster_paths.output)
                            if self._cluster_paths is not None
                            else str(get_data_dir() / "output")
                        )
                        checker.save_json(hc_report, output_dir=health_out)
                        checker.generate_remediation_report(hc_report, output_dir=health_out)
                    except Exception as save_exc:
                        self._emit("warn", f"Could not save standalone health JSON: {save_exc}")

                    summary = hc_report.summary
                    self._emit(
                        "info",
                        f"Health checks complete: {summary.get('pass', 0)} pass, "
                        f"{summary.get('fail', 0)} fail, {summary.get('warning', 0)} warning",
                    )
                    self._emit("info", "Health check data included in report.")
                except Exception as hc_exc:
                    self._emit("warn", f"Health check for report failed (non-blocking): {hc_exc}")
                    with self._lock:
                        self._state.operation_results["health_check"] = "failed"
            else:
                self._emit("info", "Health checks not selected — skipping.")

            # Port mapping source priority:
            #   1. Fresh vnetmap output (vnetmap_output_<cluster_ip>_*.txt)
            #      produced by the vnetmap workflow in this run — preferred
            #      because it already contains full switch/port topology
            #      from VAST's own tool and is cheaper than re-SSHing.
            #   2. ExternalPortMapper (SSH) — fallback when vnetmap is not
            #      available or fails to parse.
            # Matches the /generate web path (app.py _run) so both code paths
            # populate the Port Mapping section identically.
            use_vnetmap = False
            self._check_cancel()
            found = self._find_latest_topology_output(
                self._credentials.get("cluster_ip", ""), cluster_key=self._cluster_key
            )
            if found:
                vnetmap_file, found_source = found
                try:
                    from vnetmap_parser import vnetmap_matches_cluster

                    self._emit(
                        "info", f"Found {found_source} output: {vnetmap_file.name} — using as port mapping source"
                    )
                    vnetmap_result = parse_topology_output(vnetmap_file, found_source)
                    if vnetmap_result.get("available") and vnetmap_result.get("topology"):
                        matches, reason = vnetmap_matches_cluster(vnetmap_result, raw_data)
                        if not matches:
                            self._emit(
                                "warn",
                                f"Ignoring vnetmap output {vnetmap_file.name} — {reason}. "
                                "Skipping vnetmap port mapping.",
                            )
                        else:
                            raw_data["port_mapping_vnetmap"] = vnetmap_result
                            use_vnetmap = True
                            self._emit(
                                "info",
                                f"Vnetmap data parsed: {len(vnetmap_result['topology'])} connections",
                            )
                    else:
                        self._emit(
                            "warn",
                            "Vnetmap parse returned no topology — falling back to SSH port mapping.",
                        )
                except Exception as vn_exc:  # noqa: BLE001 - non-fatal
                    self._emit("warn", f"Vnetmap parse failed ({vn_exc}) — falling back to SSH port mapping.")

            if not use_vnetmap and self._port_map_source() == SOURCE_LLDP:
                self._emit("warn", "No usable LLDP port map; switch SSH collection skipped (port map source: LLDP).")
            elif not use_vnetmap and node_pw and switch_pw:
                self._emit("info", "Collecting port mapping data via SSH...")
                try:
                    from external_port_mapper import ExternalPortMapper

                    switch_inventory = raw_data.get("switch_inventory", {})
                    switches = switch_inventory.get("switches", [])
                    switch_ips = [sw.get("mgmt_ip") for sw in switches if sw.get("mgmt_ip")]

                    # Resolve hostnames and spine IPs up-front so
                    # ExternalPortMapper can scan every port on every switch
                    # and classify leaf-to-spine uplinks correctly.  Without
                    # these the mapper reverts to the legacy narrow IPL
                    # heuristic (swp29..swp32 symmetric pairs only).
                    switch_hostname_map: Dict[str, str] = {}
                    spine_ips: List[str] = []
                    for sw in switches:
                        ip = sw.get("mgmt_ip")
                        if not ip:
                            continue
                        for host_field in ("hostname", "name", "host_name"):
                            host = sw.get(host_field)
                            if host:
                                switch_hostname_map[str(host)] = ip
                                break
                        role = (sw.get("role") or sw.get("switch_type") or "").lower()
                        if "spine" in role:
                            spine_ips.append(ip)

                    if self._teleport_ssh_host:
                        # Teleport tunnel lands on a single CNode at the
                        # forwarded local SSH endpoint; pin port mapping to it.
                        cnode_ips = [self._teleport_ssh_host]
                        self._emit(
                            "info",
                            f"Teleport mode: using tunneled CNode {self._teleport_ssh_host}:"
                            f"{self._teleport_ssh_port} for port mapping",
                        )
                    elif self._tunnel_address:
                        entry_ip = self._credentials.get("cluster_ip")
                        cnode_ips = [entry_ip] if entry_ip else []
                        self._emit("info", f"Tech Port mode: using entry CNode {entry_ip} for port mapping")
                    else:
                        cnodes_network = raw_data.get("cnodes_network", [])
                        cnode_ips = []
                        for cn in cnodes_network:
                            ip = cn.get("mgmt_ip") or cn.get("ipmi_ip")
                            if ip and ip != "Unknown" and ip not in cnode_ips:
                                cnode_ips.append(ip)
                        if not cnode_ips:
                            hardware = raw_data.get("hardware", {})
                            for cn in hardware.get("cnodes", []):
                                ip = cn.get("mgmt_ip") or cn.get("ipmi_ip")
                                if ip and ip != "Unknown" and ip not in cnode_ips:
                                    cnode_ips.append(ip)

                    if switch_ips and cnode_ips:
                        for cnode_ip in cnode_ips:
                            try:
                                mapper = ExternalPortMapper(
                                    cluster_ip=self._credentials["cluster_ip"],
                                    api_user=api_creds["username"],
                                    api_password=api_creds["password"],
                                    cnode_ip=cnode_ip,
                                    node_user=self._credentials.get("node_user", "vastdata"),
                                    node_password=node_pw,
                                    switch_ips=switch_ips,
                                    switch_user=self._credentials.get("switch_user", "cumulus"),
                                    switch_password=switch_pw,
                                    switch_password_candidates=list(self._switch_password_candidates) or None,
                                    proxy_jump=bool(self._credentials.get("proxy_jump", True)),
                                    tunnel_address=self._tunnel_address,
                                    switch_hostname_map=switch_hostname_map or None,
                                    spine_ips=spine_ips or None,
                                    ssh_host=self._teleport_ssh_host,
                                    ssh_port=self._teleport_ssh_port,
                                )
                                result = mapper.collect_port_mapping()
                                if result.get("available"):
                                    raw_data["port_mapping_external"] = result
                                    use_ext_port_mapping = True
                                    self._emit("info", "Port mapping data collected successfully.")
                                    break
                            except Exception as pm_node_exc:
                                logger.warning("Port mapping via CNode %s failed: %s", cnode_ip, pm_node_exc)
                        if not use_ext_port_mapping:
                            self._emit("warn", "Port mapping collection failed for all CNodes.")
                    else:
                        if not switch_ips:
                            self._emit("warn", "No switch management IPs found — skipping port mapping.")
                        if not cnode_ips:
                            self._emit("warn", "No CNode management IPs found — skipping port mapping.")
                except Exception as pm_exc:
                    self._emit("warn", f"Port mapping collection failed (non-blocking): {pm_exc}")

            self._check_cancel()
            self._emit("info", "Processing and extracting report data...")
            data_extractor = create_data_extractor(config)
            processed = data_extractor.extract_all_data(
                raw_data,
                use_external_port_mapping=use_ext_port_mapping,
                use_vnetmap=use_vnetmap,
            )
            if not processed:
                self._emit("error", "Data processing failed, skipping report.")
                api.close()
                return

            self._check_cancel()

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            cluster_name = processed.get("cluster_summary", {}).get("name", "unknown")
            self._resolved_cluster_name = cluster_name

            processed["cluster_ip"] = self._credentials.get("cluster_ip", "")

            # QP-2: segment artifacts under clusters/<key>/ once identity is known.
            from utils.cluster_output import build_marker_identity, cluster_paths_if_enabled
            from utils.cluster_paths import write_cluster_marker

            segment = False
            # Prefer the key resolved up front (Phase 0) so the report lands in
            # the same folder operation artifacts were written to.  Only
            # resolve here if early resolution was skipped/failed.
            cp = self._cluster_paths
            if cp is None:
                cp = cluster_paths_if_enabled(config, processed)
                if cp is not None:
                    cp.ensure_all()
            if cp is not None:
                output_dir = cp.reports
                segment = True
                self._cluster_key = cp.key
                self._cluster_paths = cp
                # Refresh the marker with the full identity now that PSNT/GUID
                # are known; write_cluster_marker merges, so the provisional
                # fields written in Phase 0 are enriched, not moved.
                write_cluster_marker(
                    cp.root,
                    build_marker_identity(
                        processed,
                        cluster_ip=self._credentials.get("cluster_ip", ""),
                        version=self._resolved_cluster_version,
                    ),
                )
                self._emit("info", f"QP-2 segmentation active: writing under {cp.root}")
            else:
                output_dir = get_data_dir() / "reports"
                output_dir.mkdir(parents=True, exist_ok=True)

            report_config = ReportConfig.from_yaml(config)
            report_builder = create_report_builder(config=report_config, segment_by_cluster=segment)

            if self._credentials.get("switch_placement") == "manual" and self._credentials.get("manual_placements"):
                processed["manual_switch_placements"] = self._credentials["manual_placements"]
                self._emit(
                    "info",
                    f"Using manual switch placement ({len(self._credentials['manual_placements'])} assignments)",
                )

            json_path = output_dir / f"vast_data_{cluster_name}_{timestamp}.json"
            data_extractor.save_processed_data(processed, str(json_path))
            self._emit("info", f"JSON saved: {json_path.name}")

            pdf_path = output_dir / f"vast_asbuilt_report_{cluster_name}_{timestamp}.pdf"
            self._emit("info", "Generating PDF report...")
            if report_builder.generate_pdf_report(processed, str(pdf_path)):
                self._emit("success", f"PDF saved: {pdf_path.name}")
                with self._lock:
                    self._state.operation_results["asbuilt_report"] = "success"
                    self._state.operation_results["asbuilt_json"] = "success"
            else:
                self._emit("error", "PDF generation failed.")
                with self._lock:
                    self._state.operation_results["asbuilt_report"] = "failed"

            import json as json_mod

            meta = {
                "cluster_ip": self._credentials.get("cluster_ip", ""),
                "cluster_name": cluster_name,
                "timestamp": timestamp,
            }
            meta_path = pdf_path.parent / (pdf_path.stem + ".meta.json")
            meta_path.write_text(json_mod.dumps(meta))

            api.close()
        except _OneShotCancelled:
            raise
        except Exception as exc:
            self._emit("error", f"Report generation failed (non-blocking): {exc}")
            logger.warning("Report generation failed: %s", exc)
            with self._lock:
                self._state.operation_results["asbuilt_report"] = "failed"

    # ------------------------------------------------------------------
    # Phase: Bundle
    # ------------------------------------------------------------------

    def _run_bundling(self) -> None:
        self._check_cancel()

        with self._lock:
            self._state.phase = "bundling"
            self._state.operation_index = self._state.total_operations
            self._state.current_operation = "Bundling Results"

        self._emit("info", "")
        self._emit("info", "=" * 65)
        self._emit("info", "PHASE: BUNDLING RESULTS")
        self._emit("info", "=" * 65)

        try:
            from result_bundler import ResultBundler

            cluster_ip = self._credentials.get("cluster_ip", "").strip()
            resolved_name = getattr(self, "_resolved_cluster_name", None) or cluster_ip or "Unknown"
            # RM-5 / RM-6: honour the ``bundle.include_prior_*`` flags
            # from config.yaml (default on).  Operators who prefer to
            # hard exclude prior vperfsanity or vnetmap output can turn
            # these off without a code change.
            bundle_cfg = (self._load_config() or {}).get("bundle") or {}
            include_prior_vperf = bool(bundle_cfg.get("include_prior_vperfsanity", True))
            include_prior_vnet = bool(bundle_cfg.get("include_prior_vnetmap", True))
            bundler = ResultBundler(
                output_dir=self._cluster_paths.bundles if self._cluster_paths is not None else None,
                output_callback=self._output_callback,
                include_prior_vperfsanity=include_prior_vperf,
                include_prior_vnetmap=include_prior_vnet,
            )
            # Prefer the version resolved from the live cluster during early
            # identity fetch; fall back to any operator-supplied value, then
            # "Unknown".  Previously this only read ``credentials`` (which never
            # carries the detected version), leaving the bundle SUMMARY's
            # ``**Version:**`` line blank even when the run detected it.
            resolved_version = self._resolved_cluster_version or self._credentials.get("cluster_version") or "Unknown"
            bundler.set_metadata(
                cluster_name=resolved_name,
                cluster_ip=cluster_ip or "Unknown",
                cluster_version=resolved_version,
            )

            since: Optional[datetime] = None
            started_at = self._state.started_at
            if started_at:
                try:
                    since = datetime.fromisoformat(started_at)
                except ValueError:
                    logger.warning("Unable to parse started_at=%r for bundler since filter", started_at)

            # Mark any selected op that never produced a result_state entry
            # as "skipped" so the bundler can distinguish skipped vs failed.
            with self._lock:
                op_results = dict(self._state.operation_results)
                op_details = dict(self._state.operation_details)
            for op_id in self._selected_ops:
                cat = self._OP_CATEGORY_MAP.get(op_id, op_id)
                for sub_cat in self._categories_for(cat):
                    op_results.setdefault(sub_cat, "skipped")
            # Health checks run inside the report phase, not as a selected op, so
            # mark them skipped here when not requested; when requested, the
            # report phase records success/failed. Without this the bundler would
            # report the health category as MISSING instead of SKIPPED.
            if not self._include_health:
                op_results.setdefault("health_check", "skipped")

            bundler.collect_results(
                cluster_ip=cluster_ip or None,
                since=since,
                operation_status=op_results,
                operation_details=op_details,
                cluster_key=self._cluster_key,
            )
            bundler.set_operation_log(
                self._operation_log_snapshot(), secrets=self._credential_values(self._credentials)
            )
            bundle_path = bundler.create_bundle()

            with self._lock:
                self._state.bundle_path = str(bundle_path)

            self._emit("success", f"Bundle created: {bundle_path.name}")
        except _OneShotCancelled:
            raise
        except Exception as exc:
            self._emit("error", f"Bundling failed: {exc}")
            logger.warning("Bundling failed: %s", exc)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    _SECRET_KEY_RE = re.compile(r"password|passwd|token|secret", re.IGNORECASE)
    # Shorter values would mask ordinary words throughout the log.
    _MIN_SECRET_LEN = 4

    @classmethod
    def _credential_values(cls, credentials: Optional[Dict[str, Any]]) -> List[str]:
        """Every credential value in ``credentials``, including per-IP and candidate lists.

        Args:
            credentials: The run's credentials dict.

        Returns:
            List[str]: Distinct secret strings to mask in bundled logs.
        """
        values: set = set()

        def collect(value: Any) -> None:
            if isinstance(value, str):
                if len(value) >= cls._MIN_SECRET_LEN:
                    values.add(value)
            elif isinstance(value, dict):
                for item in value.values():
                    collect(item)
            elif isinstance(value, (list, tuple, set)):
                for item in value:
                    collect(item)

        for key, value in (credentials or {}).items():
            if cls._SECRET_KEY_RE.search(str(key)):
                collect(value)
        return sorted(values)

    @staticmethod
    def _operation_log_snapshot() -> List[Dict[str, Any]]:
        """Copy of the Output Results entries and raw transcript recorded so far, for bundling."""
        try:
            from advanced_ops import get_advanced_ops_manager

            return list(get_advanced_ops_manager().operation_log())
        except Exception as exc:  # noqa: BLE001 - bundling must not fail over the log copy
            logger.warning("Could not snapshot operation log for bundle: %s", exc)
            return []

    def _persist_ops_log(self) -> None:
        """Write the one-shot operation log to disk (cluster-scoped under QP-2).

        When segmentation resolved a cluster key during the report phase, the
        log lands under ``clusters/<key>/logs/operations``; otherwise the legacy
        flat ``logs/operations`` directory is used.  Best-effort and non-fatal.
        """
        try:
            from utils.ops_log_manager import OpsLogManager
            from advanced_ops import get_advanced_ops_manager

            mgr = get_advanced_ops_manager()
            log_dir = None
            cluster_key = getattr(self, "_cluster_key", None)
            if cluster_key:
                from utils import get_data_dir
                from utils.cluster_paths import cluster_paths

                log_dir = cluster_paths(get_data_dir(), cluster_key).ops_logs
            log_manager = OpsLogManager(log_dir=log_dir)
            log_manager.ensure_capacity(emit_fn=self._emit)
            session_id = (
                self._state.started_at.replace(":", "").replace("-", "").replace("T", "_")[:15]
                if self._state.started_at
                else "unknown"
            )
            cluster_ip = self._credentials.get("cluster_ip", "unknown")
            log_manager.save_session_log(
                mgr.operation_log(), session_id, cluster_ip, secrets=self._credential_values(self._credentials)
            )
            self._emit("info", "Operation log saved to disk.")
        except Exception as log_exc:
            self._emit("warn", f"Failed to save operation log: {log_exc}")

    def _find_latest_topology_output(
        self, cluster_ip: str, cluster_key: Optional[str] = None
    ) -> Optional[Tuple[Path, str]]:
        """Return the newest vnetmap or vnetmap_lldp output for ``cluster_ip`` and its source (NET-7).

        Same folder rules as :meth:`_find_latest_vnetmap_output`. The source this run produced
        wins; otherwise the operator's port-map source decides which files count.
        """
        if not cluster_ip:
            return None
        try:
            from utils import get_data_dir

            data_dir = get_data_dir()
            if cluster_key:
                from utils.cluster_paths import cluster_paths

                scripts_dir = cluster_paths(data_dir, cluster_key).scripts
            else:
                scripts_dir = data_dir / "output" / "scripts"
            found = find_latest_topology_output(
                Path(scripts_dir),
                cluster_ip,
                requested=self._produced_port_map_source or self._port_map_source(),
                produced=self._produced_port_map_source,
            )
            return (Path(found[0]), str(found[1])) if found else None
        except Exception as exc:  # noqa: BLE001 - purely advisory lookup
            logger.warning("port map output lookup failed: %s", exc)
            return None

    def _find_latest_vnetmap_output(self, cluster_ip: str, cluster_key: Optional[str] = None) -> Optional[Path]:
        """Return the most recent vnetmap output file for ``cluster_ip``.

        With QP-2 segmentation active (``cluster_key`` given), searches ONLY
        the per-cluster ``clusters/<key>/output/scripts`` dir. The flat
        ``output/scripts`` fallback is intentionally NOT used in that case:
        with a shared Tech Port IP the ``vnetmap_output_{ip}_*.txt`` filename
        is identical across clusters, so falling back would return a DIFFERENT
        cluster's topology when this cluster has no vnetmap of its own (e.g.
        after a switch-auth failure). Returning ``None`` lets the caller
        degrade gracefully instead of embedding another cluster's data.

        When segmentation is disabled (``cluster_key`` is ``None``), the flat
        ``output/scripts`` dir is searched, preserving legacy behavior.
        """
        if not cluster_ip:
            return None
        try:
            from utils import get_data_dir

            data_dir = get_data_dir()
            if cluster_key:
                from utils.cluster_paths import cluster_paths

                scripts_dir = cluster_paths(data_dir, cluster_key).scripts
            else:
                scripts_dir = data_dir / "output" / "scripts"

            if scripts_dir.is_dir():
                matches = sorted(
                    scripts_dir.glob(f"vnetmap_output_{cluster_ip}_*.txt"),
                    reverse=True,
                )
                if matches:
                    return Path(matches[0])
            return None
        except Exception as exc:  # noqa: BLE001 - purely advisory lookup
            logger.warning("vnetmap output lookup failed: %s", exc)
            return None

    def _load_config(self) -> Dict[str, Any]:
        """Load YAML config from the configured path."""
        import yaml

        if self._config_path:
            p = Path(self._config_path)
            if p.exists():
                with open(p, encoding="utf-8") as f:
                    return yaml.safe_load(f) or {}
        default = Path(__file__).parent.parent / "config" / "config.yaml"
        if default.exists():
            with open(default, encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        return {}

    def cancel(self) -> bool:
        """Signal cancellation."""
        self._cancel_event.set()
        return True


class _OneShotCancelled(Exception):
    """Raised internally when one-shot execution is cancelled."""

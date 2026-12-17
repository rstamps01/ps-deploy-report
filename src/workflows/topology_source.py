"""
Port-map source selection (NET-7).

The operator picks the port-map source per run: ``auto`` (default), ``vnetmap`` (switch
login) or ``lldp`` (vnetmap_lldp from the nodes). Callers ask :func:`select_topology_source`
once before vnetmap runs and, when vnetmap ran, once more with its step result.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE_AUTO = "auto"
SOURCE_VNETMAP = "vnetmap"
SOURCE_LLDP = "lldp"
VALID_SOURCES = (SOURCE_AUTO, SOURCE_VNETMAP, SOURCE_LLDP)

# Raw output written by each workflow's save step, keyed by source.
OUTPUT_PREFIXES = {SOURCE_VNETMAP: "vnetmap_output_", SOURCE_LLDP: "vnetmap_lldp_output_"}

_FILENAME_TS_RE = re.compile(r"_(\d{8}_\d{6})\.txt$")


def normalize_topology_source(requested: Optional[str]) -> str:
    """Return ``auto``, ``vnetmap`` or ``lldp``; empty means ``auto``, unknown values warn.

    Args:
        requested: Operator-selected source (case and surrounding spaces ignored).

    Returns:
        The normalized source name.
    """
    value = str(requested or "").strip().lower()
    if not value:
        return SOURCE_AUTO
    if value not in VALID_SOURCES:
        logger.warning("Unknown port map source %r; using auto", requested)
        return SOURCE_AUTO
    return value


def select_topology_source(
    requested: str,
    has_switch_creds: bool,
    vnetmap_outcome: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Decide which port-map workflow to run next.

    ``vnetmap_outcome`` is ``None`` before vnetmap runs; afterwards it is
    :func:`port_map_outcome` of the vnetmap step results: the "Run vnetmap.py" result, whose
    ``switch_auth_failed_all`` is True only when the login failed on every switch, or a skip
    marked ``skipped_before_switch_login`` (no switches in VMS on Ethernet, or a node
    network config problem).

    Truth table (``-`` = any value):

    ========= ================ =================================== =========
    requested has_switch_creds vnetmap_outcome                      result
    ========= ================ =================================== =========
    vnetmap   -                None                                 vnetmap
    vnetmap   -                any dict (never auto-switches)       None
    lldp      -                -                                    lldp
    auto      True             None                                 vnetmap
    auto      False            None                                 lldp
    auto      -                switch_auth_failed_all True          lldp
    auto      -                skipped_before_switch_login True     lldp
    auto      -                neither flag True                    None
    ========= ================ =================================== =========

    ``auto`` never switches when any switch login worked: the vnetmap result stands, even
    when the run failed for another reason. Empty or unknown ``requested`` values are
    treated as ``auto`` (unknown values log a warning).

    Args:
        requested: ``auto``, ``vnetmap`` or ``lldp``.
        has_switch_creds: Whether switch credentials were provided for this run.
        vnetmap_outcome: vnetmap step result after it ran, else ``None``.

    Returns:
        ``"vnetmap"``, ``"lldp"`` or ``None`` (nothing more to run).
    """
    source = normalize_topology_source(requested)

    if source == SOURCE_LLDP:
        return SOURCE_LLDP

    if vnetmap_outcome is None:
        if source == SOURCE_VNETMAP or has_switch_creds:
            return SOURCE_VNETMAP
        return SOURCE_LLDP

    if source == SOURCE_AUTO and (
        vnetmap_outcome.get("switch_auth_failed_all") is True
        or vnetmap_outcome.get("skipped_before_switch_login") is True
    ):
        return SOURCE_LLDP
    return None


def port_map_outcome(step_results: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    """The vnetmap result that decides an Auto fallback to LLDP.

    Args:
        step_results: vnetmap step results by step id (steps that did not run are absent).

    Returns:
        The "Run vnetmap.py" (step 4) result when it ran, else a result marked
        ``skipped_before_switch_login``, else an empty dict.
    """
    if 4 in step_results:
        return dict(step_results[4])
    for result in step_results.values():
        if result.get("skipped_before_switch_login") is True:
            return dict(result)
    return {}


def lldp_fallback_reason(vnetmap_outcome: Dict[str, Any]) -> str:
    """Why Auto moved to LLDP, for the run output and the bundle summary."""
    if vnetmap_outcome.get("skipped_before_switch_login") is True:
        return f"vnetmap skipped before any switch login ({vnetmap_outcome.get('message') or 'no reason given'})"
    return "switch login failed on every switch"


def _output_sort_key(path: Path) -> Tuple[str, float]:
    match = _FILENAME_TS_RE.search(path.name)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (match.group(1) if match else "", mtime)


def find_latest_topology_output(
    scripts_dir: Path,
    cluster_ip: str,
    requested: Optional[str] = SOURCE_AUTO,
    produced: Optional[str] = None,
) -> Optional[Tuple[Path, str]]:
    """Return the newest port-map output file for ``cluster_ip`` and its source.

    An explicit ``vnetmap`` or ``lldp`` request only considers that tool's files. ``auto``
    considers both: the newest file from ``produced`` (the source this run wrote) when one
    exists, else the newest of either. Files are ordered by the ``_YYYYMMDD_HHMMSS``
    filename timestamp, then mtime.

    Args:
        scripts_dir: Folder holding ``vnetmap_output_*`` / ``vnetmap_lldp_output_*`` files.
        cluster_ip: Cluster IP embedded in the filenames.
        requested: Operator-selected source (``auto`` when empty).
        produced: Source whose workflow completed in this run, if any.

    Returns:
        ``(path, source)`` with source ``"vnetmap"`` or ``"lldp"``, or ``None``.
    """
    if not cluster_ip or not scripts_dir.is_dir():
        return None

    source = normalize_topology_source(requested)
    sources = [source] if source in OUTPUT_PREFIXES else list(OUTPUT_PREFIXES)
    files: Dict[str, List[Path]] = {
        src: sorted(scripts_dir.glob(f"{OUTPUT_PREFIXES[src]}{cluster_ip}_*.txt"), key=_output_sort_key)
        for src in sources
    }

    if produced in files and files[produced]:
        return files[produced][-1], str(produced)

    newest: Optional[Tuple[Path, str]] = None
    for src, paths in files.items():
        if paths and (newest is None or _output_sort_key(paths[-1]) > _output_sort_key(newest[0])):
            newest = (paths[-1], src)
    return newest


def parse_topology_output(path: Path, source: str) -> Dict[str, Any]:
    """Parse a port-map output file with the parser for its source.

    Args:
        path: ``vnetmap_output_*`` or ``vnetmap_lldp_output_*`` file.
        source: ``"vnetmap"`` or ``"lldp"``.

    Returns:
        The parser's result; LLDP results carry ``source: "lldp"``.
    """
    if source == SOURCE_LLDP:
        from vnetmap_lldp_parser import VNetMapLLDPParser

        return dict(VNetMapLLDPParser(str(path)).parse())

    from vnetmap_parser import VNetMapParser

    return dict(VNetMapParser(str(path)).parse())

"""NET-7 guardrails: the vnetmap_lldp workflow never changes node configuration or existing files.

Every workflow step runs against mocked SSH while each command string is recorded, and the
workflow module sources are scanned as text. Either surface failing a rule fails the test:
no interface down/up operations, no ``ip link set``, no service state changes, no package
installs, only ``--operation show-mapping``, never ``-f``/``--force`` to the tool, and no
write outside the per-run ``mktemp -d`` folder. The wrapper and the show-mapping script are
also executed locally against stub tools to prove the tool's writes land in the per-run
folder, unaudited versions never run, and a changed ``/userdata/switch_mapping.json`` is
reported. The real audited ``vnetmap_lldp.py`` (local tool cache, else downloaded; skipped
when neither is available) runs against a fake ``clush`` to prove which files it creates.
"""

import base64
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import types
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple
from unittest.mock import patch

import pytest

SRC = Path(__file__).parent.parent / "src"
sys.path.insert(0, str(SRC))

from tool_manager import ToolManager  # noqa: E402
from workflows import get_cleanup_plan  # noqa: E402
from workflows import vnetmap_lldp_workflow as lldp_mod  # noqa: E402
from workflows.vnetmap_lldp_workflow import (  # noqa: E402
    AUDITED_TOOL_SHA256,
    MAPPING_FILE,
    RUN_DIR_RE,
    TOOL_NAME,
    WRAPPER_SOURCE,
    VnetmapLLDPWorkflow,
    build_show_mapping_script,
    build_stop_tool_command,
    build_tool_command,
)

MODULE_SOURCES = [Path(lldp_mod.__file__), SRC / "workflows" / "topology_source.py"]

FORBIDDEN_PATTERNS: List[Tuple[str, str]] = [
    (r"\bif(?:down|up)\b", "interface down/up operation"),
    (r"\bip\s+link\s+set\b", "ip link set"),
    (
        r"\bsystemctl\s+(?:-\S+\s+)*"
        r"(?:start|stop|restart|try-restart|reload|reload-or-restart|enable|disable|mask|unmask)\b",
        "systemctl state change",
    ),
    (r"\b(?:yum|dnf)\b", "yum/dnf"),
    (
        r"\brpm\s+(?:-[a-zA-Z]*[iUFe][a-zA-Z]*\b|--(?:install|upgrade|freshen|erase|reinstall)\b)",
        "rpm install/upgrade/erase",
    ),
    (r"\bpip3?\s+install\b", "pip install"),
    (r"--force\b", "--force"),
    (r"vnetmap_lldp\.py\b[^;&|\n]*\s-[a-zA-Z]*f\b", "-f passed to vnetmap_lldp.py"),
]

# Applied to commands sent to the node (not to Python source, where ``->`` and ``>=`` are code).
SHELL_WRITE_PATTERNS: List[Tuple[str, str]] = [
    (r"\b(?:cp|mv|tee|touch|chmod|chown|ln|truncate)\s", "file write command"),
    (r"(?<![0-9&])>>?\s*(?!&)\S", "shell redirect"),
]

PYTHON_INVOCATION = re.compile(r"\bpython3?\b[^;&|\n\"']*")
WRAPPER_INVOCATION = "python3 -B -I -c"
OPERATION_ARG = re.compile(r"--operation(?:\s+|=)['\"]?([\w-]+)")
RM_TARGET = re.compile(r"\brm\s+-rf\s+--\s+(\S+)")

CLUSTER_IP = "192.0.2.10"
NODE_A = "192.0.2.11"
NODE_B = "192.0.2.12"
RUN_DIR = "/tmp/asbuilt_lldp.Ab3dE6gH"


def _violations(text: str, shell: bool = True) -> List[str]:
    found = []
    for pattern, label in FORBIDDEN_PATTERNS + (SHELL_WRITE_PATTERNS if shell else []):
        for m in re.finditer(pattern, text):
            found.append(f"{label}: {m.group(0)!r}")
    for m in OPERATION_ARG.finditer(text):
        if m.group(1) != "show-mapping":
            found.append(f"--operation {m.group(1)!r}")
    for m in PYTHON_INVOCATION.finditer(text):
        if m.group(0).strip().rstrip("\\").strip() != WRAPPER_INVOCATION:
            found.append(f"python invocation other than the wrapper: {m.group(0)!r}")
    for m in RM_TARGET.finditer(text):
        # In source the target is the ``{run_dir}`` placeholder, validated by RUN_DIR_RE first.
        if not RUN_DIR_RE.match(m.group(1)) and (shell or m.group(1) != "{run_dir}"):
            found.append(f"rm outside the per-run folder: {m.group(1)!r}")
    return found


def _fake_parser_module(rows=None) -> types.ModuleType:
    if rows is None:
        rows = [
            {
                "hostname": "acme-cn1",
                "node_ip": "198.51.100.11",
                "node_mgmt_ip": NODE_A,
                "interface": "enp7s0f0",
                "switch_name": "ACME-SW-01",
                "switch_ip": "ACME-SW-01",
                "port": "swp1s0",
                "mac": "",
                "network": "A",
            },
            {
                "hostname": "acme-cn1",
                "node_ip": "203.0.113.11",
                "node_mgmt_ip": NODE_A,
                "interface": "enp7s0f1",
                "switch_name": "ACME-SW-02",
                "switch_ip": "ACME-SW-02",
                "port": "swp1s0",
                "mac": "",
                "network": "B",
            },
        ]
    mod = types.ModuleType("vnetmap_lldp_parser")

    def parse_lldp_text(text):
        return {
            "available": bool(rows),
            "topology": list(rows),
            "total_connections": len(rows),
            "switch_names": sorted({r["switch_name"] for r in rows}),
            "lldp_service_status": {"active": 2, "inactive": 0},
            "operation_failed": False,
        }

    mod.parse_lldp_text = parse_lldp_text
    return mod


class _SSHRecorder:
    """Stand-in for ``run_ssh_command`` that records every command sent."""

    def __init__(self, tool_rc: int = 0, lldpd_state: str = "active", guard: str = "guard-unchanged"):
        self.commands: List[str] = []
        self.tool_rc = tool_rc
        self.lldpd_state = lldpd_state
        self.guard = guard

    def __call__(self, host, username, password, command, timeout=30, **kwargs):
        self.commands.append(command)
        if command.startswith("mktemp -d "):
            return 0, f"{RUN_DIR}\n", ""
        if command.strip() == "which clush":
            return 0, "/usr/bin/clush\n", ""
        if "is-active lldpd " in command:
            return 0, f"{NODE_A}: {self.lldpd_state}\n{NODE_B}: {self.lldpd_state}\n", ""
        if "is-active lldpad " in command:
            return 0, f"{NODE_A}: inactive\n{NODE_B}: inactive\n", ""
        if "rpm -q " in command:
            return (
                0,
                f"{NODE_A}: lldpad-1.0.1-13.el8.x86_64\n{NODE_A}: lldpd-1.0.18-1.el8.x86_64\n"
                f"{NODE_B}: lldpad-1.0.1-13.el8.x86_64\n{NODE_B}: package lldpd is not installed\n",
                "",
            )
        if "test -s" in command:
            return 0, "ok", ""
        if command == f"sha256sum < {RUN_DIR}/vnetmap_lldp.py":
            return 0, f"{AUDITED_TOOL_SHA256[0]}  -\n", ""
        if "exec(base64.b64decode(" in command:
            out = f"LLDP Connection Mapping:\n[asbuilt-reporter] {self.guard}: {MAPPING_FILE}\n"
            return self.tool_rc, out, ""
        if command.startswith("rm -rf -- "):
            return 0, "removed\n", ""
        return 0, "", ""


def _workflow(tmp_path) -> VnetmapLLDPWorkflow:
    wf = VnetmapLLDPWorkflow()
    wf.set_output_dir(tmp_path)
    wf.set_credentials({"cluster_ip": CLUSTER_IP, "node_user": "vastdata", "node_password": "nodepass"})
    return wf


def _patched(recorder: _SSHRecorder):
    return (
        patch("workflows.vnetmap_lldp_workflow.run_ssh_command", recorder),
        patch("tool_manager.run_ssh_command", recorder),
        patch("script_runner.run_ssh_command", recorder),
        patch.dict(sys.modules, {"vnetmap_lldp_parser": _fake_parser_module()}),
    )


def _run_all_steps(tmp_path, recorder: _SSHRecorder) -> List[dict]:
    """Run steps in order like the runners do: stop at a failure, then run the cleanup plan."""
    wf = _workflow(tmp_path)
    cleanup_steps, cleanup_after = get_cleanup_plan(wf)
    results = []
    p1, p2, p3, p4 = _patched(recorder)
    with p1, p2, p3, p4:
        for step in wf.get_steps():
            result = wf.run_step(step["id"])
            results.append(result)
            if not result.get("success"):
                if step["id"] >= cleanup_after:
                    for cid in cleanup_steps:
                        wf.run_step(cid)
                break
    return results


class TestDetector:
    """The detector itself must catch every forbidden form, or the scans below prove nothing."""

    @pytest.mark.parametrize(
        "command",
        [
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation ifdown ACME-SW-01",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation=ifup ACME-SW-01",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation dry-run ACME-SW-01",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation show-mapping -f",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py -vf --operation show-mapping",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation show-mapping --force",
            "python3 /tmp/vast_scripts/vnetmap_lldp.py --operation show-mapping",
            "ifdown enp7s0f0",
            "sudo ip link set enp7s0f0 down",
            "clush -a 'sudo systemctl start lldpd'",
            "systemctl --now enable lldpd",
            "clush -a 'systemctl unmask lldpad'",
            "clush -a 'systemctl restart lldpad'",
            "sudo yum install -y lldpd",
            "dnf -y install lldpd",
            "rpm -ivh lldpd.rpm",
            "rpm -Uvh lldpd.rpm",
            "rpm -e lldpad",
            "pip install lldp",
            f"cp -p {MAPPING_FILE} /tmp/backup",
            f"echo x > {MAPPING_FILE}",
            "echo x >> ~/logs/a.log",
            "rm -rf -- /tmp/vast_scripts",
            "chmod +x /vast/data/tool.py",
        ],
    )
    def test_flags_forbidden_command(self, command):
        assert _violations(command)

    @pytest.mark.parametrize(
        "command",
        [
            "which clush",
            "clush -a 'systemctl is-active lldpd || true'",
            "clush -a 'rpm -q lldpad lldpd || true'",
            "mktemp -d /tmp/asbuilt_lldp.XXXXXXXX",
            f"rm -rf -- {RUN_DIR} && test ! -e {RUN_DIR} && echo removed",
            build_show_mapping_script(RUN_DIR),
            build_stop_tool_command(RUN_DIR),
        ],
    )
    def test_allows_read_only_command(self, command):
        assert _violations(command) == []


class TestRecordedCommands:
    def test_happy_path_runs_every_step(self, tmp_path):
        recorder = _SSHRecorder()
        results = _run_all_steps(tmp_path, recorder)
        assert len(results) == len(VnetmapLLDPWorkflow().get_steps())
        assert all(r["success"] for r in results), results

    @pytest.mark.parametrize(
        "tool_rc,lldpd_state",
        [(0, "active"), (1, "active"), (0, "inactive")],
        ids=["success", "show-mapping-fails", "lldp-not-running"],
    )
    def test_no_forbidden_command_is_sent(self, tmp_path, tool_rc, lldpd_state):
        recorder = _SSHRecorder(tool_rc=tool_rc, lldpd_state=lldpd_state)
        _run_all_steps(tmp_path, recorder)
        assert recorder.commands
        # The deploy step's wget -O / chmod target a file inside the new per-run folder.
        checked = [c for c in recorder.commands if not c.startswith(("wget ", f"chmod +x {RUN_DIR}/"))]
        violations = [v for cmd in checked for v in _violations(cmd)]
        assert violations == []

    @pytest.mark.parametrize(
        "tool_rc,lldpd_state",
        [(0, "active"), (1, "active"), (0, "inactive")],
        ids=["success", "show-mapping-fails", "lldp-not-running"],
    )
    def test_every_write_stays_in_the_per_run_folder_and_is_removed(self, tmp_path, tool_rc, lldpd_state):
        recorder = _SSHRecorder(tool_rc=tool_rc, lldpd_state=lldpd_state)
        _run_all_steps(tmp_path, recorder)
        for cmd in recorder.commands:
            if cmd.startswith("wget "):
                assert f"-O {RUN_DIR}/vnetmap_lldp.py" in cmd
            if cmd.startswith("chmod "):
                assert cmd == f"chmod +x {RUN_DIR}/vnetmap_lldp.py"
        assert recorder.commands[-1].startswith(f"rm -rf -- {RUN_DIR} ")
        assert not any("/tmp/vast_scripts" in cmd for cmd in recorder.commands)

    def test_only_python_invocation_is_the_wrapper(self, tmp_path):
        recorder = _SSHRecorder()
        _run_all_steps(tmp_path, recorder)
        invocations = [m.group(0).strip() for cmd in recorder.commands for m in PYTHON_INVOCATION.finditer(cmd)]
        assert invocations == [WRAPPER_INVOCATION]
        assert any(build_tool_command(RUN_DIR) in cmd for cmd in recorder.commands)

    def test_no_sudo_or_lldp_client_commands_are_sent(self, tmp_path):
        recorder = _SSHRecorder()
        _run_all_steps(tmp_path, recorder)
        for cmd in recorder.commands:
            assert not re.search(r"\bsudo\b", cmd), cmd
            assert not re.search(r"\blldp(?:cli|tool|ctl)\b", cmd), cmd

    def test_readiness_does_not_run_tool_when_lldp_not_running(self, tmp_path):
        recorder = _SSHRecorder(lldpd_state="inactive")
        results = _run_all_steps(tmp_path, recorder)
        assert results[-1]["success"] is False
        assert not any("exec(base64" in cmd for cmd in recorder.commands)

    def test_changed_mapping_file_fails_the_step(self, tmp_path):
        results = _run_all_steps(tmp_path, _SSHRecorder(guard="guard-changed"))
        assert results[-1]["success"] is False
        assert "changed during the run" in results[-1]["message"]

    def test_unknown_guard_fails_the_step(self, tmp_path):
        results = _run_all_steps(tmp_path, _SSHRecorder(guard="guard-unknown"))
        assert results[-1]["success"] is False
        assert "Could not confirm" in results[-1]["message"]

    def test_cleanup_stops_leftover_tool_processes_before_removing(self, tmp_path):
        recorder = _SSHRecorder()
        _run_all_steps(tmp_path, recorder)
        assert recorder.commands[-2:] == [
            build_stop_tool_command(RUN_DIR),
            f"rm -rf -- {RUN_DIR} && test ! -e {RUN_DIR} && echo removed",
        ]

    def test_unaudited_tool_fails_the_step(self, tmp_path):
        results = _run_all_steps(tmp_path, _SSHRecorder(tool_rc=4, guard="tool-unaudited"))
        assert results[-1]["success"] is False
        assert "not audited" in results[-1]["message"]

    def test_cleanup_refuses_unexpected_paths(self, tmp_path):
        wf = _workflow(tmp_path)
        wf._step_data["run_dir"] = "/tmp/vast_scripts"
        recorder = _SSHRecorder()
        p1, p2, p3, p4 = _patched(recorder)
        with p1, p2, p3, p4:
            assert wf.run_step(6)["success"] is False
        assert recorder.commands == []

    def test_show_mapping_script_refuses_unexpected_paths(self):
        for bad in ("/tmp/vast_scripts", "/tmp/asbuilt_lldp.x; rm -rf /", "/userdata"):
            with pytest.raises(ValueError):
                build_show_mapping_script(bad)

    def test_cleanup_is_declared_from_step_one(self):
        assert get_cleanup_plan(VnetmapLLDPWorkflow()) == ((6,), 1)


class TestModuleSource:
    @pytest.mark.parametrize("path", MODULE_SOURCES, ids=lambda p: p.name)
    def test_source_has_no_forbidden_command(self, path):
        assert _violations(path.read_text(), shell=False) == []

    def test_wrapper_runs_only_show_mapping_and_redirects_both_writes(self):
        assert _violations(WRAPPER_SOURCE, shell=False) == []
        assert "sys.argv = ['vnetmap_lldp.py', \"--operation\", 'show-mapping']" in WRAPPER_SOURCE
        assert 'mod.SWITCH_MAPPING_FILE = os.path.join(d, "switch_mapping.json")' in WRAPPER_SOURCE
        assert 'mod.LOG_DIR = os.path.join(d, "logs")' in WRAPPER_SOURCE
        assert 'getattr(mod, "LOG_DIR", None) != os.path.expanduser("~/logs")' in WRAPPER_SOURCE
        assert repr(AUDITED_TOOL_SHA256) in WRAPPER_SOURCE
        decoded = re.search(r"b64decode\('([^']+)'\)", build_tool_command(RUN_DIR)).group(1)
        assert base64.b64decode(decoded).decode() == WRAPPER_SOURCE


STUB_TOOL = """
__version__ = '{version}'
import os
LOG_DIR = {log_dir}
SWITCH_MAPPING_FILE = '{mapping}'
def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    open(os.path.join(LOG_DIR, 'vnetmap_x.log'), 'w').write('log')
    open(SWITCH_MAPPING_FILE, 'w').write('[]')
    {extra}
"""

BASH = shutil.which("bash")
SYSTEM_PATH = "/usr/bin:/bin:/sbin"
ORIGINAL = '{"saved": "by support"}\n'

# Stand-ins used only where the host lacks the GNU tool the CNode has (macOS: BSD stat, no
# timeout). Linux CI runs the real ones.
STAT_SHIM = """#!PYTHON
import datetime, os, sys
fmt, path = sys.argv[sys.argv.index("-c") + 1], sys.argv[-1]
st = os.stat(path)


def ts(ns):
    return datetime.datetime.fromtimestamp(ns // 10**9).strftime("%Y-%m-%d %H:%M:%S") + ".%09d" % (ns % 10**9)


fields = {"%s": st.st_size, "%y": ts(st.st_mtime_ns), "%z": ts(st.st_ctime_ns), "%i": st.st_ino,
          "%a": "%o" % (st.st_mode & 0o7777), "%u": st.st_uid, "%g": st.st_gid}
for key, value in fields.items():
    fmt = fmt.replace(key, str(value))
print(fmt)
"""
TIMEOUT_SHIM = '#!/bin/sh\n[ "$1" = "-k" ] && shift 2\nshift\nexec "$@"\n'
SHA256SUM_SHIM = '#!PYTHON\nimport hashlib, sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest() + "  -")\n'
FAILING_STAT = "#!/bin/sh\necho 'stat: cannot statx' >&2\nexit 1\n"
FAILING_SHA256SUM = "#!/bin/sh\necho 'sha256sum: read error' >&2\nexit 1\n"
FAKE_CLUSH = '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$FAKE_CLUSH_LOG"\n'


def _has_gnu_stat() -> bool:
    stat = shutil.which("stat", path=SYSTEM_PATH)
    return bool(stat) and subprocess.run([stat, "-c", "%s", "/"], capture_output=True).returncode == 0


def _tool_path(tmp_path: Path, extra: Optional[dict] = None) -> str:
    """PATH for a local run: test stand-ins (when needed), the test interpreter, then the system."""
    shims = {}
    if not _has_gnu_stat():
        shims["stat"] = STAT_SHIM
    if not shutil.which("timeout", path=SYSTEM_PATH):
        shims["timeout"] = TIMEOUT_SHIM
    if not shutil.which("sha256sum", path=SYSTEM_PATH):
        shims["sha256sum"] = SHA256SUM_SHIM
    shims.update(extra or {})
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in shims.items():
        path = bin_dir / name
        path.write_text(body.replace("PYTHON", sys.executable))
        path.chmod(0o755)
    return f"{bin_dir}:{Path(sys.executable).parent}:{SYSTEM_PATH}"


@pytest.fixture()
def run_dir():
    path = Path("/tmp") / ("asbuilt_lldp." + "".join(secrets.choice(string.ascii_letters) for _ in range(8)))
    path.mkdir()
    assert RUN_DIR_RE.match(str(path)), path
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _run_script(run_dir: Path, tmp_path: Path, path: str, env_extra: Optional[dict] = None):
    """Run the show-mapping script locally with the guarded file swapped for a temp copy and a temp HOME."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    guarded = tmp_path / "userdata_switch_mapping.json"
    if not guarded.exists():
        guarded.write_text(ORIGINAL)
    script = build_show_mapping_script(str(run_dir)).replace(MAPPING_FILE, str(guarded))
    env = {"HOME": str(home), "PATH": path, **(env_extra or {})}
    proc = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=120, env=env)
    return proc, guarded, home


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestWrapperExecution:
    def _run(
        self,
        run_dir: Path,
        tmp_path: Path,
        version="1.0.1",
        mapping=MAPPING_FILE,
        log_dir="os.path.expanduser('~/logs')",
        extra="pass",
        audit_stub=True,
        shims: Optional[dict] = None,
    ):
        tool = STUB_TOOL.format(version=version, mapping=mapping, log_dir=log_dir, extra=extra)
        (run_dir / TOOL_NAME).write_text(tool)
        audited = (hashlib.sha256(tool.encode()).hexdigest(),) if audit_stub else AUDITED_TOOL_SHA256
        wrapper = WRAPPER_SOURCE.replace(repr(AUDITED_TOOL_SHA256), repr(audited))
        with patch.object(lldp_mod, "WRAPPER_SOURCE", wrapper):
            return _run_script(run_dir, tmp_path, _tool_path(tmp_path, shims))

    def test_writes_land_in_run_dir_and_existing_file_is_unchanged(self, run_dir, tmp_path):
        proc, guarded, home = self._run(run_dir, tmp_path)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (run_dir / "switch_mapping.json").read_text() == "[]"
        assert (run_dir / "logs" / "vnetmap_x.log").exists()
        assert not (home / "logs").exists()
        assert guarded.read_text() == ORIGINAL
        assert "guard-unchanged" in proc.stdout
        assert not (run_dir / "__pycache__").exists()

    def test_unaudited_version_never_runs(self, run_dir, tmp_path):
        proc, guarded, home = self._run(run_dir, tmp_path, version="9.9.9")
        assert proc.returncode == 4
        assert "tool-unaudited" in proc.stdout
        assert not (run_dir / "switch_mapping.json").exists()
        assert not (home / "logs").exists()

    def test_audited_version_with_other_bytes_never_runs(self, run_dir, tmp_path):
        proc, _guarded, home = self._run(run_dir, tmp_path, audit_stub=False)
        assert proc.returncode == 4
        assert "tool-unaudited" in proc.stdout and "sha256" in proc.stdout
        assert not (run_dir / "switch_mapping.json").exists()
        assert not (home / "logs").exists()

    def test_changed_write_path_never_runs(self, run_dir, tmp_path):
        proc, _guarded, home = self._run(run_dir, tmp_path, mapping="/etc/elsewhere.json")
        assert proc.returncode == 4
        assert "write paths changed" in proc.stdout
        assert not (home / "logs").exists()

    def test_changed_log_dir_never_runs(self, run_dir, tmp_path):
        proc, _guarded, home = self._run(run_dir, tmp_path, log_dir="'/var/log/vnetmap'")
        assert proc.returncode == 4
        assert "write paths changed" in proc.stdout
        assert not (run_dir / "switch_mapping.json").exists()

    def test_external_change_to_mapping_file_is_reported(self, run_dir, tmp_path):
        guarded = tmp_path / "userdata_switch_mapping.json"
        proc, _g, _home = self._run(run_dir, tmp_path, extra=f"open({str(guarded)!r}, 'a').write('x')")
        assert "guard-changed" in proc.stdout

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read any file")
    def test_unreadable_mapping_file_is_still_guarded_by_stat(self, run_dir, tmp_path):
        guarded = tmp_path / "userdata_switch_mapping.json"
        guarded.write_text(ORIGINAL)
        guarded.chmod(0)
        try:
            proc, _g, _home = self._run(run_dir, tmp_path)
            assert "guard-unchanged" in proc.stdout, proc.stdout + proc.stderr
            proc, _g, _home = self._run(run_dir, tmp_path, extra=f"os.utime({str(guarded)!r}, ns=(1, 1))")
            assert "guard-changed" in proc.stdout, proc.stdout + proc.stderr
        finally:
            guarded.chmod(0o600)

    def test_failing_stat_reports_unknown(self, run_dir, tmp_path):
        proc, _g, _home = self._run(run_dir, tmp_path, shims={"stat": FAILING_STAT})
        assert "guard-unknown" in proc.stdout
        assert "guard-unchanged" not in proc.stdout

    def test_failing_hash_reports_unknown(self, run_dir, tmp_path):
        proc, _g, _home = self._run(run_dir, tmp_path, shims={"sha256sum": FAILING_SHA256SUM})
        assert "guard-unknown" in proc.stdout
        assert "guard-unchanged" not in proc.stdout

    @pytest.mark.skipif(not shutil.which("timeout", path=SYSTEM_PATH), reason="needs GNU timeout (Linux CI)")
    def test_hung_tool_is_stopped_and_the_guard_still_runs(self, run_dir, tmp_path):
        with patch.object(lldp_mod, "TOOL_TIMEOUT_S", 1):
            proc, guarded, _home = self._run(run_dir, tmp_path, extra="import time; time.sleep(60)")
        assert proc.returncode == 124, proc.stdout + proc.stderr
        assert "guard-unchanged" in proc.stdout
        assert guarded.read_text() == ORIGINAL


@pytest.mark.skipif(BASH is None or not shutil.which("pkill"), reason="needs bash and pkill")
def test_stop_command_kills_a_leftover_tool_but_not_its_own_shell(run_dir):
    leftover = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(run_dir)])
    try:
        proc = subprocess.run([BASH, "-c", build_stop_tool_command(str(run_dir))], capture_output=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        assert leftover.wait(timeout=10) != 0
    finally:
        if leftover.poll() is None:
            leftover.kill()


REAL_TOOL_CACHE = Path(__file__).parent.parent / "output" / "tools" / TOOL_NAME


@pytest.fixture(scope="module")
def real_tool_source() -> bytes:
    """The audited vnetmap_lldp.py bytes: the local tool cache, else a download; skipped otherwise."""
    if REAL_TOOL_CACHE.is_file() and hashlib.sha256(REAL_TOOL_CACHE.read_bytes()).hexdigest() in AUDITED_TOOL_SHA256:
        return REAL_TOOL_CACHE.read_bytes()
    try:
        with urllib.request.urlopen(ToolManager.TOOLS[TOOL_NAME]["url"], timeout=20) as resp:  # nosec B310
            raw = resp.read()
    except Exception as exc:  # noqa: BLE001 - offline runs skip
        pytest.skip(f"audited {TOOL_NAME} not cached and not downloadable: {exc}")
    if hashlib.sha256(raw).hexdigest() not in AUDITED_TOOL_SHA256:
        pytest.skip(f"published {TOOL_NAME} is not the audited version; re-audit it")
    return raw


@pytest.mark.skipif(BASH is None, reason="bash not available")
class TestRealTool:
    def test_creates_only_its_log_in_the_run_dir(self, run_dir, tmp_path, real_tool_source):
        (run_dir / TOOL_NAME).write_bytes(real_tool_source)
        clush_log = tmp_path / "clush_calls.log"
        path = _tool_path(tmp_path, {"clush": FAKE_CLUSH})
        proc, guarded, home = _run_script(run_dir, tmp_path, path, {"FAKE_CLUSH_LOG": str(clush_log)})

        assert "tool-unaudited" not in proc.stdout, proc.stdout
        assert "guard-unchanged" in proc.stdout, proc.stdout + proc.stderr
        assert clush_log.read_text().strip(), "the tool never reached clush"
        created = sorted(p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*"))
        assert created[0] == "logs" and created[-1] == TOOL_NAME and len(created) == 3, created
        assert re.fullmatch(r"logs/vnetmap_\d{8}_\d{6}\.log", created[1]), created
        assert list(home.rglob("*")) == []
        assert guarded.read_text() == ORIGINAL

    def test_mapping_write_follows_the_redirect(self, run_dir, real_tool_source, monkeypatch):
        monkeypatch.setattr(sys, "dont_write_bytecode", True)
        (run_dir / TOOL_NAME).write_bytes(real_tool_source)
        spec = importlib.util.spec_from_file_location("vnetmap_lldp_audited", run_dir / TOOL_NAME)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod.SWITCH_MAPPING_FILE == MAPPING_FILE
        assert mod.LOG_DIR == os.path.expanduser("~/logs")

        mod.SWITCH_MAPPING_FILE = str(run_dir / "switch_mapping.json")
        tool = mod.VnetmapLldp.__new__(mod.VnetmapLldp)
        tool.lldp_mapping = [{"switch": "ACME-SW-01", "port": "swp1"}]
        assert tool.save_mapping_to_file() is True
        assert json.loads((run_dir / "switch_mapping.json").read_text()) == tool.lldp_mapping
        assert not (run_dir / "__pycache__").exists()

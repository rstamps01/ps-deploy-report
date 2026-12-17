import hashlib
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from tool_manager import TOOL_FRESHNESS_WARN_DAYS, ToolManager


@pytest.fixture
def tool_manager(tmp_path):
    tm = ToolManager(output_callback=MagicMock())
    tm._local_tools_dir = tmp_path / "tools"
    tm._local_tools_dir.mkdir()
    return tm


@pytest.fixture
def mock_ssh():
    with patch("tool_manager.run_ssh_command") as m:
        m.return_value = (0, "ok", "")
        yield m


class TestToolManagerInit:
    def test_initialization(self):
        tm = ToolManager()
        assert isinstance(tm, ToolManager)
        assert len(ToolManager.TOOLS) == 5

    def test_vnetmap_lldp_registered_like_vnetmap(self):
        entry = ToolManager.TOOLS["vnetmap_lldp.py"]
        assert entry["url"] == (
            "https://vastdatasupport.blob.core.windows.net/support-tools/main/support/vnetperf/vnetmap_lldp.py"
        )
        assert set(entry) - {"audited_sha256"} == set(ToolManager.TOOLS["vnetmap.py"])
        assert entry["description"]
        assert entry["audited_sha256"] == ("59dd52621bbcc27932fcac9d1a9f9ec08e59d2f3bb824c2da08f8564c6a179b6",)

    def test_get_tool_info_known(self, tool_manager):
        info = tool_manager.get_tool_info("vnetmap.py")
        assert info is not None
        assert "url" in info
        assert "description" in info

    def test_get_tool_info_unknown(self, tool_manager):
        assert tool_manager.get_tool_info("nonexistent_tool") is None

    def test_get_all_tools_info(self, tool_manager):
        all_info = tool_manager.get_all_tools_info()
        assert len(all_info) == 5


class TestToolManagerLocalOps:
    def test_get_local_tool_path(self, tool_manager):
        p = tool_manager.get_local_tool_path("vnetmap.py")
        assert p == tool_manager._local_tools_dir / "vnetmap.py"

    @patch("tool_manager.requests.get")
    def test_update_local_tool_success(self, mock_get, tool_manager):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"test"
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        ok, msg = tool_manager.update_local_tool("vnetmap.py")
        assert ok is True
        assert "vnetmap.py" in msg
        assert (tool_manager._local_tools_dir / "vnetmap.py").read_bytes() == b"test"

    def _pin(self, tool_manager, content: bytes):
        digest = hashlib.sha256(content).hexdigest()
        return patch.dict(ToolManager.TOOLS["vnetmap_lldp.py"], {"audited_sha256": (digest,)})

    @patch("tool_manager.requests.get")
    def test_update_keeps_an_audited_cached_copy_over_an_unaudited_download(self, mock_get, tool_manager):
        mock_get.return_value = MagicMock(content=b"new upstream")
        cached = tool_manager.get_local_tool_path("vnetmap_lldp.py")
        cached.write_bytes(b"audited")
        with self._pin(tool_manager, b"audited"):
            ok, msg = tool_manager.update_local_tool("vnetmap_lldp.py")
        assert ok is True
        assert "Kept the audited" in msg
        assert cached.read_bytes() == b"audited"

    @patch("tool_manager.requests.get")
    def test_update_saves_an_audited_download(self, mock_get, tool_manager):
        mock_get.return_value = MagicMock(content=b"audited")
        cached = tool_manager.get_local_tool_path("vnetmap_lldp.py")
        cached.write_bytes(b"older")
        with self._pin(tool_manager, b"audited"):
            ok, _msg = tool_manager.update_local_tool("vnetmap_lldp.py")
        assert ok is True
        assert cached.read_bytes() == b"audited"

    @patch("tool_manager.requests.get")
    def test_update_saves_an_unaudited_download_when_no_audited_copy_is_cached(self, mock_get, tool_manager):
        mock_get.return_value = MagicMock(content=b"new upstream")
        with self._pin(tool_manager, b"audited"):
            ok, _msg = tool_manager.update_local_tool("vnetmap_lldp.py")
        assert ok is True
        assert tool_manager.get_local_tool_path("vnetmap_lldp.py").read_bytes() == b"new upstream"
        warnings = [c.args[1] for c in tool_manager._output_callback.call_args_list if c.args[0] == "warn"]
        assert any("not an audited release" in w for w in warnings)

    def test_cached_tool_sha256(self, tool_manager):
        assert tool_manager.cached_tool_sha256("vnetmap_lldp.py") is None
        tool_manager.get_local_tool_path("vnetmap_lldp.py").write_bytes(b"x")
        assert tool_manager.cached_tool_sha256("vnetmap_lldp.py") == hashlib.sha256(b"x").hexdigest()

    @patch("tool_manager.requests.get")
    def test_update_local_tool_network_error(self, mock_get, tool_manager):
        mock_get.side_effect = requests.RequestException("fail")

        ok, msg = tool_manager.update_local_tool("vnetmap.py")
        assert ok is False
        assert "fail" in msg or "Download failed" in msg

    @patch("tool_manager.requests.get")
    def test_update_all_tools(self, mock_get, tool_manager):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"x"
        mock_resp.raise_for_status = MagicMock()
        mock_get.return_value = mock_resp

        result = tool_manager.update_all_tools()
        assert "tools" in result
        assert set(result["tools"].keys()) == set(ToolManager.TOOLS.keys())


def _write_tool(tm, name, age_days=0):
    """Create a cached tool file and backdate its mtime by ``age_days``."""
    p = tm._local_tools_dir / name
    p.write_bytes(b"x")
    if age_days:
        old = time.time() - (age_days * 86400)
        os.utime(p, (old, old))
    return p


class TestToolFreshness:
    def test_freshness_constant_is_ten_days(self):
        assert TOOL_FRESHNESS_WARN_DAYS == 10

    def test_fresh_tool_not_stale(self, tool_manager):
        _write_tool(tool_manager, "vnetmap.py", age_days=1)
        info = tool_manager.get_tool_info("vnetmap.py")
        assert info["cached"] is True
        assert info["stale"] is False
        assert info["age_days"] == 1

    def test_old_tool_is_stale(self, tool_manager):
        _write_tool(tool_manager, "vnetmap.py", age_days=15)
        info = tool_manager.get_tool_info("vnetmap.py")
        assert info["stale"] is True
        assert info["age_days"] >= TOOL_FRESHNESS_WARN_DAYS

    def test_missing_tool_has_no_age(self, tool_manager):
        info = tool_manager.get_tool_info("vnetmap.py")
        assert info["cached"] is False
        assert info.get("stale") is False
        assert "age_days" not in info


class TestToolStatusSummary:
    def test_all_missing_needs_attention(self, tool_manager):
        status = tool_manager.get_tools_status()
        assert status["total"] == 5
        assert status["cached"] == 0
        assert status["missing"] == 5
        assert status["stale"] == 0
        assert status["needs_attention"] is True
        assert status["warn_days"] == TOOL_FRESHNESS_WARN_DAYS
        assert len(status["tools"]) == 5

    def test_all_fresh_no_attention(self, tool_manager):
        for name in ToolManager.TOOLS:
            _write_tool(tool_manager, name, age_days=2)
        status = tool_manager.get_tools_status()
        assert status["cached"] == 5
        assert status["missing"] == 0
        assert status["stale"] == 0
        assert status["needs_attention"] is False

    def test_one_stale_triggers_attention(self, tool_manager):
        names = list(ToolManager.TOOLS)
        _write_tool(tool_manager, names[0], age_days=20)
        for name in names[1:]:
            _write_tool(tool_manager, name, age_days=1)
        status = tool_manager.get_tools_status()
        assert status["missing"] == 0
        assert status["stale"] == 1
        assert status["needs_attention"] is True

    def test_one_missing_triggers_attention(self, tool_manager):
        names = list(ToolManager.TOOLS)
        for name in names[1:]:
            _write_tool(tool_manager, name, age_days=1)
        status = tool_manager.get_tools_status()
        assert status["missing"] == 1
        assert status["stale"] == 0
        assert status["needs_attention"] is True


class TestToolManagerDeploy:
    def test_deploy_to_cnode_internet_success(self, tool_manager, mock_ssh):
        mock_ssh.side_effect = [(0, "ok", ""), (0, "", ""), (0, "ok", ""), (0, "", "")]

        ok, msg = tool_manager.deploy_tool_to_cnode("vnetmap.py", "host", "user", "pass")
        assert ok is True
        assert "CNode" in msg or "directly" in msg

    @patch("paramiko.SSHClient")
    def test_deploy_to_cnode_internet_fail_local_fallback(self, mock_ssh_client, tool_manager, mock_ssh):
        (tool_manager._local_tools_dir / "vnetmap.py").write_bytes(b"local")

        mock_ssh.side_effect = [(0, "ok", ""), (1, "", "error"), (0, "", "")]

        mock_ssh_inst = MagicMock()
        mock_ssh_client.return_value = mock_ssh_inst
        mock_ssh_inst.get_transport.return_value = MagicMock()

        scp_mod = types.ModuleType("scp")
        mock_scp_class = MagicMock()
        mock_scp_instance = MagicMock()
        mock_scp_class.return_value = mock_scp_instance
        mock_scp_instance.__enter__.return_value = mock_scp_instance
        mock_scp_instance.__exit__.return_value = None
        scp_mod.SCPClient = mock_scp_class

        with patch.dict(sys.modules, {"scp": scp_mod}):
            ok, msg = tool_manager.deploy_tool_to_cnode("vnetmap.py", "host", "user", "pass")

        assert ok is True
        assert "cache" in msg.lower() or "Copied" in msg

    def test_deploy_to_cnode_both_fail(self, tool_manager, mock_ssh):
        mock_ssh.side_effect = [(0, "ok", ""), (1, "", "error")]

        ok, msg = tool_manager.deploy_tool_to_cnode("vnetmap.py", "host", "user", "pass")
        assert ok is False
        assert "cache" in msg.lower() or "local" in msg.lower()

    def test_deploy_ensures_remote_dir(self, tool_manager, mock_ssh):
        mock_ssh.side_effect = [(0, "ok", ""), (1, "", "error")]

        tool_manager.deploy_tool_to_cnode("vnetmap.py", "host", "user", "pass", skip_mkdir=False)
        first_cmd = mock_ssh.call_args_list[0][0][3]
        assert "mkdir -p" in first_cmd

        mock_ssh.reset_mock()
        mock_ssh.side_effect = [(1, "", "error")]

        tool_manager.deploy_tool_to_cnode("vnetmap.py", "host", "user", "pass", skip_mkdir=True)
        first_cmd2 = mock_ssh.call_args_list[0][0][3]
        assert "mkdir" not in first_cmd2
        assert "wget" in first_cmd2
        assert "--no-hsts" not in first_cmd2

    def test_deploy_into_caller_folder_writes_no_hsts_file(self, tool_manager, mock_ssh):
        mock_ssh.side_effect = [(1, "", "error")]
        run_dir = "/tmp/asbuilt_lldp.Ab3dE6gH"
        tool_manager.deploy_tool_to_cnode(
            "vnetmap_lldp.py", "host", "user", "pass", skip_mkdir=True, remote_dir=run_dir
        )
        cmd = mock_ssh.call_args_list[0][0][3]
        assert cmd.startswith("wget -q $(wget --help 2>&1 | grep -o -m1 -- --no-hsts) ")
        assert cmd.endswith(f"-O {run_dir}/vnetmap_lldp.py 2>&1")

    @pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
    @pytest.mark.parametrize(
        "help_text,expected", [("  --no-hsts   disable HSTS\n", "--no-hsts"), ("  -q quiet\n", "")]
    )
    def test_no_hsts_is_passed_only_when_wget_has_it(self, tool_manager, mock_ssh, tmp_path, help_text, expected):
        mock_ssh.side_effect = [(1, "", "error")]
        run_dir = "/tmp/asbuilt_lldp.Ab3dE6gH"
        tool_manager.deploy_tool_to_cnode(
            "vnetmap_lldp.py", "host", "user", "pass", skip_mkdir=True, remote_dir=run_dir
        )
        cmd = mock_ssh.call_args_list[0][0][3]
        fake = tmp_path / "wget"
        fake.write_text(f'#!/bin/sh\n[ "$1" = --help ] && printf \'{help_text}\' && exit 0\necho "ARGS:$*"\n')
        fake.chmod(0o755)
        out = subprocess.run(
            ["bash", "-c", cmd], capture_output=True, text=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}
        ).stdout
        url = ToolManager.TOOLS["vnetmap_lldp.py"]["url"]
        assert out.split() == ["ARGS:-q", *([expected] if expected else []), url, "-O", f"{run_dir}/vnetmap_lldp.py"]

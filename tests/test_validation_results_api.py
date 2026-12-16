"""
Route tests for the Validation Results page and its results API (TP-4).

Every Tech Port profile stores the same management IP (``192.168.2.2``), so
the page must filter by the per-cluster folder identity (``cluster_key``)
rather than by IP, or one cluster's artifacts are listed under another.
"""

import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from app import create_flask_app  # noqa: E402
from utils.cluster_paths import cluster_paths, write_cluster_marker  # noqa: E402

TECH_PORT_IP = "192.168.2.2"
VMS_HTTPS_IP = "192.0.2.10"
KEY_A = "ACME-A__PSNT0001"
KEY_B = "ACME-B__PSNT0002"
KEY_C = "ACME-C__PSNT0003"


def _make_cluster_folder(data_dir: Path, key: str, name: str, marker_ip: str, ts: str) -> None:
    cp = cluster_paths(data_dir, key)
    cp.ensure_all()
    write_cluster_marker(cp.root, {"name": name, "cluster_ip": marker_ip})
    (cp.reports / f"vast_data_{name}_{ts}.json").write_text(
        json.dumps({"cluster_ip": marker_ip, "cluster_summary": {"name": name}})
    )
    (cp.health / f"health_check_{name}_{ts}.json").write_text(json.dumps({"cluster_ip": marker_ip, "results": []}))
    (cp.scripts / f"vperfsanity_results_{marker_ip}_{ts}.txt").write_text(f"perf {name}")
    with zipfile.ZipFile(cp.bundles / f"validation_bundle_{name}_{ts}.zip", "w") as zf:
        zf.writestr("manifest.json", json.dumps({"metadata": {"cluster_ip": marker_ip}, "files": []}))


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as app_module
    import utils

    monkeypatch.setattr(utils, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(app_module, "get_data_dir", lambda: tmp_path)

    _make_cluster_folder(tmp_path, KEY_A, "ACME-A", TECH_PORT_IP, "20260301_120000")
    _make_cluster_folder(tmp_path, KEY_B, "ACME-B", TECH_PORT_IP, "20260302_120000")
    _make_cluster_folder(tmp_path, KEY_C, "ACME-C", VMS_HTTPS_IP, "20260303_120000")
    health = tmp_path / "output" / "health"
    health.mkdir(parents=True, exist_ok=True)
    (health / "health_check_old_20250101_120000.json").write_text(json.dumps({"cluster_ip": TECH_PORT_IP}))

    profiles_path = tmp_path / "cluster_profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "acme-a": {"cluster_ip": TECH_PORT_IP, "tech_port": True},
                "acme-b": {"cluster_ip": TECH_PORT_IP, "tech_port": True},
                "acme-c": {"cluster_ip": VMS_HTTPS_IP},
            }
        )
    )

    app = create_flask_app(config={"DEVELOPER_MODE": True})
    app.config["TESTING"] = True
    app.config["PROFILES_PATH"] = str(profiles_path)
    return app.test_client()


def _entries(resp):
    assert resp.status_code == 200
    return [e for v in resp.get_json()["operations"].values() for e in v]


class TestResultsApiClusterKey:
    def test_tech_port_clusters_never_mix(self, client):
        """REGRESSION (TP-4): ``?cluster_key=`` lists only that cluster's files."""
        for mine, other in ((KEY_A, KEY_B), (KEY_B, KEY_A)):
            entries = _entries(client.get(f"/validation-results/api/results?cluster_key={mine}"))
            ops = {e["operation"] for e in entries}
            assert {"asbuilt_reports", "health_checks", "vperfsanity", "bundles"} <= ops
            assert {e["cluster_key"] for e in entries} == {mine}
            assert not any(other in e["path"] for e in entries)

    def test_unassigned_lists_legacy_tech_port_files(self, client):
        entries = _entries(client.get("/validation-results/api/results?cluster_key=__unassigned__"))
        assert [e["filename"] for e in entries] == ["health_check_old_20250101_120000.json"]

    def test_cluster_ip_still_accepted_for_vms_https(self, client):
        entries = _entries(client.get(f"/validation-results/api/results?cluster_ip={VMS_HTTPS_IP}"))
        assert entries
        assert {e["cluster_key"] for e in entries} == {KEY_C}

    def test_tech_port_ip_bookmark_does_not_mix(self, client):
        entries = _entries(client.get(f"/validation-results/api/results?cluster_ip={TECH_PORT_IP}"))
        assert [e["filename"] for e in entries] == ["health_check_old_20250101_120000.json"]

    def test_no_filter_lists_everything(self, client):
        entries = _entries(client.get("/validation-results/api/results"))
        assert {e["cluster_key"] for e in entries} == {KEY_A, KEY_B, KEY_C, ""}


class TestResultsPageDropdown:
    def test_dropdown_lists_tech_port_clusters_by_key(self, client):
        resp = client.get("/validation-results")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert f'data-param="cluster_key" value="{KEY_A}"' in html
        assert f'data-param="cluster_key" value="{KEY_B}"' in html
        assert f"ACME-A — {TECH_PORT_IP}" in html
        assert f'data-param="cluster_ip" value="{VMS_HTTPS_IP}"' in html
        assert 'data-param="cluster_key" value="__unassigned__"' in html
        assert "Unassigned (legacy)" in html
        assert f'value="{TECH_PORT_IP}"' not in html

    def test_dropdown_escapes_cluster_names(self, client, tmp_path):
        _make_cluster_folder(tmp_path, "ACME-X", "ACME-X", TECH_PORT_IP, "20260304_120000")
        write_cluster_marker(cluster_paths(tmp_path, "ACME-X").root, {"name": "<b>ACME-X</b>"})
        html = client.get("/validation-results").get_data(as_text=True)
        assert "<b>ACME-X</b>" not in html
        assert "&lt;b&gt;ACME-X&lt;/b&gt;" in html

    def test_unassigned_check_does_not_scan_everything(self, client, monkeypatch):
        """Page load only needs to know whether one legacy Tech Port file exists."""
        from result_scanner import ResultScanner

        def _no_full_scan(self, *args, **kwargs):
            raise AssertionError("get_filter_choices must not run scan_all")

        monkeypatch.setattr(ResultScanner, "scan_all", _no_full_scan)
        html = client.get("/validation-results").get_data(as_text=True)
        assert 'data-param="cluster_key" value="__unassigned__"' in html


SHARED_NAME = "vperfsanity_results_192.168.2.2_20260305_120000.txt"


@pytest.fixture
def same_named(tmp_path):
    """The same file name in two Tech Port clusters and in the legacy flat tree."""
    for key, body in ((KEY_A, "A"), (KEY_B, "B")):
        (cluster_paths(tmp_path, key).scripts / SHARED_NAME).write_text(body)
    legacy = tmp_path / "output" / "scripts"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / SHARED_NAME).write_text("legacy")
    return tmp_path


class TestResultFileActionsClusterKey:
    def test_view_uses_requested_cluster(self, client, same_named):
        for key, body in ((KEY_A, b"A"), (KEY_B, b"B")):
            resp = client.get(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}?cluster_key={key}")
            assert resp.status_code == 200
            assert resp.data == body

    def test_empty_cluster_key_means_legacy_flat_tree(self, client, same_named):
        resp = client.get(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}?cluster_key=&download")
        assert resp.status_code == 200
        assert resp.data == b"legacy"

    def test_unknown_cluster_key_is_not_found(self, client, same_named):
        resp = client.get(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}?cluster_key=../{KEY_A}")
        assert resp.status_code == 404

    def test_delete_removes_only_requested_cluster_file(self, client, same_named):
        resp = client.delete(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}?cluster_key={KEY_B}")
        assert resp.status_code == 200
        assert not (cluster_paths(same_named, KEY_B).scripts / SHARED_NAME).exists()
        assert (cluster_paths(same_named, KEY_A).scripts / SHARED_NAME).read_text() == "A"
        assert (same_named / "output" / "scripts" / SHARED_NAME).read_text() == "legacy"

    def test_same_name_without_cluster_key_is_refused(self, client, same_named):
        assert client.get(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}").status_code == 409
        assert client.delete(f"/validation-results/api/file/vperfsanity/{SHARED_NAME}").status_code == 409
        assert (cluster_paths(same_named, KEY_A).scripts / SHARED_NAME).exists()
        assert (cluster_paths(same_named, KEY_B).scripts / SHARED_NAME).exists()

    def test_sibling_folder_with_same_prefix_is_not_served(self, client, tmp_path):
        sibling = tmp_path / "output" / "scripts_old"
        sibling.mkdir(parents=True)
        (sibling / "vperfsanity_results_x.txt").write_text("outside")
        resp = client.get("/validation-results/api/file/vperfsanity/..%2Fscripts_old%2Fvperfsanity_results_x.txt")
        assert resp.status_code == 404

    def test_page_sends_cluster_key_with_file_actions(self, client):
        html = client.get("/validation-results").get_data(as_text=True)
        assert "cluster_key=' + encodeURIComponent(e.cluster_key" in html


class TestPerClusterBundleDownloads:
    def test_create_writes_into_cluster_folder_and_downloads(self, client, tmp_path):
        resp = client.post(
            "/advanced-ops/bundle/create",
            json={"cluster_name": VMS_HTTPS_IP, "cluster_ip": VMS_HTTPS_IP, "cluster_version": "5.3"},
        )
        data = resp.get_json()
        assert resp.status_code == 200, data
        assert data["cluster_key"] == KEY_C
        assert (cluster_paths(tmp_path, KEY_C).bundles / data["name"]).exists()

        dl = client.get(f"/advanced-ops/bundle/download/{data['name']}?cluster_key={KEY_C}")
        assert dl.status_code == 200

    def test_download_finds_unique_cluster_bundle_without_key(self, client):
        resp = client.get("/advanced-ops/bundle/download/validation_bundle_ACME-A_20260301_120000.zip")
        assert resp.status_code == 200

    def test_download_with_key_only_looks_in_that_cluster(self, client):
        name = "validation_bundle_ACME-A_20260301_120000.zip"
        assert client.get(f"/advanced-ops/bundle/download/{name}?cluster_key={KEY_B}").status_code == 404
        assert client.get(f"/advanced-ops/bundle/download/{name}?cluster_key=../{KEY_A}").status_code == 404

    def test_download_empty_cluster_key_means_flat_folder(self, client, tmp_path):
        flat = tmp_path / "output" / "bundles"
        flat.mkdir(parents=True, exist_ok=True)
        old = "validation_bundle_old_20250101_120000.zip"
        (flat / old).write_bytes(b"PK")
        assert client.get(f"/advanced-ops/bundle/download/{old}?cluster_key=").status_code == 200
        name = "validation_bundle_ACME-A_20260301_120000.zip"
        assert client.get(f"/advanced-ops/bundle/download/{name}?cluster_key=").status_code == 404

    def test_download_rejects_sibling_folder_with_same_prefix(self, client, tmp_path):
        sibling = tmp_path / "output" / "bundles_old"
        sibling.mkdir(parents=True)
        (sibling / "x.zip").write_bytes(b"PK")
        assert client.get("/advanced-ops/bundle/download/..%2Fbundles_old%2Fx.zip").status_code in (400, 404)

    def test_download_same_name_in_two_clusters_needs_key(self, client, tmp_path):
        name = "validation_bundle_shared_20260306_120000.zip"
        for key in (KEY_A, KEY_B):
            with zipfile.ZipFile(cluster_paths(tmp_path, key).bundles / name, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"metadata": {"cluster_ip": TECH_PORT_IP}}))
        assert client.get(f"/advanced-ops/bundle/download/{name}").status_code == 409
        assert client.get(f"/advanced-ops/bundle/download/{name}?cluster_key={KEY_B}").status_code == 200

    def test_last_bundle_rehydrates_from_cluster_folders(self, client, tmp_path):
        name = "validation_bundle_ACME-C_20260307_120000.zip"
        manifest = {"run_started_at": "2026-03-07T12:00:00", "metadata": {"cluster_ip": VMS_HTTPS_IP}}
        with zipfile.ZipFile(cluster_paths(tmp_path, KEY_C).bundles / name, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))

        data = client.get(f"/advanced-ops/bundle/last?cluster_ip={VMS_HTTPS_IP}").get_json()
        assert data["status"] == "ok"
        assert data["name"] == name
        assert data["cluster_key"] == KEY_C

# SAFE-1: core cluster files are never changed

**Scope clarified by the owner (2026-12-17):** vperfsanity and vast_support_tools.py are external tools used
before hand-off. Their own settings, files and objects may be added, replaced and removed, including resources
from earlier runs of the same tool, provided nothing core to the cluster is affected. Log Bundle may remove
`/tmp` resources in line with log gathering. Under that scope the three workflows below are acceptable and
were re-enabled; the guard in `src/workflows/cluster_safety.py` stays with no entries. The audit below is
kept as the record of what each workflow touches.

**Owner rule (2026-12-16, zero exceptions):** no existing file on the cluster is ever edited or
overwritten. The only files a workflow may touch are the ones it adds for post-deployment testing, and it
removes them afterwards. Standard: `.cursor/rules/cluster-safety-18.mdc`.

## Audit (2026-12-16, code on `develop` at `9bbd671` = shipped v1.6.2 behavior)

Read-only audit of every command, upload and API call the app sends to nodes, the VMS container, switches
and the VMS API, plus the third-party tools it runs, for the exact invocations used. Nothing was run
against a cluster.

### Tool-owned changes (blocked 2026-12-16, accepted and re-enabled 2026-12-17)

| Workflow | What it changes | Where |
| --- | --- | --- |
| vperfsanity | Before creating anything, deletes every view whose alias/bucket is `vperfsanity` or whose path ends in `/vperfsanity`, in **any tenant**; `vperfsanity_prepare.sh -c` then deletes the `/vperfsanity` view, the `vperfsanity` view policy and the `vperfsanity` user (UID 654321), runs `umount -f` + `rmdir` on `/mnt/vperfsanity` on every pool CNode, and stops any elbencho service on ports 1611/1612. `rsync --del` spreads the package to every pool CNode (would wipe an existing dir of that name); only the SSH CNode is cleaned, so the other CNodes keep the package, including `artifacts/s3cred.txt`. elbencho's fixed `/var/tmp` logs are likely truncated (inferred from strings, not run-verified). `-U` uploads results and a config dump to VAST S3. | `vperfsanity_workflow.py` `_api_cleanup_cross_tenant_views` (~L230–292), pre-cleanup (~L326–358), cleanup step 7 |
| Support tool | `sudo cp` over `/vast/data/vast_support_tools.py` (or `/vast/data/C-*/`), then `chown` and `chmod 755` it — the tool's documented home, so an existing copy is replaced and re-owned; never removed. The tool's `inspect` appends to and rotates the fixed `/vast/data/support-checks/support-checks.log` (10 MB × 5, oldest deleted); no option redirects it. Leaves `/userdata/<host>-support_tool_logs_<ts>.tgz` (FR-11 / PR #52 removes it after download). | `support_tool_workflow.py` ~L402–417, ~L463, ~L497, ~L644–715 |
| Log bundle | `sudo rm -rf /tmp/vast_log_bundle && sudo mkdir -p` on a fixed, guessable path before staging. Leaves `/tmp/vast_log_bundle_<ts>.tar.gz` (FR-11 / PR #52 removes it). | `log_bundle_workflow.py` ~L243–265 |
| vnetmap_lldp (NET-7, unmerged) | `show-mapping` always overwrites `/userdata/switch_mapping.json` and creates `~/logs/vnetmap_<ts>.log`. | Fixed on `feature/NET-7-vnetmap-lldp` (`30f5c7d`): per-run `mktemp -d` folder, writes redirected, audited versions only, read-only fingerprint guard, cleanup step. |

### Not blocked (owner decisions 2026-12-16)

vnetmap.py (including its `/tmp/vast_scripts` deploy), the API-token fallback and system-log entries are
accepted as they are. The shared tool deploy is still reworked for the blocked tools; `SessionManager` stays on
the follow-up list.

| Area | Issue | Where |
| --- | --- | --- |
| Tool deploy (`ToolManager`, `ScriptRunner`) | Every tool goes to the fixed shared `/tmp/vast_scripts/<name>` with `wget -O` / `scp.put` (overwrites a same-named file, truncates it if the download fails) and `chmod +x`; nothing ever removes it. Used by vnetmap, support tool, vperfsanity. | `tool_manager.py` ~L201–300, `script_runner.py` ~L150–365; `cleanup_remote()` ~L1029 is never called |
| vnetmap.py (every Reporter run with Run Vnetmap) | Adds `/vast/log/vnetmap-<host>-<ts>.txt` (unique name) and, for InfiniBand with spines, `root_guid.conf` in the working dir; neither is removed. Switch side is read-only (Onyx JSON API `show`, Cumulus `nv show`, Arista eAPI `show`). Multi-password temp files are `mktemp` + `trap`-removed. | `vnetmap_workflow.py` ~L255–290, ~L761–781, ~L1125–1142, ~L1362 |
| VMS API token | When basic auth fails, `POST /apitokens/` creates a 30-day token named `VAST-As-Built-Report-<ts>` that is never revoked. | `api_handler.py` ~L460–470, ~L608–630 |
| `SessionManager` | On timeout the tmux session is killed but `/tmp/<session>_cmd.sh` and its log stay. No caller in `src/` today. | `session_manager.py` ~L232–243 vs ~L316–327 |
| System logs | Every SSH login and `sudo` adds auth/journal entries on the nodes. Unavoidable for any remote access. | — |

### Confirmed read-only

Health checks (switch `show`/`nv show`/`ntpq -p`, node reads), network config workflow (`cat`, `ip`, bonding),
switch config workflow (`show`, `nv show`, `net show`, `cat`), external port mapper (`ip link show`, MAC/LLDP
tables), vnetmap discovery reads, One-Shot validation probes, VMS data collection (`_make_api_request`
rejects non-GET). No workflow enters switch config mode or saves switch config. Login uses
`POST /sessions/` or `/jwt/` (no persistent object).

## Acceptance

- A blocked workflow is hidden, refused by the server and sends nothing to the cluster, including One-Shot
  pre-validation probes (`tests/test_cluster_safety.py`, which blocks workflows for the test only).
- No workflow is blocked; vperfsanity, Support Tools and Log Bundle behave as in v1.6.2.

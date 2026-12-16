# Handoff: SAFE-1 cluster no-write (2026-12-16)

Start here. Code and git outrank this file. Findings: [`spec.md`](spec.md). Standard:
`.cursor/rules/cluster-safety-18.mdc`.

## State

- Worktree `~/asbuilt-safe1`, branch `fix/SAFE-1-cluster-no-write` off `develop` (`9bbd671`).
- Done in this branch: the rule; `src/workflows/cluster_safety.py` blocks vperfsanity, support tool and log
  bundle (`enabled = False`, every step refused before any remote call); step-logic tests kept via the
  `cluster_writes_unblocked` fixture; `tests/test_cluster_safety.py`.
- NET-7's own violation is fixed on `feature/NET-7-vnetmap-lldp` (`30f5c7d`).
- Never switch branches in `~/vast-asbuilt-reporter`; it is the owner's demo/main checkout on `develop`.

## Next (each item: own branch or this one, guardrail test that records every remote command, owner approval to re-enable)

0. ~~Review follow-ups for this PR~~ (done 2026-12-16, gate green): `/advanced-ops/start` and both One-Shot
   routes return 403 for a blocked id before any runner or probe; `OneShotRunner.__init__` drops blocked ids
   and records them `skipped` with the reason; `AdvancedOpsManager.start_workflow` refuses them and its
   `run_step` skips them before the identity lookup; `blocked_result` carries `skipped: True` (no cleanup,
   not `failed`) and the duplicate emit is gone; `enabled` is derived from `BLOCKED_WORKFLOWS`; fallback
   definitions disabled; `tests/test_cluster_safety.py` records every socket connect, subprocess, SSH,
   remote command and API login; docs, tooltips, template defaults and Advanced Configuration toggles updated.
   One-Shot tests that select a blocked id to exercise its logic use `cluster_writes_unblocked`.
1. **Owner decisions (2026-12-16, recorded in `docs/DECISIONS.md`):**
   - vnetmap.py stays as is: its output file is not a cluster file, so the process does not change.
   - The API token fallback stays as is.
   - No v1.6.2 hotfix; SAFE-1 ships in v1.6.3.
2. **Per-run remote folder for the blocked tools' reworks** (`ToolManager` / `ScriptRunner`): `mktemp -d
   /tmp/asbuilt_<wf>.XXXXXXXX`, validate the returned path, deploy with `remote_dir=` (NET-7 added the
   parameter to `deploy_tool_to_cnode`), remove in a declared cleanup step. vnetmap.py's deploy is out of
   scope (owner decision above).
3. ~~vnetmap.py rework~~: dropped by owner decision.
4. **Log bundle:** staging and archive inside a `mktemp -d` folder; remove the folder after a verified
   download (rebase on FR-11 / PR #52 first).
5. **Support tool:** copy to a unique per-run name beside `vms.sh` with no-clobber (`cp -n` + check), never
   touch `/vast/data/vast_support_tools.py`; the tool's fixed `support-checks.log` cannot be redirected by
   option, so either run a patched copy whose `LOG_DIR`/`WORKDIR` point into the per-run folder (pin audited
   versions, as NET-7 does) or keep it blocked.
6. **vperfsanity:** unique per-run names through its env vars (`USER_NAME`, `USER_ID`, `POLICY_NAME`,
   `BUCKET_NAME`, `VIEW_PATH`, `NFS_MOUNT_DIR`, `SOURCE_DIR`); delete only objects this run created (drop the
   cross-tenant delete and the pre-run `-c`); clean every pool CNode (not just the SSH one), including
   `s3cred.txt`; elbencho on its own ports or not started if one is already running; never pass `-U`
   without owner consent.
7. Also: `SessionManager` timeout path should remove its files; consider a HUB-4 residue check.

## Gotchas

- The quality gate is fail-fast (format → lint → types → tests); run it once before the PR.
- Tests patch `BLOCKED_WORKFLOWS` (shared dict) through the `cluster_writes_unblocked` fixture; never
  empty it in production code.
- PR #52 (FR-11) touches `log_bundle_workflow.py` and `support_tool_workflow.py`; expect small conflicts
  at the top of `run_step`.

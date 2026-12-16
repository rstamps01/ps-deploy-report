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

0. **Review follow-ups for this PR** (independent review 2026-12-16, no blockers):
   - Reject blocked ids on the server before any probe: drop them in `OneShotRunner.__init__` (pre-validation
     builds node/internet probes and the vperfsanity VIP-pool `authenticate()` from raw ids,
     `oneshot_runner.py` ~L33, ~L482, ~L571, ~L1140; also `app.py` ~L1164, ~L1221) and return 403 from
     `advanced_ops.start_workflow` (~L284; `_resolve_cluster_scripts_dir` authenticates at ~L368 before the
     guard). The token fallback in `authenticate()` can otherwise leave a 30-day API token.
   - Record a blocked op as `blocked`/`skipped` with the reason, not `failed` (`oneshot_runner.py` ~L1657–1679,
     `advanced_ops.py` ~L474); drop the duplicate emit inside `run_step`.
   - Derive `enabled = "<id>" not in BLOCKED_WORKFLOWS`; set the `advanced_ops.py` fallback definitions
     (~L140–173) to `enabled: False`.
   - Strengthen `tests/test_cluster_safety.py`: patch `socket.socket.connect` to raise, assert
     `wf._script_runner is None`, add One-Shot (`run_prevalidation`, `run_all`) and Advanced Ops coverage;
     assert on the `/advanced-ops/workflows` JSON instead of grepping templates.
   - Docs still list them as available: `README.md` ~L339–341, `docs/ADVANCED-OPERATIONS.md` (~L11, ~L45,
     ~L93+), `docs/POST-INSTALL-VALIDATION.md`, tooltip `reporter.html` ~L273, VIP Pool label
     `advanced_ops.html` ~L70, defaults `config.yaml.template` ~L260–264 and `advanced_config.html` ~L366–394.
1. **Owner decisions (ask first):** keep vnetmap.py running until its rework lands, or block it too; remove
   the API token fallback or create-and-revoke within the run; whether a hotfix release is wanted for the
   field (v1.6.2 has all of the blocked behavior).
2. **Per-run remote folder for every tool** (`ToolManager` / `ScriptRunner`): `mktemp -d
   /tmp/asbuilt_<wf>.XXXXXXXX`, validate the returned path, deploy with `remote_dir=` (NET-7 added the
   parameter to `deploy_tool_to_cnode`), remove in a declared cleanup step. Retire the shared
   `/tmp/vast_scripts`.
3. **vnetmap.py:** run from the per-run folder (also holds `root_guid.conf`); delete only the exact
   `/vast/log/vnetmap-<host>-<ts>.txt` this run created after reading it back (record the `ls` of
   `/vast/log/vnetmap-*` before the run; never delete a file that was there before).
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

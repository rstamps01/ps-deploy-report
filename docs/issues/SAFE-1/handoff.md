# Handoff: SAFE-1 cluster safety (2026-12-17)

Start here. Code and git outrank this file. Findings: [`spec.md`](spec.md). Standard:
`.cursor/rules/cluster-safety-18.mdc`.

## State

- Worktree `~/asbuilt-safe1`, branch `fix/SAFE-1-cluster-no-write` off `develop` (`9bbd671`),
  [PR #57](https://github.com/rstamps01/ps-deploy-report/pull/57).
- Owner clarified the scope on 2026-12-17 (`docs/DECISIONS.md`): core cluster files and objects are never
  changed; external validation tools may add, replace and remove their own resources (including earlier runs'
  leftovers); Log Bundle may clear its `/tmp` staging. vperfsanity, Support Tools and Log Bundle are re-enabled
  with their v1.6.2 behavior.
- Kept: the guard in `src/workflows/cluster_safety.py` (`BLOCKED_WORKFLOWS`, now empty). A listed id is hidden
  (`WorkflowRegistry.list_all`, `AdvancedOpsManager.get_workflows`), refused with 403 at `/advanced-ops/start`
  and both One-Shot routes, dropped and recorded `skipped` by `OneShotRunner.__init__`, refused by
  `AdvancedOpsManager.start_workflow`/`run_step`, and refused in each tool workflow's `run_step`.
  `tests/test_cluster_safety.py` blocks the three tool workflows per test to exercise it.
- Standing owner instruction: get approval before any code change that removes, disables or blocks
  functionality (`cluster-safety-18`, `AGENTS.md`).
- NET-7's own write is fixed on `feature/NET-7-vnetmap-lldp` (`30f5c7d`).
- Never switch branches in `~/vast-asbuilt-reporter`; it is the owner's demo/main checkout on `develop`.
  The worktree has no venv; run Python from `~/vast-asbuilt-reporter/venv` (no pytest-xdist, so no
  `--parallel`).

## Next

1. Owner review and merge of PR #57 (touches an always-applied rule and `AGENTS.md`).
2. Optional, not required by the rule (ask before starting): vperfsanity cleans only the SSH CNode, so the
   package and `artifacts/s3cred.txt` stay on other pool CNodes; `SessionManager` timeout leaves its
   `/tmp/<session>_cmd.sh` and log.

## Gotchas

- PR #52 (FR-11) touches `log_bundle_workflow.py` and `support_tool_workflow.py`; expect small conflicts at
  the top of `run_step` (the SAFE-1 guard line).

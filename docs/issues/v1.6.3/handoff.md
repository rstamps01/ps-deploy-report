# Handoff: v1.6.3 implementation (updated 2026-12-17)

Start here. Code and git outrank this file. Plan: [`plan.md`](plan.md); scope and gates: [`spec.md`](spec.md);
tasks: [`tasks.md`](tasks.md). Owner decisions: `docs/DECISIONS.md` 2026-11-11.

## State

- Plan PR #51 merged to `develop` (`9bbd671`).
- Wave A merged to `develop` 2026-12-17: FR-11 #52 (`381e98a`), FR-10 #53 (`9a4ae12`), TP-4 #54 (`3eb19a5`),
  HCF-3 #55 (`b44327a`). TP-4 stays in review until its manual UI check (T8); its two pre-existing follow-ups
  (`bundle/last` keyed by IP only; rebuild-path bundles for Tech Port not cluster-scoped) are in the #54 comment.
- NET-7 (`feature/NET-7-vnetmap-lldp`, pushed, no PR yet): N1–N10 committed, `develop` merged in (`65a9b3c`),
  no-write hardening review follow-ups in `1bb397e` and `d96309e`; gate green (76%). PR (N11) next:
  [`../NET-7/handoff.md`](../NET-7/handoff.md).
- SAFE-1 merged 2026-12-17 ([#57](https://github.com/rstamps01/ps-deploy-report/pull/57), `af3419e`): rule
  `cluster-safety-18` (core cluster files never changed; tool-owned resources and log-gathering `/tmp` staging
  allowed), empty `BLOCKED_WORKFLOWS` guard. Owner instruction: get approval before any change that removes,
  disables or blocks functionality. Optional cleanups SAFE-2/SAFE-3 are tracked, not v1.6.3. #52–#55 still
  merge cleanly on `develop`.
- TP-3: owner chose "decide later"; ask again before the release cut, else move to v1.7.0 with the reason.

## Worktrees (one per branch; never switch branches in `~/vast-asbuilt-reporter`)

`~/asbuilt-net7`, `~/asbuilt-tracker` (`chore/v1.6.3-tracker`); the merged items' worktrees (`~/asbuilt-fr10`,
`~/asbuilt-fr11`, `~/asbuilt-tp4`, `~/asbuilt-hcf3`) can be removed with owner approval. Each has a `venv` symlink (excluded via `.git/info/exclude`). Remove a worktree only
after its PR merges, with owner approval.

## Next agent actions

1. NET-7 in `~/asbuilt-net7`: open the PR to `develop` (N11; the `open-pr` skill is user-invoked) per
   [`../NET-7/handoff.md`](../NET-7/handoff.md). N7–N10 and all review follow-ups are done.
2. OBS-1 and FR-7 are unblocked (HCF-3 and FR-10 merged): one worktree each off `develop`, failing-first test,
   parent review + gate + PR.
3. TP-4 follow-ups: owner to decide whether `bundle/last` keyed by IP becomes a v1.6.3 item.
4. NET-7 owner answers (`docs/DECISIONS.md` 2026-12-16): Auto fallback confirmed as built. The
   `switch_mapping.json` restore question is moot: SAFE-1 redirected the tool's writes into a per-run folder
   (`30f5c7d`). `clush -a` coverage must be re-run on the lab cluster.
5. Lab pass (owner): FR-16 T8, TP-4 T8, FR-7, NET-7 on a cluster with LLDP already active, TP-3 if
   reproducible (ask before the cut, else v1.7.0).
6. Optional, not v1.6.3: SAFE-2, SAFE-3 (ask before starting).

## Gotchas

- The `bugbot` and `security-review` subagents diff against a stale base (about 85–90 files, apparently
  `main`) and skip most item files; their findings must be verified, and the parent reviews security-sensitive
  code directly. Worth a pipeline fix item.
- `ui-tests` CI can fail at "Install Playwright browsers" when the runner cannot resolve the Ubuntu mirrors;
  re-run the failed job (PR #51 needed four attempts).
- Adding Python 3.10+ syntax to a test file can make black reformat older `with` blocks in it; accept it as
  a separate `style(tests)` commit.
- `~/Downloads/vnetmap-lldp-output.txt` is a real customer capture: format reference only, never copied.
- `vnetmap_lldp.py show-mapping` would rewrite `/userdata/switch_mapping.json`; the workflow redirects that
  write into its per-run folder and only fingerprints the file (guardrail tests enforce it). We never pass `-f`
  and never touch lldpd/lldpad.
- HCF-3 and NET-7 are behavior changes; the v1.6.3 release notes must name them (HCF-3 with the
  `fail_on: none` opt-out). FR-11 deletes with `sudo rm -f`, and a Support Tools size mismatch now fails the step.

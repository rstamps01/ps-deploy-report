# Handoff: NET-7 vnetmap_lldp — N11 (PR) and N12 (lab) (2026-12-16)

Start here. Code and git outrank this file. Plan: [`plan.md`](plan.md) (Design 2, 7–9); spec: [`spec.md`](spec.md);
tasks: [`tasks.md`](tasks.md); changelog fragment: [`changelog.md`](changelog.md). Release context:
`docs/issues/v1.6.3/handoff.md` on `chore/v1.6.3-tracker` (PR #56). Owner decisions: `docs/DECISIONS.md`
2026-11-11 and 2026-12-16 (on the tracker branch).

## State

- Worktree `~/asbuilt-net7`, branch `feature/NET-7-vnetmap-lldp`, based on `develop` after PR #51. No PR yet.
- N1–N10 committed: `b528a1f` parser, `9c4cfbe` workflow + selector + guardrail, `f026f2f` mapper/diagram,
  `18cb907` N7 extractor LLDP branch, `79529b9` N8 Reporter/One-Shot wiring + bundler/scanner, `6feefe0` N9 report
  source line, `ab37ea0` N10 UI select + config + README, `82b9ab7` review fixes.
- Independent review (generalPurpose on `git diff develop...HEAD`) done; blocker and should-fixes fixed in `82b9ab7`
  (source chosen before the switch pre-probe; "switch creds" = typed/autofilled switch password everywhere;
  vnetmap no longer skipped when `vnetmap_lldp` is also ticked; `vnetmap_lldp` default-off on Advanced Ops).
- `bash scripts/quality-gate.sh` green after the fixes (coverage 75%).
- Never switch branches in `~/vast-asbuilt-reporter`; it is the owner's demo/main checkout on `develop`.

## Owner rule 2026-12-16 (supersedes the restore question)

Nothing existing on a cluster is ever edited or overwritten (`cluster-safety-18`, SAFE-1 on
`fix/SAFE-1-cluster-no-write`). `30f5c7d` replaced the `switch_mapping.json` backup/restore: the tool runs from a
new `mktemp -d /tmp/asbuilt_lldp.XXXXXXXX` folder, a base64 wrapper redirects `SWITCH_MAPPING_FILE` and `LOG_DIR`
into it, only `AUDITED_TOOL_VERSIONS` run, `/userdata/switch_mapping.json` is fingerprinted read-only before and
after, and step 6 removes the folder (also on failure/cancel; Reporter helper uses a `finally`). Gate green.

## Next

- **Review follow-ups for `30f5c7d`** (independent review 2026-12-16):
  - Blocker: pin the audited bytes, not just `__version__`: add `AUDITED_TOOL_SHA256 =
    ("59dd52621bbcc27932fcac9d1a9f9ec08e59d2f3bb824c2da08f8564c6a179b6",)` (v1.0.1) and have the wrapper hash the
    file before `exec_module`; exit 4 on mismatch.
  - Blocker: a step 3 timeout (900 s, no PTY) leaves the remote python running, and it can re-create the run dir
    after cleanup (`os.makedirs` in the tool). Run it as `timeout -k 10 870 python3 ...`; in `_step_cleanup` run
    `pkill -u "$(id -un)" -f -- <run_dir>` before `rm -rf`, then re-check `test ! -e`.
  - `python3 -B -E -s -c ...` so no bytecode or user site is touched before the wrapper starts.
  - Guard: append `|| echo FPERR` to `stat`/`sha256sum`; print `guard-unknown` when either fingerprint has FPERR
    (fail or flag the step); use `%y %z` (ns times). A missing guard marker should fail the step (update
    `test_missing_guard_line_warns_but_passes`).
  - `mktemp`: take the last stdout line matching `RUN_DIR_RE` (a `.bashrc` echo would orphan the dir).
  - `wget --no-hsts` when `remote_dir` is set (wget may write `~/.wget-hsts`), or use `curl -fsS -o`.
  - Tests: a fixture with the real v1.0.1 source (not in git: download in the test or skip offline? decide; the
    customer capture stays out of git), a fake `clush` on PATH and a temp HOME, asserting the exact files
    created; failing `stat` / unreadable file cases; cancel via `_check_cancel` between steps (expects `[1, 6]`).
  - Nits: per-step UI route leaves the dir if stopped after step 1 (show a "run Clean Up" hint); also check
    `mod.LOG_DIR == os.path.expanduser('~/logs')`.
- **N11:** after the follow-ups, re-run the gate, push, open the PR to `develop` (body: summary, behavior change,
  no-write design, test evidence, lab gate N12 still open). The restore question below is moot.
- Rebase on `develop` once PR #54 (TP-4 per-cluster bundles) merges; TP-4 touches `result_bundler.py` and
  `result_scanner.py`, which NET-7 also changes (vnetmap categories glob both prefixes, sort by filename timestamp).
- **N12 (owner):** lab run on a cluster with LLDP active; sanitized output into `tests/fixtures/vnetmap_lldp/`.
- Known limit, not fixed: with the LLDP source, Tier 3 health checks still SSH to switches when a switch password
  is given (README and tooltip say so).

## Owner decisions (2026-12-16)

- Auto falls back to LLDP only when every switch login fails (single switch: any failure). Confirmed as built.
  Long term `vnetmap_lldp` becomes the only source after validation across all scenarios.
- **Open — ask before the PR:** a failed `switch_mapping.json` restore in step 3. Today: error line, step passes
  ("needs a manual restore"), backup kept in `/tmp/vast_scripts/.switch_mapping_backup.*`. Recommended to the
  owner: keep parsing/saving the port map, flag "ACTION REQUIRED" with the exact `cp` restore command in the
  One-Shot summary and bundle `SUMMARY.md`, and keep the backup in `/userdata` (survives reboot) instead of `/tmp`.
- `clush -a` coverage: owner re-runs it on the lab cluster (procedure given 2026-12-16); lab gate before the cut.

## Gotchas

- `vnetmap_lldp.py show-mapping` rewrites `/userdata/switch_mapping.json`; the workflow backs up and restores it and
  the guardrail test enforces that. Never pass `-f`; never touch lldpd/lldpad or interfaces.
- `~/Downloads/vnetmap-lldp-output.txt` is a real customer capture: format reference only, never copied into git.
- `bugbot` / `security-review` subagents diff against a stale base; use a `generalPurpose` reviewer on
  `git diff develop...HEAD` instead.
- App helpers that read the data dir must use `app.get_data_dir` (module-level import); tests patch both
  `utils.get_data_dir` and `app.get_data_dir`.
- The quality gate is fail-fast (format → lint → types → tests); mypy flags `Any` returns, so wrap with
  `Path(...)` / `str(...)`.
- NET-7 is a behavior change; the v1.6.3 release notes must name it (see `changelog.md` "Changed").

# Handoff: NET-7 vnetmap_lldp — N11 (PR) and N12 (lab) (2026-12-17)

Start here. Code and git outrank this file. Plan: [`plan.md`](plan.md) (Design 2, 7–9); spec: [`spec.md`](spec.md);
tasks: [`tasks.md`](tasks.md); changelog fragment: [`changelog.md`](changelog.md). Release context:
[`../v1.6.3/handoff.md`](../v1.6.3/handoff.md). Owner decisions: `docs/DECISIONS.md` 2026-11-11, 2026-12-16, 2026-12-17.

## State

- Worktree `~/asbuilt-net7`, branch `feature/NET-7-vnetmap-lldp`, pushed; open as PR #58.
- N1–N10 committed (`b528a1f`, `9c4cfbe`, `f026f2f`, `18cb907`, `79529b9`, `6feefe0`, `ab37ea0`), review fixes
  `82b9ab7`, no-write rework `30f5c7d` (owner rule `cluster-safety-18`).
- `origin/develop` merged in (`65a9b3c`, 2026-12-17): wave A (FR-10, FR-11, TP-4, HCF-3) and SAFE-1. Only
  conflict was `tasks.md`; TP-4's per-cluster bundler/scanner and NET-7's dual-prefix globbing merged cleanly.
- Review follow-ups on `30f5c7d` done in `1bb397e` and `d96309e` (`1bb397e` independently reviewed, no blockers;
  `d96309e` applies that review):
  - Wrapper pins the audited bytes (`AUDITED_TOOL_SHA256`, v1.0.1 `59dd5262…`, checked against the published
    file) and executes exactly the bytes it hashed; checks `LOG_DIR == ~/logs` too.
  - `ulimit -c 0; cd <run_dir> && timeout -k 10 840 python3 -B -I -c …`; 840 + 10 + 30 s connect < 900 s.
  - Guard: `stat -c '%s %y %z %i %a %u:%g'` and `sha256sum`, each `|| echo FPERR`; `guard-unknown` and a missing
    marker now fail step 3.
  - Clean Up runs `build_stop_tool_command` (bracketed `pkill -f` pattern that cannot match its own shell; TERM,
    then KILL) before `rm -rf`. mktemp takes the last matching line. `wget` gets `--no-hsts` only when supported.
  - Step 1 tells per-step UI users to finish with Clean Up.
- Tests: real audited tool against a fake `clush` with a temp HOME (exact files created: the tool and its log);
  failing `stat` / `sha256sum`, unreadable file, executed `pkill`, hung tool under `timeout` (Linux only), cancel
  between steps (`[1, 6]`). macOS runs use test-only stand-ins for GNU `stat`/`timeout`.
- `bash scripts/quality-gate.sh` green (coverage 76%).

## Next

- **N11 done:** [PR #58](https://github.com/rstamps01/ps-deploy-report/pull/58) to `develop`. bugbot and
  security-review found no blockers; fixed in `afb9ce9` (tool output can only make the guard fail; the
  not-audited error names the refused version; developer-mode One-Shot sends the configured source).
  CI green on `74d3ace`. Manual UI check of the source select passed 2026-12-18 (38/38, Reporter, Test Suite,
  Advanced Config, developer One-Shot): [`evidence/ui-check-2026-12-18.md`](evidence/ui-check-2026-12-18.md).
- **Owner decision 2026-12-17 (bugbot):** Auto also falls back to LLDP when vnetmap skips before any switch
  login (Ethernet with no switches in VMS, or a node network config vnetmap can't parse). vnetmap step 2 sets
  `skipped_before_switch_login`; `topology_source.port_map_outcome` picks the outcome for the Reporter job and
  One-Shot, and `lldp_fallback_reason` words the log line. The vnetmap source still never falls back.
- **Owner decision 2026-12-17 (done in `da6fca2`):** when the downloaded tool is not audited, step 1 deploys the
  audited copy from the local tool cache; Update Tools keeps an audited cached copy. The pin lives in
  `ToolManager.TOOLS["vnetmap_lldp.py"]["audited_sha256"]`. The CI real-tool test still skips on a mismatch.
- **N12 first run (2026-12-18, selab-var-203):** LLDP and Auto (no switch password) mapped only
  `se-arrow-cb3-cn-3`; vnetmap with switch login mapped all 5 nodes. Read-only node check: `lldpd` is installed,
  enabled and running only on 172.16.3.9; the other four have `lldpad` installed but disabled, no `lldpd`, no LLDP
  process. The tool and parser were correct; the gap was that a partial map looked complete (no warning, diagram
  PASS). Owner decisions: report partial coverage in PR #58; Auto keeps the partial LLDP map with warnings; do not
  change the nodes. Fixed with unmapped nodes in the step results, a Port Mapping note, a Network Diagram line and
  an amber "incomplete (X of Y nodes mapped)" banner, LLDP source only. Lab capture sanitized into
  `tests/fixtures/vnetmap_lldp/partial_coverage_show_mapping.txt`. Side finding: the landing CNode (172.16.3.7) has
  stale SSH host keys for 172.16.3.7/.8, so `clush` prints a host-key warning on stderr; our parsing reads stdout
  first and is unaffected.
- **N12 still open (owner):** a run where LLDP is already running on every node, to show LLDP and vnetmap agree;
  re-run `clush -a` coverage. Run sheet (credentials go in the browser only; the CLI has no LLDP source):
  1. Start the NET-7 build from the repo root so `config/config.yaml` loads:
     `cd ~/asbuilt-net7 && source venv/bin/activate && python3 src/main.py` (from `src/` it falls back to defaults).
  2. Click the **Update Tools** tile (top right), then the update button. Confirm the cached
     `output/tools/vnetmap_lldp.py` matches the audited pin (done 2026-12-18: `59dd5262…`).
  3. Connection Settings: cluster IP, VMS and node credentials; leave Switch Password empty.
  4. Reporter, Run Vnetmap on, source **LLDP from nodes**, Generate. Then again with **Auto** (expect the LLDP
     fallback log line).
  5. The agent then reads the step logs (switch_mapping.json unchanged, temp folder removed, per-node coverage),
     the report's source line and diagram, sanitizes `show-mapping` into fixtures and adds parser tests.
  If readiness fails, note whether the cluster has `lldpad` or `lldpd`; never pass `-f`.
- Known limits: with the LLDP source, Tier 3 health checks still SSH to switches when a switch password is given
  (README and tooltip say so). The real-tool test stops at the tool's readiness check (empty `clush` output);
  the mapping-file redirect is proven in-process on the real module, not end to end.

## Gotchas

- `~/Downloads/vnetmap-lldp-output.txt` is a real customer capture: format reference only, never copied into git.
- Never pass `-f`; never touch lldpd/lldpad or interfaces.
- `bugbot` / `security-review` subagents diff against a stale base; use a `generalPurpose` reviewer on
  `git diff develop...HEAD` instead.
- App helpers that read the data dir must use `app.get_data_dir`; tests patch both `utils.get_data_dir` and
  `app.get_data_dir`.
- NET-7 is a behavior change; the v1.6.3 release notes must name it (see `changelog.md` "Changed").

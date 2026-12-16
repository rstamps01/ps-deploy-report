# Handoff: NET-7 vnetmap_lldp — parent integration N7–N10 (2026-12-16)

Start here. Code and git outrank this file. Plan: [`plan.md`](plan.md) (Design 2, 7–9); spec: [`spec.md`](spec.md);
tasks: [`tasks.md`](tasks.md). Release context: `docs/issues/v1.6.3/handoff.md` on `chore/v1.6.3-tracker`
(PR #56). Owner decisions: `docs/DECISIONS.md` 2026-11-11 and 2026-12-16 (on the tracker branch).

## State

- Worktree `~/asbuilt-net7`, branch `feature/NET-7-vnetmap-lldp` (pushed, no PR yet), based on `develop` after
  PR #51. N1–N6 committed: `b528a1f` parser (`src/vnetmap_lldp_parser.py`), `9c4cfbe` read-only workflow
  (`src/workflows/vnetmap_lldp_workflow.py`) + source selector + guardrail test + tool manager, `f026f2f`
  mapper/diagram for name-keyed LLDP switches.
- Never switch branches in `~/vast-asbuilt-reporter`; it is the owner's demo/main checkout on `develop`.

## Next (parent integration; one implementer subagent per item is fine, parent reviews and runs the gate)

- **N7** `extract_port_mapping` LLDP branch: resolve `switch_name` to the VMS `mgmt_ip` (name, hostname,
  case-insensitive, domain stripped). Unresolved names become synthetic switches (`mgmt_ip` = name,
  `discovered_via: "lldp"`, `registered_in_vms: False`). Set `data_source = "lldp"`, `ipl_connections = []`,
  `isl_discovered = False`. The diagram reads `port_mapping_data["isl_discovered"]`; synthetic switches must also
  go into the hardware-inventory switches list `report_builder` passes to the diagram.
- **N8** Reporter job and One-Shot call `select_topology_source()` before/after vnetmap; output discovery for both
  filename patterns; add `vnetmap_lldp` to One-Shot's node-SSH and download operation sets; bundler and Results
  scanner pick up `vnetmap_lldp_*` files (TP-4 now writes bundles per cluster; rebase on `develop` once #54 merges).
- **N9** report source line + "Switch not registered in VMS" note; the `data_source.startswith("vnetmap")` gate
  accepts `lldp`.
- **N10** UI select (`vnetmap_source`: Auto / vnetmap / LLDP), config keys in `config/config.yaml.template`,
  README, `docs/development/WEB-ROUTES.md` if routes change. Then independent review, `bash scripts/quality-gate.sh`,
  changelog fragment `docs/issues/NET-7/changelog.md`, PR to `develop`.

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
- The quality gate is fail-fast (format → lint → types → tests); mypy flags `Any` returns from
  `iter_cluster_roots` values, so wrap with `Path(...)` / `str(...)`.
- NET-7 is a behavior change; the v1.6.3 release notes must name it.

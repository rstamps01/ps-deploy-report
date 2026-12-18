# asbuilt-reporter brief (generated 2026-12-17; keep under 2.5 KB; replace, don't append)

Goal: field-ready as-built PDF/JSON reports and post-install validation for VAST clusters.
Phase: v1.6.2 shipped (2026-10-17); v1.6.3 in progress | Version: 1.6.2 | CI on `develop`: green (2026-12-17)

## Next 3
1. NET-7 in review: PR #58 to `develop`; UI check passed; first lab run found LLDP on 1 of 5 nodes, partial coverage now reported (`34c5baa`). Left: a run with LLDP on every node (`docs/issues/NET-7/handoff.md`).
2. OBS-1 and FR-7, now unblocked (HCF-3 and FR-10 merged 2026-12-17).
3. Lab gates before the v1.6.3 cut: FR-16 T8, TP-4 T8, FR-7, NET-7 on a cluster with LLDP active, TP-3 (owner deciding).

## Open PRs / waiting
- Merged 2026-12-17: SAFE-1 #57, FR-11 #52, FR-10 #53, TP-4 #54, HCF-3 #55. TP-4 follow-up (`bundle/last` keyed by IP) to triage.
- Dependabot #31 (ReportLab 5, held: title-with-table layout needs 4.4 splitting), #40–#43.
- v1.6.2 ship leftovers needing approval: live UPDATE AVAILABLE check from a real 1.6.1 install; Confluence, Slack and GOV-3 advisory posts.

## Recent decisions (`docs/DECISIONS.md`, top entries)
- 2026-12-18 NET-7: partial LLDP coverage is reported (note + amber banner); Auto keeps the partial map; nodes are never changed.
- 2026-12-17 NET-7: audited `vnetmap_lldp.py` deploys from the cache if upstream changes; Auto also falls back to LLDP when vnetmap skips before any switch login.
- 2026-12-17 SAFE-1 scope: core cluster files never changed; tool-owned resources allowed; tools re-enabled. Get owner approval before removing functionality.
- 2026-12-16 NET-7 owner answers: Auto fallback confirmed; `clush -a` lab re-run.
- 2026-11-11 v1.6.3 scope: critical fixes + NET-7 in one release; HCF-3 moved in.

## Where history lives
`docs/TODO-ROADMAP.md` (live register; Grep it), `docs/ROADMAP-ARCHIVE.md`, `CHANGELOG.md` (v1.6.x) and `docs/CHANGELOG-ARCHIVE.md`, `docs/DECISIONS.md` (read single entries), `docs/PROJECT-STATUS.md`. Code and git outrank this brief.

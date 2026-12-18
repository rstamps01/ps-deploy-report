# NET-7 tasks

- [x] N1 `VNetMapLLDPParser` + ACME fixtures (Onyx and Cumulus) + parser tests (worker A)
- [x] N2 Network side from data subnet in the parser; tests (worker A)
- [x] N3 Mapper and diagram accept name-keyed switches; no inferred ISL/IPL when `isl_discovered` is False; legend note; e2e PNG test (worker B)
- [x] N4 `vnetmap_lldp.py` in `ToolManager.TOOLS`; tool manager tests (worker C)
- [x] N5 `VnetmapLLDPWorkflow` (deploy, read-only readiness, show-mapping with `switch_mapping.json` preserve, validate, save) + guardrail test written first (worker C)
- [x] N6 `select_topology_source()` + `switch_auth_failed_all` flag in `VnetmapWorkflow` step 4; truth-table tests (worker C)
- [x] N7 `extract_port_mapping` LLDP branch: switch name to `mgmt_ip`, synthetic unregistered switches, `data_source = "lldp"` (parent)
- [x] N8 Reporter job and One-Shot wiring; output discovery for both filename patterns; bundler and Results scanner (parent)
- [x] N9 Report source line and unregistered-switch note (parent)
- [x] N10 UI source select (Reporter, Test Suite), config template keys, README (parent)
- [x] N11 Independent reviews and fixes (`82b9ab7`; no-write rework follow-ups `1bb397e`, `d96309e`; cache fallback `da6fca2`; PR review fixes `afb9ce9`), changelog fragment, `quality-gate` (green, 76%), [PR #58](https://github.com/rstamps01/ps-deploy-report/pull/58) to `develop`; manual UI check of the source select passed 2026-12-18 ([evidence](evidence/ui-check-2026-12-18.md))
- [ ] N12 Lab run on a cluster with LLDP already active on the nodes (owner); sanitized output added to fixtures
  - 2026-12-18 run on selab-var-203 (LLDP, Auto, vnetmap): LLDP mapped 1 of 5 nodes because `lldpd` runs only on 172.16.3.9 (read-only check; nodes not changed). Fix: partial coverage is now reported (workflow `unmapped_nodes`, report note, amber diagram banner); fixture `partial_coverage_show_mapping.txt`. Still open: a run where LLDP is running on every node, to show LLDP and vnetmap agree.

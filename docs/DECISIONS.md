# Decisions & Memlog

Append-only decision log (ADR-lite) **and** working-memory ledger for the agentic pipeline (pipeline §24/§27). Two uses, one file:

- **Decisions** — every approval, plan decision, superseded/deleted item, and escalation resolution, with date + rationale + approver. The traceability backbone for change-control and the "open decisions" list.
- **Memlog** — skills and subagents append short, chronological, machine-readable progress/coordination entries so long runs are **resumable** after an interruption and parallel work stays coordinated.

**Rules:** append only (never rewrite history); newest at the top of each section; keep entries terse; redact secrets. Owned by the `project-manager`, appended to by all skills/subagents.

---

**Reading this file:** don't read it whole. Recent decisions are the first ~40 lines under *Decisions*; find older ones with `grep -n '^### ' docs/DECISIONS.md` (one heading per entry, `### YYYY-MM-DD — title`) and read only that entry. The Memlog section starts at `## Memlog`.

## Decisions (newest first)

### 2026-12-17 — NET-7: Auto also falls back to LLDP when vnetmap skips before any switch login
- **Problem (bugbot on PR #58):** Auto fell back to LLDP only after every switch login failed. When vnetmap's step 2 skipped before any login (an Ethernet cluster with no switches registered in VMS, or a node network config vnetmap can't parse), Auto ended with no port map, and autofill means Auto almost always tries vnetmap first.
- **Decision (owner):** fall back to LLDP in both skip cases. vnetmap's step 2 marks those skips `skipped_before_switch_login`; the Reporter job and One-Shot pass that outcome to `select_topology_source` and log the reason. Choosing **vnetmap** still never falls back. Extends the 2026-12-16 "Auto fallback" answer. **Approver:** user (2026-12-17).

### 2026-12-17 — NET-7: audited vnetmap_lldp.py comes from the cache when upstream changes
- **Problem:** only the audited `vnetmap_lldp.py` bytes run (SHA-256 pin), but field deploys download first, so a new upstream release would make every LLDP run refuse to start while CI (which skips the real-tool test on a mismatch) stays green.
- **Decision (owner):** field fix. Step 1 hashes the deployed file on the CNode and, if it is not audited, deploys the audited copy from the local tool cache; Update Tools keeps an audited cached copy instead of replacing it with an unaudited download. The CI real-tool test keeps skipping on a mismatch; a new upstream release still needs a manual re-audit. **Approver:** user (2026-12-17).

### 2026-12-17 — SAFE-1 scope clarified; vperfsanity, Support Tools and Log Bundle re-enabled
- **Clarification (owner):** vperfsanity and vast_support_tools.py are external tools used before hand-off. Their own settings, files and objects may be added, replaced and removed, including resources from earlier runs of the same tool, provided nothing core to the cluster is affected. Log Bundle may remove `/tmp` resources in line with log gathering.
- **Action:** the three workflows return to their v1.6.2 behavior; `BLOCKED_WORKFLOWS` is empty but the guard stays (hidden in listings, HTTP 403 at the start routes, steps refused before any remote call). `cluster-safety-18` now protects core cluster files and objects. The per-run-folder reworks in the SAFE-1 handoff are no longer required.
- **Standing instruction:** before any code change that removes, disables or blocks existing functionality, describe it and get owner approval first. **Approver:** user (2026-12-17).

### 2026-12-16 — Cluster safety: nothing existing on a cluster is ever changed (SAFE-1)
- **Rule (owner, zero exceptions):** no existing file on the cluster is ever edited or overwritten; only files added for post-deployment testing are touched, and they are removed afterwards. Codified as always-applied rule `cluster-safety-18` (an exception to PIPE-T1's three always-on files, because it must hold in every session).
- **Action:** audit found violations in vperfsanity, Support Tools and Log Bundle (shipped since at least v1.6.2); all three are blocked until reworked. NET-7's `switch_mapping.json` backup/restore is replaced by redirecting the tool's writes into a per-run folder; the open "failed restore" question is moot.
- **Owner decisions:** vnetmap.py is unchanged (its output file is not a cluster file); the API-token fallback stays; no v1.6.2 hotfix, SAFE-1 ships in v1.6.3. **Approver:** user (2026-12-16).

### 2026-12-16 — NET-7 owner answers (Auto fallback, restore failure, clush coverage)
- **Auto fallback:** confirmed as built. Auto falls back to LLDP only when every switch login fails; with a single switch, any login failure triggers it. **Direction:** move to `vnetmap_lldp` as the only source once it is validated across all scenarios (Tech Port, VMS HTTPS, Teleport, CBox/DBox and EBox, L2 and L3, partial LLDP).
- **`switch_mapping.json` restore failure in step 3:** open. The owner asked for the pros and cons of failing the step versus today's warning (backup path reported, step passes); decide before the NET-7 PR.
- **`clush -a` node coverage:** must be re-run on the lab cluster with LLDP active before the v1.6.3 cut; procedure given to the owner 2026-12-16.
- **Approver:** user (2026-12-16).

### 2026-11-11 — v1.6.3 scope: critical fixes + NET-7 (vnetmap_lldp)
- **Scope:** v1.6.3 carries FR-16, TP-4, FR-10, FR-11, OBS-1, TP-3, HCF-3, FR-7 and NET-7 in one release. This is a deliberate exception to patch-only semver; the release notes name the two behavior changes (HCF-3, NET-7). FR-8/9/13–15, HUB-1–9 and DATA-1 move to v1.7.0. TP-3 moves to v1.7.0 if it cannot be reproduced before the cut.
- **HCF-3:** moves from v1.7.0 to v1.6.3; default `health_check.alarms.fail_on: critical` (critical fails, major warns; `none` restores the old behavior).
- **NET-7:** the operator picks the port-map source per run: Auto (default), vnetmap or LLDP. Auto never leaves vnetmap while any switch login works. Only `vnetmap_lldp.py` is in scope; switch IPs come from the VMS switches API. The tcpdump / `nw_check.sh` enrichment is NET-8 (v1.7.x). `show-mapping` was confirmed read-only for lldpd/lldpad and interfaces, but it rewrites `/userdata/switch_mapping.json` (which `ifup` reads), so the workflow preserves that file. `-f` is never passed.
- **OBS-1:** filenames use local time through one helper.
- **Lab:** a cluster with LLDP already active on the nodes is available for the NET-7 gate.
- **Rationale:** the field needs a port map when customers keep switch credentials, and critical alarms passing as warnings is a hand-over risk; one release avoids a second field update cycle. **Approver:** user (2026-11-11). Plan: `docs/issues/v1.6.3/plan.md`.

### 2026-11-10 — Token-efficiency trim of the agent workflow (PIPE-T1)

Approved by the owner (plan *Token efficiency workflow*). Always-on context cut from about 45 KB to about 7 KB: only `AGENTS.md`, `change-control-07` and `config-security-11` stay always-applied; other rules are glob-scoped or agent-requested; `ai-develop-guidelines-02` deleted (duplicated rules 03–11); `design-guidelines-01` no longer `@`-references the 25 local Confluence docs. Billing data showed those docs were not expanded into prompts, so the bigger levers are session length, test-output volume and whole-file reads of hot state files: CHANGELOG v1.5.x and Done roadmap rows archived, pytest coverage moved out of `addopts`, CI-first verification, changelog fragments, context packs, model tiers and autonomy budgets. Gates, coverage floor and hooks unchanged. Quality tripwires in `docs/issues/PIPE-T1/spec.md`.

### 2026-10-17 — v1.6.2 shipped
- **Decision:** ship v1.6.2: merge [PR #38](https://github.com/rstamps01/ps-deploy-report/pull/38) into `develop`, merge `develop` into `main` (`9111ca2`, pushed with the admin bypass for the PR-only rule, as for v1.6.1), tag `v1.6.2`. The build-release run passed its gates and published the two macOS `.dmg` files and the Windows `.zip` as the latest release.
- **Rationale:** PR and `develop` CI were green, the release was prepared and reviewed, and the remaining live-test sections were waived on 2026-10-16. **Approver:** user (2026-10-17).

### 2026-10-16 — v1.6.2 release scope, live validation and product name
- **Live validation:** the EBox cluster report came back clean; the remaining live-test-plan sections (Test Suite, vperfsanity full and forced-failure runs, C/DBox regression, bundle inspection) are waived for v1.6.2. Field findings go to v1.6.3.
- **Product name:** "asbuilt-reporter" replaces "VAST As-Built Reporter / Report Generator" in visible text (tab titles, footer, CLI, log banners, bundle README, README and in-app guides, marketing). The packaged app name "VAST Reporter", download file names and legacy installer shortcut names stay, because the updater, installers and uninstallers depend on them. CHANGELOG history, past release notes and Confluence page titles are not rewritten.
- **TP-4 logged** for v1.6.3 (Results page cluster filter keyed on the shared Tech Port IP).
- **Rationale:** the report title already dropped "VAST"; one name everywhere avoids confusing field engineers. **Approver:** user (2026-10-16).

### 2026-09-26 — NET-6, HCF-7 and HCF-8 fold into v1.6.2
- **Decision:** three more bugs from the EBox field report ship in v1.6.2. NET-6 fixes `local.cfg` group resolution in Network Extraction and vnetmap; HCF-7 compares firmware on version tokens; HCF-8 gives skipped checks a `[SKIP]` icon and shows their reason. NET-6 is implemented as a shared parser with ClusterShell's semantics (every definition of a group is unioned), not as a remote `nodeset -e` call.
- **Rationale:** all three are small, customer-visible and were confirmed from field artifacts. The field run itself confirms the union semantics: vperfsanity's `clush` reached all 12 hosts that our parsers missed one of. A local parser keeps discovery to the existing single `cat`, adds no remote dependency, and is deterministic to test. **Approver:** user ("execute the plan", 2026-09-26).

### 2026-09-26 — Roadmap gap closure
- **Decision:** TP-1 marked done (it shipped in v1.5.7 and is archived; the Planned row was a duplicate). DOC-9 closed as obsolete. UPL-1 superseded by HUB-10. UI-5 removed from In progress (it stays Planned). CFG-1 re-scoped with a CI key-parity check. New IDs: HUB-1–23, DATA-1, FR-11–15, OBS-1, TP-3, GOV-1–3, SEC-5, PIPE-1. NET-3 and TP-2 were already in use, so the new items are NET-6 and TP-3.
- **Rationale:** the roadmap is the live register; stale Planned rows and items discussed but never recorded made status reports wrong. **Approver:** user (2026-09-26).

### 2026-09-26 — Results Hub architecture
- **Decisions** (from the field diagnostics plan, approved during planning on 2026-09-25/26):
  1. **Upload target:** a VAST-owned AWS S3 intake reached through presigned URLs. No cloud credentials on laptops.
  2. **Hybrid topology:** laptops upload to the always-reachable S3 intake; Mission Control (VPN-only) pulls from it via SQS and holds the database, dashboards and read API.
  3. **Tiered collection:** Tier-0 anonymous counts on by default; run content uploads only after the installation is enrolled. This reverses today's opt-in telemetry default and needs a `TELEMETRY.md` rewrite and Legal notice text (HUB-11).
  4. **Private triage store first:** diagnostics are triaged in a private store; a sanitized public issue is created only when a fix is scheduled.
  5. **Destination delivery via the Mission Control relay:** Slack, SFDC, vperfsanity DB and LaunchPad deliveries run server-side with service credentials, never from the laptop.
  6. **Account mapping:** PSNT lookup suggests the SFDC Account and `#internal-<customer>` channel; the engineer confirms once and the result is cached.
- **Rationale:** field failures could not be diagnosed without the engineer sending files by hand, and results posting (Field Procedure step 13) is manual. S3 is reachable from customer sites where the VPN is not; keeping connectors server-side keeps destination tokens off field laptops. Customer names stay intact in the internal hub; only material leaving it is sanitized. **Approver:** user (2026-09-25/26).

### 2026-09-25 — Project plan archive committed, redacted
- **Decision:** the Cursor plans that belong to this repo are copied into `docs/plans/` by `scripts/sync-cursor-plans.py`. `docs/plans/MANIFEST.txt` is the allow-list, and the originals stay in the shared `~/.cursor/plans/`. Every copy is redacted: IP addresses, credential values, emails, and the lab and customer names in the script's pattern list. Plans that still identify a customer after redaction are withheld and stay local. The audit of the archive is deferred to PLN-1.
- **Rationale:** the shared plans directory is local to one machine, mixes several projects, and isn't versioned, so past activity couldn't be audited from the repo. The repo is public, so verbatim copies would publish lab addresses and customer names. **Approver:** user (2026-09-25).

### 2026-09-25 — Field-feedback triage accepted; HC-1 alarm policy reversed
- **Decision:** accept the 12-item field-feedback triage into the roadmap. v1.6.2 (patch) gets DIAG-1, HCF-1, HCF-2, HCF-5, HCF-6 and INV-1. v1.7.0 (minor) gets HCF-3, HCF-4, INV-2 and DRV-1. DRV-2 comes later, and SW-1 is deferred until the reporter's logs arrive. For HCF-3, critical alarms fail the Active Alarms check and major alarms stay a warning, controlled by the new key `health_check.alarms.fail_on` (default `critical`). This reverses the v1.5.0 HC-1 decision that made alarms informational.
- **Rationale:** a field run with 17 critical/major alarms reported only a warning, which undersells a real problem to the customer. A configurable threshold keeps the informational behaviour available (`fail_on: none`). HCF-3 is in the minor release because it changes check semantics and adds a config key. **Approver:** user (2026-09-25).

### 2026-09-24 — v1.6.1 shipped
- **Decision:** v1.6.1 merged `develop` → `main` and was tagged `v1.6.1` on `7095ccb`. Build-release run `35937686117` passed its gates and attached `VAST-Reporter-v1.6.1-mac-arm64.dmg`, `-mac-x64.dmg` and `-win.zip`. The release is published as latest, not a pre-release, and `develop` was back-merged. Still open: the live update-pill check from a 1.6.0 build, and the Slack/Confluence announcement. **Approver:** user ("merge v1.6.1").

### 2026-09-08 — v1.6.1 as a patch; ReportLab 5 held
- **Decision:** ship the post-1.6.0 correction batch as **v1.6.1** (PATCH), not 1.7.0. Merge feature PRs #24/#25/#26 and the four minor Dependabot bumps (#19 scp, #21 flask, #22 types-requests, #23 jsonschema). Leave [PR #20](https://github.com/rstamps01/ps-deploy-report/pull/20) (ReportLab `>=5.0.0`) open.
- **Rationale:** the batch is corrective (rack-diagram bug, updater architecture split, UI lockouts, stale docs). The Turin catalog entry completes the same defect rather than introducing a new product surface. ReportLab 5 is a major bump of the PDF engine and needs a dedicated regenerated-report visual check. **Approver:** user (2026-09-08).

### 2026-09-02 — Add HPE Turin CBox to the built-in catalog
- **Decision:** catalog `hpe_turin_cbox` at 1U with the operator-supplied artwork, rather than leaving it a per-user Library entry.
- **Rationale:** VMS reports the literal model string; Dell and SMC Turin were already built-in; a fresh install would otherwise still hit the `hpe` 2U fallback until every SE added the device by hand. User Library entries under the same key still win. **Approver:** user (2026-09-02).

### 2026-09-02 — Library and built-in devices matched as one namespace
- **Decision:** `get_device_height` / `get_device_image_filename` / `NetworkDiagramGenerator.load_hardware_image` now merge the built-in catalog and the user Library into a single namespace matched longest-key-first, instead of searching all built-ins before any user entry.
- **Rationale:** the built-in catalog contains broad vendor fallbacks (`hpe`, `arista`, `broadwell`, `cascadelake`, `sanmina`). Under built-in-first precedence those keys swallowed any user device from the same vendor, which meant adding a device to the Library could not override a vendor default — defeating the Library's purpose. A user's 1U `hpe_turin_cbox` was claimed by the bare `hpe` key and drawn at 2U; because the rack diagram's image lookup already used merged precedence, the result was the correct artwork stretched 1.8x. Verified against all 39 catalog keys: exactly one result changes (the reported device), and vendor fallbacks still apply where nothing more specific matches. **Approver:** user (2026-09-02).

### 2026-09-02 — EBox height short-circuit left unfixed for now (HWL-3)
- **Decision:** the `ebox`/`enclosure` early return in `get_device_height` stays as-is; recorded as roadmap HWL-3 rather than folded into the precedence fix.
- **Rationale:** it returns 1U before consulting either catalog, so the built-in `supermicro_milan_ebox` and `smc_milan_ebox` — both declaring 2U — render at 1U, and no Library entry can define a 2U EBox. Correcting it changes the rendered height of every existing Milan EBox cluster, so it needs confirmation of the true rack height first; bundling a second behavioral change into a targeted bug fix would obscure which change moved a diagram. **Approver:** agent proposal, surfaced to user.

### 2026-08-01 — v1.6.1 merged to `develop` but deliberately not tagged
- **Decision:** the post-1.6.0 correction batch ([PR #18](https://github.com/rstamps01/ps-deploy-report/pull/18)) merges to `develop` and stops there; no version bump, tag, or release yet.
- **Rationale:** two of the eleven requested items (Quick Start upgrade steps, Update Tools walkthrough) need screenshots the user is supplying. Tagging now would ship a release whose own documentation is still being rewritten, and would burn a version number to publish it twice. **Approver:** user (2026-08-01).

### 2026-08-01 — Do not automate the macOS in-place upgrade
- **Decision:** keep the upgrade manual; prevent the failure instead by stating the constraint in the Download dropdown and offering **Exit & Upgrade**, which reuses the existing `/shutdown` endpoint.
- **Rationale:** an app cannot replace its own running bundle. Doing so needs a signed helper or a separate updater process outliving the app — disproportionate for an unsigned internal tool, and it introduces a code-signing requirement we do not currently have. The observed failure is a refused drag into `/Applications`, which a clean shutdown prevents outright. **Approver:** user (accepted the alternative they proposed).

### 2026-08-01 — Dependabot's Pages bump taken manually, as a pair
- **Decision:** closed Dependabot PR #10 (`upload-pages-artifact` v3→v5) and bumped `upload-pages-artifact` **and** `deploy-pages` together by hand.
- **Rationale:** the two actions are a matched pair and the artifact format changed between v4 and v5. Merging the upload half alone leaves a mismatch whose failure mode is a Pages deploy that publishes an empty site while still reporting success — worse than the outdated version it replaces. **Approver:** agent (documented in `docs/development/GITHUB-WORKFLOW.md`).

### 2026-08-01 — SEC-3 / SEC-4 documented rather than fixed
- **Decision:** plaintext credentials in `config/cluster_profiles.json` (SEC-3) and the ungated `/validation-results` route (SEC-4) are recorded in the roadmap and left as-is.
- **Rationale:** SEC-3 needs a key-storage decision and a migration for existing profiles; SEC-4 would withdraw access someone may depend on. Neither belongs in a patch release made of unrelated corrections. **Approver:** user (2026-08-01).

### 2026-07-31 — PM skill lives repo-local in the reference impl
- **Decision:** the `project-manager` skill is authored as a repo-local `.cursor/skills/project-manager/SKILL.md` here (versioned + CI-conformant); the global `~/.cursor/skills/project-manager/` + `~/.cursor/pm/projects.md` promotion happens at M6/ADF extraction.
- **Rationale:** "build in the reference repo first, then extract" (plan §29); keeps M3 self-contained and conformance-checked. **Approver:** user (M3 go-ahead).

### 2026-07-31 — Escalation channels: SMTP email + Slack reply
- **Decision:** escalation email via SMTP (`src/utils/notifier.py`); interactive reply over Slack via the Slack MCP. Both fire on the same escalation event; credentials via `SMTP_USERNAME`/`SMTP_PASSWORD` env vars only.
- **Rationale:** email is the durable record; an agent can read a Slack thread reply (to drive a 2nd loop) but cannot read an inbound mailbox. **Approver:** user (plan §16).

### 2026-07-31 — Stay bespoke (Plan A)
- **Decision:** implement all pipeline mechanics ourselves, adopting leading-framework mechanics as PATTERNS only — no external code/deps. Core patterns 1–6 woven in; 7–10 optional/phase-2.
- **Rationale:** human-oversight time (not token cost) dominates; bespoke keeps full control with modest incremental cost. **Approver:** user.

### 2026-07-31 — Canonical version source = `src/app.py` `APP_VERSION`
- **Decision:** `src/app.py` `APP_VERSION` is the single canonical version; `scripts/check-version-sync.sh` enforces all other locations against it.
- **Rationale:** resolve the prior drift where the script treated `src/__init__.py` as canonical while rules named `src/app.py`. **Approver:** user (M1).

### 2026-07-31 — Existing `src/` stays flat
- **Decision:** enforce the layered module map for NEW modules only; do not refactor the ~28 existing flat modules now (deferred backlog item).
- **Rationale:** a subpackage move triggers 40+ test-import changes for no functional gain. **Approver:** user (audit decision).

### 2026-07-31 — Release-notes + CHANGELOG consolidation (deferred to M4)
- **Decision:** move `RELEASE_NOTES_v*.md` → `docs/releases/`, split old CHANGELOG into `docs/CHANGELOG-ARCHIVE.md`, untrack `.archive/`. Standard defined in M1; one-time cleanup executed as its own reviewable PR in M4.
- **Rationale:** separate the standard from the disruptive move. **Approver:** user (audit decision).

---

## Memlog (newest first)

### 2026-11-10 — FR-16 in review

PR #49. All findings from the three reviews and re-reviews applied (the filter re-review's were applied from the PIPE-T1 thread after the FR-16 chat missed its completion). Security review clean; Bugbot's two findings were rejected by its validator. Lab re-run (T8) is the owner's.

### 2026-11-10 — FR-16 started

Branch `fix/FR-16-vperfsanity-output-stall` off `develop` (`3090153`). Plan and tasks: `docs/issues/FR-16/plan.md`, `tasks.md`. SSH streaming and the output pane run as parallel workers; filter, workflow, transcript tier and werkzeug filter are in the parent. The 2026-10-23 lab log isn't local; the fixture comes from the 2026-04-23 lab log plus the burst-wait format in `vperfsanity_run.sh`.

### 2026-11-10 — PIPE-T1 merged

#39 and #44 merged to `develop` (`3c82bf6`, `1b61fd3`). PIPE-T1 archived; KPI re-measure is PIPE-T4, due 2026-11-24. User-level skills stay in both `~/.cursor/skills` (Planalyzer depends on it) and the personal store; Cursor lists each name once.

### 2026-11-10 — PIPE-T1 thread handoff

PR #44 open, CI green, depends on #39. Handoff: `docs/issues/PIPE-T1/handoff.md`. Thread-length policy adopted: hand off at a clean boundary at about 120K context tokens, 40 turns, about 600 KB, a compaction, or a new workstream.

### 2026-10-08 — Teleport Beta removal carried onto the v1.6.2 branch
- The Beta Feature pill was still visible in field testing because PR #36 had not merged. Its UI and doc changes are now applied on `fix/v1.6.2-field-feedback` as well, so the v1.6.2 build ships without the badge either way. The changes match PR #36 line for line, so merging both should not conflict, except possibly in the CHANGELOG `[Unreleased]` entry.

### 2026-09-29 — EBox QA run (EBox lab cluster): intermittent SSH login rejection
- The fixes from 2026-09-28 held: vnetmap ran and produced results, and vperfsanity Prepare succeeded on an existing protocol pool. Failed: Support Tools Step 2 (`sudo chmod`) and vperfsanity Step 4 (`vperfsanity_run.sh -w -r`, 912 ms). Both were refused at SSH login (`Permission denied, please try again` → `Too many authentication failures`, rc=255), one second after a successful login to the same VMS IP with the same credentials. The tests never started; FR-3 cleanup ran and succeeded.
- Only one node holds the VMS IP, so this is not an IP conflict. The app never tries alternative node passwords, so it is not locking itself out. The `sshpass` path offered 4 keys before the password (2 Teleport agent entries plus `id_ed25519` and `id_rsa`), while paramiko uses `look_for_keys=False, allow_agent=False`. Why the server refused the password twice is not visible from the laptop; check the node's sshd journal and faillock.
- Implemented: `PreferredAuthentications=keyboard-interactive,password,publickey` when a password is supplied; one retry after 3 s for rc=255 login rejections with no command output (a wrong password is sshpass rc=5 and is not retried); `is_ssh_auth_failure` / `ssh_auth_failure_message`; vperfsanity reports the rejection as a login failure; SSH banner noise stripped from stderr.

### 2026-09-28 — EBox L3 field run (4× EBox, L3/VXLAN, Cumulus)
- Bundle: support tools, log bundle, switches, network, health and report OK. vnetmap and vperfsanity failed. A separate 409 "One-shot execution already running" came from the Test Suite page auto-starting after its 120 s pre-validation poll ran out while Switch SSH probes were still running (~2.5 min).
- vperfsanity: Prepare ran with the default VIP pool `main`, which does not exist on this cluster (the cluster has one replication pool and three protocol pools). vperfsanity's `vast_get_vippool_cnodes.sh` queries `/api/vips/?vippool__name=<pool>`; the empty result failed Prepare, and FR-3 cleanup ran.
- vnetmap: `/etc/vast-configure_network.py-params.ini` was read on all 4 nodes, but `get_internal_interfaces()` raised (bare except), so every node logged "Failed to get network configure", followed by `IndexError` at `all_nodes[0]['configure_network'][0]`. The parser needs `internal_interfaces=`, `data_vlan=` and `eth_mtu=` tokens. Most likely cause: no `data_vlan` in L3 network mode. Not yet confirmed; the file was not captured. `-l3` alone would not help, because it only changes switch-side mapping (LLDP instead of the MAC table) and node parsing runs first. The `jsonrpclib` warning only affects Arista, so running via EBox `vms.sh` is not required here.
- Implemented (uncommitted, no version bump): VIP pool pre-validation; vnetmap node-config pre-check that mirrors vnetmap's parser (skip with reason, log the relevant keys), `-l3` when `l3_network_mode=True`, de-duplicated EBox hosts in `-i`; SUMMARY reasons for failed/skipped operations; Test Suite waits up to 15 min and never starts without results.
- If vnetmap still cannot parse L3 node configs, that is a vnetmap.py limitation to raise with the vnetmap owners, not an app defect.

### 2026-09-27 — SE Lab C/DBox validation: SSH transport diagnostics
- Lab run on selab-var-202: vperfsanity Step 4 and Log Bundle Step 3 failed with laptop SSH drops (`Can't assign requested address` / `Broken pipe`, rc=255) mid-elbencho write and mid-tar. FR-3 cleanup still ran and removed view/policy/user. Cross-tenant views SSH appeared to hang ~31 min (likely laptop sleep freezing the timeout timer).
- Implemented: `is_ssh_transport_failure` / process-group kill on SSH timeout; vperfsanity + log_bundle report "SSH connection lost"; Network Extraction emits the SSH error for a failed `local.cfg` read; Log Bundle Step 1 includes recent `/vast/log` size. Still uncommitted; no version bump. Retest with laptop plugged in / awake.

### 2026-09-26 — Roadmap gap closure + NET-6 / HCF-7 / HCF-8
- Status-and-roadmap-gaps plan executed on `fix/v1.6.2-field-feedback` (still uncommitted). Roadmap: Results Hub section, FR follow-ups, new bugs, governance rows, stale entries fixed, Next steps and Execution status refreshed. PLANS-INDEX re-bucketed.
- Code, failing-first: `src/utils/clustershell_groups.py` + both workflow parsers (NET-6); `_firmware_compare_key` in `health_checker` (HCF-7); `_emit_health_results` and shared status icons in `oneshot_runner` (HCF-8).
- Quality gate: version-sync, black, flake8 (+E722), mypy (CI flags) clean; 1783 passed, 70.86% coverage; plan archive in sync.
- Next: the live-cluster validation pass before any commit or version bump. Open question for that pass: on 5.x, `/var/log/vast` and `/var/log/syslog` are usually absent, so FR-5 may label every bundle partial.

### 2026-09-26 — EBox field report: root cause + FR-1–6 on the v1.6.2 branch
- Engineer's ops log and app log confirmed four tool bugs: EBox `vms.sh` path (support tools), a 60-min vperfsanity cap inside the script's 2 h burst wait, skipped cleanup after a failed step (~53 TB left on the cluster), and switch ops failing when VMS has no switches. The log bundle was also near-empty.
- Decision (user): ship the fixes as v1.6.2 on the current branch; recorder/export and FR-7–10 go to v1.6.3. Plan archived as `docs/plans/field_diagnostics_pipeline_9b6d157c.plan.md` (customer names added to the sync redaction list).
- Implemented with failing-first tests: FR-1 to FR-6 and `NOT_UPLOADED` idle. Not committed; no version bump. Lab verification of the EBox wrapper and `/vast/log` paths is still required before release.

### 2026-09-25 — Ross follow-up intake + DIAG-1 expand
- Slack ask (Cooper-Smith): friendly model names w/ drive size; RLR quantity; metadata triplication; 1-strip; vperfsanity in Cluster Info.
- Roadmap: **RCS-1–5** added (target v1.7.0). DIAG-1 script expanded: `dboxes/`/`eboxes/` + capacity/RLR/strip/triplication highlights.
- Parallel plan for this branch: after DIAG-1 expand → SR-2 → RPT-VALIDATION-1/2. Teleport beta exit + Dashboard Before-you-begin = separate PRs (user-directed).

### 2026-09-25 — v1.6.2 implementation (DIAG-1 + HCF-1/2/5/6 + INV-1)
- Branch `fix/v1.6.2-field-feedback`: all six v1.6.2 code items implemented with TDD.
- DIAG-1 script ready; live probe still needs lab credentials from operator.
- Pending before PR: quality-gate. Pending leftovers (not blocking PR): SW-1 logs, 1.6.0→1.6.1 update-pill check, Slack/Confluence draft.

### 2026-09-25 — v1.6.2 start-work
- Branch: `fix/v1.6.2-field-feedback` off `develop` @ `e28d524` (CI green: run `36127788711`).
- Scaffold: `docs/issues/v1.6.2/{spec,plan,tasks}.md`.
- DIAG-1: `scripts/discover_api_fields.py` is multi-rack-only (cnodes/dnodes/boxes/switches — no ssds/nvrams/licenses/clusters). Adding `scripts/diag_api_fields.py` instead. Live lab run still needs credentials from operator.
- Next: HCF-1 failing-first tests, then HCF-2/5/6 and INV-1.

### 2026-09-25 — Thread handoff
- Tracking brought current: v1.6.1 shipped, DOC-16 done ([PR #33](https://github.com/rstamps01/ps-deploy-report/pull/33)), field-feedback items added to the roadmap, and the plan archive added at `docs/plans/`.
- Local cleanup: removed the `psdr-161` release worktree and the squash-merged local branches (`validate/v1.6.1`, `feat/hpe-turin-cbox-builtin`, `docs/field-procedure`). Kept for now: `feature/pywebview` (dormant, approach abandoned) and two old stashes.
- Resume point: the v1.6.2 branch, starting with DIAG-1 and then HCF-1.

### 2026-09-08 — v1.6.1 prepare-release
- Merged to `develop`: #24 (library precedence), #26 (HPE Turin catalog), #25 (Advanced Config docs), #19/#21/#22/#23 (minor dep floors). Held #20 (ReportLab 5).
- `release/v1.6.1` bumps `APP_VERSION` 1.6.0 → 1.6.1, folds CHANGELOG, adds `docs/releases/RELEASE_NOTES_v1.6.1.md`. Awaiting ship-release approval.

### 2026-08-01 — planalyzer promoted to L3 + coverage ratchet (pilot complete)

- Merged [`planalyzer` PR #3](https://github.com/rstamps01/planalyzer/pull/3): `adopt-existing --tier L3` (4 created — `deliver-autonomously`, `remediate-failure`, `docs/PIPELINE-METRICS.md`; 41 existing files preserved) plus the coverage ratchet L3 assumes.
- **Coverage wired for a non-Python adopter:** `@vitest/coverage-v8` over `src/lib/**`, thresholds in `vitest.config.ts` (lines/functions 60, branches 70), `npm run test:coverage`; manifest `coverage_floor: 60` and blocking gate `test` → `test_cov`. Baseline **64.53% lines** (165 tests). Threshold proven blocking (99% → exit 1) before merge.
- **Manifest-driven CI validated:** the GH Actions gate picked up `test_cov` with **no workflow edit** — the adapter indirection works as designed across stacks.
- **Portfolio:** all three projects now **L3 / ADF 0.3.0 / doctor 100** (`docs/PORTFOLIO.md` refreshed). The brownfield pilot is complete end-to-end: L1 → L2 → L3 on a Node/Next repo with zero framework changes required.

### 2026-08-01 — planalyzer L1 merged + L2 promoted
- Merged [`planalyzer` PR #1](https://github.com/rstamps01/planalyzer/pull/1) (ADF L1) and PR #2 (L2 promote).
- Portfolio: planalyzer now **L2 / ADF 0.3.0 / doctor 100**. Optional remaining: L3, coverage floor, GitLab switch-over.

### 2026-08-01 — M6 Phase E executed: framework-doctor + portfolio (ADF v0.3.0)
- **Shipped [`agentic-dev-framework` v0.3.0](https://github.com/rstamps01/agentic-dev-framework/releases/tag/v0.3.0)** — `framework_doctor.py` (score + remediations, `--target`/`--portfolio`), `framework-doctor` skill, `PM: doctor`/`PM: portfolio`, `docs/PORTFOLIO.md`.
- **Portfolio (all green):** vast-asbuilt-reporter L3 **100**, planalyzer L1 **100**, ADF L3 **100**.
- **This repo remediated:** added missing `update-framework` + `framework-doctor` skills; set `adf_version: "0.3.0"`. Doctor accepts `docs/development/` homes for PIPELINE-SECRETS / REPO-STRUCTURE.
- **M6 complete** (Phases A–E). Remaining follow-ups are optional (planalyzer → L2, richer update-framework merge).

### 2026-08-01 — M6 Phase D executed: brownfield pilot on planalyzer (ADF L1)
- **Pilot target:** [`rstamps01/planalyzer`](https://github.com/rstamps01/planalyzer) (formerly plan-analyzer) — Next.js/TypeScript Node sibling of this Python reference impl.
- **Flow:** `adopt-existing` → dry-run L1 → apply create-only (**33 created, 1 skipped** `.env.example`). Project-local skills (`comparing-plan-analysis`, `tracking-change-control`) and rules (`project-standards.mdc`, `change-control.mdc`) untouched. Pruned `python-standards-04.mdc`.
- **Manifest:** Node commands from existing npm scripts (`lint` / `format:check` / `typecheck` / `test` / `build`); `adf_version: 0.2.0`; version sync from `package.json`; coverage floor 0 until vitest coverage is wired. GitHub Actions CI added **alongside** GitLab (switch-over deferred).
- **Evidence:** validate --strict ✅, skill-conformance ✅, version-sync ✅, lint/typecheck/test ✅ (165 passed). Pre-existing prettier debt deferred (not introduced by adopt). PR: https://github.com/rstamps01/planalyzer/pull/1
- **Remaining M6 (Phase E):** `framework-doctor` + portfolio PM roll-up across adopters.

### 2026-08-01 — M6 Phase C executed: ADF bootstrap installer, tiers & adoption skills (v0.2.0)
- **Shipped [`agentic-dev-framework` v0.2.0](https://github.com/rstamps01/agentic-dev-framework/releases/tag/v0.2.0)** (gitflow: develop→main→tag, Framework CI green on both, GitHub Release published). Automates adoption.
- **Installer (`scripts/adf_bootstrap.py`):** copies the tier-appropriate core into any target repo — **idempotent + non-destructive** (create-if-absent, `--force` to overwrite, never deletes), `--dry-run` plan, `new`/`adopt` modes, post-install self-check (manifest-validate + skill-conformance), refuses to install onto itself.
- **Tiers (`core/tiers.yml`):** additive L1⊂L2⊂L3 skill+docs map. `update-framework` ships to every tier; `new-project`/`adopt-existing` are operator skills excluded from all tiers (never land in an adopter). Core is now **20 skills**.
- **Adoption skills:** `new-project` (greenfield scaffold) + `adopt-existing` (brownfield, **dry-run-first**, reconciles existing CI/docs/structure by hand).
- **Validated:** dry-run + real L3 install into a scratch target = 44 files; idempotent re-run skipped all 44; target manifest-validate + conformance + gate-resolution green. **30 ADF tests** (18 adapter + 12 installer) + full self-gate green.
- **Remaining M6 (Phase D–E):** pilot `adopt-existing` on VAST Plan Analyzer (non-destructive), then `framework-doctor` + portfolio PM roll-up.

### 2026-08-01 — M6 Phase B executed: ADF core extracted to a standalone repo
- **Created [`rstamps01/agentic-dev-framework`](https://github.com/rstamps01/agentic-dev-framework) (private), v0.1.0** — the portable Agentic Dev Framework, extracted from this reference implementation (gitflow: `main` + `develop`, Framework CI dogfooding its own gate).
- **Extracted (`core/`):** 18 stack-agnostic skills (all lifecycle + orchestration + the new `update-framework`), git-guard hooks, the manifest adapter, and the skill-conformance check. **Templates (`templates/`):** genericized `pipeline.yml`, `AGENTS.md`, 10 process rules, a manifest-driven `.github/ci.yml`, `env.example`, and docs scaffolds. Plus `HANDBOOK.md` (principles→governance), README, LICENSE, ADF's own `VERSION`/`framework_version.py`/CHANGELOG and `.cursor/pipeline.yml`.
- **Portability fix (also applied here):** `scripts/pipeline_manifest.py` is now **location-independent** — it discovers `.cursor/pipeline.yml` by walking up from cwd (and from the script's own location) and derives repo-root from the manifest, so the identical file works at `<repo>/scripts/` (adopter) or `core/scripts/` (framework). `check-skill-conformance.py` (ADF copy) gained `--skills-dir`. 18 adapter tests still green here.
- **Self-gate (ADF):** format + lint (black-compatible `.flake8`) + skill-conformance (18) + manifest-validate (strict, both ADF + shipped template) + version-sync + adapter tests — all green; Framework CI running on both branches.
- **Framework/instance model proven:** this repo is ADF's first adopter. Remaining (Phase C–E): `bootstrap-pipeline`, `new-project`/`adopt-existing` (dry-run-first), maturity-tier installer, `framework-doctor` + portfolio PM, then pilot on VAST Plan Analyzer.

### 2026-08-01 — M6 in-repo start: manifest adapter (§30) + ADF extraction spec
- **Decision (checkpoint):** M6 begins **in-repo** (prove the framework/instance seam here first); defer creating the standalone ADF repo. When created, it targets **`github.com/rstamps01/agentic-dev-framework` (private)** — no new repo until Phase B is explicitly kicked off.
- **project-manifest (§30) DONE:** built `scripts/pipeline_manifest.py` — a dependency-light adapter that resolves the canonical commands/gates from `.cursor/pipeline.yml` (`get <name>`, `gate` = blocking-gate commands in order with `version_sync`→`version.sync_check` resolution, `show`, `validate --strict`). 18 tests (`tests/test_pipeline_manifest.py`). Wired: `quality-gate` skill now sources commands from the manifest via the adapter (manifest wins on drift); CI `quality-gate` job runs `pipeline_manifest.py validate --strict`; `CATALOG.md` documents it. Skills are now stack-agnostic — a Node/Go/Docker repo swaps the manifest and every skill keeps working.
- **ADF extraction spec DONE:** `docs/development/ADF-EXTRACTION.md` — framework-vs-instance separation, precedence, a **portable-asset inventory** (core / template / instance-only), adoption tiers L1–L3, ADF versioning + `update-framework`, adoption flows (`new-project`/`adopt-existing`), `framework-doctor` + portfolio PM, a **phased extraction plan** (A reference impl ✅ → B extract core → C bootstrap+tiers → D pilot on VAST Plan Analyzer → E portfolio rollout), and the `HANDBOOK.md` outline. Indexed in `docs/README.md`.
- **Verified:** full unit gate **1635 passed, 69.25% coverage, bounded 3:18**; version-sync/black/flake8/manifest-validate green. (mypy's 5 local `paramiko` `import-untyped` errors are the documented local-only stub gap — suppressed in CI; not from changed files.)
- **Remaining (M6, needs the new repo — deferred):** `adf-core-repo`, `framework-versioning`, `bootstrap-installer`, `adoption-flows`, `maturity-tiers`, `conformance-doctor`, `methodology-handbook`, `rollout-sequence`.

### 2026-08-01 — Pipeline tails closed: flaky/timeout CI wiring (§21) + secrets registry (§19)
- **§21 test reliability (DONE):** added `pytest-timeout` to `requirements-dev.txt` + a global `--timeout=300` backstop in `pyproject.toml` (platform-auto method); wired `-m "not flaky"` into every CI test job (`ci.yml` unit/health/advanced-ops/integration/qa-cross-os) and the `build-release.yml` release gate so quarantined nondeterministic tests never block. `quality-gate` skill updated to match. Combined with the conftest network guard, the suite is now hang-proof on any OS. Verified: **1617 passed, 69.25% coverage, bounded 3:20**. Per-loop wall-clock/cost budgets remain policy-level (documented in skills; bespoke pipeline has no runtime harness to instrument them).
- **§19 secrets model (DONE):** authored `docs/development/PIPELINE-SECRETS.md` — the single registry of every secret (VAST creds, `SMTP_*`, Slack/Atlassian MCP auth, `gh`/`GITHUB_TOKEN`, optional `CURSOR_API_KEY`), its store (local `.env` / OS env / GitHub Actions secret / MCP auth), and its consumer. Referenced from `config-security-11.mdc`, `AGENTS.md`, and `docs/README.md`. Manual security assessment of the notifier/Slack/Confluence surface confirmed: redaction on every field, env-only SMTP creds, failures returned-not-raised, TLS. **Hardening applied:** `EscalationReport.subject()` now collapses CR/LF (defense-in-depth vs email header injection) + regression test. Formal `security-review` subagent pass available on-request.
- Plan `agentic_cicd_pipeline_2eb2e257`: both tails flipped to completed. Remaining open work is **M6 (ADF portability extraction)** + its `project-manifest` adapter tail.

### 2026-08-01 — Test-suite network guard (fixes local "hung agent")
- **Root cause of the recurring local hang:** several unit tests (`test_oneshot_runner`) exercise paths that open **real TCP sockets** to `10.0.0.1` (VMS API `:443`, node/switch SSH `:22`) — the switch-SSH safety-net probe in `run_all()` and `_validate_node_ssh`/`_validate_switch_ssh` build a live `VastApiHandler`. In CI those targets refuse instantly (tests pass in ms); on a dev Mac attached to a routable `10.0.0.0/8` fabric the SYNs are silently dropped, so each connect blocks its full timeout × retries × API-version probes → the suite ran for minutes and, without `--timeout`, looked like a hung agent (aborted shell `669564`). No process was actually stuck — all PIDs were dead on inspection.
- **Fix:** added an autouse network guard in `tests/conftest.py` that makes non-loopback `socket.connect`/`connect_ex` fail fast with `ConnectionRefusedError` (mirrors CI). Loopback + AF_UNIX always allowed; `@pytest.mark.integration` and `VAST_TEST_ALLOW_NETWORK=1` opt out. Any test that leaks real network I/O now surfaces instantly instead of stalling the run.
- **Verified:** the 3 previously-timing-out tests pass; full `test_oneshot_runner.py` 80/80 in 36s; **full unit suite 1616 passed in 2:19** (previously hung indefinitely). black + flake8 clean. Dev-only change (no runtime code touched).

### 2026-08-01 — v1.6.0 shipped + branch protection on `main`
- **Released v1.6.0** (first run of the new `prepare-release`/`ship-release` path). CHANGELOG `[1.6.0]` folded + dated (2026-08-01); `develop`→`main` merged (`2c9368b`); annotated tag `v1.6.0` pushed → `build-release.yml` (run `30703978929`) with the now-**blocking** quality-gate + test gates, then mac-arm64/mac-x64 `.dmg` + win `.zip` build and GitHub Release publish. Back-merged `main`→`develop` (both at `2c9368b`).
- **Quality gate:** develop CI green on the release content (full suite on ubuntu). Local run showed 69% coverage / 1611 passed; the only 5 failures were the documented env-sensitive `test_oneshot_runner` SSH-timeout cases (pass on CI), not regressions.
- **Branch protection (SEC-2, decision: admin bypass):** enabled on `main` via API — required status checks (`quality-gate`, `unit-tests (3.11/3.12)`, `integration-tests`), `enforce_admins: false` (admins merge directly so the `develop`→`main` release flow keeps working), force-push + deletion disabled. Blocks accidental red merges by non-admins.
- **Workspace-disconnect mitigation:** confirmed the disconnect is triggered by `git checkout <branch>` rewriting the watched working tree. Ran the release via ref-only ops (annotated tag on a SHA, FF ref pushes `2c9368b:develop`) to avoid checkouts; branch switches were only done between identical trees (no file changes). The one `checkout main` that disconnected had still completed server-side (false-negative spawn error).
- **Pending:** monitor `build-release` to green + verify artifacts attach; live update-pill check from a real 1.5.8 build once the Release publishes (QA §6b).

### 2026-08-01 — Pre-ship review + cross-OS QA phase (gates 1.6.0)
- **Pre-ship review:** v1.5.8 plan fully shipped (tag exists; devices/health/version-sync deliverables confirmed). Delta since v1.5.8 = 12 commits / 22 app files (+1217/-108): Teleport tsh discovery + settings + tunnel routing fixes, vnetmap cross-cluster guard + Onyx `admin` auth, switch-config filename sanitization, bundle SUMMARY version, plus non-app `notifier.py` + M0–M5. Working tree clean.
- **Update-pill requirement:** verified `src/updater.py` is present at tag `v1.5.8`, so existing 1.5.8 installs already have the in-app checker → they will detect a published v1.6.0 stable release and show the header **UPDATE AVAILABLE** pill. Repo target `rstamps01/ps-deploy-report` is correct.
- **QA decisions (user):** Linux = run-from-source only; deliver both a checklist doc AND automated tests; execution is CI-only for now; validate the pill via a staged (mocked) dry-run before the real tag; online-only update check is acceptable (documented).
- **Delivered:** `docs/development/QA-TEST-PLAN.md` (cross-OS matrix, 1.6.0 functional cases, update-pill §6, caveats, sign-off checklist); `tests/test_update_release_readiness.py` (staged 1.5.8→1.6.0 dry-run with real v1.6.0 asset names + non-semver-tag handling + dual-mac-DMG arch caveat pinned); new `qa-cross-os` CI job (functional subset on ubuntu+macOS+windows, cost-gated). Wired into `prepare-release`/`ship-release` + `docs/README.md`.
- **Two documented caveats (non-blocking):** (1) air-gapped machines never see the pill (by design); (2) a shipped 1.5.8 client links the first mac DMG, so an Intel user may get the arm64 link — follow-up: make `extract_download_urls` arch-aware for 1.6.0+ clients.
- **Still paused:** actual 1.6.0 ship (merge→tag→release) + branch-protection policy await approval; ship is now gated behind this QA phase.

### 2026-07-31 — M5 release hardening
- **Blocking release gates (§5):** removed `continue-on-error` from `build-release.yml` quality-gate + test jobs; `build` now `needs: [quality-gate, test]`, so artifacts only build after gates pass. Updated `release-packaging-12.mdc` to match (no more "does not block"). **Rationale:** a release must never ship un-gated artifacts; branch protection keeps `main` green so a proper tag still produces the `.dmg`/`.zip`.
- **Drift fix:** the release-notes step read `RELEASE_NOTES_v*.md` from repo root, but M4 moved them to `docs/releases/`. Workflow now checks `docs/releases/` first, then root, then CHANGELOG.
- **New skills (§18/§28):** `hotfix` (branch off the released tag, minimal failing-first fix, patch release, back-merge), `rollback` (re-point "latest" to last good tag — first option on a bad release), `maintain` (Dependabot triage, success comms, config migration). Indexed in `CATALOG.md` + `AGENTS.md`; all pass conformance.
- **Project manifest (§30, Phase A portability):** added `.cursor/pipeline.yml` — declarative capability profile (commands, version locations, coverage floor, artifacts, doc surfaces, notification channels, tracking files, autonomy budgets) so skills read config instead of hardcoding. Python adapter instance; schema stack-agnostic.
- **1.6.0 release PREP:** wrote `docs/releases/RELEASE_NOTES_v1.6.0.md`. Version already synced to 1.6.0; latest tag is `v1.5.8`. **Paused:** the actual merge→tag→release is a destructive/approval-gated action (PM guardrail) — awaiting explicit go-ahead.
- **Open decisions surfaced:** (a) ship `1.6.0` now? (b) branch-protection policy on `main` (SEC-2) — interacts with the direct `develop→main` merge release flow.

### 2026-07-31 — Prior-plan reconciliation + approved deletion batch
- Reconciled 173 prior Cursor plans → `docs/PLANS-INDEX.md` (this-repo: 82 shipped-stale, 13 superseded/empty, 4 minor-tail, 4 open; 70 belong to other projects). Commits `cf0a391`.
- **Approver:** user approved the conservative 12-file deletion batch. Deleted from `~/.cursor/plans/` (173 → 161); `pywebview_native_window` retained by design.
- Promoted 2 genuinely-open in-scope items to the roadmap: **SEC-2** (branch protection on `main`), **OPS-1** (Windows netsh portproxy remote access).

### 2026-07-31 — M4 tracking & docs consolidation (`c89172d`, pushed)
- Recovered from a tool-backend outage: the pre-outage chained move command had actually executed (errors were false negatives). Verified real repo state before proceeding.
- Roadmap restructured: `TODO-ROADMAP.md` trimmed 400→~260 lines (narrative header stripped, work-item state machine added), ~160 lines of Done history → `docs/ROADMAP-ARCHIVE.md`.
- CHANGELOG split: v1.5.0+ live; v1.4.7↓ → `docs/CHANGELOG-ARCHIVE.md`. Release notes → `docs/releases/`. Added `AGENTIC-CICD-PIPELINE.md` (master doc) + `PIPELINE-METRICS.md` + `PLANS-INDEX.md` (scaffold). `docs/README.md` re-indexed (0 dangling links).
- Hygiene: `.archive/` untracked + gitignored; `logs/*.out`, `.cursor/settings.json` gitignored; `scripts/clean-workspace.sh` added; workspace file renamed.
- **Docs-accuracy audit:** fixed `.vscode/README.md` workspace name, marked CHANGELOG `[1.6.0]` as **Unreleased** (no `v1.6.0` tag exists), updated `REPO-STRUCTURE.md` status to "applied". In-app docs-viewer paths + packaging spec verified intact after moves.
- **Open:** full prior-plan reconciliation (174 plan files) running via subagent → `PLANS-INDEX.md`; deletion batch will be surfaced for approval before any plan file is removed.

### 2026-07-31 — M3 orchestration in progress
- notifier.py + tests green (20/20); `notifications:` config + README/rule docs added.
- Skills authored: `remediate-failure`, `deliver-autonomously`, `project-manager`; global `~/.cursor/pm/projects.md` seeded.
- Next: governance (flaky marker + budgets), CATALOG/AGENTS update, M3 gate + commit.

### 2026-07-31 — M2 complete (`724d1a7`)
- 11 lifecycle skills + `CATALOG.md` + `scripts/check-skill-conformance.py` wired into CI; all skills conform. Pushed to `origin/develop`.

### 2026-07-31 — M1 complete
- Rules reconciled (coverage 60, canonical version, `agentic-workflow-16`, `repo-structure-17`); `AGENTS.md`, hooks (`guard-git.sh`), GitHub scaffolding, `REPO-STRUCTURE.md`. Pushed.

### 2026-07-31 — M0 baseline
- Segmented 1.6.0 work onto `develop`; `docs/PROJECT-STATUS.md` snapshot; green gate recorded (1582 unit tests). Pushed.

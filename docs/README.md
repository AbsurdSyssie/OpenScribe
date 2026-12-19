# OpenScribe documentation

This index distinguishes maintained current references from implemented design history, future roadmaps, and dated evidence. When documentation and implementation disagree, use the repository rules in [`AGENTS.md`](../AGENTS.md): migrations/constraints, implemented services/routes, focused tests, and runtime configuration take precedence over prose.

The [documentation inventory](documentation-inventory.md) lists documents by app area, including local and historical files, and defines the factual and writing review steps. The [18 October documentation review](reviews/documentation-review-2026-10-18.md) records corrections, sources, coverage, and limits.

## Maintained current references

These documents are maintained as descriptions of implemented behavior or an explicitly identified compatibility boundary.

### Setup, operations, and engineering

| Area | Reference |
| --- | --- |
| Local development | [setup.md](setup.md) |
| Local evaluator demo | [local-demo.md](local-demo.md) |
| Persistent single-host Docker runtime | [docker.md](docker.md) |
| Cloudflare overnight homepage gate | [cloudflare-overnight.md](cloudflare-overnight.md) |
| Environment variables | [environment.md](environment.md) |
| Licence, source offer, browser asset notices, and shipped-data attribution | [`LICENSE`](../LICENSE), [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md), and the bundled [medication vocabulary notice](../app/redaction/NOTICE.md) |
| Test strategy | [testing.md](testing.md) |
| Database test behavior | [dbtesting.md](dbtesting.md) |
| Persistence architecture | [DatabasePlan.md](DatabasePlan.md) |
| Frontend styling architecture | [styling_condensation_plan.md](styling_condensation_plan.md) |
| Visual design system and current surface differences | [`DESIGN.md`](../DESIGN.md) |
| Frontend roadmap and current-runtime boundary | [frontend-roadmap.md](frontend-roadmap.md) |
| Current focused backlog | [feature_todo.md](feature_todo.md) |
| Contributor rules | [`AGENTS.md`](../AGENTS.md); [`brief.md`](../brief.md) is a contributor brief, not an operational source of truth. |

### Security, identity, and API

| Area | Reference |
| --- | --- |
| Authentication and access control | [auth.md](auth.md) |
| NHS Care Identity (CIS2) deployment | [cis2.md](cis2.md) |
| Account recovery | [account_recovery_brief.md](account_recovery_brief.md) |
| Security model | [security.md](security.md) |
| Clinical safety | [SAFETY.md](../SAFETY.md) |
| Cookies and browser-storage inventory | [cookies-browser-storage.md](cookies-browser-storage.md) |
| Operator legal content and retention | [security.md#operator-legal-content](security.md#operator-legal-content) |
| XSS probe and focused checks | [security-xss.md](security-xss.md) |
| MFA secret encryption and compatibility | [mfa-secret-encryption.md](mfa-secret-encryption.md) |
| JSON API behavior | [api.md](api.md) |
| DEK/KEK architecture and production hardening | [dek-kek-production-plan.md](dek-kek-production-plan.md) |

### User workspace and content workflows

| Area | Reference |
| --- | --- |
| Permanent user workspace | [workspace.md](workspace.md) |
| User-workspace migration history and legacy `/home` redirects | [home_brief.md](home_brief.md) |
| Scribe workspace summary | [transcribe_brief.md](transcribe_brief.md) |
| Transcript capture contracts and remaining roadmap | [transcript-capture.md](transcript-capture.md) |
| Redaction medicines list maintenance | [updating-redaction-medicines.md](updating-redaction-medicines.md) |
| Telehealth physical device, crash-recovery and release-validation procedure | [telehealth-crash-walkthrough.md](telehealth-crash-walkthrough.md) |
| Template-suggestion preference | [template-suggestion-preference.md](template-suggestion-preference.md) |
| Consultation-splitting preference rollout and partial recovery | [consultation-splitting-preference.md](consultation-splitting-preference.md) |
| Deepgram streaming and live chunked STT | [live_stt.md](live_stt.md) |
| Working note implementation contract/history | [working_note_implementation.md](working_note_implementation.md) |
| Structured EMIS notes | [emis-roadmap.md](emis-roadmap.md) |
| Smart Phrase editor behavior | [editor-smart-phrases.md](editor-smart-phrases.md) |
| Library import/export | [template_io_plan.md](template_io_plan.md) |
| Hallucination check | [hallucination-check-design.md](hallucination-check-design.md) |
| Scribe browser-test roadmap | [transcribe-playwright-checklist.md](transcribe-playwright-checklist.md) |

### Provider and administration

| Area | Reference |
| --- | --- |
| STT provider configuration | [stt-config.md](stt-config.md) |
| LLM provider configuration | [llm-providers.md](llm-providers.md) |
| Gemini Enterprise deployment | [gemini-enterprise-setup.md](gemini-enterprise-setup.md) |
| Provider credential lifecycle design history/current rules | [provider-credential-combined-flow-plan.md](provider-credential-combined-flow-plan.md) |
| Canonical admin workspace map | [admin_workspace_function_map.md](admin_workspace_function_map.md) |
| System-administrator brief | [admin_brief.md](admin_brief.md) |
| Admin Usage reporting | [usage_tab.md](usage_tab.md) |
| Role-based product tutorials | [tutorials/README.md](tutorials/README.md) |

A maintained document can contain an explicitly labelled compatibility note, implemented design history, or remaining-work section. Unlabelled current-behavior claims should match code, tests, migrations, and configuration.

## Historical design records

These files are retained to explain original sequencing or design reasoning and are not active backlog/schema/runtime contracts:

- [goals.md](goals.md) — original project phases;
- [dbroadmap.md](dbroadmap.md) — early vertical-slice roadmap;
- [at-rest-encryption-plan.md](at-rest-encryption-plan.md) — implemented encryption rollout history.

Other files whose names contain `roadmap`, `plan`, `brief`, `todo`, or `design` must state their status at the top. The filename alone no longer determines whether the file is current; use this index and its status section.

## Engineering review records

- [Owner generation trace merge review — 12 November 2026](reviews/owner-generation-trace-merge-review-2026-11-12.md) records the branch revisions, delegated review scope, asset integration fixes, and pending verification before a final merge decision.
- [Telehealth final merge review — 8–9 November 2026](reviews/telehealth-final-merge-review-2026-11-08.md) records the final branch comparison, recovery fixes, independent re-review and regression verification before the merge decision.
- [Telehealth merge review — 7 November 2026](reviews/telehealth-merge-review-2026-11-07.md) records branch review findings, bounded remediation, verification, and the subsequent partial-salvage work following the maintainer's lifecycle decision.
- [Discovered issues remediation and regression review — 19 October 2026](reviews/discovered-issues-remediation-2026-10-19.md) records issue dispositions, bounded fixes, regression verification, and remaining policy/deployment work.
- [Documentation review — 18 October 2026](reviews/documentation-review-2026-10-18.md) records factual corrections, writing review, and verification limits against the [functional inventory](documentation-inventory.md).
- [Generation-stage logging, efficiency and token review — 16 October 2026](reviews/generation-stage-cost-logging-review-2026-10-16.md) covers STT, source preparation, ordinary and split generation, recovery and checking, with bounded remediation and remaining cost/transport decisions.
- [Note generation pipeline review — 16 October 2026](reviews/note-generation-pipeline-review-2026-10-16.md) records the generation sequence, information boundaries, logging, failure handling, and a prioritized follow-up backlog at the inspected commit. It is a dated assessment, not an implementation plan or current runtime contract. Actionable findings are also tracked in [`DISCOVERED_ISSUES.md`](../DISCOVERED_ISSUES.md).

## Accessibility evidence

The [human testing guide](accessibility/human-testing-guide.md) is a maintained procedure for accessibility reviewers, not an assessment result.

The [admin WCAG review — 24 October 2026](accessibility/admin-review-2026-10-24.md) records source findings, isolated synthetic browser checks, remediation priorities, and remaining human checks for the admin workspace.

The [admin accessibility remediation — 25 October 2026](accessibility/admin-verification-2026-10-25.md) records the subsequent implementation and focused regression verification. It supplements the original assessment rather than replacing its findings or claiming complete conformance.

Dated local records include the [WCAG 2.2 A/AA manual checklist](accessibility/wcag-2.2-manual-checklist-2026-10-15.md), [interactive browser assessment](accessibility/interactive-browser-assessment-2026-10-15.md), [15 October evidence handoff manifest](accessibility/evidence-manifest-2026-10-15.md), [16 October WCAG evidence summary](accessibility/evidence-summary-2026-10-16.md), [16 October Scribe Guide verification](accessibility/scribe-guide-verification-2026-10-16.md), and [18 October Help verification](accessibility/help-verification-2026-10-18.md). These records do not establish current conformance. The 15 October record preserves findings from before remediation alongside separate verification after fixes. Preserve dated reports and add later assessments. The legal documentation destination remains to be confirmed in the manifest.

## Release evidence

The [consultation-splitting Phase 10 release evidence](consultation-splitting-release-evidence-2026-09-10.md) records validation on 10 September 2026. Use [consultation-splitting-preference.md](consultation-splitting-preference.md) for the current contract; preserve the release record as dated evidence.

## Compliance evidence

Files under [`Compliance/`](Compliance/) and dated `security-evidence/` directories are assessment records captured at a point in time. Preserve them as evidence snapshots. Do not rewrite an old result merely because current code changed; add a newer assessment/remediation record with the commit/environment identified.

## Documentation maintenance

For behavior changes:

1. update the closest maintained current reference;
2. update the corresponding section in repository [`README.md`](../README.md) when entry points, setup, deployment, or user-facing routes change;
3. mark compatibility, implemented history, and remaining work explicitly;
4. use repository-relative links only;
5. update `app/api_route_audit.py` when `/api/v1` routes change;
6. update `.env.example`, Compose mapping, and [environment.md](environment.md) together for runtime setting changes;
7. do not copy secrets, transcript-derived content, provider responses, or private deployment paths into documentation;
8. run `python .github/scripts/check-operational-docs.py`.

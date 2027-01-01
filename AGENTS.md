# AGENTS.md — EchoGraph

## Verified development gate

Both independent scheduled preflights were verified on December 24, 2026: [EchoGraph evidence](https://github.com/rishabhp0125/echo-graph/issues/1#issuecomment-8022921874) and [toolchain CI](https://github.com/rishabhp0125/echo-graph/actions/runs/51518315556); [ChronicleGate evidence](https://github.com/rishabhp0125/chronicle-gate/issues/1#issuecomment-8022460967) and [toolchain CI](https://github.com/rishabhp0125/chronicle-gate/actions/runs/51518522081). Rishabh Prasad explicitly authorized autonomous implementation on December 24 conditional on both passes. This authorization takes effect only after this setup-only unlock change passes required CI and is merged to main, and while both preflights remain valid. No paid services, hosting expenditure, deployments or other provisioning are authorized by this change.

Read this file at every session. If either independently verified setup pass is invalidated, stop feature work and report; resume only when evidence is restored. An automation starting, a proposed roadmap date arriving, or an unchecked task is not authorization. All below guardrails remain binding.

## Source of truth

- EchoGraph scope and approved decisions: `docs/PRODUCT_SPEC.md` (1–41).
- Architecture and zero-cost profiles: `docs/ARCHITECTURE.md`.
- Milestones, dependencies and issue-sized work: `docs/ROADMAP.md`.
- What completion actually means: `docs/ACCEPTANCE.md`.
- Execution, review, subagents and recurring run rules: `docs/WORKFLOW.md`.

Keep EchoGraph separate from ChronicleGate: separate repository, issue backlog, worktree/session, and deployment. Cross-project shared hosting budget is $0; changes affecting both require coordination. Do not import assumptions from another project.

## Rules for subsequent authorized implementation

- Choose the smallest next approved task and preserve the agreed feature priorities. Assign separate writable scopes to subagents, preferably different branches/worktrees. One integrator owns shared contracts/migrations.
- Start from current repository state; inspect open issues/PRs; do not duplicate completed or in-flight work. Do not overwrite or destroy existing user changes. Report blockers, missing access, and local limitations, not imaginary progress.
- Prefer written interfaces and isolated components; implement and test authorization at the server before exposing access. Every record, vector lookup, graph traversal, cache entry, job, file access, assistant tool call, and export must obey workspace/share access.
- Never place recordings, secrets, API keys, environment files, provider tokens, private test outputs, user identifiers, or nonredistributable datasets in public Git history. Maintain dataset provenance, recording-level authorization, licensing, allowed purposes, and train/eval splits.
- Use only existing authorized audio material. Do not fetch protected music from external sources, reproduce protected music without uploaded files or authorized library access, reconstruct missing portions, or compose original music directly. Use isolated feature extraction/analysis, no generation of replacement recordings, and no training from user content absent explicit opt-in. No automatic sharing, publication, or irreversible edits.
- No paid resources, billable plans, unapproved trials requiring a payment commitment, or upgrades. Verify provider limits and shared quotas first. If zero-cost resources cannot support a requirement, downscope demo workload transparently, retain optional local path, and ask prior to incurring any cost.
- The public demo must use permission-cleared material and genuine retrieval/analysis, not fake metrics or results. Mark incomplete, optional, local-only, and unverified features accurately.
- Test new behavior and migrations; capture actual command results, including omitted tests or failures. Never claim deployment, model accuracy, latency, quota compliance, or scheduled unattended execution was verified unless actually verified.
- Make small, meaningful commits only when actual changes exist. No fabricated contribution dates, fake commits, empty commits for streaks, invented benchmarks, or impersonation. Attribute material AI-generated work honestly in README/project documentation and commit/PR descriptions as appropriate. Keep secrets and personal content out of logs.
- Feature work is not approved just because a scheduled job runs. Once authorized, a scheduled job may implement an approved issue, test it, commit genuine work, open or update a PR if permission allows, and report status. It must stop on missing credentials, paid-resource risk, uncertain license/data rights, unresolved cross-branch conflicts, or destructive action.

## Completion reporting

Report issue, branch, commit identifiers, PR if opened, files changed, tests (pass/fail/not run), known limitations, next task, and any decision needed. If nothing changed, state that candidly. No automated merge of unsafe or unverified changes. Follow the actual repository branch policy and required reviews.

## Owner-approved dual-agent coordination (Jan 1, 2027)

Claude Code is a separate implementation team, with the existing Codex lead as integrator and owner of shared contracts, migrations, authorization, deployment readiness and release. Current Claude reservation: [#96](https://github.com/rishabhp0125/echo-graph/issues/96). This is not a roadmap or cadence change. Read CLAUDE.md for the shared collaboration protocol. Both teams must check open issue/PR ownership and exact path claims at start and before writes; do not duplicate or overwrite reserved work or other branches. Use issue-linked isolated branches, explicit handoffs, truthful test evidence and required CI at matching head. Codex reviews and integrates only safe verified changes under existing protection; Claude leaves PRs for review, no self-merge. Do not take over a stalled Claude reservation without owner approval. The first 48 hours are a trial starting at first documented implementation session; report actual throughput and only observed limits. No extra paid usage, no credits, $0 combined hosting, no new live/cloud permissions. All existing setup, security, release and acceptance safeguards remain.

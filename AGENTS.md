# AGENTS.md — EchoGraph

## SETUP ONLY: hard gate

The owner approved the design and preparation of independent workspaces, repositories, planning documentation, workflows, and automation verification. **Do not implement any product feature, add application dependencies, provision hosting, begin training, upload music, or start feature commits until explicit authorization from the owner or designated lead confirms the setup has been completed and verified.** An automation starting, a proposed roadmap date arriving, or an unchecked task is not authorization. While locked, only perform setup work that the owner requested and report any blocker. Read this file at the start of every session. Do not remove this gate on your own.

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

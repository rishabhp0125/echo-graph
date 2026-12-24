# Development & unattended workflow

This repository is isolated from ChronicleGate. Implementation may proceed only after the verified unlock PR merges and both current scheduled preflights remain valid. See [setup verification](SETUP_STATUS.md); no costs or external audio fetching.

## Repository policy

- A public monorepo with an actual planning-only initial commit; thereafter feature branches named `feature/eg-<id>-short-name`, bugfixes similarly and docs/scaffold maintenance on separate branches. Preserve main as integrated verified state; follow actual branch protection and use PRs. Never conceal generated work or fabricate contribution dates, empty streak commits, or unreviewed test claims.
- Translate approved backlog labels in ROADMAP.md to real GitHub Issues once repository permissions are verified. An issue records owner, dependencies, acceptance criteria, files/components assigned, sensitive-data constraints, and test plan. Update actual issue status/PR/commit after completion; leave blocked work identified.
- Before editing, inspect branch/current commit, latest main, clean worktree and open/in-flight tasks. Preserve user modifications. Never use destructive reset, force-push, delete shared branches or overwrite user history.
- Use short truthful commits (e.g. `docs: define EchoGraph architecture`, later `feat(search): implement bounded query reranking`); only commit meaningful, tested or explicitly marked WIP changes. Record AI-generated implementation contribution accurately in relevant commit/PR/README. Do not claim that Rishabh independently coded AI-written files.
- PR description: scope, approved decision/issue, changed files and rationale, security/privacy/data rights, test commands+results, known limitations, cost impact and screenshots or metrics if actually measured.
- CI will eventually run lint/unit/integration/model-regression/e2e and dependency checks appropriate to changes; deployment only on verified quality gates and within quota. Do not call a placeholder workflow an implemented check.

## Lead and subagents (each session, not continuous)

Lead coordinates task choice, contracts and integration. Spawn subagents only within available concurrency and tool permissions, with explicit narrow tasks and distinct writable module ranges/worktrees. Roles: backend (auth, data, APIs), frontend (UI), audio/ML retrieval specialist (features, alignment, embeddings, evaluation), QA/infrastructure (isolation tests, provider limits, test evidence). Do not let two agents edit the same files concurrently. One integrator handles shared schemas, dependencies, and merge conflicts. Have a reviewer verify evidence and rights/permission handling before landing substantive changes.

Subagents must follow AGENTS.md, have no authority to alter budget or scope, install paid services, publish private data, or approve their own unverified claims. Return scoped diff summary, tests, issues, and risks. Lead reviews, integrates only verified scope, runs relevant tests, then commits/opens a PR if permission and authorization allow.

## Recurring development run (after explicit gate release)

Daily dedicated existing-chat automation, independent of ChronicleGate. An agent should:

1. Resolve the exact repository/branch and current approved specification; check setup gate and latest issues/PRs. If locked, perform only requested setup verification and report.
2. Verify tools, repository/environment access, no unintended changes, and zero-cost constraints. If unable to access GitHub, compute, credentials or authorized audio, stop affected work and report.
3. Choose one appropriately scoped, unblocked roadmap issue. Create a feature branch, write a concise plan and acceptance tests; delegate when supported.
4. Implement only approved scope; do not fetch protected audio or create replacement music. Use test fixtures only with clearly authorized material; respect workspace roles and metadata.
5. Run relevant tests and benchmark commands. Report failures and omitted/blocked tests. Do not advance to a deployment if critical checks fail.
6. Make actual meaningful commit(s) with current real authorship/date; open/update PR if possible; review and follow protection. Do not claim remote success before confirming actual remote receipt. Update issue progress and roadmap notes.
7. Send concise report: repository URL/branch, issue, actual changes, commit/PR, completed tests with outcomes, actual deployment status if applicable, free usage/constraints, blockers, next action. If nothing changed, report no commit honestly.
8. Stop on ambiguous permission, cost, cross-user data risk, destructive action, major product change, or request for private credentials. Ask the owner/lead rather than improvise.

Automation is periodic, not continuously coding. A schedule alone does not guarantee execution, tool availability, write permission, cloud environment or runtime while the user's computer is offline. The setup-only verification should confirm a scheduled executor can read the correct repo and AGENTS.md, access a permitted workspace, inspect expected files, and report actual observed results; use an explicitly authorized planning-only write test only if needed. No product implementation until the verified unlock PR merges and both setup preflights remain valid. Preserve separate chats and repo-scoped instructions. No unapproved charges and no false commits.

# EchoGraph

**Intelligent Musical Memory & Version Control**

EchoGraph is a planned music intelligence workspace for finding, analyzing, and understanding the evolution of musicians' authorized recordings. It combines a searchable audio archive, non-destructive recording version history, musical comparison, relationship graphs, and optional grounded AI assistance.

> **Current status: setup verified; implementation authorized upon merge of the verified unlock PR. No feature implementation or deployment yet.** This repository contains approved product decisions and development planning, not a working application or deployed service. Do not represent planned capabilities as shipped.

## Intended experience

- Search recordings by humming, playing a phrase, text, metadata, or an existing audio segment.
- Compare authorized performances across changes in tempo, tonic, phrasing, and structure.
- Maintain creative branches, versions, milestones, and timestamp-based annotations.
- Discover and confirm related motifs across recordings.
- Use individual and collaborative workspaces, with recordings private by default.
- Offer a bounded public demo using permission-cleared recordings and actual retrieval and comparison, not fabricated results.

The product is universal across musical styles, with additional support for Indian music (Sa-relative pitch representations, tonic candidates, continuous pitch transitions, and optional raag/taal annotations).

## Specifications

- [Product specification (41 decisions)](docs/PRODUCT_SPEC.md)
- [Architecture and deployment](docs/ARCHITECTURE.md)
- [Development roadmap and issue-sized tasks](docs/ROADMAP.md)
- [Acceptance criteria](docs/ACCEPTANCE.md)
- [Development workflow](docs/WORKFLOW.md)
- [Agent instructions](AGENTS.md)

## Constraints and attribution

- $0 combined hosting budget with ChronicleGate; no purchases, paid upgrades, subscriptions, or metered services without explicit approval.
- Only use authorized audio and data. No external fetching of protected music; no unauthorized redistribution or model training. Original recordings are preserved subject to user-directed deletion.
- Public demos must use synthetic nonmusical test data or appropriately permission-cleared audio; demo visitors' raw queries are private and temporary.
- This is an AI-assisted development project directed by Rishabh Prasad. Development agents are to acknowledge substantive AI implementation contributions accurately; neither the README nor commit history may imply independent human coding where it did not occur.

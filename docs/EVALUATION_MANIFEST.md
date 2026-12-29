# Evaluation manifest validation (EG-05 foundation)

The evaluation corpus must be made from permission-cleared existing recordings.
The validator accepts metadata only and does not fetch, create, upload, alter or
redistribute music. No genuine recordings or rights evidence are included with
this change. There is not yet a populated corpus or a measured retrieval score.

An authorized steward maintains a private JSON array outside this public
repository. Use a stable opaque identifier rather than a name, path, URL,
credential or private recording title. Canonical group labels must identify the
same musical idea or performer consistently across all records, including
different performances and transformations. The strict initial split policy
holds out both idea and performer groups; if a small dataset cannot satisfy it,
retain the limitation instead of weakening the split silently.

Each row has the following exact fields:

| Field | Meaning |
|---|---|
| `record_id` | Unique opaque recording ID |
| `performer_group`, `idea_group` | Canonical opaque group IDs (required) |
| `recorded_on`, `rights_reviewed_on` | Actual dates in YYYY-MM-DD form |
| `authorization_status` | Must be `confirmed` after independent review |
| `permission_basis` | `explicit_consent`, `verified_license`, or `verified_public_domain` (verify recording and composition rights separately where applicable) |
| `rights_evidence_id` | Reference to private rights evidence; not a URL or a copy of evidence |
| `allowed_uses` | Explicit nonempty array chosen from `private_analysis`, `evaluation`, `training`, `demo`, `sharing` |
| `distribution` | `private`, `restricted`, or `public`; retain detailed restrictions in the private evidence record |
| `transform_allowed` | Boolean; explicit authority for controlled changes to authorized audio |
| `source_record_id` | Null for an original, otherwise the parent record ID in the manifest |
| `transformation` | `original`, `retime`, `transpose`, or `retime_transpose` |
| `split` | `train`, `validation`, `test`, or `demo` |

Identifiers must be 1–64 ASCII letters, digits, underscores or hyphens, starting
with a letter or digit. This does not itself guarantee that IDs contain no
personal data; the steward must choose truly opaque labels. Unknown, missing,
pending or revoked permissions are rejected; training requires explicit
training permission. A demo additionally requires explicit sharing permission
and public distribution. Derivatives retain their source's groups and split,
cannot expand the source's recorded rights, and require the source's explicit
transformation permission. Parent chains must exist and be acyclic.

Use the private metadata through `echograph.evaluation_manifest.validate_manifest`
from the backend environment. Select a split and purpose using the returned
`records_for(purpose, split=...)` method; evaluation selection cannot include the
training split, or vice versa. Keep selected metadata and detailed evidence
private. The validator is not an upload API or an authorization system: callers
must independently establish current actual rights, including attribution,
specific allowed purposes, transformation permission, redistribution,
revocations, restrictions, and workspace authorization before access. Store
controlled transformation parameters privately for reproducibility.

Verify the metadata-only checks from `backend`:

```sh
python -m unittest discover -s tests -p 'test_evaluation_manifest.py' -v
```

Remaining EG-05 work: obtain authorized existing recordings, curate canonical
groups and actual reviewed rights, build the split, annotate genuine partial
and unrelated queries and alignment references, and record actual sample counts
and the reproducible evaluation results specified in [ACCEPTANCE.md](ACCEPTANCE.md).
No benchmark or public demo readiness can be inferred from the validator tests.

## Offline retrieval metric protocol (EG-05/06/07 foundation)

Use `echograph.evaluation_metrics.evaluate_rankings(manifest_payload,
protocol_payload, results_payload)` with three already-parsed private JSON
documents. The function reruns manifest validation and performs only metric
arithmetic. It does not read recordings, run a model, produce labels, validate
licenses or access a provider. Retain actual model/configuration, query
generation and transformation provenance, timing methodology and adjudication
notes in the steward's private records. IDs are opaque (the same restrictions
as above), never paths, names or credentials.

Define and freeze a protocol **before** executing retrieval:

- `split`: `validation` or `test` only, with evaluation permission for every
  participating record. Canonical idea and performer groups remain held out
  across splits; query/corpus groups may intentionally correspond within a
  split.
- `k`: integer requested depth, from 1 through the smaller of 100 and corpus size.
- `corpus_ids`: nonempty array of distinct record IDs in the selected split.
- `queries`: nonempty array of objects with exact fields `query_id`,
  `judgment_evidence_id`, `relevant_ids` and `nonrelevant_ids`. The query must
  be an eligible record distinct from all corpus members; a controlled
  derivative may be used if separately authorized and recorded in the
  manifest. The evidence ID refers to the steward's actual, independent
  adjudication; it is not a copy of evidence. Positive and negative arrays
  must be disjoint and together enumerate the whole fixed corpus. An unrelated
  query has no positive IDs. Partial/uncertain judgments do not meet this
  initial exhaustive protocol; resolve them before running or report the
  limitation. Do not derive ground truth from group labels or model outputs.

Record a results object with exact fields `config_id` (opaque ID linking to
the actual private model/config manifest and run conditions) and `attempts`.
Every attempt has the exact fields `query_id`, `status`, `ranked_ids` and
`latency_ms`. Exactly one attempt per protocol query is required: no omitted
failures, replacement queries, or silent retries. A `ranked` status has a
nonempty list of distinct corpus IDs in observed rank order, at most K.
`abstained` and `failed` require empty lists; record true failures separately
from genuine no-match abstentions. Timing is an observed finite nonnegative
number in milliseconds or null if not recorded (maximum one day per attempt).
No fabricated timing; measure comparable end-to-end retrieval attempts using
the same timing method, including cold starts if appropriate.

The resulting immutable aggregate includes corpus/query and per-status counts.
Recall@K is hits divided by all adjudicated positives, Precision@K is hits
divided by K (even if fewer results are returned), and MRR@K is reciprocal rank
of the first relevant candidate (zero for miss). Each is a macro average
over queries with at least one relevant candidate, including zero scores for
abstentions and failures. A negative-only protocol returns null for these
three metrics. On negative queries, separately report false-return and
abstention rates over **all** negative queries (including failures), or null
if none exist. Failures are not credited as correct abstentions. The latency
count is always reported; mean and nearest-rank p95 are null unless every
attempt is measured. The aggregate does not enumerate record identifiers.

Bounds: 10,000 manifest records, 2,000 corpus members, 500 queries, 100,000
pairwise judgments, top 100 rankings. These limits constrain this offline
foundation; they do not authorize production infrastructure. Keep inputs and
private outputs out of Git and do not disclose group-level results that could
identify a person. This API does not replace a real retrieval harness:
callers must run the actual approved model, preserve ordered observed output,
record all attempts, and establish current rights independently. Structural
validation cannot authenticate judgments, consent, model provenance or latency.

Verify both metadata and metric unit tests from `backend`:

```sh
python -m unittest discover -s tests -p 'test_evaluation*.py' -v
```

The tests use abstract identifiers and arithmetic only. They do not constitute
a populated evaluation dataset, measured musical accuracy, alignment error, or
robustness evidence. Actual evaluation and release acceptance remain blocked
on rights-cleared audio, reviewed correspondence judgments and reproducible
retrieval execution.

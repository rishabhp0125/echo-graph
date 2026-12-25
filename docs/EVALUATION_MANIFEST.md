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

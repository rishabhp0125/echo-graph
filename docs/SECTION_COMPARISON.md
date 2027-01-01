# Section comparison (EG-11, issue #96)

AI-assisted (Claude Code). `sparse-pitch-sections-v1` is an internal engine beside the existing `sparse-pitch-local-v1` alignment. **It is not wired into any API or screen**, and it has not been evaluated on recordings.

## What it does

Code: [section_alignment.py](../backend/echograph/section_alignment.py) (dynamic programming) and [section_comparison.py](../backend/echograph/section_comparison.py) (evidence and gates).

1. **Alignment.** Smith–Waterman local alignment over the 0.5 s absolute-pitch observations, with "hold" moves that let one observation match two equal ones. This supports local tempo ratios from 0.5 to 2. A hold cannot absorb differing material.
2. **Sections.** Repeated passes find further correspondences. A passage may recur on one side (`repeated_in_candidate`, `repeated_in_source`) but is never reported twice on both. Runs of three or more unsupported steps split a section.
3. **Chance reference.** The same alignment is run against the candidate reversed, pitch-mirrored, and both. These keep step sizes and held values but destroy real correspondence. A section must score more than 1.5 times the best decoy score, unless it covers at least 90% of the shorter input with at least 95% agreement (symmetric material matches its own decoys).
4. **Other gates.** A minimum number of distinct matched observations that grows with input size, 80% agreement, 60% observed frames, three pitch levels and four changes.
5. **Evidence.** Per section: time spans, offset, time scale and its sampling resolution, coverage, agreement, pitch error, mismatch/skip/hold counts, score, `ambiguous`, `out_of_order` and a two-level `evidence_level`. Across sections: unmatched spans with a reason, and `possible_insertion` / `possible_deletion` / `possible_substitution`.

The same inputs always give the same output. Swapping source and candidate can break ties differently.

## Bounds

At most 600 observations per side, 8 sections, 24 search rounds and 5.4 million dynamic-programming cells (three 360,000-cell passes are the chance reference). `search_truncated` means more sections may exist; unmatched spans and changes are then withheld.

## Numerical evaluation

Reproduce from `backend/`:

```bash
python tests/section_benchmark.py 1000000
```

These are seeded synthetic numbers, 200 trials per row. **They are not musical accuracy, and no rights-cleared recordings were available.** The 1.5 margin was chosen on seed base 7000; the rows below are from seed base 1000000, run once after that choice. Counts are pairs reporting any match out of 200: v1 / sections-v1.

| Unrelated pairs (false matches) | length 30 | length 120 | length 600 |
|---|---|---|---|
| Independent values, 24 levels | 0 / 0 | 0 / 0 | not run |
| Independent values, 8 levels | 2 / 0 | 24 / 0 | not run |
| Stepwise, 13 levels | 17 / 4 | 64 / 2 | not run |
| Stepwise, 7 levels, held | 18 / 2 | 41 / 11 | 27 / 7 |

| Planted 40-observation passage (detection) | 24 levels | 13-level stepwise |
|---|---|---|
| Unchanged | 200 / 200 | 200 / 200 |
| ±30 cent jitter | 200 / 200 | 200 / 200 |
| 15% dropout | 189 / 200 | 189 / 199 |
| Tempo ×1.25 | 200 / 200 | 200 / 200 |
| Tempo ×0.75 | 0 / 200 | 3 / 194 |
| Tempo ×1.5, 10% dropout, ±20 cent jitter | 0 / 200 | 1 / 200 |

Detection counts only whether anything was reported, not whether the spans were correct. Span placement is covered by a few unit tests, not measured.

One timing observation on the development container (Python 3.13): about 0.4 s for a 600×600 pair. Not a latency guarantee.

## Limitations

- **False matches remain**, up to about 5% in the hardest synthetic row. Do not present a match as proof of relatedness.
- **No transposition support.** A performance in another tonic does not match.
- Section edges can be off by a frame or two where chance values agree.
- Sampling every 0.5 s means fast material is under-sampled; tempo changes on real audio may behave much worse than on these numbers.
- Short or repetitive passages inside long low-variety material may be rejected as indistinguishable from chance.
- `ambiguous` covers only alternatives the repeat search finds, not overlapping shifts inside one section.
- All thresholds are heuristics. Nothing is a calibrated confidence.

## Integration proposal for the Codex lead

No shared contract, route or migration was changed.

- Entry point `compare_result_sections(source_payload, candidate_payload)` takes the same stored v1 payloads as `align_authorized_results`.
- It must run inside the existing pattern in `comparison_service.compare_recordings`: authorized pair read, compute, re-read, and discard everything if either job changed.
- Suggested: a separate opt-in route (for example `.../compare/{candidate_id}/sections`) with its own strict response model mirroring `SectionComparison`, leaving the v1 response unchanged.
- Decide whether about 0.4 s of pure-Python CPU per request is acceptable on the hosted profile, or whether it belongs in a job.
- Passage search still ranks with v1; changing that is a separate decision.

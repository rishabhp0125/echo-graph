# Section comparison (EG-11, issue #96)

AI-assisted (Claude Code). `sparse-pitch-sections-v1` is an internal engine beside the existing `sparse-pitch-local-v1` alignment. **It is not wired into any API or screen**, and it has not been evaluated on recordings.

## What it does

Code: [section_alignment.py](../backend/echograph/section_alignment.py) (dynamic programming) and [section_comparison.py](../backend/echograph/section_comparison.py) (evidence and gates).

1. **Alignment.** Smith–Waterman local alignment over the 0.5 s absolute-pitch observations, with "hold" moves that let one observation match two equal ones. This supports local tempo ratios from 0.5 to 2. A hold cannot absorb differing material.
2. **Sections.** Repeated passes find further correspondences. A passage may recur on one side (`repeated_in_candidate`, `repeated_in_source`) but is never reported twice on both. Runs of three or more unsupported steps split a section. A partial overlap of up to three observations with an earlier, stronger section is treated as chance agreement: it is trimmed from the later section, which is then gated again. Only sections with disjoint, ordered ranges form the primary chain. Longer partial overlaps are marked `ambiguous` and `limited`, are not reported as reordered, and no change is reported beside them.
3. **Chance reference.** The same alignment is run against the candidate reversed, pitch-mirrored, and both. These keep step sizes and held values but destroy real correspondence. A section must score more than 1.5 times the best decoy score, unless it covers at least 90% of both inputs with at least 95% agreement (symmetric material matches its own decoys). Such an exception is never labelled `stronger`.
4. **Other gates.** A minimum number of distinct matched observations that grows with input size, 80% agreement, 60% observed frames, three pitch levels and four changes.
5. **Evidence.** Per section: time spans, offset, time scale and its sampling resolution, coverage, agreement, pitch error, mismatch/skip/hold counts, score, `ambiguous`, `out_of_order` and a two-level `evidence_level`. Across sections: unmatched spans with a reason, and `possible_insertion` / `possible_deletion` / `possible_substitution`.

The same inputs always give the same output. Swapping source and candidate can break ties differently.

## Bounds

At most 600 observations per side, 8 sections, 24 search rounds and 5.4 million dynamic-programming cells (three 360,000-cell passes are the chance reference). `search_truncated` means more sections may exist; unmatched spans and changes are then withheld.

## Numerical evaluation

Reproduce from `backend/`:

```bash
python tests/section_benchmark.py 3000000
```

These are seeded synthetic numbers, 200 trials per row. **They are not musical accuracy, and no rights-cleared recordings were available.** The 1.5 margin and the coverage exception were chosen on seed base 7000; the rows below are from seed base 3000000, run once on the final code. Counts are pairs reporting any match out of 200: v1 / sections-v1.

| Unrelated pairs (false matches) | length 30 | length 120 | length 600 |
|---|---|---|---|
| Independent values, 24 levels | 0 / 0 | 0 / 0 | not run |
| Independent values, 8 levels | 3 / 0 | 27 / 0 | not run |
| Stepwise, 13 levels | 12 / 2 | 68 / 3 | not run |
| Stepwise, 7 levels, held | 17 / 1 | 57 / 3 | 40 / 6 |

| Planted 40-observation passage (detection) | 24 levels | 13-level stepwise |
|---|---|---|
| Unchanged | 200 / 200 | 200 / 200 |
| ±30 cent jitter | 200 / 200 | 200 / 200 |
| 15% dropout | 187 / 200 | 187 / 200 |
| Tempo ×1.25 | 200 / 200 | 200 / 200 |
| Tempo ×0.75 | 0 / 200 | 4 / 200 |
| Tempo ×1.5, 10% dropout, ±20 cent jitter | 0 / 200 | 0 / 200 |

In 7-level held stepwise material, a planted passage was detected as follows (v1 / sections-v1): 40 observations 197 / 165, 120 observations 200 / 200. The new engine is **less sensitive than v1** for short passages in such material, in exchange for fewer false matches.

**Structural claims.** A one-off check on seed base 7000 (200 trials, three unrelated 30-observation blocks; not part of the benchmark script) counted how often the expected claim appeared:

| Edit | 24 levels | 13-level stepwise |
|---|---|---|
| Two blocks swapped (`out_of_order`) | 199 | 140 |
| 10 observations inserted | 196 | 171 |
| 10 observations deleted | 196 | 172 |

Before the strict non-overlap rule, swapped blocks were reported in 200 and 185 trials. The difference is deliberately withheld where placements collide.

Detection counts only whether anything was reported, not whether the spans were correct. Span placement is covered by a few unit tests, not measured.

One timing observation on the development container (Python 3.13): about 0.4 s for a 600×600 pair. Not a latency guarantee.

## Limitations

- **False matches remain**, 6 of 200 in the hardest synthetic rows. Do not present a match as proof of relatedness.
- **No transposition support.** A performance in another tonic does not match.
- Section edges can be off by a frame or two where chance values agree.
- Sampling every 0.5 s means fast material is under-sampled; tempo changes on real audio may behave much worse than on these numbers.
- Short or repetitive passages inside long low-variety material may be rejected as indistinguishable from chance.
- `ambiguous` covers only alternatives the repeat search finds, not overlapping shifts inside one section.
- Inputs where under 60% of frames in a passage have a pitch observation are rejected, even if identical.
- All thresholds are heuristics. Nothing is a calibrated confidence.

## Integration

No shared contract, route or migration was changed. Entry point `compare_result_sections(source_payload, candidate_payload)` takes the same stored v1 payloads as `align_authorized_results`.

Codex integration review decision (2027-01-02, [PR #98](https://github.com/rishabhp0125/echo-graph/pull/98)):

- Later, a separate opt-in section endpoint using the existing authorized pair read, compute, re-read pattern. The v1 response stays unchanged.
- The comparison stays internal until bounded execution and concurrency are tested. No public synchronous release on the strength of one timing observation.
- No transposition work while this review is open.

Passage search still ranks with v1; changing that is a separate decision.

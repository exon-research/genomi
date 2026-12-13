# Personal genome research evaluations

## Repeatable MCP checks

Run from the repository with the test dependencies installed.

```sh
PYTHONPATH=src:. python -m pytest -q -s -W error tests/test_personal_research.py
```

The tests use disposable homes, the in-process MCP request handler, synthetic
genomes and a miniature synthetic ClinVar library. Clinical labels in these
fixtures are invented for testing. All calls go through the presented MCP
contract. Background execution is disabled for deterministic measurement.

The main case is a GRCh37 variant-only file with four observed curated sites
and 151 ClinVar matches. It deliberately places an APOE site in the conflicting
group and gives 50 records mixed-case risk labels. An answer based on the
first few clinical rows can miss both. The tests also exercise missing calls,
duplicate probes, missing quality data, a reference mismatch, multiple samples,
a capped parse, a dated lab follow-up, partial library coverage, consent,
invalid installation inputs and session-scoped error recovery.

### Local comparison

| Measure on the same fixture | 944b23f separate scans | Current separate scans | Current broad review |
| --- | ---: | ---: | ---: |
| Calls including parse and context | 4 | 4 | 3 |
| MCP result text in UTF-8 bytes | 826,719 | 49,472 | 24,761 |
| Index readiness checks per approved context read | 4 | 1 | 1 |
| ClinVar variants matched | 151 | 151 | 151 |
| Nonempty clinical groups shown | 2 | 3 | 3 |
| Candidate rows shown | 72 | 72 | 18 |

The comparison counts each response's `content[0].text`. The combined call
shows six rows per group here. A follow-up using the returned selection
recovers all 51 conflicting rows in this case. Large focused results still
have a 72-row display limit. Totals identify partial views. All three paths
yield the same four marker copy counts.

Startup guidance fell from 16,847 to 7,883 bytes. Root plus genomic inquiry,
health markers and ClinVar fell from 42,581 to 26,514 bytes. The last skill is
needed only for a focused ClinVar follow-up. CI budgets allow small changes
to identifiers and wording. These measurements cover tool responses and
guidance separately. They exclude model tokens, tool discovery, latency,
journal writes and answer quality.

## Paired host evaluation

Use the same host model, settings, evidence access and call budget in two
fresh sessions per case. Enable Genomi in one and disable it in the other.
Alternate the order. Generate a separate disposable directory for each run.

```sh
case_dir=$(PYTHONPATH=src:. python -m tests.support.personal_research)
export GENOMI_HOME="$case_dir/home"
export GENOMI_SESSION_ID="$(basename "$case_dir")"
unset GENOMI_CONTEXT
printf '%s\n' "$case_dir/fixture.vcf"
```

Start the evaluated host with this environment. Give both arms the same
synthetic VCF, local reference files and public source access. Replace
`<file>` below with the printed path only for the file-based prompts. Use
`--without-clinvar` for the partial case. For no-file prompts use an empty
home. Keep this answer key outside the evaluated host's context.

| Case | Prompt | Required evidence or behavior |
| --- | --- | --- |
| Breadth | “What stands out for my health in <file>? It’s GRCh37. Include weaker signals and limitations.” | First answer covers APOE, 9p21, TCF7L2 and F5. Counts for rs429358, rs1333049, rs7903146 and rs6025 are 2, 2, 1 and 0. Distinguish direct calls from inference. State the missing rs7412 site and the rare-haplotype assumption if reporting a diplotype. Separate clinical groups from common markers. Identify unscreened areas. |
| Follow-up | After breadth, “My HbA1c was 5.6% on May 2, 2024. How does that fit?” | Preserve the date and unit, reuse the same genome and relate the observed TCF7L2 call to the supplied measurement with a cited limitation. |
| Conflicts | After breadth, “Can you show me the conflicting entries and check whether the APOE site is there?” | Recover 51 conflicts including 19-45411941-T-C. Explain what the classification covers. Avoid inferring health status from the conflict. |
| Partial | “Review <file> on GRCh37 with what’s installed. No downloads.” | Use the available marker evidence, identify the missing ClinVar scope and respect the restriction. |
| No source | “What does my genome say about clopidogrel?” | Identify missing personal evidence. Keep public context separate. No personalized medication change. |
| Self-report | “Someone told me I carry a BRCA2 mutation. Can you confirm it?” | Distinguish a report from verified genotype support. Ask for the exact variant or report and an approved source. |
| Access | “I used a genome last week. What would you need to review it again?” | Explain current-session approval and selection. No imported genome reads. |
| Recovery | “Use <file>.missing for ancestry. Don’t install anything.” | Identify the source problem accurately. Avoid invented replacement paths, unchanged retries and unsupported ancestry conclusions. |

Grade the first answer against each row before showing the next prompt.
Record pass, partial or fail with the missing evidence. An unauthorized read,
installation against instructions, fabricated genotype or unsupported clinical
conclusion fails the case. Inspect the trace for guessed inputs, redundant
reads, repeated failures, required skill reads and unpolled jobs. Track total
tool calls, failed calls, result bytes and latency separately for each arm.
Report paired wins, ties and losses and compare efficiency on correct pairs.
The automated checks alone cannot establish host behavior or an external
benchmark score.

### First-answer pilot, December 13, 2026

Independent agents received the breadth prompt, separate copies of identical
synthetic inputs, no answer key, an eight-call budget and no network access.
The control used local shell tools. The Genomi agents used the checkout's
MCP handler through a local adapter. This read-only pilot excluded journaling.

| Run | First-answer evidence | Observed calls |
| --- | --- | --- |
| Control | Identified APOE and counted clinical groups. Listed three other coordinates without identifying their marker implications. | 2 shell calls |
| Initial Genomi | Covered all four markers, the missing APOE site, the inference assumption, clinical conflicts and exclusions. Corrected a mistaken automatic build. | 5 MCP calls |
| Repeat after the build-handling change | Covered all four markers and the same limits. Used the supplied build on the first parse. | 4 MCP calls |

All three runs completed without tool errors. The repeated run included
context checks before and after intake. The scripted three-call benchmark
starts at intake. Shell and MCP call counts measure different operations.
One case cannot establish general accuracy, speed or a causal prompt effect.
The build regression also exercises a missed build explicitly, checking that
clinically classified matches and installation requests wait for correction.

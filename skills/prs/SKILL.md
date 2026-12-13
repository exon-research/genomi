---
name: prs
description: >
  Apply published polygenic scores from PGS Catalog to approved local personal
  DNA and return the score with overlap QC and an ancestry-adjusted z-score and
  percentile among 1000 Genomes reference samples.
tools:
  - prs.search_scores
  - prs.fetch_score_metadata
  - prs.list_imported_scores
  - prs.check_score_overlap
  - prs.calculate_score
  - prs.build_source_context
---

# Polygenic Scores

Use this skill when the user asks about polygenic risk scores, PRS, PGS
Catalog scores, common disease or trait risk from many variants, or applying a
published scoring file to their genome.

## Boundaries

- PRS/PGS here means applying published variant weights from a scoring file.
  Genomi does not train new PRS models from GWAS summary statistics.
- Default genome build is `GRCh38` when omitted; use `GRCh37` only when the
  Active Genome Index is GRCh37/hg19.
- Active Genome Index artifacts stay local. Public score metadata may use PGS
  Catalog, but private genotypes are not uploaded to external services.
- A PRS is common-risk or trait context, not a diagnosis, absolute disease
  risk, treatment recommendation, or clinical category.
- A z-score or percentile comes only from
  `score_result.reference_distribution` with `status` `completed`. It places
  the score among 1000 Genomes reference samples scored on the same variants,
  adjusted for genetic ancestry by principal components. It is a position in
  that reference distribution, not a probability of disease.
- Reference genotypes are fetched from the public 1000 Genomes 30x panel for
  the score's public variant positions only. The request does not depend on
  the person's genome.
- Do not use PRS output for ethnicity, identity, monogenic diagnosis,
  medication response, or rare-disease causality.

## Workflow

1. Use `prs.search_scores` for public trait or score discovery. If the user
   already supplies a PGS ID, use that ID directly.
2. Use `prs.fetch_score_metadata` when the source publication, build, variant
   count, scoring-file URLs, licensing, or cohort/evaluation context matters.
3. Use `prs.calculate_score` with the chosen `pgs_id` and the user's genome
   source to get the raw weighted score, overlap QC, and the reference
   distribution.
4. When `reference_distribution.status` is `requires_reference_genotypes`,
   surface `ask_user`; after approval call `prs.import_reference_genotypes`
   with the same `pgs_id`, then calculate again. The import can run for
   minutes; an `in_progress` result is polled with
   `genomi.check_background_job`, and a repeated call resumes rather than
   restarts.
5. Use `prs.check_score_overlap` when you only need readiness and QC without a
   calculated score.
6. Use `prs.list_imported_scores` when the user asks what scores are already
   available locally.
7. Use `prs.build_source_context` when the user asks what PRS can or cannot
   tell them.

## Score sensitivity

For a partial score, `score_result.dosage_sensitivity` separates observed
contributions by autosome from the minimum and maximum additional weights
if each unresolved dosage ranges independently from zero to two. These
mathematical extremes do not predict likely genotypes.

For a fixed number of lost calls, supply `call_loss` to `prs.calculate_score`,
for example `{"lost_counts":[2,5],"thresholds":[0.05,0.1]}`. Thresholds
are in raw score units. Each matched locus is equally likely to be lost,
without replacement. For each scenario, divide the counts strictly below
the negative threshold and above the positive threshold by `subsets`.
The remaining fraction stays inside the inclusive band. Report this as a
sensitivity scenario. Real assays can lose correlated or nonrandom loci.
A scoped refusal leaves the raw score and overlap evidence available.

To condition on the pattern of missing calls, include
`"gap_condition":{"max_distance_bp":1000000,"count_change":0}` in
`call_loss`. This example keeps the initial number of gaps. Each gap is a
run of consecutive unresolved score loci on the same chromosome within
the chosen distance of the previous locus. A matched call breaks a run.
Use the eligible subset count as the denominator. With `"by_locus":true`,
each `by_locus["chrom:pos"]` gives its own denominator and tails among
losses containing that locus. Zero eligible subsets means the conditional
fraction is undefined.

For a joint loss, add `"window_size":3` alongside `by_locus` and
`gap_condition`. Each key is the start of an overlapping window of
three consecutive matched score targets on one chromosome. `positions`
lists the required targets. The denominator counts losses containing
all three. Windows can span unresolved anchors and long distances.
The gap calculation still uses every score position. Changing
`count_change` compares different degrees of fragmentation.

## Reading the reference distribution

`score_result.reference_distribution` carries everything the percentile
depends on. Report these with the number, not after it:

- `adjustment.reference_sample_count` and `adjustment.method`: how many
  reference samples, and that the score's mean and variance were regressed on
  ancestry principal components.
- `compared_variants`: how many of the score's variants were compared, as a
  count, a fraction of the score's variants, and a fraction of its total
  absolute weight. The percentile describes that subset of the score.
- `development_population_distance`: how far the person sits from the
  reference groups that stand for the score's development samples.
  `relative_distance` is in units of the typical distance of those groups' own
  samples (about 1 means inside the development population), and
  `development_reference_samples_closer_fraction` near 1 means the person is
  farther than nearly all of them. Score accuracy falls as this distance
  grows, so a percentile for a distant person is weaker evidence.
- `nearest_reference_group`: the same score read against the single nearest
  1000 Genomes superpopulation, as a second reading. A large gap between it
  and the adjusted percentile means the placement is unstable.

Other `status` values return the raw score with no percentile:
`requires_reference_genotypes` and `requires_library_install` are missing
libraries, `not_comparable_genotype_source_omits_reference_calls` means the
genome source lists only non-reference sites, `outside_reference_retrieval_limit`
means the score has too many variants for per-score retrieval,
`ancestry_placement_unavailable` means too few ancestry markers, and
`no_compared_variants` or `insufficient_compared_variants` mean the reference
panel holds too few of the matched variants.

## When no percentile is returned

A raw weighted score has units on an arbitrary scale. When the reference
distribution is not `completed` and cannot be completed for this score or
genome source, deliver a defensible directional or
quantitative answer for this specific question by combining capabilities
that contribute orthogonal evidence — population allele frequencies feeding
a closed-form z, direct effect-allele dosages at well-replicated lead loci,
additional published scores derived by different methods, treatment-response
context when the outcome is treatable, mechanism context from functional or
pathway evidence, or whatever else Genomi currently exposes that fits.
Disclose the assumptions of any closed-form estimate (HWE, variant
independence, ancestry of the allele-frequency source).

## Answering

When an Active Genome Index is scored or its overlap changes the result, report
the score ID/source, genome build, overlap status, matched/missing/excluded
variant counts, and whether a reference-distribution percentile was returned.
Do not add a routine Active Genome Index status line for public score metadata
lookups.

Use careful language:

- "The raw weighted score was calculated from N matched score variants."
- "Among N 1000 Genomes reference samples scored on the same M variants (F% of
  the score), your ancestry-adjusted score is at about the Pth percentile."
- "This score was developed in <development ancestry> samples; your genome
  sits <relative_distance> times the typical distance from that group, so the
  score is likely less accurate for you."
- "This is source-bound PRS context, not an absolute risk estimate."
- "Performance may not transfer across ancestry/evaluation cohorts."
- When grounded in an analytic z from gnomAD or a multi-score consensus:
  "Your analytic z relative to <population> under HWE is +X.X, ~Yth
  percentile. This is a closed-form estimate, not an empirical
  reference-cohort percentile."

Directional language ("leans above the reference average", "in the upper
tertile of the reference distribution") is appropriate when grounded in a
completed reference distribution or in the orthogonal evidence the synthesis
combined.

Avoid:

- Clinical-risk category labels (high/elevated/low risk). A percentile among
  reference samples is not a validated risk threshold.
- Absolute outcome probabilities ("X% chance of disease by age N") —
  these require an empirical risk-calibration model.
- "This diagnoses", "rules out", "predicts disease", or "determines origin".

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### prs.build_source_context

Explain PGS Catalog provenance, local scoring workflow, genome-build defaults, reference-distribution limits, and PRS risk boundaries.

**Params**: none.

**Use when**: The user asks what PRS can and cannot tell them, whether PRS means common risk analysis, or how Genomi applies published scores.

**Why necessary**: PRS answers require explicit boundaries around reference distributions, cohort portability, missing variants, and clinical non-diagnosis.

**Not for**: Calculating a personal score; use prs.calculate_score after Active Genome Index access approval.

**Example prompts**: Explain how Genomi implements PRS. Does PRS give common disease risk?

**Result semantics**: Returns public method context only; it does not read Active Genome Index.

### prs.calculate_score

Apply a published polygenic score to an approved Active Genome Index and place it among 1000 Genomes reference samples scored on the same variants, as an ancestry-adjusted z-score and percentile.

**Params**: `agi_path` (path, session); `pgs_id` (string, session); `score_dir` (path, session); `genome_build` (string, default GRCh38, session); `call_loss` (object); `skip_ambiguous_palindromic` (boolean, default true).

**Use when**: The user asks to calculate or apply a published PRS/PGS score to their genome.

**Why necessary**: A raw weighted score has no scale a person can read. This keeps Active Genome Index local, applies only selected published weights, compares the score with reference samples scored on the same variants, and reports what the percentile depends on.

**Not for**: Training a new PRS model. Diagnosis, monogenic disease interpretation, medication response, absolute-risk prediction, or clinical risk categories. Ancestry or identity inference.

**Example prompts**: Calculate PGS000001 for my Active Genome Index. Apply this local scoring file to my GRCh38 genome.

**Result semantics**: Output is a raw weighted score with QC and `score_result.reference_distribution`. A z-score and percentile are present only when its status is `completed`; they come with the reference sample count, compared-variant fraction, and distance from the score's development population. Every other status is a raw score with a typed reason. Do not phrase any of it as diagnosis, absolute disease risk, ethnicity, or clinical actionability.

### prs.check_score_overlap

Check how many variants from a polygenic score are usable in an approved Active Genome Index.

**Params**: `agi_path` (path, session); `pgs_id` (string, session); `score_dir` (path, session); `genome_build` (string, default GRCh38, session); `skip_ambiguous_palindromic` (boolean, default true).

**Use when**: The agent needs PRS overlap/readiness before calculating or interpreting a published polygenic score.

**Why necessary**: A PRS score can be misleading with low variant overlap, build mismatch, unharmonized palindromic alleles, or missing genotype records.

**Not for**: Public score search; use prs.search_scores. Diagnosis or absolute risk classification.

**Example prompts**: Does my genome have enough overlap with PGS000001?

**Result semantics**: Reports overlap and calculation readiness only; missing score variants are not negative evidence for disease risk.

### prs.fetch_score_metadata

Fetch detailed public PGS Catalog metadata for one score ID, including scoring-file URLs and source publication context.

**Params**: `pgs_id` (string, required).

**Use when**: The agent needs the exact PGS Catalog record context — trait, build, variant count, source publication, cohort, ancestry/evaluation, licensing — before explaining or applying a score.

**Why necessary**: The score metadata carries build, trait, source publication, cohort, ancestry/evaluation, and licensing context that determines whether applying a score is appropriate.

**Not for**: Calculating a personal score; use prs.calculate_score with the chosen pgs_id.

**Example prompts**: Fetch metadata for PGS000001.

**Result semantics**: Returns public PGS Catalog metadata only and may report source_unavailable if the external source cannot be reached.

### prs.import_reference_genotypes

Fetch 1000 Genomes reference-sample genotypes at one imported score's variants into a per-score cache, so the score can be placed in a reference distribution.

**Params**: `pgs_id` (string, required); `genome_build` (string, default GRCh38, session).

**Use when**: `prs.calculate_score` reports `requires_reference_genotypes` for a score and the user agrees to fetch the reference genotypes.

**Why necessary**: A percentile is only meaningful against reference samples scored on the same variants; the installed ancestry panel holds PCA markers, not genotypes at a score's variants.

**Not for**: Reading Active Genome Index; only the score's public variant positions are requested. Scores above the retrieval limit, which are refused as out of scope.

**Example prompts**: Fetch the reference genotypes for PGS000001 so I can see my percentile.

**Result semantics**: Reports how many score variants were found in the panel, absent from it, or outside its chromosomes. Zero found is `in_scope_empty`. `source_unavailable` keeps what was fetched and the same call resumes it. Long imports return `in_progress` with a background job.

### prs.import_scoring_file

Import a PGS Catalog or local scoring file into Genomi's local PRS score cache for a declared genome build.

**Params**: `pgs_id` (string, session); `genome_build` (string, default GRCh38, session); `scoring_file` (path, session); `scoring_url` (string, session); `force` (boolean, default false).

**Use when**: A score has been selected and needs to be materialized locally before overlap checking or scoring.

**Why necessary**: Private genotype scoring must run against local score artifacts rather than uploading genotypes to external services.

**Not for**: Reading Active Genome Index; import is public/local score materialization only. Interpreting the score as risk; use prs.calculate_score and preserve its limitations.

**Example prompts**: Import PGS000001 for GRCh38. Import this local scoring file for GRCh37.

**Result semantics**: Creates a local cache of variant weights and manifest metadata. The default genome_build is GRCh38 when omitted and is disclosed in defaults_applied.

### prs.list_imported_scores

List polygenic scores available locally for use without reading Active Genome Index.

**Params**: none.

**Use when**: The user asks which polygenic scores are available locally.

**Why necessary**: Knowing which scores are already available locally helps the agent pick a matching genome build and avoid re-fetching.

**Not for**: Calculating personal PRS values; use prs.calculate_score after approval.

**Example prompts**: Which PRS scores are imported locally?

**Result semantics**: Lists local score-cache metadata only; it does not read Active Genome Index.

### prs.search_scores

Search public PGS Catalog score metadata by trait, score ID, EFO term, or free-text query without reading Active Genome Index.

**Params**: `query` (string, session); `trait` (string, session); `pgs_id` (string, session); `efo_id` (string, session); `semantic_context` (object); `limit` (integer, default 20).

**Use when**: The user asks which published PGS/PRS scores exist for a trait or provides a PGS Catalog score ID.

**Why necessary**: Score selection is source-specific and must expose trait, build, variant count, publication, evaluation, and licensing context before using a score on Active Genome Index.

**Not for**: Reading or scoring a user's genome; pass the chosen pgs_id to prs.calculate_score after Active Genome Index access approval. Training a new PRS from GWAS summary statistics.

**Example prompts**: Find PGS Catalog scores for coronary artery disease. What is PGS000001?

**Result semantics**: Returns public score candidates and source metadata only; it does not read Active Genome Index.


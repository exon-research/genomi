---
name: prs
description: >
  Apply published polygenic scores from PGS Catalog to approved local personal
  DNA and return the score with overlap QC and an ancestry-adjusted z-score and
  percentile among 1000 Genomes reference samples.
tools:
  - prs.search_scores
  - prs.fetch_score_metadata
  - prs.import_scoring_file
  - prs.import_reference_genotypes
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
  the score among 1000 Genomes reference samples scored on the same terms,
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
3. Use `prs.calculate_score` with the approved genome and either the installed
   `pgs_id` or a specific imported `score_dir` to get the raw weighted score,
   overlap QC and reference distribution.
4. When `reference_distribution.status` is `requires_reference_genotypes`,
   surface `ask_user`. After approval, use the `prs.import_reference_genotypes`
   action for that public score. Supply the original folder whenever
   `required_params` lists `score_dir`, including on retries. Poll an
   `in_progress` job with `genomi.check_background_job`. Once the import
   succeeds, use `recalculate_after_install` on the original calculation to
   keep the approved genome, sample build and comparison settings.
5. Use `prs.check_score_overlap` when you only need readiness and QC without a
   calculated score.
6. Use `prs.list_imported_scores` when the user asks what scores are already
   available locally.
7. Use `prs.build_source_context` when the user asks what PRS can or cannot
   tell them.

## Auditing an imported score

When you supply a file or URL, `prs.import_scoring_file` checks the full
scoring file and its imported rows before reusing an installed score.
`score_cache_conflict` leaves the installed score unchanged. Check which
file you intend to use. To replace the installed score, repeat the import
with the intended source and `force=true`.

The scorer sums per-copy contributions. A declared product, expected-risk
normalization or raw ratio returns `invalid_scoring_file` with reason
`unsupported_score_formula`. Log ratios and beta coefficients can be
used directly. An unreported weight type leaves the additive assumption
unverified.

`scoring_file_sha256` identifies the original file after gzip decompression,
including headers, skipped lines and supplementary columns. Match it to
your file before using `source_row_number` to retrieve additional fields.
`prs.list_imported_scores` separates unverifiable scores in
`unavailable_scores`. A score without a verified file and weight database
needs a fresh import before scoring, overlap review or reference panel
retrieval. If `score_changed_during_read` occurs, check the selected score
and try again after the replacement finishes.

Use `prs.check_score_overlap` to inspect the evidence before interpreting
a score. Each additive coefficient row is a score term. The variant counts
in `sample_qc`, the minimum `min_score_variants` and the overlap thresholds
count terms. Several terms can share a position, including weights for
different alleles. `evidence_envelope.observations.distinct_matched_position_count`
counts matched chromosome and position pairs in the sample build after any
liftover. Neither count establishes how many independent signals are present.

Compare `sample_qc.overlap_fraction` (matched terms divided by all scoring-file
rows) with `sample_qc.absolute_weight_coverage.fraction` (the fraction of
total absolute coefficient weight covered by matched terms). Both include
measured zero dosages. A few missing high-weight terms can matter even
when most rows match. Neither fraction measures predictive accuracy.

- When `sample_qc.calculation_allowed` is true, the `prs.calculate_score`
  action applies to the full score regardless of the page or selection.
  To check a result, follow its `prs.check_score_overlap` action. Each
  direction supplies the approved index ID, sample build and term settings
  in `params`. If `required_params` lists `score_dir`, supply the same local
  directory used in the original request. A new call uses the current
  approved index and score file. Recheck both if either was replaced.
- For the largest missing or excluded coefficients, use
  `term_status="unresolved"` and `order_by="absolute_weight"`.
- For observed terms that move the raw sum most, use
  `term_status="matched"` and `order_by="absolute_contribution"`.
  Read the signed contribution, effect allele, dosage and match method
  together. Magnitude describes this calculation only.
- `score_terms` follows scoring-file order by default. File row numbers
  distinguish repeated positions. Missing and excluded rows give reasons.
  A missing genotype has unknown dosage.
- `sample_record` shows the indexed observation used to resolve or reject a
  term when one is available. It includes the original call and available
  quality and filter fields. Keep its coordinates separate from the term's
  position. A covering interval can start at a different base. The genotype
  describes the record at its anchor. A conflict can lack a single record.
  For all overlapping VCF observations see `active_genome_index.query_records`.
  Treat review rows and exported files as sensitive genome data.
- For a single-base term inside a gVCF reference block, supply a local
  `reference_fasta` to either score operation. Use complete primary
  chromosomes from the sample assembly. The reader verifies each requested
  sequence before use. `sample_record.ref` stays at the anchor and
  `sample_record.reference_base` gives the base at the score position.
  The reference supplies sequence only. Missing calls remain unknown.
  When unresolved blocks leave a genotype-selected subset, report no
  percentile or z-score. Follow `check_with_reference_fasta` with sequence
  for the missing chromosomes. To preserve comparison thresholds when
  retrying a calculation, follow `recalculate_with_reference_fasta` directly.
  To repeat a specific audit or calculation,
  supply the original file again if `required_params` lists `reference_fasta`.
- To continue, pass `score_terms.next_cursor` as `cursor` in the same session
  with the same genome, score, selection and QC settings. Omit `offset`.
  You may change `limit`. Only `continuity="verified_cursor"` checks the
  previous page's evidence. Using `next_offset` as `offset` gives unbound
  random access. If a cursor fails, restart without either parameter.
- For a complete local review, set `output` to a new file in an existing
  folder chosen by the user. Start at the default position (zero), without
  a cursor. The JSON file contains sensitive, unencrypted personal data.
  Keep it private. It contains the entire selection in the requested order,
  including selected missing and excluded terms. Check `sample_qc` for
  unaccounted scoring-file rows and `agi_state` for provisional results.
  The response still shows one page. Verify the file against
  `score_terms_export.sha256` and check `row_count` before analysis.
  Existing files stay unchanged. The file identifies the approved genome
  snapshot and the ordered imported score rows. Changing the score's
  weights changes `imported_rows_sha256` even if its name stays the same.

For a calculated score, `score_result.unresolved_contribution_bounds`
gives the minimum and maximum **additional** raw contribution under
independent diploid autosomal dosages from zero to two. Use only completed
bounds. They describe mathematical extremes, with no imputation or
likelihood assigned. An incomplete scoring file cannot support full
weight coverage or bounds.

## Reading the reference distribution

`score_result.reference_distribution` carries everything the percentile
depends on. Report these with the number, not after it:

- `adjustment.reference_sample_count` and `adjustment.method`: how many
  reference samples, and that the score's mean and variance were regressed on
  ancestry principal components.
- Read `compared_variants` for the number of score terms compared, their
  fraction of all terms and their fraction of total absolute weight. The
  percentile describes that subset of the score. `min_compared_variants`
  sets a separate minimum for comparison. If any panel sample carries an
  allele outside a term's declared pair, the comparison omits that term
  for everyone. The personal raw score still includes eligible personal calls.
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

Exact ties count half in both percentile calculations.

If the comparison is unavailable, keep any raw score separate.
`requires_reference_genotypes` can indicate a missing cache or older
dosages whose ploidy or allele counts cannot be verified. With approval,
repeat `prs.import_reference_genotypes` for the same score and build, then
retry. For `requires_library_install`, check the named panel and its repair
instructions. `not_comparable_genotype_source_omits_reference_calls` indicates
missing records and no matched reference genotypes.
`outside_diploid_autosomal_scope` means a term falls outside the diploid
autosomal comparison.
`not_comparable_incomplete_sample_genotypes` means the comparison panel
has weighted terms with unresolved sample genotypes. Check these before
ranking. A reference genotype at a different site cannot clear this gap.
`outside_reference_retrieval_limit`
means the score has too many variants for per-score retrieval.
For `ancestry_placement_unavailable`, check marker overlap, panel integrity
and the [projection scale](../ancestry/SKILL.md#library-handling).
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
term counts, distinct matched positions and whether a reference-distribution
percentile was returned.
Do not add a routine Active Genome Index status line for public score metadata
lookups.

Use careful language:

- "The raw weighted score used N matched terms across M distinct positions."
- "Among N 1000 Genomes reference samples scored on the same M terms (F% of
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

**Use when**: The user asks to calculate or apply a published PRS/PGS score to their genome.

**Params**: `min_score_variants` (integer [1, 2147483647] = 10); `min_score_overlap` (number [0, 1] = 0.1); `moderate_score_overlap` (number [0, 1] = 0.5); `high_score_overlap` (number [0, 1] = 0.9); `min_compared_variants` (integer [1, 2147483647] = 10); `min_reference_samples` (integer [40, 2147483647] = 40); `min_reference_group_samples` (integer [20, 2147483647] = 20); `reference_samples_per_component` (integer [20, 2147483647] = 20); `min_ancestry_overlap` (number [0.2, 1.0] = 0.2); `moderate_ancestry_overlap` (number [0.2, 1.0] = 0.5); `high_ancestry_overlap` (number [0.2, 1.0] = 0.8); `skip_ambiguous_palindromic` (boolean, default true); `agi_id` (string, session); `agi_path` (path, session); `pgs_id` (string, session); `score_dir` (path, session); `reference_fasta` (string); `genome_build` (string, default GRCh38, session).

**Not for**: Training a new PRS model. Diagnosis, monogenic disease interpretation, medication response, absolute-risk prediction, or clinical risk categories. Ancestry or identity inference.

**Example prompts**: Calculate PGS000001 for my Active Genome Index. Apply this local scoring file to my GRCh38 genome.

**Result semantics**: Output is a raw weighted score with QC and `score_result.reference_distribution`. A z-score and percentile are present only when its status is `completed`. They come with the reference sample count, fraction of score terms compared, and distance from the score's development population. Other reference statuses give a raw score with a typed reason. Insufficient score overlap blocks the raw score. Keep the interpretation within the boundaries above.

### prs.check_score_overlap

**Use when**: The agent needs PRS overlap/readiness before calculating or interpreting a published polygenic score.

**Params**: `min_score_variants` (integer [1, 2147483647] = 10); `min_score_overlap` (number [0, 1] = 0.1); `moderate_score_overlap` (number [0, 1] = 0.5); `high_score_overlap` (number [0, 1] = 0.9); `skip_ambiguous_palindromic` (boolean, default true); `agi_id` (string, session); `agi_path` (path, session); `pgs_id` (string, session); `score_dir` (path, session); `reference_fasta` (string); `genome_build` (string, default GRCh38, session); `output` (string); `term_status` (string, one of all | matched | missing | excluded | unresolved, default all); `order_by` (string, one of score_file | absolute_weight | absolute_contribution, default score_file); `cursor` (string); `offset` (integer, default 0, at least 0); `limit` (integer [1, 25] = 10).

In an approved Python session, `genomi.tables.GenomeTables` provides
`genome.check_score_overlap(pgs_id)`. Inside its `with` block, iterate the selected
terms and read `table.metadata` for QC, criteria and provenance. Each pass
reads fresh rows from the verified local file. Large scores still require
memory for the overlap calculation.

**Not for**: Public score search; use prs.search_scores. Diagnosis or absolute risk classification.

**Example prompts**: Does my genome have enough overlap with PGS000001? Which heavily weighted terms were excluded?

**Result semantics**: Reports full-score QC and a page of term evidence. A successful audit can identify insufficient overlap for scoring.

### prs.fetch_score_metadata

**Use when**: The agent needs the exact PGS Catalog record context — trait, build, variant count, source publication, cohort, ancestry/evaluation, licensing — before explaining or applying a score.

**Params**: `pgs_id` (string, required).

**Not for**: Calculating a personal score; use prs.calculate_score with the chosen pgs_id.

**Example prompts**: Fetch metadata for PGS000001.

**Result semantics**: Returns public PGS Catalog metadata only and may report source_unavailable if the external source cannot be reached.

### prs.import_reference_genotypes

**Use when**: The user approves fetching reference genotypes for a public score. Select the installed score by ID or supply its imported folder. If both are supplied, the ID must match the folder.

**Params**: `pgs_id` (string); `score_dir` (path); `genome_build` (string, default GRCh38). Input constraint: provide at least one of these requirement groups: pgs_id; score_dir.

**Not for**: Reading Active Genome Index; only the score's public variant positions are requested. Scores above the retrieval limit, which are refused as out of scope.

**Example prompts**: Fetch the reference genotypes for PGS000001 so I can see my percentile.

**Result semantics**: Reports how many score variants were found in the panel, absent from it, or outside its chromosomes. Zero found is `in_scope_empty`. `source_unavailable` keeps what was fetched and the same call resumes it. Long imports return `in_progress` with a background job.

### prs.import_scoring_file

**Use when**: A score has been selected and needs to be materialized locally before overlap checking or scoring.

**Params**: `pgs_id` (string, session); `genome_build` (string, default GRCh38); `scoring_file` (path, session); `scoring_url` (string, session); `force` (boolean, default false).

**Not for**: Reading Active Genome Index; import is public/local score materialization only. Interpreting the score as risk; use prs.calculate_score and preserve its limitations.

**Example prompts**: Import PGS000001 for GRCh38. Import this local scoring file for GRCh37.

**Result semantics**: Creates a local cache of variant weights and manifest metadata. The default genome_build is GRCh38 when omitted and is disclosed in defaults_applied.

### prs.list_imported_scores

**Use when**: The user asks which polygenic scores are available locally.

**Params**: none.

**Not for**: Calculating personal PRS values; use prs.calculate_score after approval.

**Example prompts**: Which PRS scores are imported locally?

**Result semantics**: Lists local score-cache metadata only; it does not read Active Genome Index.

### prs.search_scores

**Use when**: The user asks which published PGS/PRS scores exist for a trait or provides a PGS Catalog score ID.

**Params**: `expansion_weight` (number [0.001, 10] = 0.7); `rank_fusion_constant` (integer [1, 10000] = 60); `trait_query_weight` (number [0.001, 10] = 1.3); `query` (string, session); `trait` (string, session); `pgs_id` (string, session); `efo_id` (string, session); `semantic_context` (object); `limit` (integer, default 20).

**Not for**: Reading or scoring a user's genome; pass the chosen pgs_id to prs.calculate_score after Active Genome Index access approval. Training a new PRS from GWAS summary statistics.

**Example prompts**: Find PGS Catalog scores for coronary artery disease. What is PGS000001?

**Result semantics**: Returns public score candidates and source metadata only; it does not read Active Genome Index.


---
name: rare-variants
description: |
  Triage a personal genome's rare, potentially functional variants into ranked
  rows that each carry their own evidence, and screen the ACMG
  secondary-findings genes with per-gene assessability. Use for "which of my
  rare variants deserve attention?", candidate variants for a set of HPO terms,
  carrier status across the genome, and "do I carry anything in the ACMG
  secondary-findings genes?".
tools:
  - rare_variants.triage_candidates
  - rare_variants.screen_secondary_findings
  - rare_variants.list_secondary_findings_genes
mutating: true
---

# Rare Variant Triage

Use this skill when the user asks which of their rare variants matter, wants
candidates for an unexplained condition, or asks about the ACMG
secondary-findings genes.

## Goal

Give the person an evidence view of their rare variants, row by row, and say
plainly which variants and genes could not be assessed. The rows are the first
pass for your reasoning; they are not an answer, and no row is "the" variant.

> **Convention:** See `skills/conventions/context-routing.md`.
> **Convention:** See `skills/conventions/evidence-quality.md`.

## Contract

- Both operations need the build-matched ClinVar library (`clinvar-grch38` or
  `clinvar-grch37`). Without it they return `requires_library_install`.
- The first run on a whole genome can outlast the interactive window and
  return `status="in_progress"`; poll `genomi.check_background_job`. Later
  runs reuse the stored match.

**Triage** (`rare_variants.triage_candidates`)

- Candidates are restricted to the genome's alleles that have a ClinVar
  record, because consequence and classification are read from ClinVar.
  `coverage.candidate_restriction` states this, and
  `coverage.variant_alleles_without_a_clinvar_record_not_assessed` counts what
  was left out: novel and private variants are not triaged. For an array
  source, only positions on the array were read.
- A row is kept when no reported allele frequency reaches
  `max_population_frequency` and it either changes the protein or carries a
  ClinVar pathogenic assertion. `coverage.excluded_allele_counts` says what was
  dropped and why. ClinVar pathogenic variants dropped only for being common
  are listed in `pathogenic_assertions_above_frequency_threshold`.
- Each row in `candidates` carries:
  - `variant`, `gene`, and `genotype` (`zygosity`, `call_confidence`).
  - `rarity`: `rare` with the frequencies and their sources, or
    `frequency_not_reported` when no installed source reports one. An
    unreported frequency is not evidence of rarity; fetch it with
    `gnomad.fetch_population_frequency` for the rows you care about, then run
    the triage again.
  - `consequence`: ClinVar's molecular consequence and its class
    (`loss_of_function`, `protein_altering`, `other`).
  - `clinvar`: classification, review status, and `review_stars` (0-4).
  - `gene_constraint`: pLI, LOEUF, and missense Z when `gnomad-gene-constraint`
    is installed.
  - `inheritance_fit`: how the genotype fits the gene's inheritance from GenCC.
    `single_copy_carrier_of_recessive_gene` is carrier status.
    `possible_compound_heterozygote_phase_unknown` means two different
    candidate variants sit in one gene and nothing shows whether they are on
    the same or opposite copies; `other_rows_in_gene` names the partner rows.
    `two_copies_homozygous` is two copies of the same variant.
  - `phenotype_match`: which supplied `hpo_ids` the HPO gene annotations list
    for the row's gene.
  - `predicted_effect`: a computational prediction when a predictor is
    connected; `coverage.predicted_effect` says whether one is.
- `review_tier` groups rows by the kind of evidence they have, strongest
  first; `row_order` lists the tiers and the ordering keys inside a tier. `rank`
  is a reading order, not a probability.
- `gencc`, `hpo`, and `gnomad-gene-constraint` are optional. When one is not
  installed, `coverage.libraries` marks it `missing` and the rows lack that
  field; the missing field says nothing about the gene.
- `hpo_ids` takes HPO identifiers only (`HP:0001250`). Free text returns
  `out_of_scope_for_input`; convert it with `phenotype.normalize_terms` first.

**Secondary-findings screen** (`rare_variants.screen_secondary_findings`)

- The declared scope is the gene list in `secondary_findings_list` (version,
  citation, DOI) and, within it, ClinVar pathogenic and likely pathogenic
  variants under each gene's `reporting_rule`: one copy, two copies,
  truncating variants only (TTN), or HFE p.C282Y in two copies.
- `findings` lists the listed variants this genome carries, each with its
  ClinVar evidence, genotype, and `acmg_reporting_fit`:
  `meets_reporting_rule`, `two_variants_in_gene_phase_unknown`,
  `single_copy_carrier_below_reporting_rule`, or `zygosity_unresolved`.
- `genes` has one row per listed gene with `screen_state`,
  `listed_clinvar_variant_count`, `assessed_variant_count`,
  `not_assessed_variant_count`, and `not_assessed_reasons`. A listed variant is
  assessed from a confident direct match or sufficient evidence across the
  full reference span. A gap, overlapping variant or no-call blocks reference
  inference. The screen uses depth ≥10 and genotype quality ≥20 where
  applicable. `limited_reference_block_depth` means otherwise qualifying
  reference blocks have a minimum of 8–9. This is an unassessed subset.
  The minimum does not measure depth at each target. Other reasons distinguish
  failed filters, missing metrics, lower block minima, depth and genotype quality.
  `coverage.genome_source_scope` says what the source can speak for:
  an array reads only its own positions, and a variant-sites-only callset
  records no reference calls, so most listed variants are not assessed.
- "None observed" is true only for the assessed variants of that gene. Report
  the assessed and not-assessed counts with it.
- `not_covered_by_screen` names what the screen does not look at at all.

## Answering

Present candidates as a short list of rows worth a closer look, each with the
evidence that put it there and what is missing. Say "carrier" for a single
copy in a recessive gene. Never describe two variants in one gene as affecting
both copies unless phase is established outside Genomi. A row with a ClinVar
pathogenic assertion, and any secondary finding, needs confirmation by a
clinical-grade test before anyone acts on it; say so, and say it more firmly
when `call_confidence` is not `confident`.

When nothing is found, say what was looked at and what was not: the triage saw
only alleles with a ClinVar record, and the screen assessed only the counted
variants.

## Tools

### rare_variants.triage_candidates

List the rare, potentially functional variants in an approved Active Genome Index as ranked rows that each carry their own evidence: rarity, consequence, ClinVar state, gene constraint, inheritance fit, and phenotype match.

**Params**: `agi_path` (path, session); `db` (path, session); `hpo_ids` (array of string); `max_population_frequency` (number, default 0.01, at most 0.05); `limit` (integer, default 50, at least 1).

**Use when**: The user asks which of their rare variants deserve attention, wants candidate variants for a condition or a set of HPO terms, or asks what they are a carrier for.

**Not for**: Common-variant markers (`health_markers.scan_markers`), polygenic scores, medication response, the full ClinVar inventory including benign and drug-response rows (`clinvar.scan_candidates`), or naming a diagnosis.

**Example prompts**: Which of my rare variants should I look at? I have seizures and ataxia; which of my variants could be relevant? Am I a carrier for anything?

**Result semantics**: Rows are evidence for review, ordered for reading. Variants without a ClinVar record are not assessed, phase is never determined, and an empty result is not a clinical negative.

### rare_variants.screen_secondary_findings

Screen an approved Active Genome Index for ClinVar pathogenic and likely pathogenic variants in ACMG secondary-findings genes and review gaps using retained evidence or a supplied FASTQ pair.

**Params**: `min_read_depth` (integer, default 10, at least 1, at most 255); `min_reference_pairs` (integer, default 5, at least 1, at most 128); `min_reads_per_direction` (integer, default 2, at least 1, at most 255); `min_block_depth` (integer, default 10, at least 1, at most 255); `fastq_pair` (array of string); `agi_path` (path, session); `db` (path, session).

**Use when**: The user asks whether they carry a medically actionable variant, asks about the ACMG secondary-findings list, or asks about a listed gene such as BRCA1, LDLR, or MYBPC3 across their genome.

**Not for**: A clinical secondary-findings report, variants without a ClinVar pathogenic classification, copy-number variants, or genes outside the list.

**Example prompts**: Do I have any ACMG secondary findings? Do I carry anything actionable in the cancer or heart genes?

**Result semantics**: A finding is a ClinVar-classified variant observed in this genome and needs clinical confirmation. A gene with no finding is clear only for its assessed variants; the per-gene counts say how many that was.

Omit `fastq_pair` to reuse retained evidence. Check each lane and
`unretained_target_count`. Only single-base `reference_supported` rows
add to `technical_assessment`. Inspect `retained_assessment` for reasons.
Short events still require review. For fresh scans, supply approved R1
and R2 paths in order. A matching reference and identity markers are
required. Poll the returned job. Report pair counts separately. They do
not establish depth, genotype or absence. Strict counts stay unchanged.

### rare_variants.list_secondary_findings_genes

List the ACMG secondary-findings genes with each gene's condition, inheritance, and reporting rule, the list version and citation, and what a screen of the list does not cover.

**Params**: none.

**Use when**: The user asks which genes the secondary-findings screen covers, or before describing the screen's scope.

**Not for**: Reading a personal genome.

**Example prompts**: Which genes are on the ACMG secondary-findings list? Is PALB2 on the list?

**Result semantics**: Public list metadata only; it says nothing about any person.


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

- Both operations prefer the ClinVar release for the genome's build
  (`clinvar-grch38` or `clinvar-grch37`). Using the other build requires
  installed liftover chains. Variant positions stay in the genome's build.
  Without a compatible release the operations return `requires_library_install`.
- The first run on a whole genome can outlast the interactive window and
  return `status="in_progress"`; poll `genomi.check_background_job`. Later
  runs reuse the stored match.

**Triage** (`rare_variants.triage_candidates`)

- Candidates are restricted to the genome's alleles that have a ClinVar
  record, because consequence and classification are read from ClinVar.
  `coverage.candidate_restriction` states this, and
  `coverage.variant_alleles_without_a_clinvar_record_not_assessed` counts what
  was left out. Novel and private variants are outside the triage. Coverage
  counts allele observations. Repeated matches can contribute to one
  candidate. For an array, `array_genotypes_read` counts called probes
  and `array_alleles_compared` counts nucleotide alleles compared with ClinVar.
- For triage and the secondary findings screen, check the ClinVar entry
  in `evidence_envelope.coverage.libraries`. When available, `source_sha256`
  identifies the exact local file. Two files can share a release date.
- Each allele contributes at most one candidate. A qualifying ClinVar record
  must be non-benign and either change the protein or carry a pathogenic
  assertion. The row uses the strongest qualifying classification, then review
  status. Its reported genes, consequences and assertion come from that
  same record.
- `clinvar.reported_genes` pairs each selected record's `symbol` with its
  `ncbi_gene_id` when available. Symbols retain their case and colons.
  Within the release, labels with the same GeneID count as one gene.
  For one distinct gene, `gene` displays a label from that record.
  Symbol-only rows can group by an unambiguous name, separately from
  rows with an ID. GenCC and gnomAD look up the displayed symbol.
- With several distinct genes, `gene_assignment` is
  `unresolved_multiple_clinvar_genes`. `overlapping_genes` maps each reported
  symbol to its available GenCC inheritance modes, HPO matches and gnomAD
  constraint metrics. A repeated symbol with conflicting IDs separates them
  under `by_ncbi_gene_id`. These annotations describe each gene. ClinVar's
  consequence terms apply to the record as a whole. Gene order does not link
  a term to a gene. This also applies to common pathogenic assertions.
- For a gnomAD API measurement, `rarity.max_allele_frequency` compares
  the allele count divided by the allele number at full precision.
  `rarity.frequencies` preserves the reported value, which may be rounded.
  File-based estimates use the source frequency.
- If any supported frequency for that exact allele reaches
  `max_population_frequency`, the allele is excluded. This includes reports
  on benign records and stored global population frequencies. Where several
  records exist, `rarity.frequencies[].clinvar_ids` identifies which ones
  supplied a value when IDs are available. A ClinVar frequency vector without
  an ALT mapping supplies no allele-specific frequency.
  `coverage.excluded_allele_counts` gives counts by reason. Common pathogenic
  variants remain visible in `pathogenic_assertions_above_frequency_threshold`.
- Each row in `candidates` carries:
  - `variant` and `genotype`. Resolved genotypes include `ploidy`
    and `alt_allele_count` from the call. A weak, incomplete or conflicting
    call retains the reported genotype with its `issue` and unresolved
    zygosity. Array calls lack sequencing quality metrics.
  - `rarity`: `rare` with the frequencies and their sources, or
    `frequency_not_reported` when no installed source reports one.
    `frequency_unresolved` preserves API estimates without adequate
    counts. Rarity remains unknown in both cases. Where available, use the row's
    `population_lookup` parameters for an approved
    `gnomad.fetch_population_frequency` request. Supply the original
    database if requested and repeat the triage. For mapped alleles,
    check each stored frequency's assembly before comparing sources.
  - `consequence`: ClinVar's molecular consequence and its class
    (`loss_of_function`, `protein_altering`, `other`).
  - `clinvar`: classification, review status, and `review_stars` (0-4).
  - For a single reported gene, `gene_constraint` gives pLI, LOEUF and
    missense Z when available. `phenotype_match` lists which supplied
    `hpo_ids` the HPO annotations associate with that gene. Each entry in
    `matches` identifies the source label and how it matched. A declared
    NCBI or Entrez GeneID takes precedence when both sources report one.
    Otherwise an unambiguous symbol can match. `conflicting_annotations`
    records same-name disagreements separately. An empty `matched_hpo_ids`
    means the gene had annotations but none of the supplied terms matched.
    Missing annotations and conflicting IDs do not establish a phenotype
    mismatch.
  - `inheritance_fit`: how the genotype fits the gene's inheritance from GenCC.
    `single_copy_in_recessive_gene` describes the observed allele count.
    Gene inheritance alone cannot establish carrier status.
    `possible_compound_heterozygote_phase_unknown` requires distinct resolved
    diploid heterozygotes each assigned to the same single gene.
    `other_rows_in_gene` names up to 20 eligible partners.
    `other_row_count` gives the total when there are more.
    `two_copies_homozygous` is two copies of the same variant.
    For a diploid heterozygote with several overlapping genes, the state is
    `gene_assignment_unresolved`. This state, `non_diploid_call` and
    `zygosity_unresolved` do not establish a pair or carrier status.
  - `predicted_effect`: a computational prediction when a local predictor is
    installed (such as `alphagenome-avi-grch38` on GRCh38);
    `coverage.predicted_effect` says whether one was consulted. Note that
    AlphaGenome AVI is a composite model incorporating AlphaMissense and
    gnomAD v4.1 allele-frequency labels, so do not double-count those as
    independent confirmations.
- `review_tier` groups rows by the kind of evidence they have, strongest
  first. `row_order` lists the tiers and the ordering keys inside a tier.
  `rank` indicates reading order. Annotations in `overlapping_genes` do not
  affect ranking or count toward `genes_with_more_than_one_candidate`.
- To expand a limited list, run `list_remaining_candidates` from
  `evidence_envelope.next_actions` in the same approved context. Its parameters
  keep the original frequency cutoff, phenotype terms and quality thresholds.
- `gencc`, `hpo`, and `gnomad-gene-constraint` are optional. When one is not
  installed, `coverage.libraries` marks it `missing` and the rows lack that
  field; the missing field says nothing about the gene.
- `hpo_ids` takes HPO identifiers only (`HP:0001250`). Free text returns
  `out_of_scope_for_input`; convert it with `phenotype.normalize_terms` first.

**Secondary-findings screen** (`rare_variants.screen_secondary_findings`)

- Read `secondary_findings_list` for the version and source. This is a
  research screen for sequence variants with a pathogenic or likely
  pathogenic ClinVar label. Retain any low-penetrance qualifier.
- Compare `list_condition` with the actual ClinVar evidence. The record
  may concern another condition or transcript. Each gene counts a distinct
  eligible allele once. A shared record with multiple gene identities
  cannot support a gene-specific conclusion by itself. Distinct reported
  GeneIDs cannot establish a pair by matching the same gene label.
- For HFE the screen requires the exact p.C282Y allele on the source build.
  A site identifier alone is insufficient. TTN stop gains and frameshifts
  are leads. Splice and start changes alone cannot establish truncation.
- For a call in `findings`, `screen_copy_fit` describes only the copy
  requirement. `copy_requirement_met` does not establish reportability.
  Other values are `two_variants_in_gene_phase_unknown`,
  `single_copy_below_requirement` and
  `copy_requirement_unresolved_for_ploidy`. A non-diploid call can
  establish presence while leaving a two-copy requirement unresolved.
- Inspect `unresolved_matches` for uncertain calls. Inspect
  `unassigned_matches` separately for records with uncertain eligibility,
  including their reason, genes, classification and sample evidence.
  Two records can concern the same change. A separately eligible record
  can still support the allele while an ambiguous assertion stays visible.
  The withheld totals count only alleles without independent support.
  `withheld_clinvar_variant_count` and `withheld_reasons` describe leads
  outside each gene's assessed and unassessed totals. Several reasons can
  apply to one allele. `screen_eligibility_unresolved` means no eligible
  allele remains in that gene while these leads need review.
- `genes` has one row per listed gene with `screen_state`,
  `listed_clinvar_variant_count`, `assessed_variant_count`,
  `not_assessed_variant_count`, and `not_assessed_reasons`. A listed variant is
  assessed from a confident direct match or sufficient evidence across the
  full reference span. A gap, overlapping variant, incompatible reference
  base, incompatible array probe or no-call blocks reference inference.
  Defaults require depth ≥10 and genotype quality ≥20 where
  applicable. `limited_reference_block_depth` means otherwise qualifying
  reference blocks have a minimum of 8–9. This is an unassessed subset.
  The minimum does not measure depth at each target. Other reasons distinguish
  failed filters, missing metrics, lower block minima, depth and genotype quality.
  `coverage.genome_source_scope` says what the source can speak for:
  an array reads only its own positions, and a variant-sites-only callset
  records no reference calls, so most listed variants are not assessed.
- "None observed" is true only for the assessed variants of that gene. Report
  the assessed, unassessed and withheld counts with it.
- `not_covered_by_screen` names what the screen does not look at at all.

## Answering

Present candidates as a short list of rows worth a closer look, each with the
evidence that put it there and what is missing. State what the call establishes
and whether pathogenicity and inheritance are supported separately.
Never describe two variants in one
gene as affecting both copies unless phase is established outside Genomi.
Any ClinVar pathogenic assertion or secondary finding needs confirmation by
a clinical-grade test before anyone acts on it. Emphasize this when
`call_confidence` is not `confident`.

When nothing is found, say what was looked at and what was not: the triage saw
only alleles with a ClinVar record, and the screen assessed only the counted
variants.

## Continuing an existing review

Use one approved `agi_id` or one `agi_path` to choose a profile. Preserve
the returned `agi_id` and quality thresholds when requesting additional
candidates or following up on a coverage gap. Supply each `required_params`
input separately. Reuse the original store if `db` is required. Only add a
local read pair when the user has approved that pair for this profile.

## Tools

### rare_variants.triage_candidates

**Use when**: The user asks which of their rare variants deserve attention, wants candidate variants for a condition or a set of HPO terms, or asks what they are a carrier for.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `hpo_ids` (array of string); `max_population_frequency` (number, default 0.01, at most 0.05); `limit` (integer, default 50, at least 1).

**Not for**: Common-variant markers (`health_markers.scan_markers`), polygenic scores, medication response, the full ClinVar inventory including benign and drug-response rows (`clinvar.scan_candidates`), or naming a diagnosis.

**Example prompts**: Which of my rare variants should I look at? I have seizures and ataxia; which of my variants could be relevant? Am I a carrier for anything?

**Result semantics**: Rows are evidence for review, ordered for reading. Variants without a ClinVar record are not assessed, phase is never determined, and an empty result is not a clinical negative.

### rare_variants.screen_secondary_findings

**Use when**: The user asks whether they carry a medically actionable variant, asks about the ACMG secondary-findings list, or asks about a listed gene such as BRCA1, LDLR, or MYBPC3 across their genome.

**Params**: `min_read_depth` (integer [1, 255] = 10); `min_reference_pairs` (integer [1, 128] = 5); `min_reads_per_direction` (integer [1, 255] = 2); `compare_thresholds` (boolean, default true); `min_block_depth` (integer [1, 255] = 10); `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `fastq_pair` (array of string); `agi_id` (string, session); `agi_path` (path, session); `db` (path, session).

**Not for**: A clinical secondary-findings report, variants without a ClinVar pathogenic classification, copy-number variants, or genes outside the list.

**Example prompts**: Do I have any ACMG secondary findings? Do I carry anything actionable in the cancer or heart genes?

**Result semantics**: A finding is a ClinVar-classified variant observed in this genome and needs clinical confirmation. A gene with no finding is clear only for its assessed variants; the per-gene counts say how many that was.

Omit `fastq_pair` to reuse retained evidence. Check each lane and
`unretained_target_count`. Only `reference_supported` and `indel_reference_supported` add to
`technical_assessment`. Check `site_depths` for measured depth,
`structural_review` for long deletions and `sensitivity.changes` for
decisions that change across read cutoffs. Depth alone cannot exclude a deletion. For fresh scans, supply approved R1
and R2 paths in order. A matching reference and identity markers are
required. Poll the returned job. Report pair counts separately. They do
not establish depth, genotype or absence. Strict counts stay unchanged.

### rare_variants.list_secondary_findings_genes

**Use when**: The user asks which genes the secondary-findings screen covers, or before describing the screen's scope.

**Params**: none.

**Not for**: Reading a personal genome.

**Example prompts**: Which genes are on the ACMG secondary-findings list? Is PALB2 on the list?

**Result semantics**: Public list metadata only; it says nothing about any person.


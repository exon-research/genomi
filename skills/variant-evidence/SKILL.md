---
name: variant-evidence
description: |
  Answer specific rsID, allele, gene, region, genotype, and absence/callability
  questions using explicit session context or public evidence.
tools:
  - genomi.describe_context
  - variant.resolve
  - variant.find_gene_variants
  - variant.fetch_rsid_coordinates
  - variant.fetch_effect_predictions
  - variant.match_effect_predictions
  - variant.query_effect_predictions
  - active_genome_index.classify_genotype_support
  - active_genome_index.classify_region_callability
  - variant.gather_allele_context
  - variant.gather_gene_context
mutating: true
---

# Variant And Gene Evidence

Use this skill when the user asks about a specific rsID, allele, gene, genomic
region, observed genotype, absence/reference claim, or whether the user's own
Active Genome Index supports a claim.

## Goal

Answer with the smallest evidence packet needed. Use sample support and
callability checks when the claim requires them.

For public questions use `include_active_genome_index=false` with no genome
selectors. For personal questions check `genomi.describe_context` first.
Use the approved `agi_id` for the intended genome.

Use `variant.resolve` as the umbrella first lookup when the user's target is an
rsID, coordinate, exact allele, locus, region, or mixed text. It resolves
flexible input, checks the Active Genome Index, gathers existing deterministic
ClinVar/population/reviewed-source facts, and can search explicitly selected
accessible Active Genome Index records with `agi_id` or `include_known_active_genome_indexes`.

> **Convention:** See `skills/conventions/evidence-quality.md`.
> **Convention:** See `skills/_output-rules.md`.

## Contract

Contract:

- Personal variant claims are grounded in the selected Active Genome Index.
- Public-only variant answers are clearly marked public-only.
- Absence/reference claims require callability.
- Positive allele claims use genotype support when answer confidence matters.
- Medical meaning beyond static rows uses Journal source-review memory.
- Read the cited effect evidence separately from the genotype. For a curated
  marker, `next_actions` offers `health_markers.list_domains` for public
  evidence, comparisons across genomes or an unassessed genotype. A personal
  `health_markers.scan_markers` action carries the approved genome ID and
  quality thresholds.
  Other rsIDs can lead to `gwas.compare_variant_associations` and variants with
  no ClinVar record can lead to `variant.fetch_effect_predictions`.
- A computational prediction is a model's output, not a clinical
  classification. Report it with the model's name and score, and keep it
  apart from ClinVar and curated evidence.
- An empty ClinVar section means "no record" only when the ClinVar library for
  the genome's build is installed. When it is not, the envelope lists it under
  `coverage.libraries` with `state: missing` and carries an `install_library`
  next action.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Choosing evidence for a gene or allele

For a public question, set `include_active_genome_index=false` on either gather
operation. This excludes personal matches and sample rows even in an approved
session. Omit `agi_id` and `matches` for a public request. Use `agi_id` on its own
to return to one approved profile, or set `include_active_genome_index=true`
to require the selected profile. Without a selector, a gather still uses an
approved profile when available unless given a standalone store.

A follow-up with `required_params` needs the indicated inputs from the original
request. Supply the same local store when `db` is required. An unfilled
`missing_inputs` hint describes an optional future step.

## Tools

### variant.gather_allele_context

**Use when**: The agent needs a consolidated context pack for one exact allele before interpreting or reporting it.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `agi_id` (string, session); `include_active_genome_index` (boolean, session); `db` (path, session); `matches` (path, session); `genome_build` (string, default GRCh38, session); `population_source` (string); `population` (string).

**Result semantics**: Combines stored sample/static/population/research evidence; missing sections are facts for the agent to interpret.

### variant.gather_gene_context

**Use when**: a selected gene needs existing sample, ClinVar, and reviewed-research context before synthesis.

**Params**: `gene` (string, required); `agi_id` (string, session); `include_active_genome_index` (boolean, session); `db` (path, session); `matches` (path, session); `genome_build` (string, default GRCh38, session).

**Result semantics**: Combines stored gene-scoped sample, static, and reviewed research evidence; absence of a section is not negative evidence by itself.

### variant.find_gene_variants

Find passing variant records in an approved Active Genome Index that overlap
managed GENCODE gene intervals for 1–10 candidate genes.

**Params**: `genes` (array of string, required); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, session); `agi_id` (string, session); `cursor` (string); `per_gene_limit` (integer [1, 200] = 100).

**Use when**: A public-evidence or phenotype investigation has produced a
small, explicit candidate-gene set and the user has authorized access to the
selected Active Genome Index.

**Not for**: discovering or ranking candidate genes, interpreting pathogenicity,
consumer genotype-array indexes that lack ref/alt variant records, or claiming
that an empty interval scan rules out disease.

**Result semantics**: `match_basis=gencode_gene_interval_overlap` means only
coordinate overlap. Review `unresolved_genes`, truncation fields, genotype
support, public variant evidence, and clinical confirmation before synthesis.
If the matching GENCODE library is missing, the operation returns
`requires_library_install`; this is a blocked evidence scope, not a negative
genome result.

### variant.fetch_rsid_coordinates

**Use when**: `variant.resolve` reports `rsid_coordinates: unresolved` — the rsID is not in the installed public evidence and the selected genome does not label its records with rsIDs, so it can only be read by position.

**Params**: `rsid` (string, required); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, session).

**Not for**: interpreting the variant, or reading the genome; it sends only the public rsID to Ensembl and returns public coordinates.

`coordinates` lists primary-assembly placements with the reference allele
first. Each `variant.resolve` action is public and preserves the build. It
looks up a single-base substitution by position and other variants by region.
For a personal read, add the original approved `agi_id` and any requested
quality thresholds to those parameters. Keep `include_active_genome_index=false`
to exclude any other active genome. Confirm callability before claiming absence.

`in_scope_empty` means no primary placement was returned for this build.
`source_unavailable` leaves the lookup unresolved.

### variant.fetch_effect_predictions

Choose `local_avi` for offline AVI lookup or `public_atlas_api` for an explicitly requested public Atlas lookup under non-commercial research terms. Both take GRCh38 nuclear SNV coordinates with REF and ALT. The API needs the optional AlphaGenome SDK and `ALPHAGENOME_API_KEY` on the server. Personal matching uses `variant.match_effect_predictions` locally.

**Params**: `variants` (array of object, required); `source` (string, one of standard | local_avi | public_atlas_api, default standard); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, session). Each variant is an object with rsid alone, or with chrom, pos, ref and alt together; at most 50 variants.

**Use when**: A variant has no ClinVar record and no curated marker, and the question is what it might do. `variant.resolve` names this tool in `next_actions` for such a variant. One call scores a short list of variants.

**Not for**: clinical classification or diagnosis; concluding that a variant is harmless; reading the genome. The standard source sends each variant's rsID, or its chromosome, position, and alleles, to the Ensembl REST service, and the affected genes' Ensembl identifiers to the gnomAD API. No sample, genotype, or user detail is sent.

**Example prompts**: This BRCA2 missense variant isn't in ClinVar; what do prediction models say? Look up the local AVI scores for these public SNVs.

**Result semantics**: `evidence_kind` is `computational_prediction`. `models` states, for each model, its release, licence, published thresholds, and `covers_only`: the only variant types it scores. `variant_predictions` holds one record per alternate allele, in input order; an rsID with several alternate alleles returns one record for each, so use the record whose `alt` the genome carries. Records for an rsID spell alleles as Ensembl does (`-` for the empty side of an insertion or deletion); records for a `chrom`/`pos`/`ref`/`alt` input keep the input's spelling.

Each model under `predictions` has its own `coverage_state`: `data_returned` with the score or class, `out_of_scope_for_input` when the model does not score that variant type, `in_scope_empty` when it does but the source holds no value. Neither of the last two is a benign result. AlphaMissense scores single-nucleotide missense variants only. LOFTEE rates stop-gained, frameshift, and essential splice-site variants only. AVI also covers noncoding GRCh38 nuclear SNVs.

`gene_constraint` describes how tolerant the gene is of loss-of-function variation (gnomAD LOEUF and pLI), not what this variant does; it is reported only beside a variant that a model covers. `transcript_basis` says which transcript the consequence was computed on.

`reason: reference_allele_mismatch` means `ref` is not the base the stated genome build has at that position (`reference_allele` is); confirm the build and alleles before retrying. `reason: variant_not_annotated_by_source` means Ensembl does not hold the rsID. `status: source_unavailable` means Ensembl could not be reached and nothing was learned. A `gene_constraint` with `coverage_state: source_unavailable` means only the gnomAD lookup failed. When the optional `alphagenome-avi-grch38` library is installed locally on GRCh38, local AlphaGenome AVI scores are also attached for nuclear SNVs; note that AVI is a composite model incorporating AlphaMissense and trained with gnomAD v4.1 frequency labels, so do not double-count those as independent signals.

### variant.match_effect_predictions

**Use when**: The user wants to match their approved GRCh38 Active Genome Index locally against an installed genome-wide prediction library (starting with `alphagenome-avi-grch38`) without sending personal variants to an external service.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `model` (string, one of alphagenome_avi, default alphagenome_avi); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, session); `chromosomes` (array of string); `parallel_workers` (integer [1, 16]); `remove_shared_download` (boolean, default false); `force` (boolean, default false).

**Not for**: clinical classification or diagnosis; scoring indels, structural variants, or mitochondrial variants (explicitly counted as out-of-scope in `coverage_audit`); or GRCh37 genomes without a matching build library.

**Result semantics**: Completely offline. Streams observed SNVs from the approved Active Genome Index, persists a compact personal prediction store bound to the genome snapshot, and supports resuming interrupted runs by chromosome. By default the shared download remains available for other genomes. Only when the user asks to release it, set `remove_shared_download=true` on a whole-genome match and check `shared_download.status`. After public library cleanup, a covered request can reuse completed personal scores for the approved snapshot. `reused_personal_store` reports the saved release. A forced rebuild or expanded scope requires the public library. Inspect `coverage_audit` for non-SNVs, unsupported contigs, and reference mismatches, and `score_summary` for genome-wide score counts.

### variant.query_effect_predictions

**Use when**: Personal effect predictions have been matched and the user wants to explore high-impact personal SNVs offline under composable score, sequencing quality, region, candidate-gene, gene-constraint, regulatory-element, local ClinVar, and local population-frequency filters.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `agi_id` (string, session); `agi_path` (path, session); `model` (string, one of alphagenome_avi, default alphagenome_avi); `min_phred` (number [0.0, 100.0] = 20.0); `min_raw_score` (number [-10.0, 20.0]); `pass_only` (boolean, default true); `include_unreported_quality` (boolean, default false); `chrom` (string); `region` (string); `genes` (array of string); `gene_flank_bp` (integer [0, 100000] = 0); `max_gene_loeuf` (number [0.0, 2.0]); `regulatory_only` (boolean, default false); `clinvar_filter` (string, one of any | unclassified_only | vus_or_conflicting | matched_only, default any); `max_population_frequency` (number, at most 1.0); `include_local_context` (boolean, default true); `sort_by` (string, one of phred | raw_score | position, default phred); `limit` (integer [1, 200] = 50); `cursor` (string).

**Not for**: concluding that a high PHRED score implies disease probability, treating a nearby gene (`gene_flank_bp`) as a proven regulatory target, or treating an unreported local allele frequency as proven rarity.

**Result semantics**: Completely offline; changing thresholds does not re-scan the public prediction file. Each row separates `observation` (genotype, filter, depth, genotype quality), `prediction` (model, raw score, PHRED genome-wide rank), optional local `clinvar`, `overlapping_genes` (`coding_exon` / `utr` / `non_coding_exon` / `intronic_or_gene_body` or `genomic_location_class: intergenic`), `regulatory_elements` (ENCODE cCRE classes), `gene_constraint` (gnomAD v4.1 LOEUF/pLI), `population_frequency`, and `gene_associations` (stating exact interval overlap vs. flanking window with `regulatory_target_established: false`). Inspect `local_context_sources` to see which local libraries were consulted. AVI is a composite model incorporating AlphaMissense and gnomAD v4.1 frequency labels; do not treat those sources as independent confirmations.

### variant.resolve

**Use when**: The user gives an rsID, chromosome coordinate, allele string, locus, region, or mixed variant text and needs deterministic facts before interpretation. The agent wants one lookup that can check the selected Active Genome Index and optionally approved previously parsed Active Genome Index records.

**Params**: `db` (path, session); `shared_db` (path, session); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `min_read_depth` (integer [1, 255] = 10); `min_reference_pairs` (integer [1, 128] = 5); `min_reads_per_direction` (integer [1, 255] = 2); `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `query` (string); `rsid` (string); `region` (string); `genome_build` (string, default GRCh38, session); `agi_id` (string, session); `include_active_genome_index` (boolean); `include_known_active_genome_indexes` (boolean, default false); `include_fail` (boolean, default false); `limit` (integer, default 20). Input constraint: provide at least one of these requirement groups: query; region; rsid; chrom, pos.

**Not for**: ranking population-trait candidate rsIDs; use gwas.compare_variant_associations for that task.

**Example prompts**: What is known about rs429358, and do I have it?

**Result semantics**: Returns resolved targets, local sample matches from Active Genome Index records, stored ClinVar/population/research facts, and target_inventory facts for host-agent synthesis. Previously parsed Active Genome Index records are searched only when agi_id or include_known_active_genome_indexes is supplied and scoped access is approved. ClinVar, Mendelian, stored research, and sample evidence are interpretation context, not population-trait lead-variant ranking evidence. target_inventory exposes resolved rsID, allele, sample, support, population, and reviewed-research facts; unanswered_answer_components identifies unresolved lookup components and missing inputs. The host agent decides whether any additional operation is relevant to the user's question.

## Evidence Requirements

- Positive personal allele claims use sample observation plus genotype support
  from `active_genome_index.classify_genotype_support` or a current private `genotype_support` row.
- Negative or reference claims use `active_genome_index.classify_region_callability`.
- Medical meaning beyond static rows uses the Journal source-review sub-skill
  in the source research skill and reviewed findings stored with
  `research.record`.
- Gene/variant background with public-only context uses `research.list_sources`,
  `research.query`, `research.search`, or public research.

## Gene Synthesis Checks

When `variant.gather_gene_context` is the selected evidence packet, cover only
the pieces supported by the returned data and reviewed sources:

- Gene function in the user's question context.
- Sample observations and zygosity limits.
- ClinVar/static database labels with informational interpretation wording.
- Inheritance, mechanism, and penetrance only when supported by reviewed
  sources.
- Population evidence tension when allele frequency affects interpretation.
- Shared public-source knowledge versus private user-specific interpretation.
- Citations for every finding that reaches the user-facing answer.

Use explicit user/source evidence for phenotype, family history, medications,
and phase. Use source titles or URLs as citations, not evidence classes. Keep
medical language informational and include clinical-confirmation boundaries.

## User-Facing Answer Shape

Lead with whether the file contains/supports the allele or region claim. Then
explain what public evidence supports, its limitations, and what would reduce
uncertainty.

## Routing Checks

- Use callability for negative or reference claims.
- Use `variant.resolve` before narrower VCF or evidence tools when the input can
  be interpreted multiple ways or may exist in the Active Genome Index.
- Use `variant.find_gene_variants` only after another evidence stream has
  produced a bounded candidate-gene set. For a longer scan, pass
  `next_cursor` as `cursor` with the same genome and genes. Each page advances
  all genes. Use record keys to join overlapping genes across pages. An empty
  later page for one gene describes only the remaining records.
- Check ref/alt when rsID interpretation depends on the exact allele.
- Keep gene background separate from sample-specific interpretation.
- Use target-specific evidence packets for final interpretation.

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

Run `genomi.describe_context` first if the Active Genome Index is unknown. If an active
Active Genome Index exists, use it for sample-specific lookup. With public-only
context, answer from public/source evidence or ask the user for a file only
when personal evidence is required.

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
- A genotype read says which alleles are carried, not what they mean.
  `next_actions` names the tool that holds the effect evidence for the variant
  that was read: `health_markers.scan_markers` for a curated marker,
  `gwas.compare_variant_associations` for any other rsID, and
  `variant.fetch_effect_predictions` for a variant with no ClinVar record.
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

## Tools

### active_genome_index.classify_genotype_support

Classify whether one exact allele has enough sample support to be used in a personal interpretation.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, taken from the session when omitted); `agi_path` (path, taken from the session when omitted); `output` (path); `genome_build` (string, default auto, taken from the session when omitted); `reference_fasta` (path, taken from the session when omitted); `min_depth` (integer, default 10); `min_gq` (integer, default 20).

**Use when**: A user-specific interpretation depends on whether one exact allele is actually supported by Active Genome Index genotype/QC evidence.

**Why necessary**: A reported variant match still needs depth, genotype quality, and allele support before user-specific wording is justified.

**Example prompts**: Does this exact allele have enough support in my Active Genome Index?

**Result semantics**: Returns support_status and evidence_class; the host agent decides whether weak or missing support is a gap.

### active_genome_index.classify_region_callability

Classify whether a region can support reference or absence claims.

**Params**: `region` (string, required); `db` (path, taken from the session when omitted); `agi_path` (path, taken from the session when omitted); `output` (path); `genome_build` (string, default auto, taken from the session when omitted); `min_depth` (integer, default 10); `min_covered_fraction` (number, default 0.95); `limit` (integer, default 5000).

**Use when**: A negative, reference, absent-marker, or no-variant claim depends on whether the region was callable.

**Why necessary**: Absence claims require callability; a missing variant in a poorly covered region is not evidence of absence.

**Example prompts**: Can this region support saying a variant was absent?

**Result semantics**: Returns callability_status and support for negative/reference wording; the host agent writes the claim.

### variant.gather_allele_context

Gather existing sample, static, population, and reviewed research evidence for one allele.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, taken from the session when omitted); `matches` (path, taken from the session when omitted); `genome_build` (string, default GRCh38, taken from the session when omitted); `population_source` (string); `population` (string).

**Use when**: The agent needs a consolidated context pack for one exact allele before interpreting or reporting it.

**Why necessary**: Variant reports need sample, static, population, and reviewed-research evidence gathered without recomputing unrelated evidence.

**Result semantics**: Combines stored sample/static/population/research evidence; missing sections are facts for the agent to interpret.

### variant.gather_gene_context

Gather existing sample, ClinVar, and reviewed research evidence for one gene.

**Params**: `gene` (string, required); `db` (path, taken from the session when omitted); `matches` (path, taken from the session when omitted); `genome_build` (string, default GRCh38, taken from the session when omitted).

**Use when**: a selected gene needs existing sample, ClinVar, and reviewed-research context before synthesis.

**Why necessary**: Gene-level interpretation needs gene-scoped context, which is different from one exact variant lookup.

**Result semantics**: Combines stored gene-scoped sample, static, and reviewed research evidence; absence of a section is not negative evidence by itself.

### variant.find_gene_variants

Find passing variant records in an approved Active Genome Index that overlap
managed GENCODE gene intervals for 1–10 candidate genes.

**Params**: `genes` (array of string, required); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, taken from the session when omitted); `agi_id` (string, taken from the session when omitted); `per_gene_limit` (integer, default 100, at most 200).

**Use when**: A public-evidence or phenotype investigation has produced a
small, explicit candidate-gene set and the user has authorized access to the
selected Active Genome Index.

**Why necessary**: A source VCF may not carry gene annotations. This operation
resolves exact symbols through the matching-build GENCODE library, then reads
only those bounded intervals through the Active Genome Index reader.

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

Fetch the chromosome, position, and alleles of one rsID in a genome build from the Ensembl Variation API.

**Params**: `rsid` (string, required); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, taken from the session when omitted).

**Use when**: `variant.resolve` reports `rsid_coordinates: unresolved` — the rsID is not in the installed public evidence and the selected genome does not label its records with rsIDs, so it can only be read by position.

**Why necessary**: A VCF or gVCF often carries no rsID labels. Without coordinates in the genome's own build, an rsID lookup misses a variant the genome does carry.

**Not for**: interpreting the variant, or reading the genome; it sends only the public rsID to Ensembl and returns public coordinates.

**Result semantics**: `coordinates` lists each primary-assembly placement with `alleles` (reference allele first). `next_actions` carries one ready-to-run `variant.resolve` read per placement (by position for a single-base substitution, by region otherwise); it returns whichever allele the genome carries there. A callset that lists only variant sites returns no record where the genome matches the reference, so confirm an absence with `active_genome_index.classify_region_callability`. `in_scope_empty` means Ensembl does not hold the rsID; `source_unavailable` means the lookup could not be made and is not evidence either way.

### variant.fetch_effect_predictions

Fetch computational effect predictions for up to 50 variants: AlphaMissense missense pathogenicity, LOFTEE loss-of-function confidence, and gnomAD gene constraint.

**Params**: `variants` (array of object, required); `genome_build` (string, one of GRCh37 | GRCh38, default GRCh38, taken from the session when omitted). Each variant is an object with rsid alone, or with chrom, pos, ref and alt together; at most 50 variants.

**Use when**: A variant has no ClinVar record and no curated marker, and the question is what it might do. `variant.resolve` names this tool in `next_actions` for such a variant. One call scores a short list of variants.

**Why necessary**: Most rare variants have no catalogue record. A model score with its stated scope is the only effect evidence there is for them.

**Not for**: clinical classification or diagnosis; concluding that a variant is harmless; reading the genome. It sends each variant's rsID, or its chromosome, position, and alleles, to the Ensembl REST service, and the affected genes' Ensembl identifiers to the gnomAD API. No sample, genotype, or user detail is sent.

**Example prompts**: This BRCA2 missense variant isn't in ClinVar; what do prediction models say? Score these rare variants from my genome.

**Result semantics**: `evidence_kind` is `computational_prediction`. `models` states, for each model, its release, licence, published thresholds, and `covers_only`: the only variant types it scores. `variant_predictions` holds one record per alternate allele, in input order; an rsID with several alternate alleles returns one record for each, so use the record whose `alt` the genome carries. Records for an rsID spell alleles as Ensembl does (`-` for the empty side of an insertion or deletion); records for a `chrom`/`pos`/`ref`/`alt` input keep the input's spelling.

Each model under `predictions` has its own `coverage_state`: `data_returned` with the score or class, `out_of_scope_for_input` when the model does not score that variant type, `in_scope_empty` when it does but the source holds no value. Neither of the last two is a benign result. AlphaMissense scores single-nucleotide missense variants only. LOFTEE rates stop-gained, frameshift, and essential splice-site variants only. No model here scores synonymous, in-frame, intronic, UTR, regulatory, or other splice-region variants; such a record is `out_of_scope_for_input` with `reason: variant_type_outside_every_model_scope`.

`gene_constraint` describes how tolerant the gene is of loss-of-function variation (gnomAD LOEUF and pLI), not what this variant does; it is reported only beside a variant that a model covers. `transcript_basis` says which transcript the consequence was computed on.

`reason: reference_allele_mismatch` means `ref` is not the base the stated genome build has at that position (`reference_allele` is); confirm the build and alleles before retrying. `reason: variant_not_annotated_by_source` means Ensembl does not hold the rsID. `status: source_unavailable` means Ensembl could not be reached and nothing was learned. A `gene_constraint` with `coverage_state: source_unavailable` means only the gnomAD lookup failed.

### variant.resolve

Resolve one variant target and return deterministic public, local sample, and stored evidence facts.

**Params**: `db` (path, taken from the session when omitted); `shared_db` (path, taken from the session when omitted); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `query` (string); `rsid` (string); `region` (string); `genome_build` (string, default GRCh38, taken from the session when omitted); `agi_id` (string, taken from the session when omitted); `include_active_genome_index` (boolean); `include_known_active_genome_indexes` (boolean, default false); `include_fail` (boolean, default false); `limit` (integer, default 20).

**Use when**: The user gives an rsID, chromosome coordinate, allele string, locus, region, or mixed variant text and needs deterministic facts before interpretation. The agent wants one lookup that can check the selected Active Genome Index and optionally approved previously parsed Active Genome Index records.

**Why necessary**: Precise variant questions need deterministic target resolution before public or personal evidence can be interpreted.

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
  produced a bounded candidate-gene set; it does not generate candidates.
- Check ref/alt when rsID interpretation depends on the exact allele.
- Keep gene background separate from sample-specific interpretation.
- Use target-specific evidence packets for final interpretation.

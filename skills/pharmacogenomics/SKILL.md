---
name: pharmacogenomics
description: |
  Answer drug-response, medication, PharmGKB-style, PGxDB, ATC, DrugBank,
  gene-drug, and variant-drug questions using public PGx evidence plus local
  sample genotype support when an Active Genome Index is selected.
tools:
  - genomi.describe_context
  - pharmacogenomics.review_medication
  - pharmacogenomics.describe_gene_requirements
  - pharmacogenomics.preflight_pharmcat
  - pharmacogenomics.prepare_outside_call_tsv
  - pharmacogenomics.validate_outside_call_tsv
  - pharmacogenomics.import_pharmcat_artifacts
  - pharmacogenomics.check_pharmcat
  - pharmacogenomics.run_pharmcat
  - pharmacogenomics.fetch_clinpgx
  - pharmacogenomics.fetch_fda_labels
  - pharmacogenomics.fetch_pgxdb
  - variant.resolve
  - active_genome_index.classify_genotype_support
  - research.list_sources
  - research.record
  - research.query
mutating: true
---

# Pharmacogenomics

Use this skill when the user asks about medication response, PGx guidelines,
drug-gene or variant-drug evidence, PGxDB, ATC codes, DrugBank IDs, PharmCAT,
or pharmacogene sample evidence.

## Contract

- Drug-response claims use public PGx source evidence.
- Personal drug-response statements cite separate local genotype or PGx caller
  support.
- External PGx lookups receive selected public targets only.
- Source-backed PGx findings can be stored as shared reviewed research.
- User-specific sample interpretations can be stored as private reviewed
  research.

> **Convention:** See `skills/conventions/evidence-quality.md`.
> **Convention:** See `skills/_output-rules.md`.

## Primary Flow

1. Use `pharmacogenomics.review_medication` for ordinary medication questions.
   It combines ClinPGx, FDA PGx tables, PGxDB, stored reviewed research, and
   optional selected sample evidence in one bounded review. Set
   `include_active_genome_index=false` for a public review, including
   when passing a database path. Personal notes require the approved
   profile and its registered evidence store.
2. Inspect `evidence_envelope`, `medication_review_matrix`,
   `evidence_matrix`, `target_inventory`, `answer_support`, and
   `unanswered_answer_components` before answering. Treat each
   `medication_review_matrix.rows[]` entry as the review unit.
   Check `public_evidence.source_availability.stored_research_status`.
   A `limit_reached` review has further records. A query failure can also
   leave records unread. With `stored_research_incomplete`, no public
   source was returned and its availability remains unresolved. Try a
   public-only review, increase `limit` up to 25 or check the store as
   appropriate. A private observation cannot substitute for a source.
3. If the answer needs source review beyond returned public records, use
   `research.list_sources`, review the selected public target, then store the
   finding with `research.record`.
4. If the answer needs personal sample evidence, use the Active Genome Index
   only when selected or supplied in this chat. Confirm relevant alleles with
   `variant.resolve` or `active_genome_index.classify_genotype_support`.

## Genes The Data Type Does Not Determine

CYP2D6 and the HLA risk alleles decide the most serious drug reactions and are
not determined by the record classes an Active Genome Index holds. When a
review touches one, `sample_evidence.pharmacogene_determination` carries one
record per gene or HLA allele, every affected `medication_review_matrix` row
carries `gene_determination`, and the envelope carries the matching guidance
code. Read the record before saying anything personal about that gene.

- `structural_and_copy_number_alleles_not_determined` (CYP2D6): the marker
  observations say which allele-defining positions were read;
  `not_determinable_allele_classes` says what no array or VCF-derived index
  can show — whole-gene deletion (`*5`), duplications, CYP2D6/CYP2D7 hybrids,
  hemizygous zygosity, and the indel-defined alleles. Do not report a
  metabolizer phenotype, and do not call the gene normal. A diplotype needs a
  copy-number-aware caller; `pharmacogenomics.prepare_outside_call_tsv` and
  `pharmacogenomics.run_pharmcat` take that call as an outside call.
- `specialized_call_supplied` (CYP2D6): a copy-number-aware caller or PharmCAT
  row supplied the diplotype. Its own verification status still applies.
- `proxy_tag_variant_allele_observed` / `proxy_tag_reference_allele_observed`
  (HLA): a tag SNP stood in for the HLA allele. It is a proxy, never a typing
  result: report the cited source, the populations the tag was validated in,
  and that clinical HLA typing is required to confirm it. `population_validity`
  says whether the sample's own reference-panel context (from
  `ancestry.estimate_population_context`, never a self-reported label) falls
  inside those populations.
- `proxy_tag_not_assayed`, `proxy_tag_allele_representation_unresolved`,
  `no_implemented_proxy_tag`, or any record whose `coverage_state` is
  `out_of_scope_for_input`: the HLA allele was not determined. This is not a
  negative result; say the data type cannot answer it and name clinical HLA
  typing as the step that can.

Use `pharmacogenomics.describe_gene_requirements` for the same catalog outside
a review: its `determination_scope` carries the allele classes, the tag markers
with their validated populations, and the source citations.

## Tool Choices

- `pharmacogenomics.review_medication`: bounded medication evidence review;
  public-only by default, with Active Genome Index evidence when selected.
- `pharmacogenomics.fetch_clinpgx`, `pharmacogenomics.fetch_fda_labels`, and
  `pharmacogenomics.fetch_pgxdb`: focused public PGx source retrieval when the
  medication review needs a source-specific follow-up.
- `pharmacogenomics.describe_gene_requirements`: gene-specific sample evidence
  requirements for named allele matching, outside calls, HLA, MT-RNR1, G6PD,
  and SV/CNV-sensitive genes.
- `pharmacogenomics.check_pharmcat`: check local PharmCAT availability.
- `pharmacogenomics.preflight_pharmcat`: inspect whether the selected Active
  Genome Index can provide a suitable PharmCAT input before running it.
- `pharmacogenomics.prepare_outside_call_tsv` and
  `pharmacogenomics.validate_outside_call_tsv`: prepare or validate specialized
  outside-call evidence for PharmCAT.
- `pharmacogenomics.run_pharmcat`: run broad PharmCAT calling from the selected
  Active Genome Index and return provenance plus `sample_pgx_matrix` rows
  projected from report, phenotype, calls-only, and matcher artifacts.
- `pharmacogenomics.import_pharmcat_artifacts`: import existing PharmCAT JSON,
  TSV, matcher, phenotype, missing-position, or output-directory artifacts and
  return `sample_pgx_matrix`.

PGx capability metadata is exposed through `genomi.list_resources`; there is
no separate PGx capability-listing tool.

## Reading PharmCAT results

Select one output set per import. In a directory with several sets, specify
its exact `base_filename` or supply individual files from one sample.
The sample matrix retains competing calls as `ambiguous_sample_call`.
Only resolved rows can supply known inputs for medication review or private
research payloads. Inspect the artifacts for uncalled genes. Report annotations keep each phenotype with its diplotype in
`gene_calls`. Matcher records include per-gene missing counts when supplied.
`interpretation_readiness.missing_pgx_position_count` counts distinct
chromosome and position pairs across the listed sources. An unavailable count
means coverage is unknown. Zero only applies to the inspected sources.

## Answering

- Mention Active Genome Index evidence only when it changes the medication
  interpretation, limitation, blocker, or next action.
- Keep PGx language informational and recommend clinical confirmation for
  medication decisions.
- Do not infer medication actionability from a genotype alone; connect sample
  evidence to public drug-response evidence.
- Treat user-provided diplotypes, phenotypes, activity scores, and outside
  calls as supplied sample evidence that may need independent confirmation.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### pharmacogenomics.check_pharmcat

**Use when**: The agent needs to know whether broad PharmCAT PGx calling is available before running pharmacogenomics.run_pharmcat.

**Params**: `mode` (string, one of auto | pipeline | jar, default auto); `pipeline_command` (path); `pharmcat_jar` (path); `java_command` (path); `timeout_seconds` (integer, default 15).

**Result semantics**: Reports local PharmCAT executable/jar availability and version probe output for auditability before broad PGx calling.

### pharmacogenomics.describe_gene_requirements

**Use when**: The selected medication or source evidence names a pharmacogene and the agent needs to choose sample evidence, PharmCAT, outside-call, or targeted lookup handling.

**Params**: `gene` (string); `semantic_context` (object).

**Result semantics**: Returns packaged source-backed pharmacogene sample-evidence requirements, candidate tools, and source references for the selected gene.

### pharmacogenomics.fetch_clinpgx

**Use when**: The question involves medication response, adverse effects, CPIC/DPWG guidance, FDA drug-label PGx context, PharmGKB/ClinPGx annotations, or drug plus gene/rsID interpretation.

**Params**: `drug` (string); `gene` (string); `rsid` (string); `chemical_id` (string); `gene_id` (string); `variant_id` (string); `guideline_source` (string, one of all | cpic | dpwg | pro, default all); `include_clinical_annotations` (boolean, default true); `include_labels` (boolean, default true); `include_raw_records` (boolean, default false); `limit` (integer, default 10); `api_url` (string, default https://api.clinpgx.org/v1); `semantic_context` (object).

**Result semantics**: Fetches public guideline, annotation, and label rows; raw API records are opt-in with include_raw_records; personal interpretation requires separate local genotype or diplotype evidence.

### pharmacogenomics.fetch_fda_labels

**Use when**: The question needs FDA biomarker-labeling table context or FDA pharmacogenetic association table context for a selected drug or gene.

**Params**: `drug` (string); `gene` (string); `source` (string, one of all | biomarkers | associations, default all); `include_raw_rows` (boolean, default false); `limit` (integer, default 25); `biomarkers_url` (string, default https://www.fda.gov/drugs/science-and-research-drugs/table-pharmacogenomic-biomarkers-drug-labeling); `associations_url` (string, default https://www.fda.gov/medical-devices/precision-medicine/table-pharmacogenetic-associations); `semantic_context` (object).

**Result semantics**: Fetches official FDA table rows; keep biomarker-labeling rows separate from pharmacogenetic-association rows and combine with separate sample evidence for personal interpretation.

### pharmacogenomics.fetch_pgxdb

**Use when**: The question involves medication response, adverse effects, pharmacogenomics, PharmGKB-style evidence, a drug plus rsID, or a drug plus gene.

**Params**: `drug` (string); `atc_code` (string); `drugbank_id` (string); `rsid` (string); `gene` (string); `variant_marker` (string); `include_raw_records` (boolean, default false); `limit` (integer, default 25); `api_url` (string, default https://pgx-db.org/rest-api); `semantic_context` (object).

**Result semantics**: Fetches public PGxDB rows; sample interpretation requires separate local genotype evidence.

### pharmacogenomics.import_pharmcat_artifacts

Import existing PharmCAT report JSON, calls-only TSV, matcher JSON, phenotype JSON, missing-position VCF, or output directory without executing PharmCAT.

**Params**: `output_dir` (path); `base_filename` (string); `report_json` (path); `calls_only_tsv` (path); `match_json` (path); `phenotype_json` (path); `missing_pgx_positions_vcf` (path).

**Use when**: The agent has existing PharmCAT artifacts and needs sample-side PGx evidence without running local PharmCAT.

**Result semantics**: Parses existing PharmCAT artifacts into `sample_pgx_matrix`, evidence summaries, and record_research_payloads used by pharmacogenomics.run_pharmcat, including interpretation readiness and missing-position review facts.

### pharmacogenomics.preflight_pharmcat

**Use when**: The agent needs read-only Active Genome Index structure, sample-column, genotype-field, or header evidence before broad PharmCAT PGx calling.

**Params**: `agi_path` (path, session).

**Result semantics**: Returns local AGI-derived preflight facts without exposing the raw AGI path; PharmCAT coverage sufficiency is judged from execution artifacts, especially missing PGx position review.

### pharmacogenomics.prepare_outside_call_tsv

**Use when**: The agent has specialized caller output for HLA-A, HLA-B, CYP2D6, MT-RNR1, or another pharmacogene and needs a PharmCAT outside-call TSV.

**Params**: `caller_output_file` (path); `caller_format` (string, one of auto | pharmcat_tsv | generic_table | optitype | stellarpgx_summary, default auto); `output_file` (path); `sample` (string); `max_rows` (integer, default 200).

**Result semantics**: Writes a canonical outside-call TSV under Genomi output storage or the requested output_file, validates it, and returns output.path for pharmacogenomics.run_pharmcat with parsed rows, invalid rows, warnings, caller format, and sample identity facts.

### pharmacogenomics.review_medication

Review medication pharmacogenomic evidence as medication-first rows combining ClinPGx guideline/label context, FDA PGx table rows, PGxDB association evidence, Active Genome Index rsID lookup when selected, implemented marker-definition evidence when selected, evidence components, and target inventory.

**Params**: `db` (path); `shared_db` (path); `drug` (string); `atc_code` (string); `drugbank_id` (string); `rsid` (string); `gene` (string); `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `indication` (string); `dose` (string); `current_medications` (string); `allergies_or_contraindications` (string); `known_genotype` (string); `known_diplotype` (string); `known_phenotype` (string); `known_activity_score` (string); `known_pgx_source` (string); `source_sample_pgx_row_id` (string); `semantic_context` (object); `genome_build` (string, default GRCh38); `include_active_genome_index` (boolean); `include_known_active_genome_indexes` (boolean, default false); `include_stored_research` (boolean, default true); `include_record_research_payloads` (boolean, default false); `limit` (integer, default 10); `clinpgx_api_url` (string); `pgxdb_api_url` (string); `fda_biomarkers_url` (string); `fda_associations_url` (string).

**Use when**: Combines public PGx evidence with selected active-genome-index or marker evidence for one medication.

**Not for**: diagnosing disease risk; it is medication-response evidence.

**Example prompts**: Does my DNA say anything about clopidogrel?

**Result semantics**: Returns `medication_review_matrix` where each row carries drug, gene, variant/diplotype/phenotype, recommendation/source text, evidence IDs, sample relevance, and row readiness; the matrix states the clinical boundary once. Public-only by default unless active-genome-index context is selected.

### pharmacogenomics.run_pharmcat

Run a local PharmCAT installation from an approved Active Genome Index for broad PGx diplotype, phenotype, recommendation artifacts, and `sample_pgx_matrix` rows.

**Params**: `agi_path` (path); `output_dir` (path); `base_filename` (string); `mode` (string, one of auto | pipeline | jar, default auto); `pipeline_command` (path); `pharmcat_jar` (path); `java_command` (path); `sample` (string); `sample_file` (path); `sample_metadata` (path); `outside_call_file` (path); `reporter_sources` (string); `research_mode` (string); `max_memory` (string); `max_concurrent_processes` (integer); `include_reporter_json` (boolean, default true); `include_calls_only_tsv` (boolean, default true); `probe_version` (boolean, default true); `dry_run` (boolean, default false); `timeout_seconds` (integer, default 7200).

**Use when**: Runs local PharmCAT from the selected Active Genome Index to generate broad PGx diplotype, phenotype, and recommendation artifacts.

**Result semantics**: Runs local PharmCAT as sample-side PGx evidence generation; returns input preflight, runtime provenance, outside-call validation, `sample_pgx_matrix`, artifacts, warnings, interpretation readiness, and record_research_payloads for synthesis.

### pharmacogenomics.validate_outside_call_tsv

**Use when**: The PGx sample evidence path already has a PharmCAT outside-call TSV for CYP2D6, HLA-A, HLA-B, MT-RNR1, or another specialized caller result before PharmCAT execution.

**Params**: `outside_call_file` (path); `max_rows` (integer, default 200).

**Result semantics**: Validates outside-call TSV shape, hides the local path, returns parsed rows, invalid rows, warnings, and explains that outside calls override PharmCAT VCF-derived calls for the same gene.


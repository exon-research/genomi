---
name: clinvar
description: |
  Build and inspect ClinVar exact-match evidence and candidate inventories.
  Use for clinical labels, VUS/conflict, carrier context, and drug-response rows.
tools:
  - genomi.check_libraries
  - clinvar.match_variants
  - clinvar.query_matches
  - clinvar.scan_candidates
  - variant.gather_allele_context
  - variant.gather_gene_context
mutating: true
---

# ClinVar Evidence

Use this skill when the user asks about clinical labels, carrier findings,
pathogenic/likely pathogenic entries, VUS, conflicting classifications, drug
response, risk-factor labels, or ClinVar-derived discovery.

## Goal

For a combined first pass, use the health-markers skill and
`health_markers.review_genome`. For a ClinVar inventory, read
`candidates_by_evidence_group` for observations, ClinVar IDs, match basis,
call quality and review. `candidate_review_groups` gives counts by review type.

> **Convention:** See `skills/conventions/evidence-quality.md`.

## Contract

- ClinVar matches provide exact/static evidence for source-backed
  interpretation.
- Exact matching requires the optional build-specific library
  `clinvar-grch38` or `clinvar-grch37`.
- Candidate inventories are variant-level evidence, not interpretation.
- Candidate review groups are review targets. A heterozygous P/LP group can be
  carrier-relevance evidence; it is not a carrier-status conclusion.
- `clinvar.scan_candidates` returns a bounded table of grouped evidence,
  warnings, and coverage; use those fields rather than inferring priority from
  prose.
- By default, `clinvar.scan_candidates` includes P/LP, conflicting, VUS,
  risk/association/protective, drug-response, and benign ClinVar groups.
- `summary.selected_candidate_variants` counts unique alleles. One allele can
  appear in several groups. `summary.group_rows` counts those rows across the
  selection. Each group reports its `selected` total, zero-based `offset`
  and `emitted` count for this page.
- To continue a scan or the health overview, use the
  `continue_candidate_inventory` action in `evidence_envelope.next_actions`
  with its returned parameters until `remaining` reaches zero. A group's
  `how_to_select` starts that group from its first row. If an action lists
  `db` in `required_params`, reuse the original local database override.
- Restart without a cursor when changing the selection or after a change to
  the approved genome, evidence or ClinVar release.
- When a lookup identifies a single approved genome with stale evidence,
  the `refresh_genome_matches` action supplies its `agi_id` and build in
  `params`. Running `clinvar.match_variants` separately writes local matches
  for that genome. Pick one profile before refreshing a multi-profile review.
- If ClinVar matches are missing, `clinvar.scan_candidates` materializes them
  from the Active Genome Index before building the candidate inventory.
- When matching or scanning reclaims duplicate public records,
  `clinvar_compaction.reclaimed_bytes` reports the space saved. A pending
  cleanup retries on the next match or scan.
- VUS, conflicts, and low-review assertions are downgraded unless reviewed
  source evidence supports a stronger claim.
- Drug-response rows use pharmacogenomic source context before actionability is
  implied.

### Searching the matched source records

Use `clinvar.query_matches` to inspect the individual ClinVar VCF records
matching an approved genome. It keeps disagreements, repeated observations
and records without a candidate group. No priority or significance filter
is applied. To rank grouped evidence use `clinvar.scan_candidates`.

- Filter on `genes`, `condition_terms`, `condition_ids`, `variation_ids` or
  `rsids`. Values in each list are alternatives. Every supplied field must
  match the same source record. Different labels and identifiers on that
  record need not refer to the same condition. Omit filters for every match.
- Symbols, condition identifiers and rsIDs match exactly ignoring case.
  Condition terms match contiguous words within one label ignoring case and
  punctuation. No synonyms or ontology expansion. Use the numeric Variation
  ID as a string. An Allele ID or submission accession identifies something
  different.
- `page.total` counts sample-call and source-record pairs. Follow
  `continue_match_query` until `page.remaining` is zero. Supply a custom
  database again if requested. Restart if the release, selection or source
  changes. For a local file of every match, `clinvar.match_variants` can write
  the full unfiltered JSONL to an approved private output path.
- Check `match_basis`, `sample_call`, any `locus_issue` and liftover before
  interpreting a match. This covers passing observed calls. Missing rows
  cannot establish reference genotypes or exclude a condition.
- The `clinvar` fields describe a source record in the stated local release.
  A public Variation link may show newer data. Aggregate labels cannot be
  assigned to a specific submitter or to each condition in a list. Frequency
  fields in `info` are source annotations. Do not assign a vector to an
  allele without resolving the source allele order.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### clinvar.match_variants

**Use when**: After an Active Genome Index and the matching build-specific ClinVar library are available to materialize exact ClinVar/sample matches.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default auto, session); `force` (boolean, default false).

### clinvar.query_matches

**Use when**: A question needs the matched source rows for a gene, condition, identifier or whole approved genome.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `genome_build` (string, default auto, session); `genes` (array of string); `condition_terms` (array of string); `condition_ids` (array of string); `variation_ids` (array of string); `rsids` (array of string); `cursor` (string).

### clinvar.scan_candidates

Build a deterministic candidate inventory and candidate review groups from exact ClinVar matches, materializing those matches from the Active Genome Index when needed.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `common_frequency_min` (number [0, 1] = 0.01); `rare_frequency_max` (number [0, 1] = 0.001); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default GRCh38, session); `agi_id` (string, session); `cursor` (string); `evidence_groups` (array of clinvar_p_lp | clinvar_conflicting | clinvar_vus | clinvar_risk_association_protective | clinvar_drug_response | clinvar_benign); `force` (boolean, default false).

**Use when**: Broad Active Genome Index disease or risk triage when exact ClinVar candidate inventory is needed.

## Interpretation Rules

- Pathogenic/likely pathogenic labels need zygosity, inheritance, population
  frequency, gene-disease context, and source quality.
- Carrier language belongs in `phenotype.plan_risk_investigation` with
  `investigation_type:"carrier_review"` after reviewing the group gates.
- VUS and conflicting labels use uncertainty/conflict wording.
- Drug-response labels require pharmacogenomic guideline context before clinical
  actionability is implied.
- Common association/risk/protective labels usually provide limited context for
  personal common-disease risk.

## Routing Checks

- Prioritize ClinVar matches by actionability, review status, uncertainty,
  population context, inheritance, and zygosity.
- If a ClinVar operation returns `status="requires_library_install"`, explain how
  the named library helps this request and ask before installing it.
- Treat ClinVar condition strings as database labels that need interpretation.
- Keep the whole candidate inventory local; send selected public targets to
  Journal source-review memory.

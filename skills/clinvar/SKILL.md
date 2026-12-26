---
name: clinvar
description: |
  Build and inspect ClinVar exact-match evidence and candidate inventories.
  Use for clinical labels, VUS/conflict, carrier context, and drug-response rows.
tools:
  - genomi.check_libraries
  - clinvar.match_variants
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

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### clinvar.match_variants

**Use when**: After an Active Genome Index and the matching build-specific ClinVar library are available to materialize exact ClinVar/sample matches.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default auto, session); `force` (boolean, default false).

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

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

Use `clinvar.query_matches` for records, `clinvar.scan_candidates` for
groups or `health_markers.review_genome` for an overview. See
`skills/conventions/evidence-quality.md`.

## Contract

Use one approved Active Genome Index and local `clinvar-grch38` or
`clinvar-grch37`. For `requires_library_install`, explain and ask first.
Queries and scans build missing matches. Refresh stale results with
`refresh_genome_matches`, approved `agi_id` and build. Matches retry
cleanup. `clinvar_compaction.reclaimed_bytes` tracks recovered space.

Follow `evidence_envelope.next_actions` unchanged, adding the custom
`db` if in `required_params`. Drop cursors on genome, selection or
release changes.

## Tools

### clinvar.match_variants

Materialize ClinVar matches for the selected genome. Use a private
`output` path for a local JSONL of all matched pairs.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default auto, session); `force` (boolean, default false).

### clinvar.query_matches

Find matching source records before ranking, including disagreements,
repeated observations and unclassified records.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `genome_build` (string, default auto, session); `genes` (array of string); `condition_terms` (array of string); `condition_ids` (array of string); `variation_ids` (array of string); `rsids` (array of string); `info_fields` (array of string); `output` (string); `include_trimmed_sample_alleles` (boolean, default false); `cursor` (string).

In a `genomi.GenomeTables` block, `matches = g.query_matches(**filters)`
returns every selected pair. See `matches.result` for release and scope.
For VCF/gVCF use `g.match_calls(matches, fields=["AD"])` to resolve each
FORMAT observation by sample record offset and snapshot.

- All filters must match the same record. Any listed value suffices.
  Omit filters for all pairs. `genes`, `rsids` and `condition_ids` use
  case-insensitive exact IDs. `variation_ids` takes numeric strings.
- `condition_terms` matches consecutive words ignoring punctuation
  and case. A label and ID can name different conditions.
- `info_fields=["CLNACC", "ORIGIN"]` selects case-sensitive tags in
  `clinvar.info` on verified sites-only releases. It does not filter.
  Flags are true, dots and vectors stay intact, absent keys are omitted.
  Defaults include MC, RS, CLNSIGCONF, SVTYPE, CN and AF_ESP, AF_EXAC and AF_TGP.
- `include_trimmed_sample_alleles` trims shared suffix then prefix from
  same-build A/C/G/T sample alleles, keeping both nonempty. No left
  alignment or merging. Check `sample_padding`, `genotype_alts` and
  the native call for `trimmed_sample_allele` matches. Exact exports,
  snapshots and scans stay unchanged.
- `page.total` counts call and source pairs. Follow `continue_match_query`
  until `page.remaining` is zero. For all selected `match_records`, set
  `output` to a new private JSONL path without `cursor`. Retain
  `match_records_export` (digest and count), release and snapshot.
- Check `sample_call`, `match_basis`, `locus_issue` and liftover. Only
  passing calls match. Absence cannot establish a reference genotype
  or exclude a condition.
- Cross-build matches require reciprocal spans. Keep sample alleles
  native. A minus strand denotes a reverse-complemented substitution.
  Indels require a forward span through the next base.
- Cite the local release. Links may show newer evidence. Preserve
  source allele order for frequencies. Aggregate classifications
  cannot be assigned to individual conditions or submitters.

### clinvar.scan_candidates

Review `candidates_by_evidence_group` for calls, quality, IDs, match
basis and review status. Check warnings, coverage and review counts in
`candidate_review_groups`.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `common_frequency_min` (number [0, 1] = 0.01); `rare_frequency_max` (number [0, 1] = 0.001); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default GRCh38, session); `agi_id` (string, session); `cursor` (string); `evidence_groups` (array of clinvar_p_lp | clinvar_conflicting | clinvar_vus | clinvar_risk_association_protective | clinvar_drug_response | clinvar_benign); `force` (boolean, default false).

- The default includes P/LP, conflicting, VUS, risk/association/protective,
  drug response and benign groups. `summary.selected_candidate_variants`
  counts distinct alleles. One allele can appear in several groups.
- `summary.group_rows` tracks rows across groups. Each group has `selected`,
  zero-based `offset` and `emitted` counts. `how_to_select` starts that
  group at zero. Follow `continue_candidate_inventory` until `remaining`
  is zero, including when continuing a health overview.

## Interpretation Rules

- Review zygosity, inheritance, gene–disease evidence, frequency and
  source quality before interpreting pathogenic or likely pathogenic
  labels. A heterozygous finding alone cannot establish carrier status.
  Use `phenotype.plan_risk_investigation` with
  `investigation_type="carrier_review"` and check its evidence gates.
- Preserve uncertainty for VUS, conflicts and weak reviews. Common
  associations rarely determine personal risk. Drug response requires
  pharmacogenomic guideline context.
- Consult other capabilities for independent evidence before concluding.
  Keep personal inventories local. Send only selected public targets to
  Journal source-review memory.

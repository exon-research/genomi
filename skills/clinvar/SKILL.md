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

Investigate labels in a person's approved genome. Use
`clinvar.query_matches` for source rows, `clinvar.scan_candidates` for
grouped triage and `health_markers.review_genome` for a combined first pass.
See `skills/conventions/evidence-quality.md`.

## Contract

Matching requires an approved Active Genome Index and a local
`clinvar-grch38` or `clinvar-grch37` library. If `requires_library_install`,
explain the gap and ask before installing. Queries and scans materialize
missing matches. For stale evidence, use the `refresh_genome_matches`
action with the approved `agi_id` and build. Resolve one profile at a time.
Matching retries pending cleanup. `clinvar_compaction.reclaimed_bytes`
counts space recovered.

Read `evidence_envelope.next_actions` for continuations. Pass the supplied
parameters unchanged and reuse a custom `db` if listed in `required_params`.
Restart without a cursor when changing the genome, selection or release.

## Tools

### clinvar.match_variants

Materialize ClinVar matches for the selected genome. Use a private
`output` path for a local JSONL of all matched pairs.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default auto, session); `force` (boolean, default false).

### clinvar.query_matches

Find matching source records before ranking, including disagreements,
repeated observations and unclassified records.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `genome_build` (string, default auto, session); `genes` (array of string); `condition_terms` (array of string); `condition_ids` (array of string); `variation_ids` (array of string); `rsids` (array of string); `output` (string); `include_trimmed_sample_alleles` (boolean, default false); `cursor` (string).

In an approved Python session, `genomi.tables.GenomeTables` provides
`genome.query_matches(**filters)`. Iterate the complete selection inside its
`with` block and inspect `table.result` for the release and scope.

- Alternatives within each filter are joined by OR. All supplied filters
  must match one source record. Omit filters to inspect every match.
- `genes`, `rsids` and `condition_ids` match exact public symbols or IDs
  ignoring case. `variation_ids` takes numeric strings. Allele IDs and
  submission accessions are different identifiers.
- `condition_terms` matches contiguous words within a label ignoring case
  and punctuation. No synonyms or ontology expansion. A matching label and
  ID may describe different conditions on one record.
- For a same-build search set `include_trimmed_sample_alleles` to true to
  also compare called A/C/G/T alleles after removing shared suffix then
  prefix, keeping both alleles nonempty. A `trimmed_sample_allele` match
  reports `sample_padding` and the original sample call. Check the ALT
  index against `genotype_alts` for multiallelic calls. Only the sample
  allele is shortened. This does not left-align repeats, combine records
  or add results to candidate scans, exact exports or snapshots.
- `page.total` counts pairs of sample calls and source rows. Follow
  `continue_match_query` until `page.remaining` is zero.
- To save every selected row at once, set `output` to a new local file
  and omit `cursor`. Each JSON line is one `match_records` object. Keep the
  `match_records_export` digest and count with the release and snapshot.
  The file contains sensitive sample evidence.
- On single-sample VCF or gVCF indexes, compare `sample_call.record_offset`
  with `record_offset` in `active_genome_index.query_records` for the
  original FORMAT fields. Only compare offsets within one `agi_snapshot_id`.
- Check `sample_call`, `match_basis`, `locus_issue` and any liftover.
  Only passing calls are matched. Absence cannot establish a reference
  genotype or exclude a condition.
- Cite the local release. Variation links can show newer evidence. VCF
  aggregate classifications cannot be assigned to each condition or
  submitter. Frequency vectors in `info` require source allele order.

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
